"""Read-only OpenCode conversations projected onto the pane's existing event rows.

Every read is one stateless ``scripts/opencode_records.read_conversation`` call: the whole conversation, in
ascending order, with OpenCode's live streaming overlays verbatim. There is no LRU, no saved position, no busy
or activity cache and no lock here, and nothing polls, renders or sends. The decoder returns parsed messages;
``_wire`` gives each one its own compact JSON text again for the exact lexeme and byte facts the rows display.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import pathlib
import re
import sys
from collections import Counter
from dataclasses import dataclass

import conversation_rows
import item_keys
from opencode_programs import SESSION_ID
from tool_diff import opencode_diff

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
from claude_headless.lexical import ReaderError, parse_record, preview_data  # noqa: E402
import opencode_records  # noqa: E402

REF = re.compile(r"[A-Za-z0-9_-]{1,256}\Z")
SAFE_INTEGER = 2**53 - 1
RESPONSE_LIMIT = 8 * 1024 * 1024
PAGE_ROWS = 100
PROVIDER_FIELDS = frozenset(("reasoningEncryptedContent", "providerState", "providerResultState", "providerContext"))
FLAGS = frozenset(("compaction", "agent-switched", "model-switched", "location-switched"))


def encoded(value):
    """Compact UTF-8 JSON; escape lone surrogates without changing stored strings."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8", "backslashreplace")


