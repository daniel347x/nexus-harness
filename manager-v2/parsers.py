"""Delta-only parsers for Claude Code JSONL, OpenCode SQLite rows, and Antigravity/Neon transcripts."""
from __future__ import annotations

import datetime
import json
import re
import sys
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from adapters.agy_transcript import (  # noqa: E402 — the one shared pure on-disk Neon decoder
    extract_agy_host_id_from_line0 as _extract_agy_host_id_from_line0,
    parse_antigravity_delta as _parse_antigravity_delta,
    scan_agy_acp_logs as _scan_agy_acp_logs,
)
from oc_claude_view import queued_message  # noqa: E402

PREVIEW_CHARS = 120
CLAUDE_PARSER_GENERATION = 2
_UUID_ONLY_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)


def compact_json(value: Any, limit: int = PREVIEW_CHARS) -> tuple[str, int]:
    """Return (<=limit char compact-JSON preview, UTF-8 byte size) matching oc_history.py."""
    if value is None:
        return "", 0
    if isinstance(value, str):
        raw = value
    else:
        try:
            raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            raw = str(value)
    nbytes = len(raw.encode("utf-8", errors="replace"))
    flat = " ".join(raw.split())
    return (flat if len(flat) <= limit else flat[: limit - 1] + "…"), nbytes


def compact_text(value: Any, limit: int = PREVIEW_CHARS) -> tuple[str, int]:
    """Flatten text/content blocks into a <=limit char preview and exact UTF-8 byte count."""
    text = extract_text_content(value)
    nbytes = len(text.encode("utf-8", errors="replace"))
    flat = " ".join(text.split())
    return (flat if len(flat) <= limit else flat[: limit - 1] + "…"), nbytes


def extract_text_content(value: Any) -> str:
    """Normalize string or [{type:'text', text:...}] blocks into plain UTF-8 text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item.get("content"), str):
                    parts.append(item["content"])
                else:
                    parts.append(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
        return "\n".join(parts)
    if isinstance(value, dict):
        if isinstance(value.get("text"), str):
            return value["text"]
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def iso_to_ms(value: Any, fallback_ms: int = 0) -> int:
    """Convert ISO-8601 string or epoch s/ms number into integer epoch milliseconds."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = float(value)
        if num <= 0:
            return fallback_ms
        return int(num * 1000) if num < 1e11 else int(num)
    if isinstance(value, str) and value:
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return int(dt.timestamp() * 1000)
        except ValueError:
            pass
    return fallback_ms


def _read_complete_lines(path: Path, byte_offset: int, prev_inode: int | None) -> tuple[list[tuple[int, bytes]], int, int, bool]:
    """Seek to byte_offset, read only complete newline-terminated lines, and detect inode/truncation reset."""
    st = path.stat()
    inode = int(st.st_ino)
    size = int(st.st_size)
    reset = False
    if prev_inode is not None and inode != prev_inode:
        byte_offset = 0
        reset = True
    elif size < byte_offset:
        byte_offset = 0
        reset = True
    if size <= byte_offset:
        return [], byte_offset, inode, reset

    lines: list[tuple[int, bytes]] = []
    with path.open("rb") as fh:
        fh.seek(byte_offset)
        pos = byte_offset
        while True:
            raw = fh.readline()
            if not raw:
                break
            if not raw.endswith(b"\n"):
                # Trailing partial line still being written: stop before it and retry next tick.
                break
            lines.append((pos, raw))
            pos += len(raw)
    return lines, pos, inode, reset


# --------------------------------------------------------------------------- Claude Code

