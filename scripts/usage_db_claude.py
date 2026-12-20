"""First-class incremental Claude transcript ingestion onto the v7 usage ledger.

Reads strictly Room-discovered sessions at their engine-reported transcript_path
plus sibling <stem>/subagents/agent-<id>.jsonl files via claude_records rules,
tracking per-file (dev, ino, byte_offset, last_uuid) read marks in ingest_files.
Never scans project folders, never uses file-time cutoffs, never synthesizes
sidechain agent ids or session prefixes, and never re-reads a replaced file from byte 0.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
import os
from pathlib import Path
import stat
import time
from typing import Any

import claude_records
from usage_db_sources import parked_generation_settled
from usage_db_store import upsert_call, upsert_session, upsert_tool_call, upsert_turn
from usage_db_turns import capped, class_of, edited_paths, tool_classes, waits_of


def _iso_seconds(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) / 1000.0 if value > 1e11 else float(value)
    if isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt.timestamp() if dt.tzinfo is not None else None
        except (ValueError, OverflowError):
            return None
    return None


def _parse_jsonl_chunk(path: Path, offset: int) -> tuple[list[dict[str, Any]], int, str | None]:
    """Read complete newline-terminated JSONL objects strictly starting at byte offset."""
    records: list[dict[str, Any]] = []
    last_uuid: str | None = None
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
                raise claude_records.ClaudeReadError(
                    f"read_failed: {path}:+{lineno} (offset {begin}): invalid UTF-8 ({exc})",
                    path=str(path),
                    line=lineno,
                ) from exc
            try:
                obj = json.loads(decoded)
            except json.JSONDecodeError as exc:
                raise claude_records.ClaudeReadError(
                    f"read_failed: {path}:+{lineno} (offset {begin}): malformed JSON ({exc.msg})",
                    path=str(path),
                    line=lineno,
                ) from exc
            if not isinstance(obj, dict):
                raise claude_records.ClaudeReadError(
                    f"read_failed: {path}:+{lineno} (offset {begin}): JSONL record must be an object",
                    path=str(path),
                    line=lineno,
                )
            records.append(obj)
            uid = obj.get("uuid")
            if isinstance(uid, str) and uid:
                last_uuid = uid
    return records, pos, last_uuid


def _verify_uuid_before_offset(path: Path, byte_offset: int, expected_uuid: str | None) -> bool:
    """Verify the last complete non-blank JSONL line ending at byte_offset carries expected_uuid."""
    if byte_offset == 0:
        return expected_uuid is None
    if not expected_uuid:
        return True
    try:
        with path.open("rb") as fh:
            # Read backwards in bounded chunks until we capture the final non-blank line ending at byte_offset.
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
                    return isinstance(obj, dict) and obj.get("uuid") == expected_uuid
                chunk_size = min(chunk_size * 2, 1024 * 1024)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return False


def _read_incremental_file(
    path: Path,
    mark: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], int, int, int, str | None, dict[str, Any] | None]:
    """Read strictly unread records from path using verified (dev, ino, byte_offset, last_uuid) mark.

    Returns (new_records, dev, ino, new_offset, new_last_uuid, warning_or_none).
    A replaced file NEVER re-reads from byte 0: it continues strictly after last_uuid, or
    if last_uuid is absent it re-anchors at current EOF with a visible warning.
    """
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise claude_records.CopyUnavailableError(f"copy_unavailable: {path}", path=str(path)) from exc
    except OSError as exc:
        raise claude_records.ClaudeReadError(f"read_failed: {path}: {exc}", path=str(path)) from exc
    if not stat.S_ISREG(st.st_mode):
        raise claude_records.CopyUnavailableError(f"copy_unavailable: not a regular file: {path}", path=str(path))

    dev, ino, size = st.st_dev, st.st_ino, st.st_size
    if mark is None:
        recs, new_off, last_uid = _parse_jsonl_chunk(path, 0)
        return recs, dev, ino, new_off, last_uid, None

    old_dev = mark.get("dev")
    old_ino = mark.get("ino")
    old_off = mark.get("byte_offset") or 0
    old_uid = mark.get("last_uuid")

    same_file = (
        old_dev == dev
        and old_ino == ino
        and size >= old_off
        and _verify_uuid_before_offset(path, old_off, old_uid)
    )
    if same_file:
        if size == old_off:
            return [], dev, ino, old_off, old_uid, None
        recs, new_off, last_uid = _parse_jsonl_chunk(path, old_off)
        return recs, dev, ino, new_off, (last_uid or old_uid), None

    # File was replaced, rotated, or rewritten: NEVER re-read from byte 0.
    all_recs, eof_off, eof_uid = _parse_jsonl_chunk(path, 0)
    if old_uid is not None:
        anchor_idx = None
        for idx, rec in enumerate(all_recs):
            if rec.get("uuid") == old_uid:
                anchor_idx = idx
                break
        if anchor_idx is not None:
            tail = all_recs[anchor_idx + 1 :]
            new_uid = old_uid
            for rec in reversed(tail):
                u = rec.get("uuid")
                if isinstance(u, str) and u:
                    new_uid = u
                    break
            return tail, dev, ino, eof_off, new_uid, None

    # Unmatched replacement: log visible warning and re-anchor at EOF without re-admitting history.
    warning = {
        "code": "file_replaced_reanchored_at_eof",
        "path": str(path),
        "previous_last_uuid": old_uid,
        "reanchored_uuid": eof_uid,
        "byte_offset": eof_off,
    }
    return [], dev, ino, eof_off, eof_uid, warning


def _extract_text_blocks(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            b["text"]
            for b in content
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
        )
    return ""


def _ingest_claude_file(
    db,
    *,
    sid: str,
    file_path: Path,
    is_subagent: bool,
    file_agent_id: str | None,
    session_login: str | None,
    r11_account: str | None,
    warnings: list[dict[str, Any]],
) -> Counter:
    counts = Counter()
    path_str = str(file_path)
    mark_row = db.execute(
        "SELECT dev, ino, byte_offset, last_uuid FROM ingest_files WHERE session_id=? AND path=?",
        (sid, path_str),
    ).fetchone()
    mark = dict(mark_row) if mark_row is not None else None

    records, dev, ino, new_off, new_uid, replace_warn = _read_incremental_file(file_path, mark)
    if replace_warn is not None:
        replace_warn["session_id"] = sid
        warnings.append(replace_warn)

    classes = tool_classes()
    # Track the latest provider message.id seen in this file so any later distinct message.id
    # order-closes earlier answers and tool rows in this file.
    latest_mid_row = db.execute(
        """SELECT message_id FROM calls
           WHERE session_id=? AND file_path=? AND message_id IS NOT NULL
           ORDER BY rowid DESC LIMIT 1""",
        (sid, path_str),
    ).fetchone()
    current_mid: str | None = latest_mid_row[0] if latest_mid_row is not None else None
    recorded_agent_id: str | None = file_agent_id

    with db:
        upsert_session(db, {"id": sid, "backend": "claude"})
        for idx, rec in enumerate(records):
            if rec.get("isMeta"):
                continue
            is_sidechain = bool(rec.get("isSidechain"))
            raw_agent = rec.get("agentId")
            agent_id = raw_agent if isinstance(raw_agent, str) and raw_agent else None
            if is_sidechain and agent_id is None:
                warnings.append(
                    {
                        "code": "sidechain_agent_id_missing",
                        "session_id": sid,
                        "path": path_str,
                        "uuid": rec.get("uuid"),
                    }
                )
            if agent_id is not None and recorded_agent_id is None:
                recorded_agent_id = agent_id

            rec_type = rec.get("type")
            rec_uuid = rec.get("uuid") if isinstance(rec.get("uuid"), str) and rec.get("uuid") else None
            ts = _iso_seconds(rec.get("timestamp")) or 0.0
            msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}

            if rec_type == "assistant":
                raw_mid = msg.get("id")
                mid = raw_mid if isinstance(raw_mid, str) and raw_mid else None
                if mid is not None and current_mid is not None and mid != current_mid:
                    # A later distinct message.id order-closes all earlier message.id rows & tool rows in this file.
                    db.execute(
                        """UPDATE calls SET order_closed=1
                           WHERE session_id=? AND file_path=? AND message_id IS NOT NULL AND message_id!=?
                             AND order_closed=0""",
                        (sid, path_str, mid),
                    )
                    db.execute(
                        """UPDATE tool_calls SET order_closed=1
                           WHERE session_id=? AND file_path=? AND message_id IS NOT NULL AND message_id!=?
                             AND order_closed=0""",
                        (sid, path_str, mid),
                    )
                if mid is not None:
                    current_mid = mid

                # Population (i): provider-answer counts keyed by (session_id, file_path, message.id).
                if mid is not None:
                    usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
                    inp = usage.get("input_tokens")
                    cread = usage.get("cache_read_input_tokens")
                    cwrite = usage.get("cache_creation_input_tokens")
                    out = usage.get("output_tokens")
                    usage_known = int(any(isinstance(v, int) for v in (inp, cread, cwrite, out)))
                    context = None
                    if any(isinstance(v, int) for v in (inp, cread, cwrite)):
                        context = int((inp or 0) + (cread or 0) + (cwrite or 0))
                    stop_reason = msg.get("stop_reason")
                    is_final = 1 if stop_reason is not None else 0
                    effort = rec.get("effort") if isinstance(rec.get("effort"), str) and rec.get("effort") else None
                    model = msg.get("model") if isinstance(msg.get("model"), str) and msg.get("model") else None
                    content = msg.get("content") if isinstance(msg.get("content"), list) else []
                    tool_uses = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
                    tool_names = [b.get("name") for b in tool_uses if isinstance(b.get("name"), str)]
                    call_pk = f"claude:{sid}:{path_str}:{mid}"
                    existing = db.execute(
                        "SELECT is_final, order_closed, tool_count, tool_names FROM calls WHERE id=?",
                        (call_pk,),
                    ).fetchone()
                    prev_tools = existing["tool_count"] or 0 if existing is not None else 0
                    prev_names = json.loads(existing["tool_names"]) if (existing is not None and existing["tool_names"]) else []
                    merged_names = prev_names + tool_names
                    billing_account = r11_account or session_login
                    billing_evidence = (
                        "R11 proxy_exchanges"
                        if r11_account
                        else ("Room session.login" if session_login else "not recorded")
                    )
                    call_row = {
                        "id": call_pk,
                        "session_id": sid,
                        "timestamp": ts,
                        "provider": "anthropic",
                        "model": model,
                        "thinking_level": effort,
                        "input_uncached": inp if isinstance(inp, int) else None,
                        "cache_read": cread if isinstance(cread, int) else None,
                        "cache_write": cwrite if isinstance(cwrite, int) else None,
                        "output": out if isinstance(out, int) else None,
                        "reasoning": None,
                        "context_tokens": context,
                        "tool_count": prev_tools + len(tool_uses),
                        "tool_names": json.dumps(merged_names) if merged_names else None,
                        "source": "claude",
                        "response_id": mid,
                        "billing_account": billing_account,
                        "billing_evidence": billing_evidence,
                        "finish": stop_reason,
                        "usage_known": usage_known,
                        "file_path": path_str,
                        "message_id": mid,
                        "call_kind": "assistant",
                        "is_final": 1 if (is_final or (existing is not None and existing["is_final"] == 1)) else 0,
                        "order_closed": existing["order_closed"] if existing is not None else 0,
                        "final_reason": "stop_reason" if is_final else None,
                    }
                    counts["calls_changed"] += upsert_call(db, call_row)
                    counts["calls"] += 1

                # Population (ii): record text keyed by (session_id, file_path, record_uuid) — final & order-closed as read.
                content = msg.get("content") if isinstance(msg.get("content"), list) else []
                text_val = _extract_text_blocks(content)
                if text_val and rec_uuid is not None:
                    counts["turns_changed"] += upsert_turn(
                        db,
                        {
                            "id": f"claude-rec:{sid}:{path_str}:{rec_uuid}",
                            "session_id": sid,
                            "at": ts,
                            "input_id": rec_uuid,
                            "kind": "assistant_text",
                            "kind_source": "claude_record",
                            "absorbed": "after-turn",
                            "source": "claude",
                            "file_path": path_str,
                            "message_id": mid,
                            "record_uuid": rec_uuid,
                            "text": text_val,
                            "is_final": 1,
                            "order_closed": 1,
                            "final_reason": "record_appended",
                        },
                    )

                # Population (iii): tool rows keyed by (session_id, file_path, tool_use_id).
                for b_idx, block in enumerate(content):
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    tuid = block.get("id")
                    if not isinstance(tuid, str) or not tuid:
                        tuid = f"{rec_uuid or mid or idx}:{b_idx}"
                    tool_name = str(block.get("name") or "unknown")
                    raw_inp = block.get("input")
                    stored_inp = capped(raw_inp)
                    wk, wo = waits_of(tool_name, stored_inp)
                    tc_pk = f"claude-tool:{sid}:{path_str}:{tuid}"
                    counts["tool_calls_changed"] += upsert_tool_call(
                        db,
                        {
                            "id": tc_pk,
                            "session_id": sid,
                            "call_id": tuid,
                            "call_row": f"claude:{sid}:{path_str}:{mid}" if mid else None,
                            "tool": tool_name,
                            "input": stored_inp,
                            "started_at": ts,
                            "background": 1
                            if isinstance(raw_inp, dict)
                            and (raw_inp.get("run_in_background") or raw_inp.get("background"))
                            else 0,
                            "class": class_of(tool_name, stored_inp, classes.version),
                            "class_rules": classes.version,
                            "edited_paths": edited_paths(tool_name, raw_inp),
                            "exit_status": "unknown",
                            "source": "claude",
                            "waits_on_kind": wk,
                            "waits_on": wo,
                            "file_path": path_str,
                            "message_id": mid,
                            "is_final": 0,
                            "order_closed": 0,
                        },
                    )

            elif rec_type == "user":
                content = msg.get("content")
                blocks = content if isinstance(content, list) else []
                results = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"]
                for block in results:
                    tuid = block.get("tool_use_id")
                    if not isinstance(tuid, str) or not tuid:
                        continue
                    tc_pk = f"claude-tool:{sid}:{path_str}:{tuid}"
                    exit_status = "error" if block.get("is_error") else "ok"
                    cur = db.execute(
                        """UPDATE tool_calls
                           SET ended_at=?, exit_status=?, is_final=1, order_closed=1, final_reason='tool_result'
                           WHERE id=?""",
                        (ts, exit_status, tc_pk),
                    )
                    counts["tool_results_matched"] += cur.rowcount

                prose = _extract_text_blocks(
                    [b for b in blocks if not (isinstance(b, dict) and b.get("type") == "tool_result")]
                ) if results else (content if isinstance(content, str) else _extract_text_blocks(blocks))
                if prose and rec_uuid is not None:
                    origin_obj = rec.get("origin") if isinstance(rec.get("origin"), dict) else {}
                    is_notice = (
                        origin_obj.get("kind") == "task-notification"
                        or rec.get("turnOrigin") == "task_notification"
                    )
                    counts["turns_changed"] += upsert_turn(
                        db,
                        {
                            "id": f"claude-rec:{sid}:{path_str}:{rec_uuid}",
                            "session_id": sid,
                            "at": ts,
                            "input_id": rec_uuid,
                            "kind": "notice" if is_notice else "user",
                            "kind_source": "claude_record",
                            "absorbed": "after-turn",
                            "source": "claude",
                            "file_path": path_str,
                            "record_uuid": rec_uuid,
                            "text": prose,
                            "is_final": 1,
                            "order_closed": 1,
                            "final_reason": "record_appended",
                        },
                    )

            elif rec_type == "attachment":
                queued = claude_records.queued_delivery(rec)
                if queued is not None:
                    uid = queued["source_uuid"] or rec_uuid or f"queued-{idx}"
                    counts["turns_changed"] += upsert_turn(
                        db,
                        {
                            "id": f"claude-rec:{sid}:{path_str}:{uid}",
                            "session_id": sid,
                            "at": ts,
                            "input_id": queued["source_uuid"] or rec_uuid,
                            "kind": "notice" if queued["origin"] == "task-notification" else "queued_user",
                            "kind_source": "claude_queued_delivery",
                            "absorbed": "mid-turn",
                            "source": "claude",
                            "file_path": path_str,
                            "record_uuid": rec_uuid or uid,
                            "text": queued["text"],
                            "is_final": 1,
                            "order_closed": 1,
                            "final_reason": "record_appended",
                        },
                    )

        db.execute(
            """INSERT INTO ingest_files
               (session_id, path, is_subagent, agent_id, dev, ino, byte_offset, last_uuid, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)
               ON CONFLICT(session_id, path) DO UPDATE SET
                 is_subagent=excluded.is_subagent, agent_id=coalesce(excluded.agent_id, ingest_files.agent_id),
                 dev=excluded.dev, ino=excluded.ino, byte_offset=excluded.byte_offset,
                 last_uuid=excluded.last_uuid, updated_at=excluded.updated_at""",
            (sid, path_str, 1 if is_subagent else 0, recorded_agent_id, dev, ino, new_off, new_uid, time.time()),
        )
    counts["records"] += len(records)
    return counts


def _r11_claude_account(room, sid: str) -> str | None:
    if room is None or not hasattr(room, "proxy_exchanges"):
        return None
    resp = room.proxy_exchanges(sid)
    if not isinstance(resp, dict):
        raise RuntimeError(f"Room.proxy_exchanges({sid}): unexpected reply {resp!r}")
    if not resp.get("ok"):
        err = resp.get("error") or {}
        if isinstance(err, dict) and err.get("code") in ("not_found", "unknown_coverage"):
            return None
        raise RuntimeError(f"Room.proxy_exchanges({sid}): {err or resp}")
    items = resp["items"]
    if not isinstance(items, list):
        raise RuntimeError(f"Room.proxy_exchanges({sid}): malformed items {type(items).__name__}")
    accounts = {
        r["wire_account_id"]
        for r in items
        if r.get("wire_account_id")
    }
    return next(iter(accounts)) if len(accounts) == 1 else None


# @beacon[
#   id=usage-db-claude@ingest_claude,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Ingests unsettled Claude sessions strictly via Room transcript_path plus sibling subagents/agent-*.jsonl files under per-file ingest_files read marks, maintaining three distinct native populations (calls, record text, tool rows) without folder scans or side-channel stores; a session whose current generation equals its parked_settled_generation mark is skipped (parked_skipped) until generation g+1.,
# ]
def ingest_claude(db, room) -> dict:
    """Ingest all unsettled Claude sessions in ingest_sessions from their Room-recorded transcript_path."""
    rows = db.execute(
        """SELECT session_id, transcript_path, parked_settled_generation FROM ingest_sessions
           WHERE engine='claude' AND settled_at IS NULL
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
        if not transcript_path:
            unavailable.append(sid)
            continue
        tp = Path(transcript_path)
        session_login = data.get("login")
        r11_account = _r11_claude_account(room, sid)

        files_to_read: list[tuple[Path, bool, str | None]] = [(tp, False, None)]
        for sub in claude_records.list_subagents(tp):
            if sub.get("status") != "ok":
                warnings.append(
                    {
                        "code": "subagent_label_not_known",
                        "session_id": sid,
                        "path": sub["path"],
                        "label": "label not known",
                        "error": sub.get("error"),
                    }
                )
            files_to_read.append((Path(sub["path"]), True, sub.get("agent_file_id")))

        session_ok = False
        for file_path, is_subagent, file_agent_id in files_to_read:
            try:
                file_counts = _ingest_claude_file(
                    db,
                    sid=sid,
                    file_path=file_path,
                    is_subagent=is_subagent,
                    file_agent_id=file_agent_id,
                    session_login=session_login,
                    r11_account=r11_account,
                    warnings=warnings,
                )
                totals.update(file_counts)
                totals["files"] += 1
                session_ok = True
            except claude_records.CopyUnavailableError:
                if not is_subagent:
                    unavailable.append(sid)
                else:
                    warnings.append({"code": "subagent_copy_unavailable", "session_id": sid, "path": str(file_path)})
            except (claude_records.ClaudeRecordError, OSError) as exc:
                errors.append({"session_id": sid, "path": str(file_path), "error": str(exc)})
        if session_ok:
            totals["sessions"] += 1

    return {
        "sessions": totals["sessions"],
        "files": totals["files"],
        "records": totals["records"],
        "calls": totals["calls"],
        "calls_changed": totals["calls_changed"],
        "turns_changed": totals["turns_changed"],
        "tool_calls_changed": totals["tool_calls_changed"],
        "tool_results_matched": totals["tool_results_matched"],
        "unavailable": unavailable,
        "parked_skipped": parked_skipped,
        "warnings": warnings,
        "errors": errors,
    }
