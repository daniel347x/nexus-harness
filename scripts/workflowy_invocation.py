"""Invocation identity and recovery shared by the two script-side Workflowy clients.

No transport, SDK or daemon imports: both adapters supply initialize/reopen/send.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import errno
import hashlib
import json
import re
import time
import uuid

META_KEY = "workflowy-nexus/invocation"
# Exact daemon rule (workflowy_mcp/invocations.py:30,139): lowercase canonical nxi1-UUIDv4 with RFC 4122 variant.
INVOCATION_ID_RE = re.compile(r"nxi1-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
_ID_RE = INVOCATION_ID_RE
REPLY_TOO_LARGE = "reply_too_large"  # data.code of the SDK adapter's over-limit reply error
# The SDK clients report a reply past their SSE event limit as "SSE stream ended without a response", a lost
# reply to them. A call that loses its reply this way this many times in a row stops instead of retrying forever.
STREAM_ENDED_LIMIT = 3

# Used ONLY when an old daemon cannot retain answers. These individual operations
# are read-safe; unknown verbs are not assumed safe from their family name.
READ_SAFE = {
    "node": {"read", "search", "scry", "export", "ancestors", "resolve", "describe"},
    "anchor": {"dock.list", "dock.peek", "dock.render", "dock.get_description", "point.read",
               "point.resolve", "search", "describe"},
    "beacon": {"snippet", "resolve", "check", "describe"},
    "glimpse": {"run", "estate", "describe"},
    "lightning_rod": {"gather", "render_tags", "render_search", "render_symbols", "render_nodes", "describe"},
    "slice_group": {"list", "get", "render", "sift", "merge.render", "purge.preview", "describe"},
    "system": {"ping", "broker.status", "config.get", "job.status", "archives.list", "describe"},
    "tag": {"purge.preview", "describe"},
}


def as_dict(value):
    if isinstance(value, dict):
        return value
    dump = getattr(value, "model_dump", None)
    return dump(by_alias=True, exclude_none=True) if dump else {}


def capable(initialize_result):
    meta = as_dict(initialize_result).get("_meta")
    advertisement = meta.get(META_KEY) if isinstance(meta, dict) else None
    return isinstance(advertisement, dict) and advertisement.get("protocol") == 1


# @beacon[
#   id=workflowy-invocation@validate_invocation_id,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Validate a canonical nxi1-UUIDv4 invocation_id against the NEXUS daemon's exact pattern and UUID.version == 4 check; raises ValueError before anything hits the wire.,
# ]
def validate_invocation_id(invocation_id: str) -> str:
    """Return canonical ``nxi1-UUIDv4`` unchanged, or raise ValueError before anything hits the wire."""
    if (not isinstance(invocation_id, str)
            or not INVOCATION_ID_RE.fullmatch(invocation_id)
            or uuid.UUID(invocation_id[5:]).version != 4):
        raise ValueError(
            f"invalid Workflowy invocation_id {invocation_id!r}: "
            "expected a canonical nxi1-UUIDv4 (RFC 4122 version 4, variant 8/9/a/b)"
        )
    return invocation_id


def mint_invocation_id() -> str:
    """Mint a fresh random canonical nxi1-UUIDv4 for one new logical Workflowy invocation."""
    return f"nxi1-{uuid.uuid4()}"


# @beacon[
#   id=workflowy-invocation@derive_invocation_id,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Derive a deterministic, process-stable canonical nxi1-UUIDv4 from non-empty string key parts via SHA-256 with RFC 4122 version-4 and variant nibbles stamped and validated.,
# ]
def derive_invocation_id(key: str, *parts: str) -> str:
    """Derive a stable canonical ``nxi1-UUIDv4`` from ``key`` and any extra ``parts``.

    Hashes the JSON-encoded tuple with SHA-256, takes 16 bytes, stamps RFC 4122 version 4 and
    variant bits (8/9/a/b), formats lowercase canonical UUID text, and validates before returning.
    """
    tokens = (key, *parts)
    if not all(isinstance(part, str) and part for part in tokens):
        raise ValueError("derive_invocation_id requires non-empty string key parts")
    digest = bytearray(
        hashlib.sha256(json.dumps(tokens, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).digest()[:16]
    )
    digest[6] = (digest[6] & 0x0F) | 0x40
    digest[8] = (digest[8] & 0x3F) | 0x80
    return validate_invocation_id(f"nxi1-{uuid.UUID(bytes=bytes(digest))}")


def arguments(verb, params, invocation_id=None, intent="invoke"):
    """Copy, never mutate a caller's semantic arguments; preserve string params; validate invocation_id."""
    copied = deepcopy(params) if params is not None else {}
    if invocation_id is not None:
        validate_invocation_id(invocation_id)
        carrier = {"protocol": 1, "invocation_id": invocation_id, "intent": intent}
        if isinstance(copied, str):
            obj = json.loads(copied)
            end = copied.rfind("}")
            # Splice only the new member: do not round-trip the other values
            # (notably high-precision numbers) through Python's JSON encoder.
            copied = copied[:end] + ("," if obj else "") + '"_nexus":' + json.dumps(carrier) + copied[end:]
        else:
            copied["_nexus"] = carrier
    return {"verb": verb, "params": copied}


