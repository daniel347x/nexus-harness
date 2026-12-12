"""On-demand O(1) native tool-call body fetcher (never writes to v2.sqlite3)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from parsers import extract_text_content
from adapters import agy_transcript

DEFAULT_OPENCODE_DB = Path.home() / ".local/share/opencode/opencode.db"
MAX_DETAIL_BYTES = 2 * 1024 * 1024  # 2 MB cap per field


def _truncate(text: str, max_bytes: int = MAX_DETAIL_BYTES) -> tuple[str, int, bool]:
    raw = text.encode("utf-8", errors="replace")
    total = len(raw)
    if total <= max_bytes:
        return text, total, False
    return raw[:max_bytes].decode("utf-8", errors="ignore"), total, True


def _read_jsonl_at(path: Path, offset: int) -> dict[str, Any] | None:
    if not path.is_file() or offset < 0:
        return None
    try:
        with path.open("rb") as fh:
            fh.seek(offset)
            line = fh.readline()
    except OSError:
        return None
    if not line:
        return None
    try:
        obj = json.loads(line)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        return None


def _pretty_input(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return str(value)


# @beacon[
#   id=opc-v2@fetch_tool_detail,
#   slice_labels=opc-v2,opc-v2-reader,
#   kind=ast,
#   comment=Read one native tool body by exact byte offset or OpenCode primary key, routing every Neon JSONL decode through the shared pure transcript adapter; preserve the existing 2 MB detail view and never persist bodies in v2.sqlite3.,
# ]
def fetch_tool_detail(
    tool_entry: dict[str, Any],
    *,
    opencode_db_path: Path | str = DEFAULT_OPENCODE_DB,
    max_bytes: int = MAX_DETAIL_BYTES,
) -> dict[str, Any]:
    """Fetch a selected runtime body; Neon decoding belongs to the shared transcript adapter."""
    ref = tool_entry.get("ref") or {}
    kind = ref.get("kind")
    base = {
        "id": tool_entry.get("id"),
        "name": tool_entry.get("name"),
        "status": tool_entry.get("status", "unknown"),
    }

    if kind == "claude":
        path = Path(str(ref.get("path") or ""))
        use_offset = ref.get("use_offset")
        if not path.is_file() or use_offset is None:
            return {**base, "available": False, "reason": "live native store no longer resident (trimmed)"}
        use_obj = _read_jsonl_at(path, int(use_offset))
        if use_obj is None:
            return {**base, "available": False, "reason": "could not read native Claude tool_use record"}
        call_id = str(ref.get("call_id") or tool_entry.get("id") or "")
        raw_input: Any = None
        for block in (use_obj.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_use" and str(block.get("id") or "") == call_id:
                raw_input = block.get("input")
                break
        raw_output = ""
        res_offset = ref.get("result_offset")
        if res_offset is not None:
            res_obj = _read_jsonl_at(path, int(res_offset))
            if res_obj is not None:
                for block in (res_obj.get("message") or {}).get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_result" and str(block.get("tool_use_id") or "") == call_id:
                        raw_output = extract_text_content(block.get("content"))
                        break
        in_text, in_bytes, in_trunc = _truncate(_pretty_input(raw_input), max_bytes)
        out_text, out_bytes, out_trunc = _truncate(raw_output, max_bytes)
        return {
            **base,
            "available": True,
            "input": in_text,
            "input_bytes": in_bytes,
            "input_truncated": in_trunc,
            "output": out_text,
            "output_bytes": out_bytes,
            "output_truncated": out_trunc,
        }

    if kind == "opencode":
        db_path = Path(opencode_db_path)
        msg_id = ref.get("message_id")
        ordinal = ref.get("ordinal")
        if not db_path.is_file() or msg_id is None or ordinal is None:
            return {**base, "available": False, "reason": "live native store no longer resident (trimmed)"}
        con = None
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            con.execute("PRAGMA busy_timeout=2000")
            row = con.execute(
                "SELECT data FROM session_part WHERE message_id = ? AND ordinal = ?",
                (str(msg_id), int(ordinal)),
            ).fetchone()
        except sqlite3.Error as exc:
            return {**base, "available": False, "reason": f"OpenCode read error: {exc}"}
        finally:
            if con is not None:
                con.close()
        if row is None:
            return {**base, "available": False, "reason": "live native store no longer resident (trimmed)"}
        try:
            pdata = json.loads(row[0])
        except ValueError:
            return {**base, "available": False, "reason": "malformed OpenCode part JSON"}
        state = pdata.get("state") if isinstance(pdata.get("state"), dict) else {}
        raw_out = state.get("output")
        if raw_out is None:
            raw_out = state.get("content")
        if raw_out is None and state.get("error") is not None:
            raw_out = state.get("error")
        in_text, in_bytes, in_trunc = _truncate(_pretty_input(state.get("input")), max_bytes)
        out_text, out_bytes, out_trunc = _truncate(extract_text_content(raw_out), max_bytes)
        return {
            **base,
            "available": True,
            "input": in_text,
            "input_bytes": in_bytes,
            "input_truncated": in_trunc,
            "output": out_text,
            "output_bytes": out_bytes,
            "output_truncated": out_trunc,
        }

    if kind == "antigravity":
        path = Path(str(ref.get("path") or ""))
        if not path.is_file():
            return {**base, "available": False, "reason": "live native store no longer resident (trimmed)"}
        raw_input: Any = None
        call_offset = ref.get("call_offset")
        if call_offset is not None:
            call_obj = agy_transcript.read_record(path, int(call_offset))
            if call_obj is not None:
                calls = call_obj.get("tool_calls") or []
                idx = int(ref.get("call_idx") or 0)
                if 0 <= idx < len(calls) and isinstance(calls[idx], dict):
                    raw_input = calls[idx].get("args", calls[idx].get("input"))
        output_parts: list[str] = []
        btrd_offsets = ref.get("btrd_offsets") or []
        if btrd_offsets:
            for off in btrd_offsets:
                chunk_obj = agy_transcript.read_record(path, int(off))
                if chunk_obj is not None:
                    output_parts.append(str(chunk_obj.get("content") or ""))
        res_offset = ref.get("result_offset")
        if res_offset is not None and not output_parts:
            res_obj = agy_transcript.read_record(path, int(res_offset))
            if res_obj is not None:
                output_parts.append(str(res_obj.get("content") or ""))
        in_text, in_bytes, in_trunc = _truncate(_pretty_input(raw_input), max_bytes)
        out_text, out_bytes, out_trunc = _truncate("\n".join(output_parts), max_bytes)
        return {
            **base,
            "available": True,
            "input": in_text,
            "input_bytes": in_bytes,
            "input_truncated": in_trunc,
            "output": out_text,
            "output_bytes": out_bytes,
            "output_truncated": out_trunc,
        }

    return {**base, "available": False, "reason": "no native lookup reference on this tool call"}
