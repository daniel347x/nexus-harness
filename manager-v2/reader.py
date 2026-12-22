"""Manager App v2 reads: one live request each, no store, no cache, no saved position.

Every answer is computed from the core's own recorded rows (`Room`), the engine's recorded transcript
through the one decoders (`claude_records`, `agy_records`, `opencode_records`), or the History archive's
labelled historical copy — chosen once per request by `history_archive.select_copy` from recorded facts
(a recorded purge row, a close request with no recorded transcript_path, or an id with no Room row that
the archive records). A read that cannot answer from a recorded fact refuses by name (never an empty
list, never a live-error fallback).

Per-engine read positions (packet U9D-1): a turn read answers the records after the supplied position
**and the whole current form of every item a returned record belongs to or completes**, keyed by its
canonical `turn:<session>@<message>` subject. Claude's position is its last record `uuid`; Neon's is its
last `step_index`; OpenCode keeps no position and every read returns the whole message list. A position the
source no longer holds answers 409 `position_unknown`.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import sys
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
_SCRIPTS = _HERE.parent / "scripts"
_PANE = _HERE.parent / "transcription-pane"
for _path in (str(_SCRIPTS), str(_PANE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import agy_records  # noqa: E402
import claude_records  # noqa: E402
from . import marks_bridge  # noqa: E402
import oc_claude  # noqa: E402
import opencode_records  # noqa: E402
from engine.room import Room  # noqa: E402
import phone_links_server  # noqa: E402
from program_cards import core_of  # noqa: E402
import seat_roles  # noqa: E402
from .marks_bridge import MarkBridgeError  # noqa: E402

PAGE_SIZE = 500
PROGRAMS_CAP = 1000
RECENT_SEATS_LIMIT = 200
PREVIEW_CHARS = 120
DETAIL_BYTES = 2 * 1024 * 1024
TIME_SPARK_BINS = 16
NOTE_KIND_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
DECISION_ID_RE = re.compile(r"^(?:D-\d+|DR-\d{8}-\d+)$")
REPORT_STATES = frozenset(("open", "writing", "landed", "archived"))
TOKEN_SPARK = {"available": False, "reason": "D-63 · Ticket [ap:M89373] not served", "series": []}
HISTORY_COPY_LABEL = "historical (Docket retired at C7)"
_TOOL_STATUS = {
    "completed": "ok",
    "error": "error",
    "running": "running",
    "pending": "running",
    "stored": "ok",
    "pending-or-missing": "unknown",
}
EMPTY_SESSION_MARKS = {"starred": False, "pinned": False, "name": None, "manager_session": None, "tags": []}
SENDER_MESSAGE_STATES = ("passed", "not known", "returned")


# --------------------------------------------------------------------------- small shared readers


def _room_failure(answer: Any, what: str) -> MarkBridgeError:
    error = answer.get("error") if isinstance(answer, dict) else None
    code = str((error or {}).get("code") or (answer.get("code") if isinstance(answer, dict) else "") or "unknown_coverage")
    message = str((error or {}).get("message") or (answer.get("message") if isinstance(answer, dict) else "") or f"{what} failed")
    return MarkBridgeError(404 if code == "not_found" else 503, code, message)


def answer_items(answer: Any, what: str) -> list[dict[str, Any]]:
    """One Room listing answer's items; an unavailable answer refuses by the core's own code."""
    if not isinstance(answer, dict) or answer.get("ok") is not True:
        raise _room_failure(answer, what)
    items = answer.get("items")
    if not isinstance(items, list):
        raise MarkBridgeError(503, "unknown_coverage", f"{what} returned no items list")
    return items


def answer_data(answer: Any, what: str) -> dict[str, Any]:
    """One Room single-answer payload; an unavailable answer refuses by the core's own code."""
    if not isinstance(answer, dict) or answer.get("ok") is not True:
        raise _room_failure(answer, what)
    data = answer.get("data")
    if not isinstance(data, dict):
        raise MarkBridgeError(503, "unknown_coverage", f"{what} returned no data object")
    return data