def result_text(result):
    obj = as_dict(result)
    structured = obj.get("structuredContent")
    if isinstance(structured, (dict, list)):
        return json.dumps(structured)
    content = obj.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(c["text"] for c in content if isinstance(c, dict) and c.get("type") == "text"
                     and isinstance(c.get("text"), str))


class WorkflowyToolError(RuntimeError):
    """A Workflowy tool failure raised by a wrapper, preserving the structured NEXUS error."""

    def __init__(self, message, *, error=None):
        super().__init__(message)
        self.error = error if isinstance(error, dict) else {}
        code = self.error.get("code")
        self.code = code if isinstance(code, str) and code else ("operation_failed" if self.error else None)


class WorkflowyErrorText(str):
    """A string error summary that still carries the decoded NEXUS error dict."""

    def __new__(cls, text, *, error=None):
        obj = super().__new__(cls, text)
        obj.error = error if isinstance(error, dict) else {}
        return obj


def _extract_error_dict(payload):
    """Extract a structured error dict from an already-decoded NEXUS/MCP envelope dict."""
    if not isinstance(payload, dict) or payload.get("success") is True:
        return {}
    error = payload.get("error")
    if isinstance(error, dict):
        data = error.get("data")
        if isinstance(data, dict) and isinstance(data.get("code"), str) and data["code"]:
            return data
        return error
    if payload.get("success") is False:
        return {"code": "operation_failed", "message": str(error or "")}
    return {}


def _unwrap_error_object(raw):
    """Normalize an already-isolated error attribute (e.g. exc.error or JSON-RPC error)."""
    if not isinstance(raw, dict):
        return {}
    if isinstance(raw.get("error"), dict):
        return _extract_error_dict(raw)
    data = raw.get("data")
    if isinstance(data, dict) and isinstance(data.get("code"), str) and data["code"]:
        return data
    return raw


