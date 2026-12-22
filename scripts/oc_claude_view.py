#!/usr/bin/env python3
"""oc_claude_view.py — Room-first conversation and Claude/Neon/OpenCode viewer (Destination 2, U9-P1 & U9-P7).

Every conversation read asks `Room.session(S)` once and dispatches strictly by the
recorded `(engine, transcript_path, engine_session_id, run_dir)` to the engine's one
decoder:
- Claude: `claude_records` (`read_records` + `merge_answer`, using `claude_records.queued_delivery`);
- Neon / Antigravity: `agy_records` (`read_conversation`);
- OpenCode: `opencode_records` (`read_conversation`).

Historical copies are selected strictly from recorded facts (a closed session with null
`transcript_path`, a purged session, or an unrowed id with a verified History record),
and labelled `"historical copy"` with `copy: "historical"`. A failed live read fails
visibly by name — never caught to fall back to History.

No directory scan, no prefix routing, no text-based mid-turn classification,
no host-card IPC, and no swallows.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from typing import Any, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agy_records
import claude_records
import opencode_records

FINISH: dict[str, str] = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "tool_use": "tool-calls",
    "max_tokens": "length",
}
_AGY_TOOL_STATUS: dict[str, str] = {"stored": "completed", "error": "error", "running": "running"}
_UNSET = object()


class LiveCopyGone(RuntimeError):
    """This conversation's live transcript is absent."""


class CopyUnavailable(RuntimeError):
    """No requested copy is readable; the reason names the exact failure."""


class NoSessionRowError(CopyUnavailable):
    """Neither Room nor History holds a record for the requested session id."""


def _open_room():
    from engine.room import Room

    return Room.open()


def program_core(handle: Any) -> str | None:
    """`[ap:CORE]` or a bare six-character core → CORE; anything else None."""
    text = str(handle or "").strip()
    found = re.search(r"\[ap:([A-Z0-9]{6})\]", text)
    return found.group(1) if found else text if re.fullmatch(r"[A-Z0-9]{6}", text) else None


def _stamp_ms(stamp: Any) -> int:
    if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
        return int(stamp * 1000) if 0 < stamp < 1e11 else int(stamp)
    if not isinstance(stamp, str) or not stamp:
        return 0
    try:
        return int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return 0


def _date(ms: int | None) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d") if ms else "?"


