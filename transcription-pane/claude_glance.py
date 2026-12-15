"""One Claude Code session's glance for the sidebar (desktop and phone Programs), read from its recorded transcript.

A glance is what an expanded row shows: the session's newest text messages (the OpenCode glance's own rule,
opencode_programs.glance_messages, over the prose the one decoder's merged items carry, claude_reader.item_text)
and its latest tool call (the same status, preview data and times its conversation row shows).

Every glance reads the one recorded transcript path (``Room.session(S).transcript_path``) through the one decoder,
``scripts/claude_records.py``: ``read_records`` owns the JSONL read and names its failures, and this module keeps
only the newest records whose own serialized bytes fit TAIL_LIMIT, so what is displayed is bounded by bytes and by
GLANCE_MESSAGES. The present decoder reads the whole recorded file for that read (it has no tail API); this module
therefore does no second parse of transcript lines and no clock-bounded file I/O. Nothing is cached between
requests and no transcript is discovered, scanned or guessed. Display only: nothing here is authority.
"""
from __future__ import annotations

import json
import os

import claude_records
from claude_reader import call_preview, call_status, item_text, recorded_session, stamp_seconds
from opencode_programs import GLANCE_MESSAGES, glance_messages

TAIL_LIMIT = 8 * 1024 * 1024           # serialized bytes of the newest records one glance displays


def _messages(items):
    """The glance's message candidates, newest first: (role, time, text) for genuine user/assistant prose."""
    for item in reversed(items):
        if item.get("kind") not in ("user", "assistant"):
            continue
        text = item_text(item)
        if text.strip():
            yield item.get("kind"), stamp_seconds(item.get("timestamp")), text


def _call(items):
    """The newest assistant item that made calls, and its last call — display facts only."""
    for item in reversed(items):
        if item.get("kind") != "assistant":
            continue
        calls = [call for call in item.get("tool_calls") or [] if isinstance(call, dict)]
        if not calls:
            continue
        call = calls[-1]
        return {"name": call.get("name") if isinstance(call.get("name"), str) else "unknown tool",
                "status": call_status(call),
                "previewData": call_preview(call.get("input")),
                "time": stamp_seconds(item.get("timestamp")),
                "resultTime": stamp_seconds(call.get("result_timestamp"))}
    return None


def _model(items):
    """The newest assistant item's own recorded model, or None when it records none."""
    for item in reversed(items):
        if item.get("kind") == "assistant":
            model = item.get("model")
            if isinstance(model, str) and model and not model.startswith("<"):
                return model
    return None


def tail(path):
    """`(records, displayed bytes, file size, total records)` for one glance.

    The one decoder, ``claude_records.read_records``, opens exactly the recorded path (its own regular-file rule
    and its named ``copy_unavailable``/``read_failed``) and reads the whole file; this function then keeps only the
    newest records whose own serialized bytes fit TAIL_LIMIT, so the displayed window is bounded by bytes while
    ``glance_messages`` bounds it by message count. A truly bounded file read would need a tail API on that decoder.
    """
    try:
        size = os.stat(path).st_size
    except FileNotFoundError as error:
        raise claude_records.CopyUnavailableError(f"copy_unavailable: {path}", path=str(path)) from error
    except OSError as error:
        raise claude_records.ClaudeReadError(f"read_failed: {path}: {error}", path=str(path)) from error
    records = claude_records.read_records(path)
    kept, used = [], 0
    for record in reversed(records):
        length = len(json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if kept and used + length > TAIL_LIMIT:
            break
        kept.append(record)
        used += length
    kept.reverse()
    return kept, used, size, len(records)


# @beacon[
#   id=opc-pane@ClaudeGlance,
#   slice_labels=opc-pane,opc-room-api,
#   kind=ast,
#   comment=GET /api/claude/glance: one read of the session's recorded transcript through the one decoder (read_records; it reads the whole file today), displayed as the newest records whose serialized bytes fit TAIL_LIMIT and at most GLANCE_MESSAGES messages, with the latest call's own status, preview and times; no cache, no lock, no clock and no transcript discovery.,
# ]
class ClaudeGlance:
    """The pane server's Claude glances: one bounded tail display of the one recorded transcript per request."""

    def glance(self, session) -> dict:
        """The session's glance from its own recorded transcript (display only)."""
        facts = recorded_session(session)
        records, used, size, total = tail(facts["transcript_path"])
        items = claude_records.merge_answer(records)
        messages = glance_messages(_messages(items))
        return {"schemaVersion": 1, "backend": "claude", "status": "complete", "copy": "live",
                "uuid": facts["native_id"], "messages": messages, "call": _call(items),
                "lastAt": max((stamp for _, stamp, _ in _messages(items) if stamp is not None), default=None),
                "model": _model(items),
                # The byte bound kept fewer records than the transcript holds, and the glance is still short of messages.
                "partial": len(records) < total and len(messages) < GLANCE_MESSAGES,
                "read": {"mode": "tail", "bytes": used, "records": len(records), "size": size}}