# @beacon[
#   id=workflowy-invocation@tool_error,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The one NEXUS error reader across MCP results, decoded envelopes, JSON error strings and wrapper exceptions: reads structuredContent, error attributes and cause chains first, decodes whole JSON only when needed, never searches rendered prose.,
# ]
def tool_error(result, *, _seen=None):
    """Extract the structured NEXUS error dict from an MCP result, envelope, JSON reply or exception."""
    if result is None:
        return {}
    if isinstance(result, WorkflowyErrorText):
        if result.error:
            return _unwrap_error_object(result.error)
        result = str(result)
    if isinstance(result, BaseException):
        seen = set() if _seen is None else _seen
        if id(result) in seen:
            return {}
        seen.add(id(result))
        err = _unwrap_error_object(as_dict(getattr(result, "error", None)))
        if err:
            return err
        reply = getattr(result, "reply", None)
        if reply is not None:
            err = tool_error(reply, _seen=seen)
            if err:
                return err
        code = getattr(result, "code", None)
        if isinstance(code, str) and code:
            return {"code": code, "message": str(result)}
        nested = getattr(result, "exceptions", None)
        if nested:
            for item in nested:
                err = tool_error(item, _seen=seen)
                if err:
                    return err
        if result.__cause__ is not None:
            return tool_error(result.__cause__, _seen=seen)
        return {}
    if isinstance(result, str):
        text = result.strip()
        if not text.startswith("{"):
            return {}
        try:
            payload = json.loads(text)
        except (ValueError, TypeError):
            return {}
        return _extract_error_dict(payload)
    obj = as_dict(result)
    if not obj:
        return {}
    structured = obj.get("structuredContent")
    if isinstance(structured, dict):
        if set(structured) == {"result"} and isinstance(structured["result"], dict):
            structured = structured["result"]
        return _extract_error_dict(structured)
    if "success" in obj or "error" in obj:
        return _extract_error_dict(obj)
    if isinstance(obj.get("content"), (list, str)):
        try:
            payload = json.loads(result_text(obj))
        except (ValueError, TypeError):
            return {}
        return _extract_error_dict(payload)
    return {}


def tool_error_code(result):
    """Typed NEXUS error code via tool_error; generic structured errors return 'operation_failed', non-errors None."""
    error = tool_error(result)
    if not error:
        return None
    code = error.get("code")
    return code if isinstance(code, str) and code else "operation_failed"


def forbidden_parameters(result):
    """Rejected parameter names from a typed forbidden_parameter error's extra.parameters (never prose)."""
    error = tool_error(result)
    if not error and isinstance(result, dict) and result.get("code") == "forbidden_parameter":
        error = result
    if error.get("code") != "forbidden_parameter":
        return []
    extra = error.get("extra")
    params = extra.get("parameters") if isinstance(extra, dict) else None
    if not isinstance(params, list):
        return []
    return [name for name in params if isinstance(name, str)]


def error_result(error):
    payload = {"success": False, "error": error}
    return {"isError": True, "structuredContent": payload,
            "content": [{"type": "text", "text": json.dumps(payload)}]}


class TransportFailure(RuntimeError):
    def __init__(self, message, *, not_sent=False):
        super().__init__(message)
        self.not_sent = not_sent


class RPCFailure(RuntimeError):
    def __init__(self, error):
        super().__init__(f"Workflowy MCP: {json.dumps(error)}")
        self.error = error


class OutcomeUnknown(RuntimeError):
    def __init__(self, invocation_id, message):
        self.error = {"code": "upstream_outcome_unknown", "message": message,
                      "retryable": False, "outcome": "unknown", "invocation_id": invocation_id,
                      "recovery": "read_back_before_retry"}
        super().__init__(json.dumps({"success": False, "error": self.error}))


class ReplyTooLarge(RuntimeError):
    """A reply the SDK clients cannot read: final, never a lost reply to retry."""
    def __init__(self, message):
        self.error = {"code": REPLY_TOO_LARGE, "message": message, "retryable": False}
        super().__init__(message)


def reply_too_large_message(limit):
    return (f"Workflowy reply exceeded the {limit / 1048576:g} MiB SSE event limit; "
            "use the stdlib client (oc_common.WorkflowyHTTP) or a smaller read")


class ObservationBudgetExpired(Exception):
    """The observer may add no recovery work; this says nothing about execution."""


class ObservationBudget:
    """One absolute monotonic deadline, never a timeout on an in-flight request."""

    def __init__(self, deadline, *, clock=None):
        self.deadline = deadline
        self.clock = clock or time.monotonic

    def remaining(self):
        return max(0.0, self.deadline - self.clock())

    def check(self):
        if self.remaining() <= 0:
            raise ObservationBudgetExpired("observer recovery budget expired")

    async def sleep(self, delay, *, sleep=None):
        self.check()
        await (sleep or asyncio.sleep)(min(delay, self.remaining()))
        self.check()


_observation_budget = ContextVar("workflowy_observation_budget", default=None)


