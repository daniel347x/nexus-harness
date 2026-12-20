"""First-class Antigravity/Neon usage ingestion onto the v7 usage ledger.

Reads strictly Room-discovered Antigravity sessions at their engine-reported
transcript_full.jsonl via agy_records, validated against model_catalog.neon_transcript_models(),
with per-session (dev, ino, byte_offset, last_step_index) read marks in ingest_sessions.
Zero legacy host store reads, zero scalar caches, zero folder scans, zero swallows.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import math
from pathlib import Path
from typing import Any

import agy_records
import model_catalog
from usage_db_sources import parked_generation_settled
from usage_db_store import upsert_call, upsert_session


class NeonRecordError(RuntimeError):
    """Named failure raised on an invalid, truncated, or unknown-model Neon usage record."""

    code = "neon_record_invalid"


def _moment(value: Any) -> float | None:
    if type(value) in (int, float) and math.isfinite(value):
        return float(value)
    if isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt.timestamp() if dt.tzinfo is not None else None
        except (ValueError, OverflowError, OSError):
            return None
    return None


def _neon_transcript_map() -> dict[str, tuple[str, str | None]]:
    """Expand model_catalog.antigravity_models() into exact transcript_model -> (base_model, effort)."""
    mapping: dict[str, tuple[str, str | None]] = {}
    for model_id, spec in model_catalog.antigravity_models().items():
        if spec.get("include_bare_transcript_model"):
            mapping[model_id] = (model_id, None)
        fmt = spec["transcript_model_format"]
        for effort in spec.get("efforts") or ():
            mapping[fmt.format(model=model_id, effort=effort)] = (model_id, effort)
    return mapping


def _extract_neon_call(
    row: dict[str, Any],
    native: str,
    *,
    include_checkpoints: bool = True,
    allowed_models: frozenset[str] | None = None,
    model_map: dict[str, tuple[str, str | None]] | None = None,
) -> dict[str, Any] | None:
    """Validate and extract one Neon PLANNER_RESPONSE/MODEL or CHECKPOINT/SYSTEM usage row."""
    checkpoint = row.get("type") == "CHECKPOINT" and row.get("source") == "SYSTEM"
    if checkpoint and not include_checkpoints:
        return None
    if not checkpoint and (row.get("type") != "PLANNER_RESPONSE" or row.get("source") != "MODEL"):
        return None
    status = row.get("status")
    if status == "RUNNING":
        return None
    if any(row.get(key) is True for key in ("partial", "truncated", "content_truncated", "is_truncated")):
        raise NeonRecordError("Neon invocation explicitly reports incomplete data")
    errored = not checkpoint and status == "ERROR"
    models = model_catalog.neon_transcript_models() if allowed_models is None else allowed_models
    if (status != "DONE" and not errored) or (not checkpoint and row.get("model") not in models):
        raise NeonRecordError(
            f"Neon invocation has an unknown completion ({status!r}) or model ({row.get('model')!r})"
        )
    step = row.get("step_index")
    stamp = _moment(row.get("created_at"))
    counts = [row.get(key) for key in ("input_tokens", "cache_read_tokens", "output_tokens")]
    if (
        not isinstance(native, str)
        or not native
        or type(step) is not int
        or step < 0
        or stamp is None
        or any(type(n) is not int or n < 0 for n in counts)
    ):
        raise NeonRecordError("Neon invocation has missing or invalid identity, timestamp or token counts")
    base_model: str | None = None
    effort: str | None = None
    if not checkpoint:
        raw_model = row["model"]
        resolved_map = _neon_transcript_map() if model_map is None else model_map
        base_model, effort = resolved_map.get(raw_model, (raw_model, None))
    out: dict[str, Any] = {
        "native": native,
        "step": step,
        "at": stamp,
        "tokens": counts,
        "model": base_model,
        "effort": effort,
    }
    if checkpoint:
        out["kind"] = "checkpoint"
    if errored:
        out["status"] = "ERROR"
    return out


# @beacon[
#   id=usage-db-neon@ingest_neon,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Ingests unsettled Antigravity/Neon sessions strictly via Room transcript_path and direct agy_records.read_transcript_delta calls (skipping a session whose current generation equals its parked_settled_generation mark), extracting PLANNER_RESPONSE/MODEL (validated against model_catalog.neon_transcript_models()) and CHECKPOINT/SYSTEM (null model) rows and publishing stable call IDs and the four ingest_sessions read-mark columns atomically per session.,
# ]
def ingest_neon(db, room, *, allowed_models: frozenset[str] | None = None) -> dict:
    """Ingest all unsettled Antigravity sessions in ingest_sessions from their Room-recorded transcript_path."""
    models = model_catalog.neon_transcript_models() if allowed_models is None else allowed_models
    model_map = _neon_transcript_map()
    rows = db.execute(
        """SELECT session_id, transcript_path, engine_session_id, dev, ino, byte_offset, last_step_index,
                  parked_settled_generation
           FROM ingest_sessions
           WHERE engine='antigravity' AND settled_at IS NULL
           ORDER BY discovered_at, session_id"""
    ).fetchall()
    totals = Counter()
    warnings: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    unavailable: list[str] = []
    parked_skipped: list[str] = []

    for row in rows:
        sid = row["session_id"]
        resp = room.session(sid, live=False)
        if not isinstance(resp, dict) or not resp.get("ok"):
            errors.append({"session_id": sid, "error": str(resp.get("error") if isinstance(resp, dict) else resp)})
            continue
        data = resp["data"]
        if parked_generation_settled(row, data):
            parked_skipped.append(sid)
            continue
        transcript_path = data.get("transcript_path") or row["transcript_path"]
        native = data.get("engine_session_id") or row["engine_session_id"]
        if not transcript_path or not native:
            unavailable.append(sid)
            continue
        tp = Path(transcript_path)
        try:
            delta = agy_records.read_transcript_delta(
                tp,
                dev=row["dev"],
                ino=row["ino"],
                byte_offset=row["byte_offset"] or 0,
                last_step_index=row["last_step_index"],
            )
            if delta.warning is not None:
                replace_warn = dict(delta.warning)
                replace_warn["session_id"] = sid
                warnings.append(replace_warn)
            extracted = []
            for _off, _end, _sha, raw in delta.entries:
                call = _extract_neon_call(
                    raw,
                    native,
                    include_checkpoints=True,
                    allowed_models=models,
                    model_map=model_map,
                )
                if call is not None:
                    extracted.append(call)
            with db:
                upsert_session(
                    db,
                    {
                        "id": sid,
                        "backend": "antigravity",
                        "provider": "antigravity",
                        "program_root": data.get("program"),
                        "seat_role": data.get("role") or "not recorded",
                        "native_id": native,
                        "model": data.get("model") or data.get("requested_model"),
                    },
                )
                for call in extracted:
                    fresh, cached, output = call["tokens"]
                    checkpoint = call.get("kind") == "checkpoint"
                    errored = not checkpoint and call.get("status") == "ERROR"
                    totals["changed_calls"] += upsert_call(
                        db,
                        {
                            "id": f"antigravity:{call['native']}:{call['step']}",
                            "session_id": sid,
                            "timestamp": call["at"],
                            "step_index": call["step"],
                            "provider": "antigravity",
                            "model": None if checkpoint else call["model"],
                            "thinking_level": None if checkpoint else call.get("effort"),
                            "input_uncached": fresh,
                            "cache_read": cached,
                            "cache_write": 0,
                            "output": output,
                            "reasoning": None,
                            "context_tokens": fresh + cached,
                            "usage_known": 1,
                            "source": "antigravity",
                            "response_id": f"{call['native']}:{call['step']}",
                            "finish": "checkpoint" if checkpoint else ("error" if errored else "stop"),
                            "error_code": "native_error" if errored else None,
                            "billing_account": None,
                            "billing_evidence": "Native account identity was not recorded",
                            "file_path": str(tp),
                            "call_kind": "checkpoint" if checkpoint else "planner",
                            "is_final": 1,
                            "order_closed": 1,
                            "final_reason": "checkpoint" if checkpoint else "neon_step",
                        },
                    )
                    totals["calls"] += 1
                    if checkpoint:
                        totals["checkpoint_records"] += 1
                    else:
                        totals["planner_calls"] += 1
                        if errored:
                            totals["errored_calls"] += 1
                db.execute(
                    """UPDATE ingest_sessions
                       SET transcript_path=?, engine_session_id=?, dev=?, ino=?, byte_offset=?, last_step_index=?
                       WHERE session_id=?""",
                    (str(tp), native, delta.dev, delta.ino, delta.byte_offset, delta.last_step_index, sid),
                )
            totals["sessions"] += 1
        except agy_records.CopyUnavailableError:
            unavailable.append(sid)
        except (agy_records.AgyRecordError, NeonRecordError, OSError) as exc:
            errors.append({"session_id": sid, "path": str(tp), "error": str(exc)})

    return {
        "status": "partial" if errors else "ok",
        "sessions": totals["sessions"],
        "calls": totals["calls"],
        "planner_calls": totals["planner_calls"],
        "errored_calls": totals["errored_calls"],
        "checkpoint_records": totals["checkpoint_records"],
        "changed_calls": totals["changed_calls"],
        "unavailable": unavailable,
        "parked_skipped": parked_skipped,
        "warnings": warnings,
        "errors": errors,
    }