def drain(room: Room, method: str, **kwargs: Any) -> list[dict[str, Any]]:
    """Page one Room keyset listing to completion; a repeated cursor or a failed page refuses loudly."""
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    seen: set[str] = set()
    while True:
        answer = getattr(room, method)(**kwargs, limit=PAGE_SIZE, cursor=cursor)
        items.extend(answer_items(answer, f"Room.{method}"))
        if not answer.get("has_more"):
            return items
        cursor = answer.get("next_cursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise MarkBridgeError(503, "unknown_coverage", f"Room.{method} page cursor is not usable")
        seen.add(cursor)


def drain_bounded(room: Room, method: str, *, max_items: int, **kwargs: Any) -> tuple[list[dict[str, Any]], bool]:
    """Page one Room keyset listing up to max_items; reports honestly whether more rows remain."""
    cap = max(1, int(max_items))
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    seen: set[str] = set()
    while len(items) < cap:
        page_limit = min(PAGE_SIZE, cap - len(items))
        answer = getattr(room, method)(**kwargs, limit=page_limit, cursor=cursor)
        page = answer_items(answer, f"Room.{method}")
        items.extend(page)
        if not answer.get("has_more"):
            return items[:cap], False
        if len(items) >= cap:
            return items[:cap], True
        cursor = answer.get("next_cursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise MarkBridgeError(503, "unknown_coverage", f"Room.{method} page cursor is not usable")
        seen.add(cursor)
    return items[:cap], False


def session_row(room: Room, sid: str) -> dict[str, Any] | None:
    """One session strictly by PK, or None when the store records no row for it."""
    answer = room.session(sid)
    if isinstance(answer, dict) and answer.get("ok") is True:
        return answer.get("data") if isinstance(answer.get("data"), dict) else None
    error = answer.get("error") if isinstance(answer, dict) else None
    if str((error or {}).get("code") or "") == "not_found":
        return None
    raise _room_failure(answer, "Room.session")


def iso_ms(value: Any) -> int | None:
    """Epoch milliseconds from an ISO-8601 transcript timestamp, or None when it is not one."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def _ms(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number <= 0:
        return None
    return int(number * 1000) if number < 1e11 else int(number)


def _json_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return str(value)


def _preview(value: Any, limit: int = PREVIEW_CHARS) -> str:
    return _json_text(value)[:limit]


def _truncate(text: str, limit: int = DETAIL_BYTES) -> tuple[str, int, bool]:
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= limit:
        return text, len(raw), False
    return raw[:limit].decode("utf-8", errors="ignore"), len(raw), True


def _fingerprint(payload: Any) -> int:
    """The answer's own content fingerprint, computed in the same request (a poll marker, never stored)."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True, default=str)
    return int.from_bytes(hashlib.sha256(raw.encode("utf-8")).digest()[:6], "big")


def _public_tool(tool_id: Any, name: Any, status: Any, input_value: Any, input_bytes: int | None,
                 output_value: Any, output_bytes: int | None, *, has_ref: bool) -> dict[str, Any]:
    return {
        "id": None if tool_id is None else str(tool_id),
        "name": str(name or "tool"),
        "status": _TOOL_STATUS.get(str(status or ""), str(status or "unknown")),
        "in_preview": _preview(input_value),
        "in_bytes": int(input_bytes) if isinstance(input_bytes, int) else len(_json_text(input_value).encode("utf-8")),
        "out_preview": _preview(output_value),
        "out_bytes": int(output_bytes) if isinstance(output_bytes, int) else len(_json_text(output_value).encode("utf-8")),
        "has_ref": has_ref,
    }


# @beacon[
#   id=opc-v2@session_context,
#   slice_labels=opc-v2-reader,
#   kind=ast,
#   comment=Project session context through one oc_claude.format_context_status call: absent context_at means not recorded; otherwise window_tokens is the guard's effective_window, recorded_window_tokens is the recorded engine size, supported_window_source is the formatter's source, and planning_reference is not emitted.,
# ]
def session_context(row: dict[str, Any]) -> dict[str, Any]:
    """Project context through the one formatter, with effective window_tokens and no planning_reference."""
    if row.get("context_at") is None:
        return {"state": "not recorded"}
    formatting = oc_claude.format_context_status(row)
    return {
        "state": "measured",
        "occupancy_tokens": row.get("context_tokens"),
        "window_tokens": formatting["effective_window"],
        "recorded_window_tokens": formatting["recorded_window"],
        "supported_window_source": formatting["source"],
        "measured_at": row.get("context_at"),
        "model": row.get("model") or row.get("requested_model"),
    }


def _finite_epoch(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if f > 0 else None


def _pick_recorded(candidates: list[tuple[str, Any]], *, pick: str = "max") -> tuple[float | None, str | None]:
    best_val: float | None = None
    best_basis: str | None = None
    for basis, raw in candidates:
        val = _finite_epoch(raw)
        if val is None:
            continue
        if best_val is None or (pick == "max" and val > best_val) or (pick == "min" and val < best_val):
            best_val = val
            best_basis = basis
    return best_val, best_basis


# @beacon[
#   id=opc-v2@session_meta,
#   slice_labels=opc-v2,opc-v2-reader,opc-v2-programs,opc-session-lifecycle,
#   kind=ast,
#   comment=Project one Room session dict for /api/v2 endpoints (spec [ap:40QKKD] §2.2): carries id, runtime, parent/parent_id, role, verbatim sessions.row (or None), seat, seat_number, holds_seat, is_primary (seat == 'role:primary' and holds_seat is True), live_state, last_activity_at, stop_act_generation, independent raw explicit_closed (no close inference or browser population filter), ended_by_act, purge_state, state ('closed' when live_state == 'stopped' else 'open'), process, turn, turn_live, context, raw engine-confirmed model (never sourced from session_context), requested_model, effort, started_at/started_ms, stopped_at, stop_kind, context_at, last_recorded_at/ms/basis, label/title, generation, marks, is_manager, and display_name; context comes from session_context through format_context_status with window_tokens as effective_window, recorded_window_tokens as the recorded size, supported_window_source, and no planning_reference.,
# ]
def session_meta(row: dict[str, Any], marks: dict[str, Any] | None = None) -> dict[str, Any]:
    """Project independent close and covering facts from Room, keeping the one context formatter."""
    sid = str(row.get("id") or "")
    entry = marks if isinstance(marks, dict) else {}
    name = entry.get("name") if isinstance(entry.get("name"), str) and entry["name"].strip() else None
    label = row.get("label") if isinstance(row.get("label"), str) and row["label"].strip() else None
    ctx = session_context(row)
    role = row.get("role")
    raw_holds = row.get("holds_seat")
    holds_seat = bool(raw_holds) if isinstance(raw_holds, (bool, int)) else None
    seat = row.get("seat")
    is_primary = (seat == "role:primary" and holds_seat is True) if holds_seat is not None else None
    started_at = row.get("started_at")
    started_ms = _ms(started_at)
    stopped_at = row.get("stopped_at")
    context_at = row.get("context_at")
    live_state = row.get("live_state")
    last_activity_at = row.get("last_activity_at")
    stop_act_generation = row.get("stop_act_generation")
    ended_by_act = row.get("ended_by_act")
    purge_state = row.get("purge_state")
    last_at, last_basis = _pick_recorded([
        ("context_at", context_at),
        ("stopped_at", stopped_at),
        ("last_activity_at", last_activity_at),
        ("started_at", started_at),
    ], pick="max")
    return {
        "id": sid,
        "runtime": row.get("engine"),
        "native_id": row.get("engine_session_id"),
        "program": row.get("program"),
        "socket": row.get("socket"),
        "parent": row.get("parent"),
        "parent_id": row.get("parent"),
        "role": row.get("role"),
        "row": row.get("row"),
        "seat": seat,
        "seat_number": row.get("seat_number"),
        "holds_seat": holds_seat,
        "is_primary": is_primary,
        "live_state": live_state,
        "last_activity_at": last_activity_at,
        "stop_act_generation": stop_act_generation,
        "explicit_closed": row.get("explicit_closed"),
        "ended_by_act": ended_by_act,
        "purge_state": purge_state,
        "state": "closed" if live_state == "stopped" else "open",
        "shows": row.get("shows"),
        "process": row.get("process"),
        "turn": row.get("turn"),
        "turn_live": (row.get("turn") == "running") if isinstance(row.get("turn"), str) else None,
        "context": ctx,
        "model": row.get("model"),
        "requested_model": row.get("requested_model"),
        "effort": row.get("effort"),
        "title": label,
        "label": label,
        "generation": row.get("generation"),
        "started_at": started_at,
        "started_ms": started_ms,
        "created_at": started_ms,
        "stopped_at": stopped_at,
        "stop_kind": row.get("stop_kind"),
        "context_at": context_at,
        "last_recorded_at": last_at,
        "last_recorded_ms": _ms(last_at),
        "last_recorded_basis": last_basis,
        "transcript_path": row.get("transcript_path"),
        "run_dir": row.get("run_dir"),
        "manager_session": entry.get("manager_session"),
        "marks": {
            "starred": bool(entry.get("starred")),
            "pinned": bool(entry.get("pinned")),
            "name": name,
            "manager_session": entry.get("manager_session"),
            "tags": list(entry.get("tags") or []),
        },
        "is_manager": (role in seat_roles.manager_conversation_roles()) if isinstance(role, str) and role else None,
        "display_name": name or label or sid,
    }


# --------------------------------------------------------------------------- per-engine turn reads


def _claude_tool(tool: dict[str, Any]) -> dict[str, Any]:
    return _public_tool(
        tool.get("tool_use_id"), tool.get("name"), tool.get("status"), tool.get("input"), None,
        tool.get("result"), None, has_ref=bool(tool.get("tool_use_id")),
    )


def _claude_reading(row: dict[str, Any], position: str | None) -> tuple[list[tuple[int, dict[str, Any]]], str | None, int]:
    """Delegate position and whole-item completion to the one merger, preserving each item's global index."""
    try:
        records = claude_records.read_records(row.get("transcript_path"))
        items = claude_records.merge_answer(records)
        selected_items = claude_records.merge_answer(records, after_uuid=position) if position is not None else items
    except claude_records.CopyUnavailableError as error:
        raise MarkBridgeError(404, "copy_unavailable", str(error)) from error
    except claude_records.PositionUnknownError as error:
        raise MarkBridgeError(409, "position_unknown", str(error)) from error
    except claude_records.ClaudeRecordError as error:
        raise MarkBridgeError(503, error.code, str(error)) from error
    position_out = None
    for record in reversed(records):
        uuid = record.get("uuid")
        if isinstance(uuid, str) and uuid:
            position_out = uuid
            break
    identities = {(item.get("kind"), item.get("id")) for item in selected_items}
    selected = [index for index, item in enumerate(items) if (item.get("kind"), item.get("id")) in identities]
    total = sum(1 for item in items if item.get("kind") != "orphan_tool_result")
    return [(index, items[index]) for index in selected], position_out, total


# @beacon[
#   id=opc-v2@_message_senders,
#   slice_labels=opc-v2-reader,opc-mail,
#   kind=ast,
#   comment=Join sender and authorship facts through Room messages selected by the native ids in the returned decoder slice. Empty slices perform no historical Mail read; stored sender labels keep their exact existing authority.,
# ]
def _message_senders(
    room: Room, sid: str, *, native_ids: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Map only requested delivered native ids to their recorded sender and authorship facts."""
    if native_ids is not None and not native_ids:
        return {}
    by_native: dict[str, dict[str, Any]] = {}
    session_cache: dict[str, dict[str, Any] | None] = {}

    def label_for(sender: str | None) -> str | None:
        if not isinstance(sender, str) or not sender.strip():
            return None
        clean = sender.strip()
        if clean in ("app:oc-manager-app", "not recorded"):
            return None
        if clean.startswith(("cc-", "agy-", "ses_")):
            if clean not in session_cache:
                session_cache[clean] = session_row(room, clean)
            srow = session_cache[clean]
            if isinstance(srow, dict):
                lbl = srow.get("label")
                if isinstance(lbl, str) and lbl.strip():
                    return lbl.strip()
                role = srow.get("role")
                if role == "desk":
                    return "the Desk"
                if isinstance(role, str) and role.strip():
                    return f"{role.strip()} ({clean})"
            return clean
        return clean

    for state in SENDER_MESSAGE_STATES:
        selection = {"native_ids": native_ids} if native_ids is not None else {}
        for msg in drain(room, "messages", passed_to=sid, state=state, **selection):
            nat = msg.get("native_id")
            if not isinstance(nat, str) or not nat:
                continue
            raw_sender = msg.get("sender")
            sender_val = raw_sender.strip() if isinstance(raw_sender, str) and raw_sender.strip() else "not recorded"
            by_native[nat] = {
                "sender": sender_val,
                "author_kind": msg.get("author_kind"),
                "sender_label": label_for(raw_sender),
            }
    return by_native


def _apply_turn_sender(
    entry: dict[str, Any],
    native: str | None,
    senders: dict[str, dict[str, Any]] | None,
    *,
    is_task: bool = False,
) -> None:
    """Attach recorded Room.messages sender metadata onto one user-role turn, or honest 'not recorded'."""
    info = senders.get(native) if (isinstance(senders, dict) and isinstance(native, str) and native) else None
    if info is not None:
        entry["sender"] = info["sender"]
        if info.get("author_kind") is not None:
            entry["author_kind"] = info["author_kind"]
        if info.get("sender_label"):
            entry["sender_label"] = info["sender_label"]
    else:
        entry["sender"] = "not recorded"
        if is_task:
            entry["sender_label"] = "task notification"


def _attach_turn_senders(room: Room, sid: str, turns: list[dict[str, Any]]) -> None:
    """Join decoded user turns only; preserve the decoder's unmatched/task fallback without another parser."""
    native_ids = list(dict.fromkeys(
        turn["native_turn_id"] for turn in turns
        if turn.get("role") == "user" and isinstance(turn.get("native_turn_id"), str)
        and turn["native_turn_id"]
    ))
    senders = _message_senders(room, sid, native_ids=native_ids)
    for turn in turns:
        native = turn.get("native_turn_id")
        if turn.get("role") == "user" and native in senders:
            turn.pop("sender_label", None)
            _apply_turn_sender(turn, native, senders)


def _claude_turn(row: dict[str, Any], item: dict[str, Any], seq: int,
                 senders: dict[str, dict[str, Any]] | None = None) -> dict[str, Any] | None:
    sid = str(row.get("id") or "")
    kind = item.get("kind")
    if kind == "assistant":
        text = "\n\n".join(block.get("text") or "" for block in item.get("text_blocks") or ()).strip("\n")
        thinking = "\n\n".join(block.get("thinking") or "" for block in item.get("thinking_blocks") or ()).strip("\n")
        usage = item.get("usage") if isinstance(item.get("usage"), dict) else {}
        native = item.get("message_id") or item.get("id")
        return {
            "seq": seq,
            "native_turn_id": native,
            "subject": marks_bridge.turn_subject(sid, "claude", row.get("engine_session_id"), native),
            "role": "assistant",
            "ts": iso_ms(item.get("timestamp")) or 0,
            "text": text,
            "thinking": thinking or None,
            "tools": [_claude_tool(tool) for tool in item.get("tool_calls") or ()],
            "model": item.get("model"),
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "cache_read_tokens": usage.get("cache_read_input_tokens"),
            "partial": False,
        }
    if kind in ("user", "synthetic"):
        queued = bool(item.get("queued"))
        native = (item.get("source_uuid") if queued else None) or item.get("id")
        entry = {
            "seq": seq,
            "native_turn_id": native,
            "subject": marks_bridge.turn_subject(sid, "claude", row.get("engine_session_id"), native),
            "role": "user",
            "ts": iso_ms(item.get("timestamp")) or 0,
            "text": str(item.get("text") or ""),
            "thinking": None,
            "tools": [],
            "model": None,
            "input_tokens": None,
            "output_tokens": None,
            "cache_read_tokens": None,
            "partial": False,
        }
        _apply_turn_sender(entry, native, senders, is_task=(item.get("origin") == "task-notification"))
        if queued:
            entry.update({"queued": True, "delivery_id": item.get("delivery_id"),
                          "origin": item.get("origin")})
        return entry
    # A tool result that matched no call is that call's record; it is never a message of its own.
    return None


def _neon_tool(call: dict[str, Any]) -> dict[str, Any]:
    entry = call if isinstance(call, dict) else {}
    input_value = entry.get("inputPreview") if entry.get("inputPreview") is not None else entry.get("previewData")
    output_value = entry.get("preview") if entry.get("preview") is not None else entry.get("outputPreview")
    return _public_tool(
        entry.get("id"),
        entry.get("name"),
        entry.get("status"),
        input_value,
        entry.get("inputBytes"),
        output_value,
        entry.get("outputBytes"),
        has_ref=isinstance(entry.get("id"), str),
    )


def _neon_reading(row: dict[str, Any], position: int | None) -> tuple[list[tuple[int, dict[str, Any]]], int | None, int]:
    """Every selected Neon row with its step position, the new last step, and the transcript's row count."""
    try:
        reading = agy_records.read_conversation(
            row.get("transcript_path"),
            engine_session_id=row.get("engine_session_id") or "",
            host_session_id=str(row.get("id") or ""),
            # Conversation turns return lightweight card summaries only (zero tool-body preload and zero
            # retained/ disk reads); on-demand single-call detail reads use agy_records.read_tool_call
            # with retained=row.get("run_dir") in tool_payload.
            retained=None,
            after_step=position,
            include_tool_bodies=False,
        )
    except agy_records.CopyUnavailableError as error:
        raise MarkBridgeError(404, "copy_unavailable", str(error)) from error
    except agy_records.PositionUnknownError as error:
        raise MarkBridgeError(409, "position_unknown", str(error)) from error
    except agy_records.AgyRecordError as error:
        raise MarkBridgeError(503, error.code, str(error)) from error
    except ValueError as error:
        raise MarkBridgeError(404, "copy_unavailable", f"Neon copy not recorded for this session: {error}") from error
    rows = reading.get("rows") or []
    return ([(event["seq"], event) for event in rows], reading.get("position"),
            int(reading.get("total_rows") or 0))


def _neon_turn(row: dict[str, Any], event: dict[str, Any], seq: int) -> dict[str, Any] | None:
    sid = str(row.get("id") or "")
    kind = event.get("kind")
    native = event.get("uuid")
    subject = event.get("subject") or marks_bridge.turn_subject(
        sid, "antigravity", row.get("engine_session_id"), native)
    if kind == "assistant":
        calls = event.get("calls") if isinstance(event.get("calls"), list) else []
        usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
        return {
            "seq": seq,
            "native_turn_id": native,
            "subject": subject,
            "role": "assistant",
            "ts": event.get("created_at_ms") or 0,
            "text": str(event.get("text") or ""),
            "thinking": event.get("thinking") if isinstance(event.get("thinking"), str) else None,
            "tools": [_neon_tool(call) for call in calls if isinstance(call, dict)],
            "model": event.get("model"),
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "cache_read_tokens": usage.get("cache_read_tokens"),
            "partial": (event.get("native_status") == "RUNNING")
            if isinstance(event.get("native_status"), str) else None,
            "native_status": event.get("native_status"),
        }
    if kind == "user":
        return {
            "seq": seq,
            "native_turn_id": native,
            "subject": subject,
            "role": "user",
            "ts": event.get("created_at_ms") or 0,
            "text": str(event.get("text") or ""),
            "thinking": None,
            "tools": [],
            "model": None,
            "input_tokens": None,
            "output_tokens": None,
            "cache_read_tokens": None,
            "partial": event.get("native_status") == "RUNNING",
            "sender": event.get("sender") or "not recorded",
        }
    if kind == "meta":
        return None
    return {
        "seq": seq,
        "native_turn_id": native,
        "subject": subject,
        "role": "system",
        "ts": event.get("created_at_ms") or 0,
        "text": str(event.get("text") or ""),
        "thinking": None,
        "tools": [],
        "model": None,
        "input_tokens": None,
        "output_tokens": None,
        "cache_read_tokens": None,
        "partial": False,
        "native_status": event.get("native_status"),
    }


def _opencode_tools(message: dict[str, Any]) -> list[dict[str, Any]]:
    message_id = str(message.get("id") or "")
    tools: list[dict[str, Any]] = []
    for index, part in enumerate(message.get("content") or ()):
        if not isinstance(part, dict) or part.get("type") != "tool":
            continue
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        output = state.get("output")
        if output is None:
            output = state.get("content")
        if output is None and state.get("error") is not None:
            output = state.get("error")
        tools.append(_public_tool(
            part.get("id") or part.get("callID") or f"{message_id}:{index}",
            part.get("name") or part.get("tool"),
            state.get("status"),
            state.get("input"),
            None,
            output,
            None,
            has_ref=bool(part.get("id") or part.get("callID")),
        ))
    return tools


def _opencode_turn(message: dict[str, Any], seq: int,
                   senders: dict[str, dict[str, Any]] | None = None) -> dict[str, Any] | None:
    kind = str(message.get("type") or message.get("role") or "")
    message_id = str(message.get("id") or "")
    clock = message.get("time") if isinstance(message.get("time"), dict) else {}
    created = _ms(clock.get("created")) or 0
    if kind in ("user", "synthetic", "system"):
        text = message.get("text") if isinstance(message.get("text"), str) else ""
        parts = message.get("content") if isinstance(message.get("content"), list) else []
        extra = [
            part.get("text") for part in parts
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
        ]
        joined = "\n\n".join([text, *extra]) if (text or extra) else ""
        if not joined.strip():
            return None
        entry = {
            "seq": seq,
            "native_turn_id": message_id,
            "role": "system" if kind == "system" else "user",
            "ts": created,
            "text": joined,
            "thinking": None,
            "tools": [],
            "model": None,
            "input_tokens": None,
            "output_tokens": None,
            "cache_read_tokens": None,
            "partial": False,
        }
        if entry["role"] == "user":
            _apply_turn_sender(entry, message_id, senders)
        return entry
    if kind != "assistant":
        return None
    parts = message.get("content") if isinstance(message.get("content"), list) else []
    text_parts, thinking_parts = [], []
    for part in parts:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text" and isinstance(part.get("text"), str):
            text_parts.append(part["text"])
        elif part.get("type") in ("reasoning", "thinking") and isinstance(part.get("text"), str):
            thinking_parts.append(part["text"])
    tools = _opencode_tools(message)
    if not text_parts and not thinking_parts and not tools:
        return None
    model = message.get("model") if isinstance(message.get("model"), dict) else {}
    model_id = model.get("id") if isinstance(model.get("id"), str) else None
    variant = model.get("variant")
    tokens = message.get("tokens") if isinstance(message.get("tokens"), dict) else {}
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    return {
        "seq": seq,
        "native_turn_id": message_id,
        "role": "assistant",
        "ts": created,
        "text": "\n\n".join(text_parts),
        "thinking": "\n\n".join(thinking_parts) or None,
        "tools": tools,
        "model": f"{model_id}#{variant}" if model_id and isinstance(variant, str) and variant else model_id,
        "input_tokens": tokens.get("input") if isinstance(tokens.get("input"), int) else None,
        "output_tokens": tokens.get("output") if isinstance(tokens.get("output"), int) else None,
        "cache_read_tokens": cache.get("read") if isinstance(cache.get("read"), int) else None,
        "partial": not isinstance(clock.get("completed"), (int, float)),
    }


def _opencode_reading(row: dict[str, Any]) -> tuple[list[tuple[int, dict[str, Any]]], None, int]:
    """Every OpenCode message with its list position; OpenCode keeps no saved position."""
    sid = str(row.get("id") or "")
    try:
        reading = opencode_records.read_conversation(sid)
    except opencode_records.OpenCodeReadError as error:
        raise MarkBridgeError(503, "opencode_read_failed", str(error)) from error
    messages = reading.get("messages") or []
    return list(enumerate(messages)), None, len(messages)


def engine_reading(row: dict[str, Any], position: Any) -> tuple[list[tuple[int, dict[str, Any]]], Any, int]:
    """Selected (seq, item) pairs at this engine's own position, the new position, and the record count."""
    engine = row.get("engine")
    if engine == "claude":
        return _claude_reading(row, position)
    if engine == "antigravity":
        step = None
        if position is not None:
            try:
                step = int(position)
            except (TypeError, ValueError):
                raise MarkBridgeError(409, "position_unknown", f"Neon position {position!r} is not a step index") from None
        return _neon_reading(row, step)
    if engine == "opencode":
        return _opencode_reading(row)
    raise MarkBridgeError(503, "unknown_engine", f"session engine {engine!r} is not recorded")


def _turn_for(row: dict[str, Any], item: dict[str, Any], seq: int,
              senders: dict[str, dict[str, Any]] | None = None) -> dict[str, Any] | None:
    engine = row.get("engine")
    if engine == "claude":
        return _claude_turn(row, item, seq, senders=senders)
    if engine == "antigravity":
        return _neon_turn(row, item, seq)
    turn = _opencode_turn(item, seq, senders=senders)
    if turn is not None:
        turn["subject"] = marks_bridge.turn_subject(
            str(row.get("id") or ""), "opencode", row.get("engine_session_id"), turn["native_turn_id"])
    return turn


_TURN_KEYS = (
    "seq", "native_turn_id", "subject", "role", "ts", "text", "thinking", "tools", "model",
    "input_tokens", "output_tokens", "cache_read_tokens", "partial", "queued", "delivery_id",
    "origin", "sender", "author_kind", "sender_label", "native_status", "reply_source",
)


def _public_turn(turn: dict[str, Any], *, engine: str | None) -> dict[str, Any]:
    """Add the core item key for one turn (the wire key V1's ☆ and Reply already use)."""
    entry = {key: value for key, value in turn.items() if key in _TURN_KEYS}
    subject = entry.get("subject")
    entry["item_key"] = marks_bridge.addresses.to_wire(subject, engine=engine) if (subject and engine) else None
    return entry


def _read_session_marks(room: Room, sid: str, *, include_turns: bool = True) -> dict[str, Any]:
    selection = {"include_turns": False} if not include_turns else {}
    marks = marks_bridge.read_session_marks(
        marks_bridge.USE_DEFAULT_ENGINE_DB, sid, room=room, **selection,
    )
    return marks if isinstance(marks, dict) else {}


def live_turns(room: Room, row: dict[str, Any], position: Any) -> tuple[list[dict[str, Any]], Any, int]:
    """Decode one engine slice, then join only its user native ids to recorded Mail sender facts."""
    pairs, position_out, total = engine_reading(row, position)
    engine = row.get("engine")
    sid = str(row.get("id") or "")
    turns: list[dict[str, Any]] = []
    for seq, item in pairs:
        turn = _turn_for(row, item, seq)
        if turn is not None:
            turns.append(turn)
    if sid and engine in ("claude", "opencode"):
        _attach_turn_senders(room, sid, turns)
    return [_public_turn(turn, engine=engine) for turn in turns], position_out, total


# --------------------------------------------------------------------------- History (the archive's record)


def _history():
    from history_archive import HistoryArchive  # the one archive reader; imported only on this branch

    return HistoryArchive()


def _history_reader_error(error: Exception) -> MarkBridgeError:
    """Name one History failure by its own code: 404 for an absent record, its status otherwise."""
    code = getattr(error, "code", None)
    status = getattr(error, "status", None)
    message = str(error)
    if code == 404:
        return MarkBridgeError(404, str(status) if isinstance(status, str) and status else "no_session_row", message)
    if isinstance(code, int) and 400 <= code < 600:
        return MarkBridgeError(code, str(status) if isinstance(status, str) and status else "history_read_failed",
                               message)
    return MarkBridgeError(503, "history_read_failed", message)


def history_record(sid: str) -> dict[str, Any] | None:
    """The archive's own recorded metadata row for one exact id, or None when it holds none.

    `backend`, `id`, `native_uuid`, `key`, `title` and the archive's existing recorded fields come from the
    archive's `sessions_id` index; nothing is derived from a session id's spelling or a host display row.
    """
    archive = _history()
    read_record = getattr(archive, "record_for_id", None)
    if not callable(read_record):
        raise MarkBridgeError(503, "history_record_reader_not_available",
                              "the History archive offers no record_for_id reader yet")
    try:
        record = read_record(sid)
    except Exception as error:  # the archive's own typed failure, named rather than hidden
        raise _history_reader_error(error) from error
    return record if isinstance(record, dict) else None


def history_key(sid: str) -> str | None:
    """The archive's own stored key for this exact id (its sessions_id index), or None when unarchived."""
    archive = _history()
    read_key = getattr(archive, "key_for_id", None)
    if not callable(read_key):
        raise MarkBridgeError(503, "history_key_reader_not_available",
                              "the History archive offers no key_for_id reader yet")
    try:
        key = read_key(sid)
    except Exception as error:
        raise _history_reader_error(error) from error
    return key if isinstance(key, str) and key else None


# @beacon[
#   id=opc-v2@copy_decision,
#   slice_labels=opc-v2,opc-v2-reader,opc-history,
#   kind=ast,
#   comment=The one live-vs-historical decision for a rowed session: history_archive.select_copy over the session's recorded row, its recorded purge row from Room.purge(sid), and its recorded transcript_path; a purged session or a stopped session with no recorded transcript_path reads History, a recorded path reads that file live, and no live error falls back to History.,
# ]
def copy_decision(room: Room, sid: str, row: dict[str, Any]) -> dict[str, Any]:
    """The one live-vs-historical decision for a rowed session, through history_archive.select_copy.

    The facts are the session's own recorded row plus its recorded purge row (`Room.purge(sid).state`); a
    purged row or a stopped row with no recorded transcript_path reads History, a recorded transcript_path
    reads that file live, and no live error ever falls back to History. select_copy uses its session key only
    for an id with no Room row, which this function never sees; the unrowed branch reads `record_for_id`.
    """
    from history_archive import select_copy  # the one source decision

    purge_answer = room.purge(sid)
    purge = None
    if isinstance(purge_answer, dict) and purge_answer.get("ok") is True:
        purge = purge_answer.get("data") if isinstance(purge_answer.get("data"), dict) else None
    else:
        error = purge_answer.get("error") if isinstance(purge_answer, dict) else None
        if str((error or {}).get("code") or "") != "not_found":
            raise _room_failure(purge_answer, "Room.purge")
    facts = dict(row)
    if purge is not None:
        facts["purge"] = purge
    try:
        decision = select_copy(None, facts)
    except Exception as error:  # select_copy's own typed refusal, by its code
        raise _history_reader_error(error) from error
    if not isinstance(decision, dict) or decision.get("copy") not in ("live", "historical"):
        raise MarkBridgeError(503, "history_copy_decision_not_recorded",
                              f"the copy decision for {sid} records no live or historical copy")
    return decision


def _record_key(record: dict[str, Any], sid: str) -> str:
    """The archive's own recorded key for this record, or the same archive's sessions_id lookup for it."""
    key = record.get("key")
    if isinstance(key, str) and key:
        return key
    key = history_key(sid)
    if key:
        return key
    raise MarkBridgeError(503, "history_record_key_not_recorded",
                          f"the archived record for {sid} records no History key")


def _record_text(record: dict[str, Any], name: str) -> str | None:
    value = record.get(name)
    return value if isinstance(value, str) and value.strip() else None


def history_meta(sid: str, record: dict[str, Any], marks: dict[str, Any] | None = None) -> dict[str, Any]:
    """Archived metadata has no managed close fact; absent facts stay null, never inferred from native state."""
    role = _record_text(record, "role")
    state = _record_text(record, "state") or _record_text(record, "status")
    title = _record_text(record, "title")
    entry = marks if isinstance(marks, dict) else None
    name = entry.get("name") if isinstance(entry, dict) and isinstance(entry.get("name"), str) else None
    recorded_id = _record_text(record, "id") or sid
    return {
        "id": recorded_id,
        "runtime": _record_text(record, "backend"),
        "native_id": _record_text(record, "native_uuid"),
        "program": None,
        "socket": _record_text(record, "socket"),
        "parent": None,
        "parent_id": _record_text(record, "parentID") or _record_text(record, "parentId"),
        "role": role,
        "row": None,
        "seat": None,
        "seat_number": None,
        "holds_seat": None,
        "is_primary": None,
        "state": state,
        "shows": None,
        "process": "not known",
        "turn": None,
        "turn_live": None,
        "context": {"state": "not recorded"},
        "model": _record_text(record, "model"),
        "requested_model": None,
        "effort": None,
        "title": title,
        "label": title,
        "generation": None,
        "started_at": None,
        "started_ms": _ms(record.get("createdAt")),
        "created_at": _ms(record.get("createdAt")),
        "stopped_at": None,
        "stop_kind": None,
        "context_at": None,
        "live_state": None,
        "last_activity_at": None,
        "stop_act_generation": None,
        "explicit_closed": None,
        "ended_by_act": None,
        "purge_state": None,
        "last_recorded_at": None,
        "last_recorded_ms": None,
        "last_recorded_basis": None,
        "transcript_path": None,
        "run_dir": None,
        "manager_session": _record_text(record, "managerSession"),
        "marks": dict(entry) if entry is not None else None,
        "is_manager": (role in seat_roles.manager_conversation_roles()) if role is not None else None,
        "display_name": name or title or recorded_id,
        "copy": "historical",
        "archived": True,
    }


def history_session(sid: str) -> dict[str, Any] | None:
    """The labelled historical meta for an id the core store does not row, or None when unarchived."""
    record = history_record(sid)
    return history_meta(sid, record) if record is not None else None


def history_turns(room: Room, sid: str, position: Any, *, key: str, backend: str | None) -> tuple[list[dict[str, Any]], Any, int]:
    """Decode the History slice and join only its actual user native ids, keeping its own event cursor."""
    if position is not None:
        try:
            start = int(position)
        except (TypeError, ValueError):
            raise MarkBridgeError(409, "position_unknown", f"History position {position!r} is not a seq") from None
    else:
        start = 0
    events: list[dict[str, Any]] = []
    cursor = None
    first = True
    try:
        archive = _history()
        while True:
            page = archive.events(key, fromSeq=start if first else None, cursor=cursor)
            events.extend(page.get("events") or [])
            first = False
            if not page.get("hasMore"):
                break
            cursor = page.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                raise MarkBridgeError(503, "history_read_failed", "History page has no cursor")
    except MarkBridgeError:
        raise
    except Exception as error:
        raise _history_reader_error(error) from error
    wire_engine = backend if (isinstance(backend, str) and backend in marks_bridge.addresses.ENGINES) else None
    turns: list[dict[str, Any]] = []
    total = 0
    for row in events:
        if not isinstance(row, dict):
            continue
        aliases = row.get("aliases") if isinstance(row.get("aliases"), list) else []
        native = aliases[0] if aliases and isinstance(aliases[0], str) and aliases[0] else None
        subject = marks_bridge.turn_subject(sid, backend, None, native) if (
            native and isinstance(backend, str)) else None
        kind = str(row.get("kind") or "")
        role = "user" if kind in ("user", "task") else "assistant" if kind == "assistant" else "system"
        thinking_blocks = row.get("thinking") if isinstance(row.get("thinking"), list) else []
        thinking = "\n\n".join(
            block.get("text", "") for block in thinking_blocks
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        ).strip("\n") or None
        calls = row.get("calls") if isinstance(row.get("calls"), list) else []
        turn: dict[str, Any] = {
            "seq": int(row.get("seq") or 0),
            "native_turn_id": native,
            "subject": subject,
            "role": role,
            "ts": _ms(row.get("time")) or 0,
            "text": str(row.get("text") or ""),
            "thinking": thinking,
            "tools": [
                _public_tool(call.get("id"), call.get("name"), call.get("status"), call.get("previewData"),
                             call.get("inputBytes"), None, calls[i].get("outputBytes"), has_ref=False)
                for i, call in enumerate(calls) if isinstance(call, dict)
            ],
            "model": row.get("model") if isinstance(row.get("model"), str) else None,
            "input_tokens": None,
            "output_tokens": None,
            "cache_read_tokens": None,
            "partial": (row.get("partial") is True) if isinstance(row.get("partial"), bool) else None,
            "copy": "historical",
        }
        if role == "user":
            _apply_turn_sender(turn, native, None, is_task=(kind == "task"))
        turns.append(turn)
        total = max(total, int(row.get("seq") or 0) + 1)
    if sid:
        _attach_turn_senders(room, sid, turns)
    return [_public_turn(turn, engine=wire_engine) for turn in turns], total, total


def _attach_reply_source(turns: list[dict[str, Any]], *, sid: str, meta: dict[str, Any], copy: str) -> None:
    """Attach the Reply provenance block onto every projected turn from its own session meta and copy."""
    source = {
        "session_id": sid,
        "title": meta.get("display_name") or sid,
        "archived": copy == "historical",
    }
    for turn in turns:
        turn["reply_source"] = dict(source)


def session_turns(
    room: Room, sid: str, row: dict[str, Any] | None, position: Any,
    *, include_turn_marks: bool = True,
) -> tuple[list[dict[str, Any]], Any, int, dict[str, Any], str, str, dict[str, Any]]:
    """One copy decision and decoder slice; read turn marks only for callers that consume them."""
    if row is None:
        record = history_record(sid)
        if record is None:
            raise MarkBridgeError(404, "no_session_row", f"no recorded session or archived copy for {sid}")
        marks = _read_session_marks(room, sid, include_turns=include_turn_marks)
        backend = _record_text(record, "backend")
        turns, position_out, total = history_turns(room, sid, position, key=_record_key(record, sid), backend=backend)
        meta = history_meta(sid, record, marks.get("session"))
        _attach_reply_source(turns, sid=sid, meta=meta, copy="historical")
        return turns, position_out, total, meta, "history", "historical", marks
    decision = copy_decision(room, sid, row)
    marks = _read_session_marks(room, sid, include_turns=include_turn_marks)
    if decision["copy"] == "historical":
        record = history_record(sid)
        if record is None:
            raise MarkBridgeError(
                404, "copy_unavailable",
                f"{sid} is recorded {decision.get('reason')} and History holds no archived copy")
        backend = _record_text(record, "backend")
        turns, position_out, total = history_turns(room, sid, position, key=_record_key(record, sid), backend=backend)
        meta = {**session_meta(row, marks.get("session")), "copy": "historical", "archived": True}
        _attach_reply_source(turns, sid=sid, meta=meta, copy="historical")
        return turns, position_out, total, meta, "history", "historical", marks
    turns, position_out, total = live_turns(room, row, position)
    meta = session_meta(row, marks.get("session"))
    _attach_reply_source(turns, sid=sid, meta=meta, copy="live")
    return turns, position_out, total, meta, "engine", "live", marks


# --------------------------------------------------------------------------- payload builders


def _time_spark(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Fixed-width buckets of when these open sessions started (their own recorded started_at)."""
    starts = sorted(value for value in (_ms(row.get("started_at")) for row in rows) if value)
    if not starts:
        return {"available": False, "reason": "no recorded session start", "start_ms": None, "end_ms": None,
                "duration_ms": 0, "seat_count": 0, "active_count": 0, "buckets": []}
    first, last = starts[0], starts[-1]
    span = max(1, last - first)
    buckets = [0] * TIME_SPARK_BINS
    for value in starts:
        buckets[min(TIME_SPARK_BINS - 1, int((value - first) * TIME_SPARK_BINS / span))] += 1
    return {"available": True, "start_ms": first, "end_ms": last, "duration_ms": last - first,
            "seat_count": len(starts), "active_count": len(starts), "buckets": buckets}


def _open_forest_roots(projected: list[dict[str, Any]], *, limit: int = 3) -> list[dict[str, Any]]:
    """Top-level roots of a program's already-fetched open sessions, from recorded parent only (capped at limit)."""
    if not projected:
        return []
    open_ids = {s["id"] for s in projected if isinstance(s.get("id"), str) and s["id"]}
    roots = [
        s for s in projected
        if not (isinstance(s.get("parent"), str) and s["parent"] and s["parent"] != s.get("id") and s["parent"] in open_ids)
    ]
    # Defensive cycle fallback: never hide all open seats if recorded parents form a cycle.
    candidates = roots if roots else list(projected)
    candidates.sort(key=lambda s: (
        s.get("last_activity_at") is None,
        -(float(s["last_activity_at"]) if isinstance(s.get("last_activity_at"), (int, float)) else 0.0),
        str(s.get("id") or ""),
    ))
    return candidates[:limit]


# @beacon[
#   id=opc-v2@programs_payload,
#   slice_labels=opc-v2,opc-v2-reader,opc-v2-programs,opc-programs,
#   kind=ast,
#   comment=Build the selected Programs view (1h/6h/24h/7d or starred/pinned/bookmarked; no unbounded all) through indexed Room selection including sealed programs with a local 1,000-program pager cap and one bounded newest-first Room.stopped_sessions read (200 cap, live=False) for closed freestanding seats in timed views. Derive seat_cards from the top-level roots (up to 3) of each program's already-fetched open sessions using recorded parent only (zero extra queries/fields). Restrict marks to returned programs and sessions; report programs_capped and recent_seats_capped/next_cursor honestly without global drains, per-program fan-out, cache or polling.,
# ]
def programs_payload(room: Room, *, view: str = "24h") -> dict[str, Any]:
    """Selected Room programs (incl. sealed, capped locally) and bounded closed freestanding seats for timed views."""
    windows = {"1h": 3600, "6h": 6 * 3600, "24h": 24 * 3600, "7d": 7 * 86400}
    mark_kinds = {"starred": "star", "pinned": "showcase", "bookmarked": "bookmark"}
    if view not in windows and view not in mark_kinds:
        raise MarkBridgeError(400, "schema", f"unknown program view: {view!r}")
    activity_since = float(room.clock()) - windows[view] if view in windows else None
    programs, programs_capped = drain_bounded(
        room, "programs", max_items=PROGRAMS_CAP,
        with_activity=True,
        include_sealed=True,
        activity_since=activity_since,
        mark=mark_kinds.get(view),
    )
    sessions = answer_items(
        room.running_sessions(programs=[None, *(program["id"] for program in programs)]),
        "Room.running_sessions",
    )
    stopped_free: list[dict[str, Any]] = []
    recent_seats_capped = False
    recent_seats_next_cursor: str | None = None
    if activity_since is not None:
        stopped_answer = room.stopped_sessions(
            activity_since=activity_since,
            freestanding=True,
            newest_first=True,
            limit=RECENT_SEATS_LIMIT,
            live=False,
        )
        stopped_free = answer_items(stopped_answer, "Room.stopped_sessions")
        recent_seats_capped = bool(stopped_answer.get("has_more"))
        next_cur = stopped_answer.get("next_cursor")
        recent_seats_next_cursor = next_cur if isinstance(next_cur, str) and next_cur else None
    marks = marks_bridge.read_global_marks(
        marks_bridge.USE_DEFAULT_ENGINE_DB, room=room,
        program_ids=[program["id"] for program in programs],
        session_ids=[row["id"] for row in sessions] + [row["id"] for row in stopped_free],
    )
    session_marks = marks.get("sessions") or {}
    program_marks = marks.get("programs") or {}
    by_program: dict[str, list[dict[str, Any]]] = {}
    for row in sessions:
        program = row.get("program")
        if isinstance(program, str) and program:
            by_program.setdefault(program, []).append(row)
    entries: list[dict[str, Any]] = []
    for program in programs:
        handle = program.get("id")
        if not isinstance(handle, str):
            continue
        members = sorted(by_program.get(handle, []), key=lambda item: str(item.get("id") or ""))
        projected = [session_meta(row, session_marks.get(row.get("id"))) for row in members]
        entry_marks = program_marks.get(handle) or {}
        first_candidates: list[tuple[str, Any]] = [("program_birth", program.get("started_at"))]
        last_candidates: list[tuple[str, Any]] = [
            ("program_birth", program.get("started_at")),
            ("stance", program.get("stance_at")),
            ("sealed", program.get("sealed_at")),
        ]
        for row in members:
            first_candidates.append(("open_session_start", row.get("started_at")))
            last_candidates.append(("open_session_start", row.get("started_at")))
            last_candidates.append(("open_session_stop", row.get("stopped_at")))
            last_candidates.append(("open_session_context", row.get("context_at")))
            last_candidates.append(("open_session_activity", row.get("last_activity_at")))
        first_at, first_basis = _pick_recorded(first_candidates, pick="min")
        last_at, last_basis = _pick_recorded(last_candidates, pick="max")
        first_ms = _ms(first_at)
        last_ms = _ms(last_at)
        entries.append({
            "handle": handle,
            "name": program.get("title"),
            "title": program.get("title"),
            "status": program.get("shows"),
            "shows": program.get("shows"),
            "lifecycle": program.get("lifecycle"),
            "kind": program.get("kind"),
            "started_at": program.get("started_at"),
            "stance_at": program.get("stance_at"),
            "sealed_at": program.get("sealed_at"),
            "first_recorded_at": first_at,
            "first_recorded_ms": first_ms,
            "first_recorded_basis": first_basis,
            "last_recorded_at": last_at,
            "last_recorded_ms": last_ms,
            "last_recorded_basis": last_basis,
            "last_active_at": program["last_activity_at"],
            "last_active_ms": _ms(program["last_activity_at"]),
            "has_running_sessions": program["has_running_sessions"],
            "paused_until": program.get("paused_until"),
            "stance": program.get("stance"),
            "conductor_id": program.get("lead"),
            "lead": program.get("lead"),
            "updated_at": last_ms,
            "open_count": len(projected),
            "session_count": len(projected),
            "active_sessions": [row.get("id") for row in members],
            "sessions": projected,
            "seat_cards": _open_forest_roots(projected, limit=3),
            "seat_count": len(projected),
            "time_spark": _time_spark(members),
            "token_spark": dict(TOKEN_SPARK),
            "marks": {
                "starred": bool(entry_marks.get("starred")),
                "keep": bool(entry_marks.get("keep")),
                "pinned": bool(entry_marks.get("pinned")),
                "bookmarked": bool(entry_marks.get("bookmarked")),
                "tags": list(entry_marks.get("tags") or []),
            },
        })
    entries.sort(key=lambda item: (
        not item["has_running_sessions"],
        item["last_active_at"] is None,
        -(item["last_active_at"] or 0),
        item["handle"],
    ))
    recent = [session_meta(row, session_marks.get(row.get("id"))) for row in sessions if not row.get("program")]
    recent.sort(key=lambda item: (-(item.get("created_at") or 0), str(item.get("id") or "")))
    recent_seats = [session_meta(row, session_marks.get(row.get("id"))) for row in stopped_free]
    payload = {
        "ok": True,
        "view": view,
        "programs": entries,
        "programs_capped": programs_capped,
        "programs_limit": PROGRAMS_CAP,
        "recent": recent,
        "recent_seats": recent_seats,
        "recent_seats_capped": recent_seats_capped,
        "recent_seats_limit": RECENT_SEATS_LIMIT,
        "recent_seats_next_cursor": recent_seats_next_cursor,
        "tag_defs": marks.get("tag_defs") or [],
        "round_reads_since": marks.get("round_reads_since"),
        "capabilities": {"card": True, "program_cards": True, "reports": True, "owed": True,
                         "card_summary": False, "program_sessions": True},
        "reports_available": True,
        "card_summary_available": False,
        "seat_cards": {entry["handle"]: entry["seat_cards"] for entry in entries},
        "time_spark": {
            "available": any(entry["time_spark"]["available"] for entry in entries),
            "bins": TIME_SPARK_BINS,
            "by_program": {entry["handle"]: entry["time_spark"] for entry in entries},
        },
        "token_spark": dict(TOKEN_SPARK),
    }
    payload["rev"] = _fingerprint({key: value for key, value in payload.items() if key != "rev"})
    return payload


# @beacon[
#   id=opc-v2@program_sessions_payload,
#   slice_labels=opc-v2,opc-v2-reader,opc-v2-programs,opc-programs,opc-session-lifecycle,
#   kind=ast,
#   comment=On-demand program session page verifies the exact program and reads its program-bounded Room.sessions slice(s) (scope='open' live=True, scope='closed' live=False, or bounded open-first scope='all' with newest_first filling remaining budget from closed live=False without implying unqueried closed rows absent when open fills the bound). Select marks only for returned sessions before session_meta; preserve cursor, limits, errors and every requested member without a global mark drain.,
# ]
def program_sessions_payload(
    room: Room,
    handle: str,
    *,
    scope: str = "closed",
    limit: int = 500,
    cursor: str | None = None,
    newest_first: bool = False,
) -> dict[str, Any]:
    """`GET /api/v2/programs/<P>/sessions`: on-demand bounded program sessions via Room."""
    if scope not in ("closed", "open", "all"):
        raise MarkBridgeError(400, "schema", f"scope must be 'closed', 'open', or 'all', got {scope!r}")
    if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= 500):
        raise MarkBridgeError(400, "schema", f"limit must be an integer between 1 and 500, got {limit!r}")
    if scope == "all" and cursor is not None:
        raise MarkBridgeError(400, "schema", "cursor is not supported with scope='all'")
    program = room.program(handle, live=False)
    if not (isinstance(program, dict) and program.get("ok") is True):
        err_obj = program.get("error") if isinstance(program, dict) else None
        code = str((err_obj or {}).get("code") or (program.get("code") if isinstance(program, dict) else "") or "")
        if code == "not_found":
            raise MarkBridgeError(404, "not_found", f"program not found: {handle}")
        raise _room_failure(program, "Room.program")
    if program.get("data") is None:
        raise MarkBridgeError(404, "not_found", f"program not found: {handle}")

    def _run_sessions(*, live_state: str, req_limit: int, req_cursor: str | None, req_nf: bool, live: bool) -> tuple[list[dict[str, Any]], bool, str | None]:
        try:
            answer = room.sessions(
                program=handle,
                live_state=live_state,
                newest_first=req_nf,
                limit=req_limit,
                cursor=req_cursor,
                live=live,
            )
        except ValueError as err:
            raise MarkBridgeError(400, "schema", str(err)) from None
        if not (isinstance(answer, dict) and answer.get("ok") is True):
            err_obj = answer.get("error") if isinstance(answer, dict) else None
            code = str((err_obj or {}).get("code") or (answer.get("code") if isinstance(answer, dict) else "") or "")
            msg = str((err_obj or {}).get("message") or (answer.get("message") if isinstance(answer, dict) else "") or "Room.sessions failed")
            if code == "invalid_argument":
                raise MarkBridgeError(400, "schema", msg)
            raise MarkBridgeError(503, code or "room_unavailable", msg)
        items = answer.get("items")
        if not isinstance(items, list):
            raise MarkBridgeError(503, "room_unavailable", "Room.sessions returned non-list items")
        more = bool(answer.get("has_more"))
        next_cur = answer.get("next_cursor") if more else None
        return items, more, next_cur

    if scope == "all":
        open_items, open_capped, _ = _run_sessions(
            live_state="running", req_limit=limit, req_cursor=None, req_nf=True, live=True,
        )
        rem = limit - len(open_items)
        if rem > 0:
            closed_items, closed_capped, _ = _run_sessions(
                live_state="stopped", req_limit=rem, req_cursor=None, req_nf=True, live=False,
            )
            closed_not_loaded = False
        else:
            closed_items = []
            closed_capped = False
            closed_not_loaded = True
        items = open_items + closed_items
        marks = marks_bridge.read_global_marks(
            marks_bridge.USE_DEFAULT_ENGINE_DB, room=room,
            program_ids=[], session_ids=[row["id"] for row in items],
        )
        session_marks = marks.get("sessions") or {}
        projected = [session_meta(row, session_marks.get(row.get("id"))) for row in items]
        return {
            "ok": True,
            "program": handle,
            "scope": "all",
            "sessions": projected,
            "count": len(projected),
            "open_count": len(open_items),
            "closed_count": len(closed_items),
            "limit": limit,
            "has_more": bool(open_capped or closed_capped),
            "open_capped": open_capped,
            "closed_capped": closed_capped,
            "closed_not_loaded": closed_not_loaded,
            "next_cursor": None,
            "as_of": time.time(),
        }

    items, has_more, next_cursor = _run_sessions(
        live_state=("stopped" if scope == "closed" else "running"),
        req_limit=limit,
        req_cursor=cursor,
        req_nf=bool(newest_first),
        live=(scope == "open"),
    )
    marks = marks_bridge.read_global_marks(
        marks_bridge.USE_DEFAULT_ENGINE_DB, room=room,
        program_ids=[], session_ids=[row["id"] for row in items],
    )
    session_marks = marks.get("sessions") or {}
    projected = [session_meta(row, session_marks.get(row.get("id"))) for row in items]
    return {
        "ok": True,
        "program": handle,
        "scope": scope,
        "sessions": projected,
        "count": len(projected),
        "limit": limit,
        "has_more": has_more,
        "next_cursor": next_cursor,
        "as_of": time.time(),
    }


def _project_report_item(item: Mapping[str, Any]) -> dict[str, Any]:
    projected = dict(item)
    if projected.get("state") == "landed":
        projected["address"] = phone_links_server.address(core_of(projected["report_ap"]))
    else:
        projected["address"] = None
    return projected


def program_card(room: Room, handle: str) -> dict[str, Any]:
    """`GET /api/v2/programs/<P>/card`: Room.program(P) membership and Room.card(P) detail."""
    program = room.program(handle)
    if not (isinstance(program, dict) and program.get("ok") is True):
        error = program.get("error") if isinstance(program, dict) else None
        if str((error or {}).get("code") or "") == "not_found":
            raise MarkBridgeError(404, "not_found", f"program not found: {handle}")
        raise _room_failure(program, "Room.program")
    card = room.card(handle)
    if isinstance(card, dict) and card.get("ok") is True:
        data = dict(card.get("data") or {})
        owed = data.pop("owed", None)
        reports = data.pop("reports", None)
        return {
            "ok": True,
            "available": True,
            "found": True,
            "program": handle,
            "program_row": program.get("data"),
            "card": data,
            "owed": list(owed.get("items") or []) if isinstance(owed, dict) else list(owed or []),
            "reports": [_project_report_item(item) for item in (reports or [])],
        }
    error = card.get("error") if isinstance(card, dict) else None
    if str((error or {}).get("code") or "") == "not_found":
        return {"ok": True, "available": True, "found": False, "program": handle,
                "program_row": program.get("data"), "card": None, "owed": [], "reports": []}
    raise _room_failure(card, "Room.card")


# @beacon[
#   id=opc-v2@reports_payload,
#   slice_labels=opc-v2,opc-v2-reader,opc-v2-programs,opc-cards-reports,opc-html-report,
#   kind=ast,
#   comment=GET /api/v2/reports reader over Room.reports(include_also=...): projects address via phone_links_server.address for landed reports and None otherwise, matching program_card and program_cards.typed_card.,
# ]
def reports_payload(room: Room, *, home_program: str | None, program: str | None,
                    include_also: bool = False, state: str | None, limit: int) -> dict[str, Any]:
    """`GET /api/v2/reports`: the one universal Room.reports(home_program, program, include_also, state, limit) read."""
    if state is not None and str(state).strip():
        state = str(state).strip().lower()
        if state not in REPORT_STATES:
            raise MarkBridgeError(400, "schema", "report state must be one of " + ", ".join(sorted(REPORT_STATES)))
    else:
        state = None
    cap = max(1, min(int(limit), 200))
    items = answer_items(
        room.reports(
            home_program=home_program,
            program=program,
            include_also=bool(include_also),
            state=state,
            limit=cap,
        ),
        "Room.reports",
    )
    projected = [_project_report_item(item) for item in items]
    return {"ok": True, "available": True, "count": len(projected), "items": projected}


# @beacon[
#   id=opc-v2@managers_payload,
#   slice_labels=opc-v2,opc-v2-reader,opc-manager,opc-session-lifecycle,
#   kind=ast,
#   comment=Read Room.manager_pills once for running Managers, five recent stopped primaries and all non-purged sub-sessions, exact primary metadata and sibling labels. Select marks only for returned ids and retain Room activity order and recorded recency without creation-time or browser membership guesses.,
# ]
def managers_payload(room: Room) -> dict[str, Any]:
    """Room's selected pills population, seat facts and naming metadata; no App history scan."""
    population = room.manager_pills(roles=seat_roles.manager_conversation_roles())
    sessions = answer_items(population, "Room.manager_pills")
    metadata = answer_data(population, "Room.manager_pills")
    primary = metadata["primary_id"]
    primary_seat_number = metadata["primary_seat_number"]
    sub_session_labels = metadata["sub_session_labels"]
    names = marks_bridge.read_global_marks(
        marks_bridge.USE_DEFAULT_ENGINE_DB, room=room,
        program_ids=[], session_ids=[row["id"] for row in sessions],
    ).get("sessions") or {}
    managers: list[dict[str, Any]] = []
    for row in sessions:
        entry = session_meta(row, names.get(row.get("id")))
        managers.append({
            "id": entry["id"],
            "runtime": entry["runtime"],
            "live_state": entry["live_state"],
            "ended_by_act": entry["ended_by_act"],
            "purge_state": entry["purge_state"],
            "state": entry["state"],
            "shows": entry["shows"],
            "turn_live": entry["turn_live"],
            "generation": entry["generation"],
            "manager_session": entry["manager_session"],
            "display": None,
            "context": entry["context"],
            "account": None,
            "resumable": None,
            "can_receive_now": None,
            "seat": entry["seat"],
            "holds_seat": entry["holds_seat"],
            "is_primary": entry["id"] == primary,
            "tenure_state": None,
            "tenure_number": entry["seat_number"],
            "tenure_title": entry["label"],
            "title": entry["title"],
            "recency": row.get("last_activity_at"),
            "started_at": row.get("started_at"),
            "ended_at": None,
            "display_name": entry["display_name"],
        })
    return {"ok": True, "available": True,
            "rev": _fingerprint({"managers": managers, "primary_seat_number": primary_seat_number,
                                 "sub_session_labels": sub_session_labels}),
            "managers": managers, "primary_seat_number": primary_seat_number,
            "sub_session_labels": sub_session_labels}


def _turn_preview(text: str) -> tuple[str, str]:
    clean = str(text or "").strip()
    if len(clean) <= 360:
        return clean, ""
    return clean[:220].rstrip(), clean[-120:].lstrip()


# @beacon[
#   id=opc-v2@rounds_payload,
#   slice_labels=opc-v2,opc-v2-reader,opc-v2-rounds,
#   kind=ast,
#   comment=Build conversation rounds with its exact turn-subject mark/note scope selected at Room, or retain every real item in All mode. Keep fresh read dots, notes, tags and session identity through one request with no global drain for a conversation and no cache.,
# ]
def rounds_payload(room: Room, *, scope: str, session_id: str | None) -> dict[str, Any]:
    """`GET /api/v2/rounds`: one conversation's turns with their marks, or every starred/noted/tagged turn."""
    if scope != "all" and not session_id:
        raise MarkBridgeError(400, "schema", "conversation rounds take a session")
    turn_items = marks_bridge.read_turn_items(
        marks_bridge.USE_DEFAULT_ENGINE_DB, room=room,
        session_id=session_id if scope != "all" else None,
    )
    if scope == "all":
        return _rounds_all(room, turn_items)
    return _rounds_conversation(room, session_id, turn_items)


def _rounds_all(room: Room, turn_items: dict[str, Any]) -> dict[str, Any]:
    items = turn_items.get("items") if isinstance(turn_items.get("items"), dict) else {}
    names = turn_items.get("session_names") if isinstance(turn_items.get("session_names"), dict) else {}
    noted = items
    rows: list[dict[str, Any]] = []
    sessions: dict[str, dict[str, Any]] = {}
    for subject, item in noted.items():
        if not isinstance(subject, str) or not isinstance(item, dict):
            continue
        if not (item.get("starred") or (item.get("note") or "").strip() or item.get("tags")):
            continue
        sid = str(item.get("session_id") or "")
        if sid and sid not in sessions:
            sessions[sid] = session_row(room, sid) or history_session(sid) or {}
        meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
        label = meta.get("label") if isinstance(meta.get("label"), dict) else {}
        row = sessions.get(sid) or {}
        entry = session_meta(row, names.get(sid)) if row else {}
        excerpt = str(meta.get("excerpt") or "")
        head, tail = _turn_preview(excerpt)
        ts = int(float(meta["time"]) * 1000) if isinstance(meta.get("time"), (int, float)) else 0
        meta_backend = meta.get("backend") if isinstance(meta.get("backend"), str) and meta.get("backend").strip() else None
        rows.append({
            "subject": subject,
            "session_id": sid,
            "session_name": entry.get("display_name") or label.get("title") or sid,
            "manager_session": entry.get("manager_session"),
            "program": entry.get("program"),
            "runtime": entry.get("runtime") or meta_backend,
            "role": meta.get("role") or "assistant",
            "seq": meta.get("seq"),
            "ts": ts,
            "excerpt": head,
            "excerpt_tail": tail,
            "read": None,
            "starred": bool(item.get("starred")),
            "note": str(item.get("note") or ""),
            "noted_at": item.get("noted_at"),
            "note_version": item.get("note_version"),
            "tags": list(item.get("tags") or []),
            "set_at": item.get("set_at"),
            "item_key": marks_bridge.addresses.to_wire(subject),
            "_sort": max(float(item.get("noted_at") or 0), float(item.get("set_at") or 0), float(ts) / 1000.0),
        })
    rows.sort(key=lambda row: (-row["_sort"], str(row.get("subject") or "")))
    for row in rows:
        row.pop("_sort", None)
    return {
        "ok": True,
        "available": True,
        "scope": "all",
        "rev": _fingerprint(rows),
        "round_reads_since": turn_items.get("round_reads_since"),
        "tag_defs": turn_items.get("tag_defs") or [],
        "unread_count": 0,
        "items": rows,
    }


def _rounds_conversation(room: Room, session_id: str | None, turn_items: dict[str, Any]) -> dict[str, Any]:
    if not session_id:
        raise MarkBridgeError(400, "schema", "conversation rounds take a session")
    row = session_row(room, session_id)
    turns, _position, _total, meta, _source, copy, marks = session_turns(room, session_id, row, None)
    turn_marks = marks.get("turns") if isinstance(marks.get("turns"), dict) else {}
    since = marks.get("round_reads_since")
    manager_flag = meta.get("is_manager")
    is_manager = manager_flag is True
    noted = turn_items.get("items") if isinstance(turn_items.get("items"), dict) else {}
    items: list[dict[str, Any]] = []
    unread = 0
    for turn in turns:
        subject = turn.get("subject")
        role = str(turn.get("role") or "assistant")
        text = str(turn.get("text") or "")
        mark = turn_marks.get(subject) if subject else None
        entry = noted.get(subject) if subject else None
        starred = bool(mark.get("starred")) if isinstance(mark, dict) else False
        tags = list(mark.get("tags") or []) if isinstance(mark, dict) else []
        note = str(entry.get("note") or "") if isinstance(entry, dict) else ""
        if not text.strip() and not starred and not note.strip() and not tags:
            continue
        read_value: bool | None = None
        if is_manager and role == "assistant" and text.strip() and subject:
            explicit = mark.get("read") if isinstance(mark, dict) else None
            if isinstance(explicit, bool):
                read_value = explicit
            else:
                read_value = not (
                    isinstance(since, (int, float)) and float(turn.get("ts") or 0) / 1000.0 >= float(since)
                )
            if not read_value:
                unread += 1
        head, tail = _turn_preview(text)
        item = {
            "subject": subject,
            "session_id": session_id,
            "session_name": meta.get("display_name") or session_id,
            "program": meta.get("program"),
            "runtime": meta.get("runtime"),
            "role": role,
            "seq": turn.get("seq"),
            "ts": turn.get("ts"),
            "excerpt": head,
            "excerpt_tail": tail,
            "read": read_value,
            "starred": starred,
            "note": note,
            "noted_at": entry.get("noted_at") if isinstance(entry, dict) else None,
            "note_version": entry.get("note_version") if isinstance(entry, dict) else None,
            "tags": tags,
            "set_at": entry.get("set_at") if isinstance(entry, dict) else None,
            "item_key": turn.get("item_key"),
        }
        if "[desk:DR-" in text or "From Desk-" in text:
            item["desk_source"] = text[:8000]
        items.append(item)
    return {
        "ok": True,
        "available": True,
        "scope": "conversation",
        "session_id": session_id,
        "session_name": meta.get("display_name") or session_id,
        "program": meta.get("program"),
        "is_manager": manager_flag,
        "copy": copy,
        "rev": _fingerprint(items),
        "round_reads_since": since,
        "tag_defs": marks.get("tag_defs") or [],
        "unread_count": unread,
        "items": items,
    }


def note_payload(room: Room, subject_kind: str, subject_id: str, *, include_parts: bool,
                 include_captured: bool) -> dict[str, Any]:
    """`GET /api/v2/notes/<kind>/<id>`: one note row through Room.note, captured body decoded when asked."""
    kind = str(subject_kind or "").strip()
    sid = str(subject_id or "").strip()
    if not NOTE_KIND_RE.fullmatch(kind):
        raise MarkBridgeError(400, "schema", f"invalid note subject_kind: {subject_kind!r}")
    if not sid or len(sid) > 512:
        raise MarkBridgeError(400, "schema", "subject_id must be a non-empty string")
    answer = room.note(kind, sid, include_parts=include_parts, include_captured=include_captured)
    if not (isinstance(answer, dict) and answer.get("ok") is True):
        raise _room_failure(answer, "Room.note")
    data = dict(answer.get("data") or {})
    captured = data.get("captured")
    body = None
    if isinstance(captured, str) and captured.strip():
        try:
            parsed = json.loads(captured)
            body = parsed if isinstance(parsed, dict) else None
        except ValueError as error:
            raise MarkBridgeError(503, "captured_body_unreadable", f"{kind}:{sid}: {error}") from error
    data["captured_body"] = body
    return {"ok": True, "available": True, "note": data}


def decision_payload(room: Room, ruling_id: str, *, settings_path: Path | str | None = None) -> dict[str, Any]:
    """`GET /api/v2/decisions/<id>`: a Desk ruling by id, or the retired Docket's own C7 archive row."""
    clean = str(ruling_id or "").strip().upper()
    if not DECISION_ID_RE.fullmatch(clean):
        raise MarkBridgeError(400, "schema", "expected decision id D-<n> or ruling id DR-YYYYMMDD-NNN")
    if clean.startswith("DR-"):
        answer = room.desk_ruling(clean)
        if not (isinstance(answer, dict) and answer.get("ok") is True):
            raise _room_failure(answer, "Room.desk_ruling")
        if answer.get("data") is None:
            raise MarkBridgeError(404, "not_found", f"no Desk ruling is recorded as {clean}")
        return {"ok": True, "available": True, "id": clean, "copy": "live", "decision": answer["data"]}
    return {"ok": True, "available": True, "id": clean, "copy": "historical",
            "note": HISTORY_COPY_LABEL, "decision": _docket_decision(clean, settings_path)}


def _docket_decision(decision_id: str, settings_path: Path | str | None = None) -> dict[str, Any]:
    """The retired Docket's decision row from C7's own archive file, labelled historical."""
    import oc_history_settings  # the one settings loader for the Manager Library

    settings = oc_history_settings.load(settings_path)
    folder = Path(settings.library_dir).expanduser() / "retired" / "docket"
    files = sorted(folder.glob("decisions.*.json.gz")) if folder.is_dir() else []
    if not files:
        raise MarkBridgeError(404, "not_found",
                              f"the Docket is retired and {decision_id} has no archived row under {folder}")
    path = files[-1]
    try:
        document = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
    except (OSError, ValueError, EOFError) as error:
        raise MarkBridgeError(503, "docket_archive_unreadable", f"{path}: {error}") from error
    rows = document if isinstance(document, list) else document.get("decisions") if isinstance(document, dict) else None
    if not isinstance(rows, list):
        raise MarkBridgeError(503, "docket_archive_shape_not_known",
                              f"{path} is not the archived decision rows this route reads")
    for row in rows:
        if isinstance(row, dict) and str(row.get("id") or row.get("decision_id") or "").upper() == decision_id:
            return row
    raise MarkBridgeError(404, "not_found", f"{decision_id} is not in {path.name}")


# @beacon[
#   id=opc-v2@session_payload,
#   slice_labels=opc-v2,opc-v2-reader,
#   kind=ast,
#   comment=Serve exact-session metadata with the existing copy decision and session-only marks, without draining unused turn marks. Preserve context, source, copy, rev, primary facts and honest archived absence; no retired target, title or witness shape.,
# ]
def session_payload(room: Room, sid: str) -> dict[str, Any]:
    """`GET /api/v2/sessions/<sid>`: the recorded row with its chosen copy, or the archive's own record."""
    row = session_row(room, sid)
    marks = _read_session_marks(room, sid, include_turns=False)
    if row is not None:
        decision = copy_decision(room, sid, row)
        meta = session_meta(row, marks.get("session"))
        if decision["copy"] == "historical":
            meta = {**meta, "copy": "historical", "archived": True}
            return {"ok": True, "session": meta, "context": meta.get("context"), "source": "history",
                    "copy": "historical", "rev": _fingerprint(meta)}
        return {"ok": True, "session": meta, "context": meta.get("context"), "source": "room",
                "copy": "live", "rev": _fingerprint(meta)}
    record = history_record(sid)
    if record is None:
        raise MarkBridgeError(404, "no_session_row", f"no recorded session or archived copy for {sid}")
    meta = history_meta(sid, record, marks.get("session"))
    return {"ok": True, "session": meta, "context": meta.get("context"), "source": "history",
            "copy": "historical", "rev": _fingerprint(meta)}


# @beacon[
#   id=opc-v2@turns_payload,
#   slice_labels=opc-v2,opc-v2-reader,opc-v2-conversation,
#   kind=ast,
#   comment=Serve the one live or labelled History decoder slice at its native position, joining only returned user native ids to Room Mail and reading session-only marks. Empty deltas do no historical sender join. Preserve Reply provenance, lightweight Neon tools, whole OpenCode reads, fingerprint/reset semantics and honest position errors without a cache.,
# ]
def turns_payload(room: Room, sid: str, *, position: Any = None, client_rev: int | None = None,
                  after_seq: int | None = None) -> dict[str, Any]:
    """The engine's decoder slice with exact sender joins and no unconsumed turn-mark map."""
    row = session_row(room, sid)
    turns, position_out, total, meta, source, copy, _marks = session_turns(
        room, sid, row, position, include_turn_marks=False,
    )
    meta = {**meta, "copy": copy}
    reset = position is None
    rev = _fingerprint(turns)
    if position is not None and not turns:
        return {"ok": True, "changed": False, "session_id": sid, "context": meta.get("context"),
                "rev": client_rev if client_rev is not None else rev, "reset_epoch": 0, "turn_count": total,
                "turns": [], "has_more": False, "position": position_out, "source": source,
                "copy": meta.get("copy")}
    last_seq = turns[-1]["seq"] if turns else -1
    if position is None and client_rev is not None and client_rev == rev and (
            after_seq is None or after_seq >= last_seq):
        return {"ok": True, "changed": False, "session_id": sid, "context": meta.get("context"),
                "rev": rev, "reset_epoch": 0, "turn_count": total, "turns": [], "has_more": False,
                "position": position_out, "source": source, "copy": meta.get("copy")}
    return {
        "ok": True,
        "changed": True,
        "reset": reset,
        "reset_epoch": 0,
        "session_id": sid,
        "session": meta,
        "context": meta.get("context"),
        "rev": rev,
        "turn_count": total,
        "turns": turns,
        "has_more": False,
        "position": position_out,
        "source": source,
        "copy": meta.get("copy"),
    }


# @beacon[
#   id=opc-v2@turn_payload,
#   slice_labels=opc-v2,opc-v2-reader,opc-read-aloud,
#   kind=ast,
#   comment=Serve /api/v2/sessions/<sid>/turns/<msg_id>: one turn's full text via session_turns (live or historical across Claude, OpenCode and Neon), 404 turn_not_found when absent; avoids excerpt truncation for Read Aloud.,
# ]
def turn_payload(room: Room, sid: str, msg_id: str) -> dict[str, Any]:
    """`GET /api/v2/sessions/<sid>/turns/<msg_id>`: one turn's full text from its live or archived decoder."""
    row = session_row(room, sid)
    turns, _position, _total, _meta, source, copy, _marks = session_turns(
        room, sid, row, None, include_turn_marks=False,
    )
    target_subject = f"turn:{sid}@{msg_id}"
    matched: dict[str, Any] | None = None
    for turn in turns:
        subj = turn.get("subject")
        if isinstance(subj, str) and (subj == target_subject or ("@" in subj and subj.split("@", 1)[1] == msg_id)):
            matched = turn
            break
        if isinstance(turn.get("native_turn_id"), str) and turn["native_turn_id"] == msg_id:
            matched = turn
            break
    if matched is None:
        for turn in turns:
            if turn.get("seq") is not None and str(turn["seq"]) == msg_id:
                matched = turn
                break
    if matched is None:
        raise MarkBridgeError(404, "turn_not_found", f"no turn {msg_id!r} in {sid}")
    return {
        "ok": True,
        "available": True,
        "session_id": sid,
        "source": source,
        "copy": copy,
        "turn": matched,
    }


# @beacon[
#   id=opc-v2@tool_payload,
#   slice_labels=opc-v2,opc-v2-reader,
#   kind=ast,
#   comment=Serve /api/v2/sessions/<sid>/tools/<call_id>: the call's whole input and output from its own engine read (Claude transcript, single-call Neon lookup via agy_records.read_tool_call without decoding sibling tools, or OpenCode message route), bounded to 2 MiB per field, 404 tool_call_not_found when that engine no longer holds the call.,
# ]
def tool_payload(room: Room, sid: str, call_id: str) -> dict[str, Any]:
    """`GET /api/v2/sessions/<sid>/tools/<call_id>`: one tool call's whole body from its own engine."""
    row = session_row(room, sid)
    if row is None:
        if history_session(sid) is not None:
            raise MarkBridgeError(404, "tool_call_not_found",
                                  "an archived conversation carries tool previews only; no live body exists")
        raise MarkBridgeError(404, "no_session_row", f"no recorded session or archived copy for {sid}")
    if copy_decision(room, sid, row)["copy"] != "live":
        raise MarkBridgeError(404, "tool_call_not_found",
                              "a historical copy carries tool previews only; no live body exists")
    engine = row.get("engine")
    if engine == "claude":
        pairs, _position, _total = _claude_reading(row, None)
        for _seq, item in pairs:
            for tool in item.get("tool_calls") or ():
                if tool.get("tool_use_id") == call_id:
                    return _tool_detail(call_id, tool.get("name"), tool.get("status"),
                                        tool.get("input"), tool.get("result"))
        raise MarkBridgeError(404, "tool_call_not_found", f"no Claude call {call_id!r} in this transcript")
    if engine == "antigravity":
        try:
            body = agy_records.read_tool_call(
                row.get("transcript_path"),
                engine_session_id=row.get("engine_session_id") or "",
                host_session_id=str(row.get("id") or ""),
                retained=row.get("run_dir"),
                call_id=call_id,
            )
        except agy_records.CopyUnavailableError as error:
            raise MarkBridgeError(404, "copy_unavailable", str(error)) from error
        except agy_records.AgyRecordError as error:
            raise MarkBridgeError(503, error.code, str(error)) from error
        except ValueError as error:
            raise MarkBridgeError(404, "copy_unavailable", f"Neon copy not recorded for this session: {error}") from error
        if body is None:
            raise MarkBridgeError(404, "tool_call_not_found", f"no Neon call {call_id!r} in this transcript")
        call = body.get("call") if isinstance(body.get("call"), dict) else {}
        return _tool_detail(call_id, call.get("name"), call.get("status"), body.get("input"), body.get("output"))
    if engine == "opencode":
        try:
            reading = opencode_records.read_conversation(sid)
        except opencode_records.OpenCodeReadError as error:
            raise MarkBridgeError(503, "opencode_read_failed", str(error)) from error
        for message in reading.get("messages") or ():
            message_id = str(message.get("id") or "")
            for index, part in enumerate(message.get("content") or ()):
                if not isinstance(part, dict) or part.get("type") != "tool":
                    continue
                part_id = part.get("id") or part.get("callID") or f"{message_id}:{index}"
                if part_id != call_id:
                    continue
                state = part.get("state") if isinstance(part.get("state"), dict) else {}
                output = state.get("output")
                if output is None:
                    output = state.get("content")
                if output is None:
                    output = state.get("error")
                return _tool_detail(call_id, part.get("name") or part.get("tool"),
                                    state.get("status"), state.get("input"), output)
        raise MarkBridgeError(404, "tool_call_not_found", f"no OpenCode call {call_id!r} in this session")
    raise MarkBridgeError(503, "unknown_engine", f"session engine {engine!r} is not recorded")


def _tool_detail(tool_id: str, name: Any, status: Any, input_value: Any, output_value: Any) -> dict[str, Any]:
    in_text, in_bytes, in_truncated = _truncate(_json_text(input_value))
    out_text, out_bytes, out_truncated = _truncate(_json_text(output_value))
    return {
        "ok": True,
        "tool": {
            "id": tool_id,
            "name": str(name or "tool"),
            "status": _TOOL_STATUS.get(str(status or ""), str(status or "unknown")),
            "available": True,
            "input": in_text,
            "input_bytes": in_bytes,
            "input_truncated": in_truncated,
            "output": out_text,
            "output_bytes": out_bytes,
            "output_truncated": out_truncated,
        },
    }


def probe_room(room: Room) -> dict[str, Any]:
    """One live Room probe for the health route: the store answers a real indexed query or refuses."""
    programs = answer_items(room.programs(limit=1), "Room.programs")
    return {"ok": True, "programs": len(programs)}


# --------------------------------------------------------------------------- star / note capture


# @beacon[
#   id=opc-v2@turn_capture,
#   slice_labels=opc-v2,opc-v2-reader,opc-marks,
#   kind=ast,
#   comment=Capture one turn through the shared conversation decoder and its selected native-id sender join, reading session-only name marks rather than an unused turn-mark map. Preserve V1 fields/body and the same stored provenance with no second parser.,
# ]
def turn_capture(room: Room, subject: str) -> dict[str, Any] | None:
    """The V1 capture (`fields`, `body`) for one `turn:` subject, read from that turn's own engine record.

    One conversation projection serves every V2 caller, so no second parser exists beside it; the
    resolver belongs to the reader, and `marks_bridge` only stores what it returns.
    """
    if not isinstance(subject, str) or not subject.startswith("turn:"):
        return None
    rest = subject[len("turn:"):]
    sid, separator, native = rest.partition("@")
    if not separator or not sid or not native or "/" in native:
        return None
    row = session_row(room, sid)
    if row is None:
        return None
    try:  # a star on a historical turn is captured from the client's own shown text, never a live re-read
        if copy_decision(room, sid, row)["copy"] != "live":
            return None
        turns, _position, _total = live_turns(room, row, None)
    except MarkBridgeError:
        return None
    for turn in turns:
        if turn.get("subject") != subject:
            continue
        engine = row.get("engine")
        session_key = f"{engine}:{sid}"
        label: dict[str, str] = {}
        title = row.get("label")
        if isinstance(title, str) and title.strip() and title.isprintable():
            label["title"] = title.strip()[:400]
        role = row.get("role")
        if isinstance(role, str) and role.strip() and role.isprintable():
            label["role"] = role.strip()[:40]
        program = row.get("program")
        if isinstance(program, str):
            matched = marks_bridge.CORE_RE.fullmatch(program.strip())
            if matched and len(matched.group(1)) == 6:
                label["program"] = matched.group(1)
        name_mark = marks_bridge.read_session_marks(
            marks_bridge.USE_DEFAULT_ENGINE_DB, sid, room=room, include_turns=False,
        )
        manager_session = (name_mark.get("session") or {}).get("manager_session")
        if isinstance(manager_session, str) and manager_session.strip() and manager_session.isprintable():
            label["managerSession"] = manager_session.strip()[:80]
        text = str(turn.get("text") or "")
        seq = turn.get("seq") if isinstance(turn.get("seq"), int) else 0
        seconds = float(turn.get("ts") or 0) / 1000.0
        now = float(time.time())
        wire_key = marks_bridge.addresses.to_wire(subject, engine=engine)
        fields = {
            "kind": "message",
            "role": turn.get("role") or "assistant",
            "time": seconds,
            "excerpt": text[:marks_bridge.EXCERPT_LIMIT],
            "availability": "complete",
            "session": session_key,
            "backend": engine,
            "seq": seq,
            "label": label,
            "completeness": "full",
            **({"sender": turn["sender"]} if isinstance(turn.get("sender"), str) else {}),
            **({"sender_label": turn["sender_label"]} if isinstance(turn.get("sender_label"), str) else {}),
        }
        body = {
            "schemaVersion": 1,
            "key": wire_key,
            "kind": "message",
            "role": turn.get("role") or "assistant",
            "text": text,
            "textBytes": len(text.encode("utf-8")),
            "parts": None,
            "time": seconds,
            "model": turn.get("model"),
            "effort": None,
            "savedAt": now,
            "completeness": "full",
            "source": {"backend": engine, "session": session_key, "seq": seq},
        }
        return {"fields": fields, "body": body}
    return None