# @beacon[
#   id=workflowy-invocation@observer_recovery_budget,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Scope one absolute observer recovery deadline across both adapters and nested reconnects; None explicitly leaves semantic launch/recovery unbounded; always restore the caller context.,
# ]
@contextmanager
def observer_recovery_budget(budget):
    """Carry an observer's budget unchanged; None suspends it for semantic work."""
    token = _observation_budget.set(budget)
    try:
        yield budget
    finally:
        _observation_budget.reset(token)


def current_observation_budget():
    return _observation_budget.get()


def check_observation_budget():
    budget = current_observation_budget()
    if budget is not None:
        budget.check()


async def _recovery_sleep(delay):
    budget = current_observation_budget()
    if budget is None:
        await asyncio.sleep(delay)
    else:
        await budget.sleep(delay)


def _leaves(exc):
    """Unwrap task groups/causes, but keep an adapter's current-request evidence."""
    nested = getattr(exc, "exceptions", None)
    if nested:
        return [leaf for item in nested for leaf in _leaves(item)]
    if isinstance(exc, (TransportFailure, RPCFailure, ReplyTooLarge)) or as_dict(getattr(exc, "error", None)):
        return [exc]  # an adapter's classification outranks the parser/socket cause
    if exc.__cause__ is not None:
        return _leaves(exc.__cause__)
    return [exc]


# @beacon[
#   id=workflowy-invocation@not_sent,
#   slice_labels=opc-workflowy-recovery,
#   kind=ast,
#   comment=One request-specific reader accepts direct connect and session rejection evidence plus the exact upstream_not_sent RPC contract; every preserved leaf must qualify.,
# ]
def not_sent(exc):
    """Only evidence about THIS request, never a stale recovery's original send."""
    leaves = _leaves(exc)
    return all(_not_sent_one(item) for item in leaves)


_SDK_INVALID_REQUEST = -32600
_SDK_CONNECTION_CLOSED = -32000


def _sdk_session_terminated(error: dict) -> bool:
    """One reader for the MCP SDK's session-terminated rejection: typed data.code first, else text-only ErrorData.

    mcp.client.streamable_http synthesizes ErrorData(code=-32600, message='Session terminated') with no data field.
    """
    data = error.get("data")
    if isinstance(data, dict) and data.get("code") in {"session_terminated", "session_not_found"}:
        return True
    message = error.get("message")
    return (error.get("code") == _SDK_INVALID_REQUEST and isinstance(message, str)
            and message.lower() in {"session terminated", "session not found"})


def _sdk_stream_ended_item(item) -> bool:
    """One reader for the MCP SDK's abandoned SSE stream error: typed data.code first, else text-only ErrorData.

    mcp.client.streamable_http reuses CONNECTION_CLOSED (-32000) for both daemon-restart 'Connection closed'
    and 'SSE stream ended ...', with no data field distinguishing them.
    """
    error = as_dict(getattr(item, "error", None))
    data = error.get("data")
    if isinstance(data, dict) and data.get("code") == "sse_stream_ended":
        return True
    message = error.get("message")
    if error.get("code") == _SDK_CONNECTION_CLOSED and isinstance(message, str):
        return "sse stream ended" in message.lower()
    return "sse stream ended" in str(item).lower()


def _not_sent_one(exc):
    if isinstance(exc, TransportFailure):
        return exc.not_sent
    if isinstance(exc, ConnectionRefusedError) or getattr(exc, "errno", None) == errno.ECONNREFUSED:
        return True
    # Both httpx and the SDK's httpx2 expose connect-only failures this way.
    if type(exc).__name__ in {"ConnectError", "ConnectTimeout", "PoolTimeout"}:
        return True
    error = as_dict(getattr(exc, "error", None))
    data = error.get("data")
    if (error.get("code") == -32603 and isinstance(data, dict)
            and data.get("code") == "upstream_not_sent"
            and data.get("outcome") == "not_sent" and data.get("retryable") is True):
        return True
    # SDKs can preserve the server's JSON-RPC rejection instead of synthesizing
    # "Session terminated" from HTTP 404. Require the invalid-request envelope,
    # not an application/tool error or an exception merely quoting these words.
    return _sdk_session_terminated(error)


