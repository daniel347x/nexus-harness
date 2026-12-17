"""First-class Antigravity/Neon usage ingestion onto the v7 usage ledger.

Reads strictly Room-discovered Antigravity sessions at their engine-reported
transcript_full.jsonl via agy_records, validated against model_catalog.neon_transcript_models(),
with per-session (dev, ino, byte_offset, last_step_index) read marks in ingest_sessions.
Zero legacy host store reads, zero scalar caches, zero folder scans, zero swallows.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
import math
import os
from pathlib import Path
import stat
from typing import Any

import agy_records
import model_catalog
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


def _verify_step_before_offset(path: Path, byte_offset: int, expected_step: int | None) -> bool:
    if byte_offset == 0:
        return expected_step is None
    if expected_step is None:
        return True
    try:
        with path.open("rb") as fh:
            chunk_size = min(byte_offset, 65536)
            pos = byte_offset
            tail = b""
            while pos > 0:
                step = min(pos, chunk_size)
                pos -= step
                fh.seek(pos)
                tail = fh.read(step) + tail
                lines = [ln for ln in tail.splitlines() if ln.strip()]
                if len(lines) >= 2 or pos == 0:
                    if not lines:
                        return False
                    obj = json.loads(lines[-1].decode("utf-8"))
                    return isinstance(obj, dict) and obj.get("step_index") == expected_step
                chunk_size = min(chunk_size * 2, 1024 * 1024)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return False


def _read_chunk_from(path: Path, offset: int) -> tuple[list[dict[str, Any]], int, int | None]:
    rows: list[dict[str, Any]] = []
    last_step: int | None = None
    pos = offset
    lineno = 0
    with path.open("rb") as fh:
        fh.seek(offset)
        while True:
            begin = fh.tell()
            raw_line = fh.readline()
            if not raw_line:
                pos = begin
                break
            if not raw_line.endswith(b"\n"):
                pos = begin
                break
            pos = fh.tell()
            lineno += 1
            if not raw_line.strip():
                continue
            try:
                decoded = raw_line.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise agy_records.AgyReadError(
                    f"read_failed: {path}:+{lineno}: invalid UTF-8 ({exc})",
                    path=str(path),
                    line=lineno,
                ) from exc
            try:
                obj = json.loads(decoded)
            except json.JSONDecodeError as exc:
                raise agy_records.AgyReadError(
                    f"read_failed: {path}:+{lineno}: malformed JSON ({exc.msg})",
                    path=str(path),
                    line=lineno,
                ) from exc
            if not isinstance(obj, dict):
                raise agy_records.AgyReadError(
                    f"read_failed: {path}:+{lineno}: JSONL record must be an object",
                    path=str(path),
                    line=lineno,
                )
            step = obj.get("step_index")
            if type(step) is not int or step < 0:
                raise agy_records.AgyReadError(
                    f"step_order_invalid: {path}:+{lineno}: invalid step_index {step!r}",
                    code="step_order_invalid",
                    path=str(path),
                    line=lineno,
                )
            if last_step is not None and step <= last_step:
                raise agy_records.AgyReadError(
                    f"step_order_invalid: {path}:+{lineno}: step_index {step} <= {last_step}",
                    code="step_order_invalid",
                    path=str(path),
                    line=lineno,
                )
            last_step = step
            rows.append(obj)
    return rows, pos, last_step


def _read_incremental_neon(
    path: Path,
    mark: dict[str, Any],
) -> tuple[list[dict[str, Any]], int, int, int, int | None, dict[str, Any] | None]:
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise agy_records.CopyUnavailableError(f"copy_unavailable: {path}", path=str(path)) from exc
    except OSError as exc:
        raise agy_records.AgyReadError(f"read_failed: {path}: {exc}", path=str(path)) from exc
    if not stat.S_ISREG(st.st_mode):
        raise agy_records.CopyUnavailableError(f"copy_unavailable: not a regular file: {path}", path=str(path))

    dev, ino, size = st.st_dev, st.st_ino, st.st_size
    old_dev = mark.get("dev")
    old_ino = mark.get("ino")
    old_off = mark.get("byte_offset") or 0
    old_step = mark.get("last_step_index")

    if old_dev is None and old_ino is None and old_step is None and old_off == 0:
        entries = agy_records.read_transcript(path)
        rows: list[dict[str, Any]] = []
        last_step: int | None = None
        eof_off = 0
        for _off, end, _sha, obj in entries:
            step = obj.get("step_index")
            if type(step) is not int or step < 0:
                raise agy_records.AgyReadError(
                    f"step_order_invalid: {path}: invalid step_index {step!r}",
                    code="step_order_invalid",
                    path=str(path),
                )
            if last_step is not None and step <= last_step:
                raise agy_records.AgyReadError(
                    f"step_order_invalid: {path}: step_index {step} <= {last_step}",
                    code="step_order_invalid",
                    path=str(path),
                )
            last_step = step
            eof_off = end
            rows.append(obj)
        return rows, dev, ino, eof_off, last_step, None

    same_file = (
        old_dev == dev
        and old_ino == ino
        and size >= old_off
        and _verify_step_before_offset(path, old_off, old_step)
    )
    if same_file:
        if size == old_off:
            return [], dev, ino, old_off, old_step, None
        rows, new_off, new_step = _read_chunk_from(path, old_off)
        if old_step is not None and rows and rows[0]["step_index"] <= old_step:
            raise agy_records.AgyReadError(
                f"step_order_invalid: {path}: step_index {rows[0]['step_index']} <= {old_step}",
                code="step_order_invalid",
                path=str(path),
            )
        return rows, dev, ino, new_off, (new_step if new_step is not None else old_step), None

    # Replaced file: NEVER re-read from byte 0. Continue strictly after old_step, or re-anchor at EOF visibly.
    entries = agy_records.read_transcript(path)
    all_rows = [obj for _off, _end, _sha, obj in entries]
    eof_off = entries[-1][1] if entries else 0
    eof_step = all_rows[-1].get("step_index") if all_rows else None
    if old_step is not None:
        anchor_idx = None
        for idx, obj in enumerate(all_rows):
            if obj.get("step_index") == old_step:
                anchor_idx = idx
                break
        if anchor_idx is not None:
            tail = all_rows[anchor_idx + 1 :]
            new_step = tail[-1]["step_index"] if tail else old_step
            return tail, dev, ino, eof_off, new_step, None

    warning = {
        "code": "file_replaced_reanchored_at_eof",
        "path": str(path),
        "previous_last_step_index": old_step,
        "reanchored_step_index": eof_step,
        "byte_offset": eof_off,
    }
    return [], dev, ino, eof_off, eof_step, warning


# @beacon[
#   id=usage-db-neon@ingest_neon,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Ingests unsettled Antigravity/Neon sessions strictly via Room transcript_path and agy_records.read_transcript under ingest_sessions read marks, validating models against model_catalog.neon_transcript_models() and keeping CHECKPOINT rows distinct with null model.,
# ]
def ingest_neon(db, room, *, allowed_models: frozenset[str] | None = None) -> dict:
    """Ingest all unsettled Antigravity sessions in ingest_sessions from their Room-recorded transcript_path."""
    models = model_catalog.neon_transcript_models() if allowed_models is None else allowed_models
    model_map = _neon_transcript_map()
    rows = db.execute(
        """SELECT session_id, transcript_path, engine_session_id, dev, ino, byte_offset, last_step_index
           FROM ingest_sessions
           WHERE engine='antigravity' AND settled_at IS NULL
           ORDER BY discovered_at, session_id"""
    ).fetchall()
    totals = Counter()
    warnings: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    unavailable: list[str] = []

    for row in rows:
        sid = row["session_id"]
        resp = room.session(sid, live=False)
        if not isinstance(resp, dict) or not resp.get("ok"):
            errors.append({"session_id": sid, "error": str(resp.get("error") if isinstance(resp, dict) else resp)})
            continue
        data = resp["data"]
        transcript_path = data.get("transcript_path") or row["transcript_path"]
        native = data.get("engine_session_id") or row["engine_session_id"]
        if not transcript_path or not native:
            unavailable.append(sid)
            continue
        tp = Path(transcript_path)
        try:
            new_rows, dev, ino, new_off, new_step, replace_warn = _read_incremental_neon(tp, dict(row))
            if replace_warn is not None:
                replace_warn["session_id"] = sid
                warnings.append(replace_warn)
            extracted = []
            for raw in new_rows:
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
                    (str(tp), native, dev, ino, new_off, new_step, sid),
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
        "warnings": warnings,
        "errors": errors,
    }