def text_bytes(text):
    """TextEncoder's UTF-8 count: each unpaired UTF-16 surrogate counts as U+FFFD."""
    return len(text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace").encode("utf-8"))


def raw_members(text):
    """Direct wire lexemes of validated JSON, with last-key semantics like JS rawMembers.

    The stdlib decoder finds spans without a preview parser's node/depth ceilings.
    Opaque payload duplicate keys and numeric spellings remain in each raw value.
    """
    text = text.strip()
    if not text or text[0] not in "[{":
        return {}
    decoder, i, index, fields = json.JSONDecoder(), 1, 0, {}
    while i < len(text):
        while text[i] in " \t\r\n":
            i += 1
        if text[i] in "}]":
            break
        key = index
        index += 1
        if text[0] == "{":
            key, i = decoder.raw_decode(text, i)
            while text[i] in " \t\r\n":
                i += 1
            i += 1
            while text[i] in " \t\r\n":
                i += 1
        _, end = decoder.raw_decode(text, i)
        fields[key] = text[i:end]
        i = end
        while i < len(text) and text[i] in " \t\r\n":
            i += 1
        if i == len(text) or text[i] != ",":
            break
        i += 1
    return fields


def stored_text(wire):
    return json.loads(wire) if wire.startswith('"') else wire


def _clean(value):
    """A display copy for re-serialization: a non-finite stored number reads null, as the archive's own JSON does."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items()}
    return value


def _wire(message):
    """One decoded message's own compact JSON text (the decoder returns the parsed value only)."""
    return json.dumps(_clean(message), ensure_ascii=False, separators=(",", ":"), allow_nan=False)


# @beacon[
#   id=opc-pane@snapshot_text,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Server port of packaged toolSnapshotText: retain raw lexemes and decoded strings including lone surrogates; count UTF-8 like TextEncoder; Node differential tests own parity.,
# ]
def snapshot_text(state_wire):
    """Keep JS snapshot text verbatim; TextEncoder counts a lone surrogate as 3 bytes."""
    state = json.loads(state_wire)
    state = state if isinstance(state, dict) else {}
    raw = raw_members(state_wire)
    has_input, has_content = "input" in state, "content" in state
    has_output, has_error = has_content or "output" in state, "error" in state
    input_text = stored_text(raw["input"]) if has_input else "(input not available)"
    output = "(output not available)"
    if has_content:
        if isinstance(state["content"], list):
            blocks = raw_members(raw["content"])
            output = "\n\n".join(
                block["text"] if isinstance(block, dict) and block.get("type") == "text" and
                isinstance(block.get("text"), str) else blocks[i]
                for i, block in enumerate(state["content"]))
        else:
            output = stored_text(raw["content"])
    elif has_output:
        output = stored_text(raw["output"])
    if has_error:
        output = "Error:\n" + stored_text(raw["error"]) + ("\n\nAvailable output:\n" + output if has_output else "")
    status = state.get("status") or "unknown"
    return {"input": input_text, "output": output, "status": status,
            "pending": status in ("streaming", "pending"), "hasInput": has_input,
            "hasOutput": has_output, "hasError": has_error,
            "inputBytes": text_bytes(input_text) if has_input else None,
            "outputBytes": text_bytes(output) if has_output or has_error else None}


def safe_ref(value):
    return isinstance(value, str) and REF.fullmatch(value) is not None


def row_ref(message_id, slot):
    value = message_id + "_" + slot
    # Hash bytes only, never an HTTP body: preserve distinct stored identifiers.
    return value if safe_ref(value) else "ocrow_" + hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()


def call_ref(session_id, message_id, index, part_id):
    return "occall_" + hashlib.sha256(encoded([1, session_id, message_id, index, part_id])).hexdigest()


def object_value(value):
    return value if isinstance(value, dict) else {}


def string_value(value):
    return value if isinstance(value, str) else None


def number(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def integer(value):
    return value if type(value) is int and 0 <= value <= SAFE_INTEGER else None


# @beacon[
#   id=opc-pane@step_completed,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The step-completion fact the engine's own message records: a stored finish reason or a completion stamp on time.completed. Display rows use it to mark a still-streaming step partial and a still-running row, from the record itself, never from a busy map or a clock.,
# ]
def step_completed(message):
    """The step's own recorded completion: a stored `finish` reason or a `time.completed` stamp."""
    times = object_value(message.get("time"))
    return bool(message.get("finish")) or number(times.get("completed")) is not None


def display_facts(value):
    """Exclude continuation envelopes, not operational tool input/output strings or keys."""
    if isinstance(value, list):
        return [display_facts(v) for v in value]
    if not isinstance(value, dict):
        return value
    return {k: (v if k == "state" and value.get("type") == "tool" else display_facts(v))
            for k, v in value.items() if k not in PROVIDER_FIELDS and
            not (k == "state" and value.get("type") in ("text", "reasoning"))}


def detail(value):
    return json.dumps(display_facts(value), ensure_ascii=False, indent=2, allow_nan=False)


def encrypted(value):
    if isinstance(value, dict):
        return bool(value.get("reasoningEncryptedContent")) or any(encrypted(v) for v in value.values())
    return isinstance(value, list) and any(encrypted(v) for v in value)


@dataclass
class Message:
    data: dict
    wire: str

    @classmethod
    def read(cls, wire):
        data = json.loads(wire)
        if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not data["id"]:
            raise ValueError("message id unavailable")
        return cls(data, wire)


def event(message, slot, kind, text="", *, part=None, **facts):
    mid = message["id"]
    times = object_value(message.get("time"))
    part_time = object_value(object_value(part).get("time"))
    stamp = number(part_time.get("created"))
    if stamp is None:
        stamp = number(times.get("created"))
    model = object_value(message.get("model"))
    ref = row_ref(mid, slot)
    return {"recordRef": ref, "uuid": ref, "seq": 0, "kind": kind, "scope": "main",
            "status": "stored", "text": text, "textBytes": text_bytes(text),
            "partial": False, "time": stamp / 1000 if stamp is not None else None,
            "thinking": [], "calls": [], "orphanResults": [], "toolResults": 0,
            "isMeta": kind not in ("user", "assistant"), "originKind": None,
            "model": string_value(model.get("id")), "effort": string_value(model.get("variant")),
            "agent": string_value(message.get("agent")), "receipt": None, **facts}


def call_status(state):
    """A tool part's state as the event rows' call status (shared with the phone's tool snapshot)."""
    status = string_value(state.get("status"))
    return {"streaming": "not-final-fragment", "running": "pending-or-missing",
            "completed": "stored", "error": "error"}.get(status, "unknown · " + str(status or "missing"))


def call_times(message, part, status):
    """A tool part's (time, resultTime) in seconds, shared by its row and its snapshot (display only: how long the
    call took): the part's creation, else its message's; its completion only once the call is over."""
    times = object_value(part.get("time"))
    started, ended = number(times.get("created")), number(times.get("completed"))
    if started is None:
        started = number(object_value(message.get("time")).get("created"))
    terminal = status in ("stored", "error") or step_completed(message)
    return (started / 1000 if started is not None else None,
            ended / 1000 if ended is not None and terminal else None)


def call_summary(session_id, message, part, index, state_wire):
    """One tool part's compact call facts, shared by the conversation row and the glance.

    `state_wire` is that part's exact stored state lexeme, so the preview and byte counts are the row's own."""
    state = object_value(part.get("state"))
    snapshot = snapshot_text(state_wire)
    status = call_status(state)
    child = object_value(state.get("metadata")).get("sessionID") if part.get("name") == "subagent" else None
    started, ended = call_times(message, part, status)
    return {"callRef": call_ref(session_id, message["id"], index, part["id"]), "block": index, "id": part["id"],
            "name": string_value(part.get("name")) or "unknown tool", "status": status,
            "previewData": input_preview(state_wire), "inputBytes": snapshot["inputBytes"],
            "outputBytes": snapshot["outputBytes"], "time": started, "resultTime": ended,
            "messageId": message["id"], "partIndex": index,
            "childSessionId": child if isinstance(child, str) and SESSION_ID.fullmatch(child) else None}


def input_preview(state_wire):
    raw = raw_members(state_wire).get("input")
    if raw is None:
        return preview_data("", None)
    try:
        text, root = parse_record(('{"input":' + raw + '}').encode("utf-8"))
        return preview_data(text, root.members()["input"])
    except (ValueError, UnicodeError, RecursionError):
        return {"schemaVersion": 1, "status": "unavailable", "reason": "input lexical preview limit"}


def text_partial(m):
    """The assistant text-part settlement fact shared by event rows and context admission."""
    return not (step_completed(m) or number(object_value(m.get("time")).get("streamed")) is not None)


def message_rows(session_id, source):
    m = source.data
    kind, mid = m.get("type"), m["id"]
    if kind == "assistant":
        content = m.get("content") if isinstance(m.get("content"), list) else []
        wire_parts = raw_members(raw_members(source.wire).get("content", "[]"))
        ids = Counter(p.get("id") for p in content if isinstance(p, dict) and isinstance(p.get("id"), str))
        rows = []
        for i, item in enumerate(content):
            p = object_value(item)
            typ = p.get("type")
            row = event(m, "p" + str(i), "assistant", part=p)
            if typ == "text":
                text = p.get("text") if isinstance(p.get("text"), str) else "OpenCode · text unavailable\n" + detail(p)
                row.update(text=text, textBytes=text_bytes(text),
                           partial=text_partial(m))
            elif typ == "reasoning":
                text = p.get("text") if isinstance(p.get("text"), str) else ""
                times = object_value(p.get("time"))
                streaming = number(times.get("completed")) is None if times else not step_completed(m)
                redacted = not text and not streaming and encrypted(p.get("state"))
                origin = "encrypted-reasoning" if redacted else "empty-reasoning" if not text else None
                row.update(partial=streaming, originKind=origin, thinking=[{
                    "blockIndex": i, "availability": "redacted" if redacted else "stored",
                    "streaming": streaming, "text": None if redacted else text,
                    "textBytes": None if redacted else text_bytes(text)}])
            elif typ == "tool" and isinstance(p.get("id"), str) and p["id"] and ids[p["id"]] == 1:
                state = object_value(p.get("state"))
                state_wire = raw_members(wire_parts[i]).get("state", "{}")
                row.update(partial=state.get("status") in ("streaming", "running"),
                           calls=[call_summary(session_id, m, p, i, state_wire)])
            else:
                label = "malformed tool · no unique part id" if typ == "tool" else "unknown part · " + str(typ or "unknown")
                text = "OpenCode · " + label + "\n" + detail(item)
                row.update(originKind=str(typ or "unknown"), text=text, textBytes=text_bytes(text), isMeta=True)
            rows.append(row)
        if not content:
            text = "Assistant empty step · no content recorded" if step_completed(m) else "Assistant step started · no content yet"
            rows.append(event(m, "p0", "assistant", text, originKind="assistant-empty", partial=not step_completed(m)))
        if "error" in m or "retry" in m:
            text = "OpenCode · assistant state\n" + detail({k: m[k] for k in ("error", "retry") if k in m})
            rows.append(event(m, "state", "task", "description: OpenCode · assistant state\n" + text,
                              originKind="assistant-state"))
        # ☆ keys: every text part of one message is that message's one star; a tool part is its own (prt_…).
        for row in rows:
            item_keys.stamp_row(row, item_keys.opencode_session(session_id), mid)
        return rows
    if kind == "idle":
        return [event(m, "m", "result", originKind="idle")]
    if kind in FLAGS:
        text = "description: OpenCode · " + kind + "\n" + detail({k: v for k, v in m.items() if k not in ("id", "type", "time")})
        return [event(m, "m", "task", text, originKind=kind)]
    if kind in ("user", "synthetic", "system", "skill"):
        text = m.get("text") if isinstance(m.get("text"), str) else ""
        extras = {k: v for k, v in m.items() if k not in ("id", "type", "time", "text") and k not in PROVIDER_FIELDS}
        if extras:
            text += ("\n\n" if text else "") + "OpenCode · recorded facts\n" + detail(extras)
        if kind != "user":
            text = "OpenCode · " + kind + "\n" + text
        row = event(m, "m", kind, text, originKind=None if kind == "user" else kind)
        if kind == "skill":
            skill_name = next((m.get(k) for k in ("name", "skill") if isinstance(m.get(k), str) and m.get(k)), "")
            row["wake"] = {"kind": "skill", "name": skill_name}
        elif kind in ("synthetic", "system"):
            meta = m.get("metadata") if isinstance(m.get("metadata"), dict) else {}
            source = meta.get("source")
            if source == "subagent":
                desc = m.get("description") if isinstance(m.get("description"), str) else meta.get("description")
                row["wake"] = {"kind": "subagent", "description": desc if isinstance(desc, str) else ""}
            elif source == "shell":
                cmd = m.get("description") if isinstance(m.get("description"), str) else meta.get("command")
                row["wake"] = {"kind": "shell", "command": cmd if isinstance(cmd, str) else ""}
            else:
                row["wake"] = {"kind": "notice"}
        return [item_keys.stamp_row(row, item_keys.opencode_session(session_id), mid)]
    if kind == "shell":
        lines = ["OpenCode · shell"]
        for key in ("command", "status", "exit"):
            if key in m:
                lines.append(key + ": " + (m[key] if isinstance(m[key], str) else detail(m[key])))
        output = m.get("output")
        body = output.get("output") if isinstance(output, dict) else output
        if "output" in m:
            lines.append("output:\n" + (body if isinstance(body, str) else detail(body)))
        extras = {k: v for k, v in m.items() if k not in ("id", "type", "time", "command", "status", "exit", "output")}
        if isinstance(output, dict):
            extras["output facts"] = {k: v for k, v in output.items() if k != "output"}
        if extras:
            lines.append(detail(extras))
        row = event(m, "m", "shell", "\n".join(lines), originKind="shell", partial=m.get("status") == "running")
        row["wake"] = {"kind": "shell", "command": m.get("command") if isinstance(m.get("command"), str) else ""}
        return [row]
    label = "unknown message · " + str(kind or "unknown")
    text = "OpenCode · " + label + "\n" + detail({k: v for k, v in m.items() if k not in ("id", "time", "type")})
    return [event(m, "m", string_value(kind) or "unknown", text, originKind=string_value(kind) or "unknown",
                  partial=False)]


# @beacon[
#   id=opc-pane@glance_call,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The glance's tool call (OpenCode): from a session's newest messages, newest first, the newest assistant step that made calls and its last call; the same name, status, preview data and times as that call's conversation row (message_rows). No derived open flag: the status is the record's own.,
# ]
def glance_call(session_id, sources):
    """The newest tool call of a session from its newest messages (newest first), or None."""
    for source in sources:
        if source.data.get("type") != "assistant":
            continue
        calls = [call for row in message_rows(session_id, source) for call in row["calls"]]
        if not calls:
            continue
        shown = calls[-1]
        return {key: shown[key] for key in ("name", "status", "previewData", "time", "resultTime")}
    return None


def receipt(steps, outcome):
    costs = [number(step.get("cost")) for step in steps if step.get("type") == "assistant" or
             step.get("type") == "compaction" and ("model" in step or "cost" in step or step.get("status") in ("completed", "failed"))]
    last = next((s for s in reversed(steps) if s.get("type") == "assistant"), {})
    tokens = object_value(last.get("tokens"))
    cache = object_value(tokens.get("cache"))
    return {"subtype": outcome if isinstance(outcome, str) and outcome else "unknown",
            "is_error": True if outcome == "failed" else False if outcome == "succeeded" else None,
            "total_cost_usd": sum(costs) if costs and all(c is not None for c in costs) else None,
            "usage": {"input_tokens": integer(tokens.get("input")), "output_tokens": integer(tokens.get("output")),
                      "reasoning_tokens": integer(tokens.get("reasoning")), "cache_read_input_tokens": integer(cache.get("read")),
                      "cache_creation_input_tokens": integer(cache.get("write"))}}


# @beacon[
#   id=opc-pane@build_rows,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Pure complete V2 message/part mapping: stable slots, visible unknowns and encrypted/empty blocks (thinking carries textBytes, null when redacted), exact tool snapshots, idle/legacy receipts and dense positions; message_rows stamps each settled user/assistant text row and each final-input tool call with its ☆ star key (item_keys), then every row gains conversation_rows' semantic facts (rowId, semanticKind, prose availability/hasProse) beside its legacy fields.,
# ]
def build_rows(session_id, messages):
    """Every message and assistant slot is represented; no glance/valuable-text filter."""
    rows, turn = [], []
    last_idle = max((i for i, s in enumerate(messages) if s.data.get("type") == "idle"), default=-1)
    for i, source in enumerate(messages):
        m = source.data
        mapped = message_rows(session_id, source)
        turn.append(m)
        if m.get("type") == "idle":
            mapped[0]["receipt"] = receipt(turn, m.get("outcome"))
            turn = []
        elif i > last_idle and m.get("type") == "assistant" and m.get("finish") == "stop" and step_completed(m):
            mapped.append(event(m, "r", "result", receipt=receipt(turn, "failed" if "error" in m else "succeeded"),
                                originKind="legacy-stop"))
            turn = []
        rows.extend(mapped)
    for seq, row in enumerate(rows):
        row["seq"] = seq
    for row in rows:
        row.update(conversation_rows.make_row_record(row))
    # An OpenCode ☆ ref is the ses_ id and the row's position alone, so the rows carry it as every page does.
    item_keys.stamp_refs({"events": rows}, "opencode", [session_id])
    return rows


@dataclass(frozen=True)
class Conversation:
    messages: list
    rows: list
    epoch: str


# @beacon[
#   id=opc-pane@OpenCodeConversation,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The App's OpenCode conversation projection: every page and every tool snapshot is one stateless opencode_records.read_conversation call (whole list in ascending order, no saved position, no LRU, no busy or activity cache, no lock); rows keep every message and part slot with their exact recorded tool snapshots, the page names its copy (live), and a changed conversation is a cursor's stale epoch, never a cache rebuild.,
# ]
class OpenCodeConversation:
    """Read one OpenCode conversation whole per request, projected onto the App's event rows."""

    def __init__(self, request=None, *, response_limit=RESPONSE_LIMIT):
        # `request` is opencode_records' own Transport shape ((path) -> (status, payload)); None is that module's
        # authenticated GET. This module never holds a second HTTP reader of its own.
        self.request = request
        self.response_limit = response_limit

    def _conversation(self, sid):
        """(messages, rows, epoch) from one whole read through the one OpenCode reader."""
        data = opencode_records.read_conversation(sid, request=self.request)
        messages = [Message(message, _wire(message)) for message in data["messages"]]
        rows = build_rows(sid, messages)
        witness = hashlib.sha256()
        for row in rows:
            witness.update(("\x00" + str(row.get("uuid")) + "\x00" + str(row.get("textBytes"))).encode("utf-8", "surrogatepass"))
        return Conversation(messages, rows, "oc_" + witness.hexdigest()[:16])

    def _cursor(self, sid, epoch, position):
        identity = hashlib.sha256(sid.encode("utf-8")).hexdigest()[:24]
        return base64.urlsafe_b64encode(encoded([1, identity, epoch, position])).decode("ascii").rstrip("=")

    def _decode(self, sid, cursor, epoch):
        try:
            if not safe_ref(cursor):
                raise ValueError()
            data = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
            if (not isinstance(data, list) or len(data) != 4 or type(data[0]) is not int or data[0] != 1 or
                    data[1] != hashlib.sha256(sid.encode("utf-8")).hexdigest()[:24] or data[2] != epoch or
                    not safe_ref(data[2]) or integer(data[3]) is None):
                raise ValueError()
            return data[3]
        except (ValueError, TypeError, UnicodeError):
            raise ReaderError(400, "schema", "invalid OpenCode cursor identity/schema") from None

    def _envelope(self, sid, conversation, events, boundary, delta):
        has_more = boundary < len(conversation.rows)
        used = len(encoded({"events": events}))
        if used > self.response_limit:
            raise ReaderError(413, "response-limit",
                              f"OpenCode response exceeds {self.response_limit} bytes; not cropped")
        return {"schemaVersion": 1, "backend": "opencode", "source": "opencode", "copy": "live",
                "sessionRef": sid, "scopeRef": "main", "fileEpoch": conversation.epoch,
                "events": events, "hasMore": has_more,
                "nextCursor": self._cursor(sid, conversation.epoch, boundary) if has_more else None,
                "deltaCursor": self._cursor(sid, conversation.epoch, boundary), "rowsAhead": len(conversation.rows) - boundary,
                "leafRef": None, "targetRef": None, "indexLimit": None, "branches": [], "traces": [],
                "summaryUpdates": [], "subagentActivity": [], "eventUpdates": [], "diagnostics": [],
                "status": "complete", "change": "append" if delta else "snapshot",
                # The session object has no public reader in the one OpenCode decoder yet (opencode_records.read_session).
                "sessionInfo": None}

    # @beacon[
    #   id=opc-pane@OpenCodeConversation.events,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=One whole opencode_records.read_conversation call per page: a first page returns the newest PAGE_ROWS rows, a cursor continues after its own position, the epoch witnesses the rows read, and the response bound substitutes one oversized row through conversation_rows.limit_row rather than cropping,
    # ]
    def events(self, *, id, fileEpoch=None, cursor=None, fromSeq=None):
        if not isinstance(id, str) or SESSION_ID.fullmatch(id) is None:
            raise ReaderError(400, "schema", "invalid OpenCode session id")
        if fileEpoch is not None and not safe_ref(fileEpoch) or cursor is not None and (fromSeq is not None or fileEpoch is None):
            raise ReaderError(400, "schema", "cursor requires epoch and excludes fromSeq")
        if fromSeq is not None and integer(fromSeq) is None:
            raise ReaderError(400, "schema", "fromSeq must be a nonnegative safe integer")
        conversation = self._conversation(id)
        if fileEpoch is not None and fileEpoch != conversation.epoch:
            raise ReaderError(409, "stale-epoch", "OpenCode conversation changed; resync by position")
        position = integer(fromSeq) if cursor is None else self._decode(id, cursor, conversation.epoch)
        rows = conversation.rows
        if position is None:
            start = len(rows)
            candidates = list(reversed(rows[max(0, start - PAGE_ROWS):start]))
        else:
            start = min(position, len(rows))
            candidates = rows[start:start + PAGE_ROWS]
        selected, used = [], 0
        for row in candidates:
            size = len(encoded(row)) + (1 if selected else 0)
            if used + size > self.response_limit - 64 * 1024:
                if not selected:
                    size = len(encoded(row))
                    row = conversation_rows.limit_row(row, body_bytes=size, limit_bytes=self.response_limit)
                    selected.append(row)
                    used += len(encoded(row))
                break
            selected.append(row)
            used += size
        if position is None:
            selected.reverse()
            boundary = len(rows)
        else:
            boundary = start + len(selected)
        return self._envelope(id, conversation, selected, boundary, delta=False)

    # @beacon[
    #   id=opc-pane@OpenCodeConversation.witness,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=The tool call's server-owned association facts, refused by name (503 unknown_coverage) until the one OpenCode reader exposes the session object (opencode_records.read_session): this module keeps no second HTTP reader to supply OpenCode's session creation/directory facts.,
    # ]
    def witness(self, *, id, messageId, partIndex, callRef, fileEpoch):
        """The tool call's server-owned association facts.

        Refused by name: the association carries OpenCode's own session facts (session `time.created`, the session's
        `location.directory`), and the one OpenCode reader (`scripts/opencode_records.py`) exposes no session-object
        reader yet; this module keeps no second HTTP reader to make up for it.
        """
        raise ReaderError(503, "unknown_coverage",
                          "OpenCode session facts have no public reader; opencode_records.read_session is required")

    # @beacon[
    #   id=opc-pane@OpenCodeConversation.snapshot,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=The phone's direct read of one OpenCode tool body (GET /api/opencode/tool-record) from one whole fresh conversation read: revalidates the call's own message/part/unique-id witness then returns its exact snapshot_text with recorded diff evidence and unchanged byte counts/status/times; never a cache or the inspector mailbox.,
    # ]
    def snapshot(self, *, id, callRef, fileEpoch):
        if not isinstance(id, str) or SESSION_ID.fullmatch(id) is None:
            raise ReaderError(400, "schema", "invalid OpenCode session id")
        if not safe_ref(callRef) or not safe_ref(fileEpoch):
            raise ReaderError(400, "schema", "invalid OpenCode call identity")
        conversation = self._conversation(id)
        if fileEpoch != conversation.epoch:
            raise ReaderError(409, "stale-epoch", "OpenCode conversation changed; read it again")
        call = next((c for row in conversation.rows for c in row["calls"] if c["callRef"] == callRef), None)
        source = call and next((s for s in conversation.messages if s.data["id"] == call["messageId"]), None)
        if source is None:
            raise ReaderError(404, "missing", "OpenCode call missing from this conversation")
        m, i = source.data, call["partIndex"]
        content = m.get("content") if isinstance(m.get("content"), list) else []
        p = object_value(content[i]) if i < len(content) else {}
        pid = p.get("id")
        if (m.get("type") != "assistant" or p.get("type") != "tool" or not isinstance(pid, str) or not pid or
                sum(isinstance(v, dict) and v.get("id") == pid for v in content) != 1 or call_ref(id, m["id"], i, pid) != callRef):
            raise ReaderError(404, "missing", "OpenCode call identity missing or mismatched")
        state_wire = raw_members(raw_members(raw_members(source.wire).get("content", "[]"))[i]).get("state", "{}")
        snap = snapshot_text(state_wire)
        if (snap["inputBytes"] or 0) + (snap["outputBytes"] or 0) > self.response_limit:
            raise ReaderError(413, "body-limit", f"OpenCode tool snapshot exceeds {self.response_limit} bytes; not cropped")
        state = object_value(p.get("state"))
        status, stored = call_status(state), snap["hasOutput"] or snap["hasError"]
        started, ended = call_times(m, p, status)
        terminal = status in ("stored", "error") or step_completed(m)
        return {"schemaVersion": 1, "backend": "opencode", "source": "opencode", "copy": "live", "sessionRef": id,
                "diff": opencode_diff(p.get("name"), state),
                "callRef": callRef, "fileEpoch": conversation.epoch, "toolName": string_value(p.get("name")) or "unknown tool",
                "input": snap["input"] if snap["hasInput"] else None, "output": snap["output"] if stored else None,
                "inputBytes": snap["inputBytes"], "outputBytes": snap["outputBytes"], "status": status,
                "inputAvailability": "stored" if snap["hasInput"] else "missing",
                "outputAvailability": "stored" if stored else status, "caption": "stored", "artifactRef": None,
                "provenance": "opencode-v2", "inputFinal": state.get("status") != "streaming", "live": True,
                "terminal": terminal, "time": started, "resultTime": ended}