def transport_loss(exc):
    for item in _leaves(exc):
        status = getattr(getattr(item, "response", None), "status_code", None)
        if (status is not None and 400 <= status < 500) or isinstance(item, ReplyTooLarge):
            continue  # authentication/endpoint errors and unreadable replies are final, not reconnect loops
        if isinstance(item, (TransportFailure, OSError, EOFError, TimeoutError)):
            return True
        if type(item).__module__.split(".")[0] in {"httpx", "httpx2", "httpcore", "httpcore2", "anyio"}:
            return True
        if _sdk_session_terminated(as_dict(getattr(item, "error", None))) or _sdk_stream_ended_item(item):
            return True
        text = str(item).lower()
        if any(s in text for s in ("session terminated", "session task", "connection closed",
                                   "closed resource", "failed to parse json response",
                                   "server returned an error response", "timed out", "session is not running", "client is not connected")):
            return True
    return False


def _stream_ended(exc):
    return any(_sdk_stream_ended_item(item) for item in _leaves(exc))


def _report_lost_reply(client, family, verb, params, attempt, sent_at, exc):
    """Tell the client's optional ``on_lost_reply`` observer that this call's reply was lost and will be re-sent:
    {call, handle, attempt (the send that was lost, 1-based), sentAt, lostAt, error}. Visibility only: returns None
    when recorded (or no observer is set), or ``'lost_reply_unrecorded: <error>'`` when the observer raises."""
    observer = getattr(client, "on_lost_reply", None)
    if not callable(observer):
        return None
    handle = next((params[key] for key in ("root_handle", "node_handle", "dock_handle", "parent_handle")
                   if isinstance(params, dict) and isinstance(params.get(key), str)), None)
    try:
        observer({"call": f"{family} {verb}", "handle": handle, "attempt": attempt, "sentAt": sent_at,
                  "lostAt": time.time(), "error": str(exc)[:300]})
    except Exception as err:  # noqa: BLE001 — return observer failure in the call's result instead of swallowing
        return f"lost_reply_unrecorded: {type(err).__name__}: {err}"
    return None


# @beacon[
#   id=workflowy-invocation@connect_with_retry,
#   slice_labels=opc-basic,opc-workflowy-recovery,
#   kind=ast,
#   comment=Retry adapter initialization with inherited absolute observer checks and recovery sleeps; unbounded by default with no keeper-pass deadline.,
# ]
async def connect_with_retry(open_once, *, client=None):
    """Retry initialization within the inherited observer budget, unbounded otherwise."""
    delay = 1
    while True:
        check_observation_budget()
        try:
            return await open_once()
        except ObservationBudgetExpired:
            raise
        except Exception as exc:
            if not (not_sent(exc) or transport_loss(exc)):
                raise
            # Initialize carries no semantic work. Keep the adapters' existing
            # socket ownership; these waits add no execution deadline or refusal.
            await _recovery_sleep(delay)
            delay = min(delay * 2, 30)