def _object_json(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object, got {type(value).__name__}")
    return value


# ------------------------------------------------------------------------------------ Room session listing


def list_all(*, room: Any = None, program: str | None = None, parent: str | None = None, role: str | None = None) -> list[dict[str, Any]]:
    """Running Claude sessions strictly from Room."""
    owned = room is None
    active_room = _open_room() if owned else room
    try:
        ans = active_room.running_sessions(engine="claude", program=program, parent=parent, role=role)
        if not isinstance(ans, dict) or ans.get("ok") is False or ans.get("error"):
            raise RuntimeError(f"Room.running_sessions(engine='claude') failed: {(ans or {}).get('error')}")
        return [dict(row) for row in (ans.get("items") or ()) if isinstance(row, Mapping)]
    finally:
        if owned:
            active_room.store.close()


def asked_rows(
    *,
    room: Any = None,
    program: str | None = None,
    parent: str | None = None,
    role: str | None = None,
    socket: str | None = None,
) -> list[dict[str, Any]]:
    """Filtered running Claude sessions strictly from Room."""
    owned = room is None
    active_room = _open_room() if owned else room
    try:
        ans = active_room.running_sessions(
            engine="claude",
            program=program,
            parent=parent,
            role=role,
            socket=socket,
        )
        if not isinstance(ans, dict) or ans.get("ok") is False or ans.get("error"):
            raise RuntimeError(f"Room.running_sessions(engine='claude') failed: {(ans or {}).get('error')}")
        return [dict(row) for row in (ans.get("items") or ()) if isinstance(row, Mapping)]
    finally:
        if owned:
            active_room.store.close()


def phase_note(session: Any) -> str:
    """Display note strictly from a Room session row's `shows` and `oldest_refused`."""
    if not isinstance(session, Mapping):
        return ""
    shows = session.get("shows")
    parts: list[str] = []
    if isinstance(shows, str) and shows not in ("", "idle", "no prompt open", "running", "gone"):
        parts.append(shows)
    if session.get("oldest_refused"):
        parts.append("refused message pending")
    return "; ".join(parts)


# ------------------------------------------------------------------------------------ record projection


# @beacon[
#   id=oc-claude-view@transcript_messages,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Project claude_records.merge_answer items into OpenCode-shaped CLI messages; delegates parsing, mid-turn queued_delivery, and answer merging completely to claude_records, and carries tool_use_result.persistedOutputPath (and persistedOutputSize) into state.metadata.,
# ]
def transcript_messages(records: Any, agent: str | None = None) -> list[dict[str, Any]]:
    """Convert raw Claude JSONL records via `claude_records.merge_answer` into CLI message dicts."""
    merged = claude_records.merge_answer(records, include_sidechain=False)
    out: list[dict[str, Any]] = []
    for item in merged:
        kind = item.get("kind")
        at = _stamp_ms(item.get("timestamp"))
        if kind == "assistant":
            parts: list[dict[str, Any]] = []
            for block in item.get("content") or ():
                btype = block.get("type")
                if btype == "text":
                    parts.append({"type": "text", "text": block.get("text") or ""})
                elif btype in ("thinking", "redacted_thinking"):
                    parts.append({"type": "reasoning", "text": block.get("thinking") or ""})
                elif btype == "tool_use":
                    status = block.get("status") or "pending"
                    st: dict[str, Any] = {
                        "status": "running" if status == "pending" else status,
                        "input": block.get("input"),
                    }
                    if block.get("result") is not None:
                        st["content"] = [{"type": "text", "text": block["result"]}]
                    if block.get("is_error") and block.get("result"):
                        st["error"] = str(block["result"])[:2000]
                    tur = block.get("tool_use_result")
                    if isinstance(tur, Mapping):
                        persisted = tur.get("persistedOutputPath")
                        if isinstance(persisted, str) and persisted.strip():
                            meta: dict[str, Any] = {
                                "truncated": True,
                                "outputPath": persisted.strip(),
                            }
                            size = tur.get("persistedOutputSize")
                            if type(size) is int and size >= 0:
                                meta["stubTotalBytes"] = size
                            st["metadata"] = meta
                    parts.append(
                        {
                            "type": "tool",
                            "name": block.get("name") or "?",
                            "callID": block.get("tool_use_id"),
                            "state": st,
                        }
                    )
            m: dict[str, Any] = {
                "id": item.get("id"),
                "type": "assistant",
                "time": {"created": at},
                "content": parts,
                "model": {"providerID": "anthropic", "id": item.get("model") or "?"},
            }
            if agent:
                m["agent"] = agent
            stop = item.get("stop_reason")
            if stop:
                m["finish"] = FINISH.get(stop, stop)
                if m["finish"] == "stop":
                    m["time"]["completed"] = at
            usage = item.get("usage")
            if isinstance(usage, Mapping):
                m["tokens"] = {
                    "input": usage.get("input_tokens") or 0,
                    "output": usage.get("output_tokens") or 0,
                    "reasoning": 0,
                    "cache": {
                        "read": usage.get("cache_read_input_tokens") or 0,
                        "write": usage.get("cache_creation_input_tokens") or 0,
                    },
                }
            out.append(m)
        elif kind == "task-notification":
            out.append({"id": item.get("id"), "type": "synthetic", "time": {"created": at}, "text": item.get("text") or ""})
        elif kind in ("user", "synthetic"):
            msg_out: dict[str, Any] = {
                "id": item.get("id"),
                "type": kind,
                "time": {"created": at},
                "text": item.get("text") or "",
            }
            if item.get("origin"):
                msg_out["origin"] = item["origin"]
            if item.get("alias"):
                msg_out["alias"] = item["alias"]
            out.append(msg_out)
    return out


# @beacon[
#   id=oc-claude-view@agy_events_to_messages,
#   slice_labels=opc-basic,opc-claude-seats,opc-manager,
#   kind=ast,
#   comment=Project agy_records.read_conversation rows into CLI messages using agy_records.BODY_LIMIT_MARKER and agy_records.result_chunk (zero adapters.agy_transcript, zero host IPC).,
# ]
def agy_events_to_messages(
    rows: Any,
    *,
    include_tool_bodies: bool = False,
    tool_name_filter: str | None = None,
    agent: str | None = None,
) -> list[dict[str, Any]]:
    """Project `agy_records.read_conversation` rows into CLI message dicts."""
    out: list[dict[str, Any]] = []
    for row in rows or ():
        if not isinstance(row, Mapping):
            continue
        ntype = row.get("native_type")
        nsrc = row.get("native_source")
        nstatus = row.get("native_status")
        at = _stamp_ms(row.get("time"))
        meta_agy = {
            "step_index": row.get("step_index"),
            "native_session_id": row.get("native_session_id"),
            "native_status": nstatus,
        }
        if (ntype, nsrc) == ("USER_INPUT", "USER_EXPLICIT"):
            text = row.get("text") if isinstance(row.get("text"), str) else ""
            out.append(
                {
                    "id": row.get("uuid"),
                    "type": "user",
                    "sender": row.get("sender") or "not recorded",
                    "time": {"created": at},
                    "text": text,
                    "_agy": meta_agy,
                }
            )
            continue
        if (ntype, nsrc) == ("USER_INPUT", "SYSTEM_SDK"):
            text = row.get("text") if isinstance(row.get("text"), str) else ""
            if row.get("result_frame") or agy_records.result_chunk(text, row.get("native_session_id")) is not None:
                continue
            out.append({"id": row.get("uuid"), "type": "synthetic", "time": {"created": at}, "text": text, "_agy": meta_agy})
            continue
        if (ntype, nsrc) == ("SYSTEM_MESSAGE", "SYSTEM"):
            text = row.get("text") if isinstance(row.get("text"), str) else ""
            out.append({"id": row.get("uuid"), "type": "synthetic", "time": {"created": at}, "text": text, "_agy": meta_agy})
            continue
        if (ntype, nsrc) == ("PLANNER_RESPONSE", "MODEL"):
            text = row.get("text") if isinstance(row.get("text"), str) else ""
            thinking = row.get("thinking") if isinstance(row.get("thinking"), str) else ""
            parts: list[dict[str, Any]] = []
            if thinking:
                parts.append({"type": "reasoning", "text": thinking})
            if text:
                parts.append({"type": "text", "text": text})
            if not parts and not (row.get("calls") or ()):
                continue
            m: dict[str, Any] = {
                "id": row.get("uuid"),
                "type": "assistant",
                "time": {"created": at},
                "content": parts,
                "_agy": meta_agy,
            }
            if agent:
                m["agent"] = agent
            if row.get("model"):
                m["model"] = {"providerID": "antigravity", "id": row["model"]}
            if nstatus == "DONE":
                m["finish"] = "stop"
            usage = row.get("usage")
            if (
                isinstance(usage, Mapping)
                and type(usage.get("input_tokens")) is int
                and usage["input_tokens"] >= 0
                and type(usage.get("cache_read_tokens")) is int
                and usage["cache_read_tokens"] >= 0
            ):
                out_tok = usage.get("output_tokens")
                m["tokens"] = {
                    "input": usage["input_tokens"],
                    "output": out_tok if type(out_tok) is int and out_tok >= 0 else None,
                    "reasoning": 0,
                    "cache": {"read": usage["cache_read_tokens"], "write": 0},
                }
            out.append(m)
            continue
        if (ntype, nsrc) == ("GENERIC", "MODEL"):
            calls = row.get("calls") or []
            parts = []
            for number, call in enumerate(calls):
                if not isinstance(call, Mapping):
                    continue
                name = call.get("name") or "?"
                status = _AGY_TOOL_STATUS.get(call.get("status"), "pending-or-missing")
                state: dict[str, Any] = {
                    "status": status,
                    "outputBytes": call.get("outputBytes"),
                    "outputSource": call.get("outputSource"),
                }
                if call.get("previewData") is not None:
                    state["input"] = call["previewData"]
                if call.get("preview") is not None:
                    state["preview"] = call["preview"]
                    state["previewLabel"] = call.get("previewLabel") or "preview"
                if include_tool_bodies and (tool_name_filter is None or name == tool_name_filter):
                    bodies = row.get("_tool_bodies") or []
                    step_data = bodies[number] if number < len(bodies) else None
                    if isinstance(step_data, Mapping):
                        if step_data.get("bodyLimit"):
                            state["content"] = [{"type": "text", "text": agy_records.BODY_LIMIT_MARKER}]
                        else:
                            raw_in = step_data.get("input")
                            if isinstance(raw_in, str):
                                try:
                                    state["input"] = json.loads(raw_in)
                                except ValueError:
                                    state["input"] = raw_in
                            elif raw_in is not None:
                                state["input"] = raw_in
                            raw_out = step_data.get("output")
                            text_out = raw_out if isinstance(raw_out, str) else ("" if raw_out is None else str(raw_out))
                            state["content"] = [{"type": "text", "text": text_out}]
                            if status == "error" and text_out:
                                state["error"] = text_out[:2000]
                parts.append(
                    {
                        "type": "tool",
                        "id": call.get("nativeCallId") or call.get("id"),
                        "callID": call.get("id"),
                        "name": name,
                        "state": state,
                    }
                )
            m = {
                "id": row.get("uuid"),
                "type": "assistant",
                "time": {"created": at},
                "content": parts,
                "_agy": meta_agy,
            }
            if agent:
                m["agent"] = agent
            if row.get("model"):
                m["model"] = {"providerID": "antigravity", "id": row["model"]}
            out.append(m)
    return out


def history_messages(turns: Any) -> list[dict[str, Any]]:
    """Project validated History turns into CLI message dicts."""
    out: list[dict[str, Any]] = []
    for turn in turns:
        origin = turn.get("origin")
        kind = (
            "assistant"
            if turn["role"] == "assistant"
            else "synthetic"
            if origin in ("task-notification", "synthetic")
            else "shell"
            if origin == "shell"
            else "user"
        )
        message: dict[str, Any] = {"type": kind, "time": {"created": turn["ts"] or 0}}
        if "id" in turn:
            message["id"] = turn["id"]
        if "end" in turn:
            message["finish"] = turn["end"]
        if kind == "assistant":
            message["content"] = ([{"type": "text", "text": turn["text"]}] if turn["text"] else []) + [
                {
                    "type": "tool",
                    "name": stub["name"],
                    "callID": stub.get("id"),
                    "state": {
                        "status": {"ok": "completed", "error": "error", "unknown": "unknown"}[stub["status"]],
                        "input": stub["preview"],
                    },
                }
                for stub in turn.get("tools", [])
            ]
            if "model" in turn or "effort" in turn:
                message["model"] = {
                    key: turn[field]
                    for key, field in (("id", "model"), ("variant", "effort"))
                    if field in turn
                }
        else:
            message["command" if kind == "shell" else "text"] = turn["text"]
            if kind == "user" and origin:
                message["origin"] = origin
        out.append(message)
    return out


# ------------------------------------------------------------------------------------ single-source dispatch


def read_live_session(
    row: Mapping[str, Any],
    *,
    include_tool_bodies: bool = False,
    tool_name_filter: str | None = None,
) -> list[dict[str, Any]]:
    """Read one live session strictly by `(engine, transcript_path, engine_session_id, run_dir)` from Room."""
    sid = str(row["id"])
    engine = row.get("engine")
    if engine == "claude":
        records = claude_records.read_records(row.get("transcript_path"))
        return transcript_messages(records, agent=row.get("role"))
    if engine == "antigravity":
        engine_sid = row.get("engine_session_id")
        if not isinstance(engine_sid, str) or not engine_sid:
            raise agy_records.CopyUnavailableError(
                f"copy_unavailable: {sid} has no recorded engine_session_id"
            )
        decoded = agy_records.read_conversation(
            row.get("transcript_path"),
            engine_session_id=engine_sid,
            host_session_id=sid,
            retained=row.get("run_dir"),
            include_tool_bodies=include_tool_bodies,
        )
        return agy_events_to_messages(
            decoded["rows"],
            include_tool_bodies=include_tool_bodies,
            tool_name_filter=tool_name_filter,
            agent=row.get("role"),
        )
    if engine == "opencode":
        decoded = opencode_records.read_conversation(sid)
        return list(decoded["messages"])
    raise CopyUnavailable(f"unsupported engine {engine!r} for session {sid}")


def _is_historical_room_row(row: Mapping[str, Any]) -> bool:
    """Explicit recorded-fact predicate choosing History over live (U9-P7)."""
    if row.get("purge_state") == "purged" or row.get("purged") is True:
        return True
    stopped = row.get("live_state") == "stopped"
    engine = row.get("engine")
    if stopped and engine in ("claude", "antigravity") and not row.get("transcript_path"):
        return True
    return False


def _history_missing(settings: Any) -> str:
    return (
        f"History's database is missing at {settings.archive_path}; "
        "oc.sh history rebuild recreates it from the monthly images"
    )


def _lookup_history_row(con: Any, sid: str, engine: str | None) -> Any:
    if ":" in sid:
        return con.execute("SELECT * FROM sessions WHERE key=?", (sid,)).fetchone()
    if engine:
        row = con.execute("SELECT * FROM sessions WHERE key=?", (f"{engine}:{sid}",)).fetchone()
        if row is not None:
            return row
    return con.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()


def _read_history_copy(
    sid: str,
    row: Any,
    con: Any,
    settings: Any,
    *,
    original: bool = False,
) -> dict[str, Any]:
    """Read one verified historical copy from History (never called from a live exception handler)."""
    import oc_history as history

    key = row["key"]
    backend = row["backend"]
    if original:
        path = history.original_path(settings, row)
        if not path.is_file():
            raise CopyUnavailable(f"historical_original_missing: {key}: {path}")
        if backend == "antigravity":
            raise CopyUnavailable(
                f"historical_original_unavailable: {key}: Antigravity native originals are not archived (reduced History only)"
            )
        full = history.read_original(path)
        if backend == "opencode":
            msgs = full["messages"]
        else:
            matches = [n for n in full["transcripts"] if n.endswith(".jsonl") and "/subagents/" not in n]
            if not matches:
                raise CopyUnavailable(f"historical_original_missing_transcript: {key}: {path}")
            raw_text = full["members"][matches[0]]
            records = [json.loads(line) for line in raw_text.splitlines() if line.strip()]
            msgs = transcript_messages(records, agent=(full.get("record") or {}).get("agent"))
        label = f"historical copy · full original · {path} · written {_date(full['manifest'].get('written_at'))}"
        return {
            "sid": row["id"],
            "key": key,
            "copy": "historical",
            "messages": msgs,
            "label": label,
            "notes": [],
            "row": dict(row),
        }

    row, turns = history.stored_turns(con, key, _row=row)
    label = "historical copy · History's reduced copy"
    label += " · trimmed " + _date(row["pruned_at"]) if row["pruned_at"] else " · archived"
    label += " · no thinking or tool outputs (tool inputs as 120-character previews)"
    return {
        "sid": row["id"],
        "key": key,
        "copy": "historical",
        "messages": history_messages(turns),
        "label": label,
        "notes": [],
        "row": dict(row),
    }


# @beacon[
#   id=oc-claude-view@conversation,
#   slice_labels=opc-basic,opc-claude-seats,opc-history,opc-room-api,opc-data-questions,opc-addressing,
#   kind=ast,
#   comment=Read one session once through Room.session(S) and dispatch strictly by recorded engine and live-vs-historical facts to claude_records, agy_records, opencode_records, or labelled History; live errors fail visibly by name and never fall back to History.,
# ]
def conversation(
    sid: str,
    *,
    original: bool = False,
    include_tool_bodies: bool = False,
    tool_name_filter: str | None = None,
    room: Any = None,
    _history: Any = _UNSET,
    _settings: Any = None,
) -> dict[str, Any]:
    """Read `{sid, key, copy, messages, label, notes, row}` choosing live vs historical from recorded facts only."""
    raw_sid = str(sid or "").strip()
    if "/agent-" in raw_sid:
        raise CopyUnavailable(f"{raw_sid}: Claude subagent transcripts are read via claude_records.list_subagents")
    bare_sid = raw_sid.split(":", 1)[1] if ":" in raw_sid else raw_sid

    owned_room = room is None
    active_room = _open_room() if owned_room else room
    try:
        ans = active_room.session(bare_sid, live=False)
    finally:
        if owned_room:
            active_room.store.close()

    if not isinstance(ans, dict):
        raise RuntimeError(f"Room.session({bare_sid}) returned non-dict")
    err = ans.get("error")
    room_row: dict[str, Any] | None = None
    if err:
        code = err.get("code") if isinstance(err, dict) else str(err)
        if code != "not_found":
            raise RuntimeError(f"Room.session({bare_sid}) failed: {err}")
    else:
        data = ans.get("data")
        if isinstance(data, Mapping) and data.get("id"):
            room_row = dict(data)

    if room_row is not None and not _is_historical_room_row(room_row):
        # Live source selected by recorded facts: any live read error MUST propagate visibly by name!
        engine = str(room_row.get("engine") or "unknown")
        msgs = read_live_session(
            room_row,
            include_tool_bodies=include_tool_bodies,
            tool_name_filter=tool_name_filter,
        )
        label = "live" + (" (--original applies only to historical copies)" if original else "")
        return {
            "sid": bare_sid,
            "key": f"{engine}:{bare_sid}",
            "copy": "live",
            "messages": msgs,
            "label": label,
            "notes": [],
            "row": room_row,
        }

    # Explicit historical branch: closed row with null transcript_path, purged row, or unrowed id.
    import oc_history as history
    import oc_history_settings

    settings = _settings or oc_history_settings.load()
    owned_hist = _history is _UNSET
    con = history.open_archive(settings.archive_path, readonly=True) if owned_hist else _history
    if con is None:
        raise CopyUnavailable(_history_missing(settings))
    try:
        if owned_hist:
            con.execute("BEGIN")
        hrow = _lookup_history_row(con, raw_sid, room_row.get("engine") if room_row else None)
        if hrow is None:
            if room_row is None:
                raise NoSessionRowError(f"no_session_row: {bare_sid}")
            raise CopyUnavailable(f"historical_copy_unavailable: {bare_sid}: not archived in History")
        return _read_history_copy(bare_sid, hrow, con, settings, original=original)
    finally:
        if owned_hist:
            con.close()


def messages(execution_id: str, *, room: Any = None, include_tool_bodies: bool = False) -> list[dict[str, Any]]:
    """Read one session's live messages strictly through Room.session(S) and its engine decoder."""
    owned_room = room is None
    active_room = _open_room() if owned_room else room
    try:
        ans = active_room.session(execution_id, live=False)
    finally:
        if owned_room:
            active_room.store.close()
    if not isinstance(ans, dict) or ans.get("error"):
        err = (ans or {}).get("error") if isinstance(ans, dict) else "malformed Room.session answer"
        code = err.get("code") if isinstance(err, dict) else str(err)
        if code == "not_found":
            raise NoSessionRowError(f"no_session_row: {execution_id}")
        raise RuntimeError(f"Room.session({execution_id}) failed: {err}")
    row = ans.get("data")
    if not isinstance(row, Mapping):
        raise NoSessionRowError(f"no_session_row: {execution_id}")
    return read_live_session(row, include_tool_bodies=include_tool_bodies)


def archived_sessions(
    live_ids: set[str],
    *,
    _history: Any = _UNSET,
    _settings: Any = None,
    _sid: str | None = None,
    _prefix: bool = False,
) -> list[dict[str, Any]]:
    """Read historical session metadata strictly from History's exact rows (zero prefix/meta_rules)."""
    import oc_history as history
    import oc_history_settings

    settings = _settings or oc_history_settings.load()
    owned = _history is _UNSET
    con = history.open_archive(settings.archive_path, readonly=True) if owned else _history
    if con is None:
        raise CopyUnavailable(_history_missing(settings))
    try:
        out: list[dict[str, Any]] = []
        for row in history.conversation_rows(con, sid=_sid, prefix=_prefix):
            if row["id"] in live_ids:
                continue
            parent_id = row["parent_key"].split(":", 1)[-1] if row["parent_key"] else None
            out.append(
                {
                    "id": row["id"],
                    "engine": row["backend"],
                    "label": row["title"] or "",
                    "title": row["title"] or "",
                    "role": row["role"] if "role" in row.keys() else "not recorded",
                    "parent": parent_id,
                    "program": f"[ap:{row['program_core']}]" if row["program_core"] else None,
                    "started_at": row["created_at"],
                    "time": {"created": row["created_at"], "updated": row["last_at"]},
                    "copy": "historical",
                    "history": {
                        k: row[k]
                        for k in ("key", "pruned_at", "archived_at", "archive_version", "program_core")
                    },
                }
            )
        return out
    finally:
        if owned:
            con.close()
