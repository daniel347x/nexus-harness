"""One Claude Code session's glance for the sidebar (desktop and phone Programs), read from its recorded transcript.

A glance is what an expanded row shows: the session's newest text messages (the OpenCode glance's own rule,
opencode_programs.glance_messages, over the prose the one decoder's merged items carry, claude_reader.item_text)
and its latest tool call (the same status, preview data and times its conversation row shows).

Every glance reads the one recorded transcript path (``Room.session(S).transcript_path``) through the one decoder,
``scripts/claude_records.py``: ``read_tail_records`` reads strictly backwards from EOF within TAIL_LIMIT bytes,
owns the regular-file check and JSONL parsing, and names its failures. Nothing is cached between requests, no
whole-file read runs, no wall clock bounds the read, and no transcript is discovered, scanned or guessed. Display
only: nothing here is authority.
"""
from __future__ import annotations

import claude_records
from claude_reader import call_preview, call_status, item_text, recorded_session, stamp_seconds
from opencode_programs import GLANCE_MESSAGES, glance_messages

TAIL_LIMIT = 8 * 1024 * 1024           # maximum trailing transcript bytes read for one glance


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
    """`(records, bytes read, file size, reached start)` for one glance.

    Delegates strictly to ``claude_records.read_tail_records(path, max_bytes=TAIL_LIMIT)``: one byte-bounded
    backwards read from EOF with the decoder's regular-file check and named ``copy_unavailable``/``read_failed``
    errors, zero whole-file read and zero wall clock.
    """
    return claude_records.read_tail_records(path, max_bytes=TAIL_LIMIT)


# @beacon[
#   id=opc-pane@ClaudeGlance,
#   slice_labels=opc-pane,opc-room-api,
#   kind=ast,
#   comment=GET /api/claude/glance: one byte-bounded EOF-backwards read of the session's recorded transcript through claude_records.read_tail_records (bounded by TAIL_LIMIT bytes and GLANCE_MESSAGES messages, zero whole-file read), passing include_sidechain=(agent_id is not None) for /agent-<id> subagent sessions and returning merged prose messages, latest call status/preview/times, and partial=(not reached_start and len(messages) < GLANCE_MESSAGES); no cache, no lock, no clock and no transcript discovery.,
# ]
class ClaudeGlance:
    """The pane server's Claude glances: one bounded tail display of the one recorded transcript per request."""

    def glance(self, session) -> dict:
        """The session's glance from its own recorded transcript (display only)."""
        facts = recorded_session(session)
        records, used, size, reached_start = tail(facts["transcript_path"])
        items = claude_records.merge_answer(records, include_sidechain=facts["agent_id"] is not None)
        messages = glance_messages(_messages(items))
        return {"schemaVersion": 1, "backend": "claude", "status": "complete", "copy": "live",
                "uuid": facts["native_id"], "messages": messages, "call": _call(items),
                "lastAt": max((stamp for _, stamp, _ in _messages(items) if stamp is not None), default=None),
                "model": _model(items),
                # The byte bound stopped before the start of the transcript, and the glance is still short of messages.
                "partial": (not reached_start) and len(messages) < GLANCE_MESSAGES,
                "read": {"mode": "tail", "bytes": used, "records": len(records), "size": size}}