# @beacon[
#   id=opc-v2@parse_claude_delta,
#   slice_labels=opc-v2,opc-v2-updater,
#   kind=ast,
#   comment=Seeks a Claude Code JSONL transcript to its stored byte offset, restarting at offset 0 with reset=True when the inode changed or the file shrank, and parses only complete lines: user records become user turns keyed by the record uuid (their tool_result blocks patch the call), assistant blocks merge by message.id, system text is kept, a message delivered mid-turn becomes a user turn keyed by its source_uuid (recognized only by oc_claude_view.queued_message), isSidechain/isMeta records are skipped and every other record type is dropped. Tool calls and results carry exact byte offsets for O(1) tool fetch.,
# ]
def parse_claude_delta(path: Path, byte_offset: int = 0, prev_inode: int | None = None) -> tuple[list[dict[str, Any]], int, int, bool]:
    raw_lines, new_offset, inode, reset = _read_complete_lines(path, byte_offset, prev_inode)
    events: list[dict[str, Any]] = []
    path_str = str(path)
    mtime_ms = int(path.stat().st_mtime * 1000)

    for line_offset, raw in raw_lines:
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except ValueError:
            continue
        if not isinstance(obj, dict) or obj.get("isSidechain") or obj.get("isMeta"):
            continue
        rec_type = obj.get("type")
        ts = iso_to_ms(obj.get("timestamp"), fallback_ms=mtime_ms)

        if rec_type == "user":
            msg = obj.get("message") or {}
            content = msg.get("content")
            text_parts: list[str] = []
            if isinstance(content, str):
                if content.strip():
                    text_parts.append(content)
            elif isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "tool_result":
                        tid = block.get("tool_use_id")
                        if tid:
                            out_prev, out_bytes = compact_text(block.get("content"))
                            events.append({
                                "kind": "tool_result",
                                "call_id": str(tid),
                                "status": "error" if block.get("is_error") else "ok",
                                "out_preview": out_prev,
                                "out_bytes": out_bytes,
                                "result_offset": line_offset,
                            })
                    elif btype == "text":
                        txt = block.get("text")
                        if isinstance(txt, str) and txt.strip():
                            text_parts.append(txt)
            if text_parts:
                native_id = obj.get("uuid") or f"u-{line_offset}"
                events.append({
                    "kind": "turn",
                    "role": "user",
                    "ts": ts,
                    "native_turn_id": str(native_id),
                    "text": "\n\n".join(text_parts),
                    "thinking": None,
                    "tools": [],
                    "merge": False,
                })

        elif rec_type == "assistant":
            msg = obj.get("message") or {}
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            text_parts = []
            think_parts = []
            tools: list[dict[str, Any]] = []
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "thinking":
                    th = block.get("thinking")
                    if isinstance(th, str) and th:
                        think_parts.append(th)
                elif btype == "text":
                    tx = block.get("text")
                    if isinstance(tx, str) and tx:
                        text_parts.append(tx)
                elif btype == "tool_use":
                    tid = str(block.get("id") or f"call-{line_offset}-{len(tools)}")
                    name = str(block.get("name") or "tool")
                    in_prev, in_bytes = compact_json(block.get("input"))
                    tools.append({
                        "id": tid,
                        "name": name,
                        "status": "running",
                        "in_preview": in_prev,
                        "in_bytes": in_bytes,
                        "out_preview": "",
                        "out_bytes": 0,
                        "ref": {
                            "kind": "claude",
                            "path": path_str,
                            "use_offset": line_offset,
                            "call_id": tid,
                        },
                    })
            if not text_parts and not think_parts and not tools:
                continue
            usage = msg.get("usage") or {}
            msg_id = msg.get("id") or obj.get("uuid") or f"a-{line_offset}"
            events.append({
                "kind": "turn",
                "role": "assistant",
                "ts": ts,
                "native_turn_id": str(msg_id),
                "text": "\n\n".join(text_parts),
                "thinking": "\n\n".join(think_parts) or None,
                "tools": tools,
                "model": msg.get("model"),
                "input_tokens": _int_or_none(usage.get("input_tokens")),
                "output_tokens": _int_or_none(usage.get("output_tokens")),
                "cache_read_tokens": _int_or_none(usage.get("cache_read_input_tokens")),
                "merge": True,
            })

        elif rec_type == "system":
            text = extract_text_content(obj.get("content"))
            if text.strip():
                events.append({
                    "kind": "turn",
                    "role": "system",
                    "ts": ts,
                    "native_turn_id": str(obj.get("uuid") or f"s-{line_offset}"),
                    "text": text,
                    "thinking": None,
                    "tools": [],
                    "merge": False,
                })
        else:
            queued = queued_message(obj)
            if queued is not None:
                events.append({
                    "kind": "turn",
                    "role": "user",
                    "ts": ts,
                    "native_turn_id": str(queued["source_uuid"] or obj.get("uuid") or f"u-{line_offset}"),
                    "text": queued["text"],
                    "thinking": None,
                    "tools": [],
                    "merge": False,
                })

    return events, new_offset, inode, reset


# --------------------------------------------------------------------------- Antigravity / Neon

def extract_agy_host_id_from_line0(path: Path) -> str | None:
    """Inspect only line 0 of transcript_full.jsonl for an agy-<host_uuid> identifier."""
    return _extract_agy_host_id_from_line0(path)


# @beacon[
#   id=opc-v2@scan_agy_acp_logs,
#   slice_labels=opc-v2,opc-v2-updater,
#   kind=ast,
#   comment=Delegate the incremental claude-headless/antigravity generation native-acp.log scan to the shared pure on-disk Neon transcript adapter, which maps native Antigravity brain IDs to host agy-uuid IDs with zero host.sqlite3 reads.,
# ]
def scan_agy_acp_logs(
    agy_runs_root: Path,
    dir_mtimes: dict[str, Any],
    native_to_host: dict[str, str],
) -> None:
    """Update native_to_host[brain_uuid] = 'agy-<host_uuid>' incrementally through the shared transcript adapter."""
    _scan_agy_acp_logs(agy_runs_root, dir_mtimes, native_to_host)


# @beacon[
#   id=opc-v2@parse_antigravity_delta,
#   slice_labels=opc-v2,opc-v2-updater,
#   kind=ast,
#   comment=Delegate the Antigravity/Neon transcript_full.jsonl delta to the shared pure on-disk Neon transcript adapter, which seeks the stored byte offset and returns USER_INPUT, PLANNER_RESPONSE, GENERIC, and SYSTEM_MESSAGE steps and compacts injected BEGIN TOOL RESULT DATA chunks at exact offsets.,
# ]
def parse_antigravity_delta(path: Path, byte_offset: int = 0, prev_inode: int | None = None) -> tuple[list[dict[str, Any]], int, int, bool]:
    """Delegate the manager-v2 event dialect to the one shared pure on-disk Neon transcript decoder."""
    return _parse_antigravity_delta(path, byte_offset, prev_inode)