# @beacon[
#   id=workflowy-invocation@call_with_recovery,
#   slice_labels=opc-basic,opc-workflowy-recovery,
#   kind=ast,
#   comment=Both adapters keep one validated canonical nxi1-UUIDv4 key (caller-supplied keys fail before the wire via validate_invocation_id) and sticky recovery across structured session rejections and lost replies; exact RPC not-sent evidence uses the same existing reopen branch and cannot reset earlier recover intent. Wrapped typed outcomes retain precedence; observer checks bound only added recovery never in-flight work. A reply too large for the SDK clients is final (ReplyTooLarge): at once when the adapter says so, else after STREAM_ENDED_LIMIT stream-ended losses in a row. Each lost reply about to be re-sent is reported to the client's optional on_lost_reply observer, surfacing any observer error as lost_reply_unrecorded in the call's result.,
# ]
async def call_with_recovery(client, family, verb, params=None, *, invocation_id=None):
    """One key across session rejection/loss; bound added recovery, never framing.

    A rejection describes only its current attempt; it cannot clear an earlier
    possible send or turn sticky recover intent back into invoke. A reply too
    large to read raises ReplyTooLarge instead of reconnecting forever. A lost
    reply that will be re-sent is reported to the client's ``on_lost_reply``
    observer, if it has one (_report_lost_reply), and any observer error is
    returned in the call's result as ``lost_reply_unrecorded: <error>``.
    """
    key = validate_invocation_id(invocation_id) if invocation_id is not None else mint_invocation_id()
    params = deepcopy(params)  # bind the invocation before any await or caller mutation
    client.last_invocation_id = key
    client.last_result = None
    intent, delay, ended, attempts, sent_at = "invoke", 1, 0, 0, None
    read_safe = verb in READ_SAFE.get(family, set())
    lost_reply_warnings: list[str] = []

    def _finalize(result):
        if lost_reply_warnings and isinstance(result, dict):
            result = dict(result)
            result["lost_reply_unrecorded"] = (
                lost_reply_warnings[0] if len(lost_reply_warnings) == 1 else "; ".join(lost_reply_warnings)
            )
        client.last_result = result
        return result

    while True:
        check_observation_budget()
        await client._wait_connected()
        check_observation_budget()
        generation = client._session_generation
        keyed = client._invocation_capable
        if intent == "recover" and not keyed and not read_safe:
            raise OutcomeUnknown(key, "The reply was lost and this daemon cannot recover invocation receipts; read back before retry.")
        attempts, sent_at = attempts + 1, time.time()
        try:
            result = as_dict(await client._send_tool(family, arguments(verb, params, key if keyed else None, intent)))
        except ObservationBudgetExpired:
            raise
        except Exception as exc:
            # Resource/prompt-style errors can also arrive from an MCP peer.
            leaves = _leaves(exc)
            rpc_error = as_dict(getattr(leaves[0], "error", None)) if len(leaves) == 1 else {}
            data = rpc_error.get("data")
            if isinstance(data, dict) and data.get("code") == REPLY_TOO_LARGE:
                raise ReplyTooLarge(rpc_error.get("message") or str(exc)) from exc
            if isinstance(data, dict) and data.get("code") in {"restarting", "upstream_outcome_unknown", "invocation_key_conflict"}:
                result = error_result(data)
            elif not_sent(exc) or transport_loss(exc):
                ended = ended + 1 if _stream_ended(exc) else 0
                if ended >= STREAM_ENDED_LIMIT:
                    raise ReplyTooLarge(
                        f"Workflowy reply lost {ended} times in a row ({exc}): most likely it exceeded the SDK "
                        "clients' SSE event limit; use the stdlib client (oc_common.WorkflowyHTTP) or a smaller read"
                        + ("" if read_safe else ". The call's outcome is unknown: read back before retry")) from exc
                if not not_sent(exc):
                    if keyed:
                        intent = "recover"
                    elif not read_safe:
                        raise OutcomeUnknown(key, f"Workflowy reply lost ({exc}); read back before retry, not blindly resend.") from exc
                    unrecorded = _report_lost_reply(client, family, verb, params, attempts, sent_at, exc)
                    if unrecorded is not None:
                        lost_reply_warnings.append(unrecorded)
                await _recovery_sleep(delay)
                delay = min(delay * 2, 30)
                check_observation_budget()
                await client._reopen(generation)
                continue
            else:
                raise
        error = tool_error(result)
        if error.get("code") in {"upstream_outcome_unknown", "invocation_key_conflict"}:
            return _finalize(result)
        if keyed and "_nexus" in forbidden_parameters(result):
            client._invocation_capable = False
            # A refusal of a recovery says nothing about the original execution.
            if intent == "recover" and not read_safe:
                raise OutcomeUnknown(key, "This daemon refuses receipt recovery; the original call remains unknown. Read back before retry.")
            continue
        if error.get("outcome") == "not_sent" and error.get("retryable") is True:
            await _recovery_sleep(float(error.get("retry_after") or delay))
            check_observation_budget()
            await client._reopen(generation)
            continue
        return _finalize(result)