# --------------------------------------------------------------------------- OpenCode

# @beacon[
#   id=opc-v2@build_opencode_turn,
#   slice_labels=opc-v2,opc-v2-updater,
#   kind=ast,
#   comment=Builds one logical turn dict from an OpenCode v2 session_message row and its ordered session_part rows, compacting tool inputs/outputs with O(1) (message_id, ordinal) refs while preserving full prose and reasoning.,
# ]
def build_opencode_turn(msg_row: dict[str, Any], part_rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    mtype = str(msg_row.get("type") or "")
    if mtype in ("idle", "location-switched", "model-switched"):
        return None
    try:
        mdata = json.loads(msg_row["data"]) if isinstance(msg_row.get("data"), str) else (msg_row.get("data") or {})
    except ValueError:
        mdata = {}

    ts = int(msg_row.get("time_created") or msg_row.get("time_updated") or 0)
    msg_id = str(msg_row["id"])

    if mtype in ("user", "synthetic", "system"):
        role = "system" if mtype == "system" else "user"
        text_parts = []
        if isinstance(mdata.get("text"), str) and mdata["text"].strip():
            text_parts.append(mdata["text"])
        for part in part_rows:
            try:
                pdata = json.loads(part["data"]) if isinstance(part.get("data"), str) else (part.get("data") or {})
            except ValueError:
                continue
            if part.get("type") == "text" and isinstance(pdata.get("text"), str) and pdata["text"].strip():
                if pdata["text"] not in text_parts:
                    text_parts.append(pdata["text"])
        text = "\n\n".join(text_parts)
        if not text and mtype == "synthetic" and isinstance(mdata.get("description"), str):
            text = mdata["description"]
        if not text:
            return None
        return {
            "role": role,
            "ts": ts,
            "native_turn_id": msg_id,
            "text": text,
            "thinking": None,
            "tools": [],
            "model": None,
            "input_tokens": None,
            "output_tokens": None,
            "cache_read_tokens": None,
        }

    if mtype != "assistant":
        return None

    text_parts: list[str] = []
    think_parts: list[str] = []
    tools: list[dict[str, Any]] = []
    for part in part_rows:
        ptype = part.get("type")
        try:
            pdata = json.loads(part["data"]) if isinstance(part.get("data"), str) else (part.get("data") or {})
        except ValueError:
            continue
        if ptype == "text":
            tx = pdata.get("text")
            if isinstance(tx, str) and tx:
                text_parts.append(tx)
        elif ptype == "reasoning":
            th = pdata.get("text")
            if isinstance(th, str) and th:
                think_parts.append(th)
        elif ptype == "tool":
            state = pdata.get("state") if isinstance(pdata.get("state"), dict) else {}
            raw_status = str(state.get("status") or "unknown")
            status = {
                "completed": "ok",
                "error": "error",
                "running": "running",
                "pending": "running",
            }.get(raw_status, "unknown")
            in_prev, in_bytes = compact_json(state.get("input"))
            raw_out = state.get("output")
            if raw_out is None:
                raw_out = state.get("content")
            if raw_out is None and state.get("error") is not None:
                raw_out = state.get("error")
            out_prev, out_bytes = compact_text(raw_out)
            call_id = str(part.get("call_id") or pdata.get("id") or f"{msg_id}:{part.get('ordinal', len(tools))}")
            tools.append({
                "id": call_id,
                "name": str(pdata.get("name") or "tool"),
                "status": status,
                "in_preview": in_prev,
                "in_bytes": in_bytes,
                "out_preview": out_prev,
                "out_bytes": out_bytes,
                "ref": {
                    "kind": "opencode",
                    "message_id": msg_id,
                    "ordinal": int(part.get("ordinal") or 0),
                },
            })

    if not text_parts and not think_parts and not tools:
        return None

    model_info = mdata.get("model")
    if isinstance(model_info, dict):
        model_str = str(model_info.get("id") or "")
        if model_info.get("variant"):
            model_str = f"{model_str}#{model_info['variant']}"
    elif isinstance(model_info, str):
        model_str = model_info
    else:
        model_str = None

    tokens = mdata.get("tokens") if isinstance(mdata.get("tokens"), dict) else {}
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    return {
        "role": "assistant",
        "ts": ts,
        "native_turn_id": msg_id,
        "text": "\n\n".join(text_parts),
        "thinking": "\n\n".join(think_parts) or None,
        "tools": tools,
        "model": model_str or None,
        "input_tokens": _int_or_none(tokens.get("input")),
        "output_tokens": _int_or_none(tokens.get("output")),
        "cache_read_tokens": _int_or_none(cache.get("read")),
    }


def _int_or_none(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None
