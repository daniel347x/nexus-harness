"""Invocation identity and recovery shared by the two script-side Workflowy clients.

No transport, SDK or daemon imports: both adapters supply initialize/reopen/send.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import errno
import json
import time
import uuid

META_KEY = "workflowy-nexus/invocation"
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


def mint_invocation_id():
    return f"nxi1-{uuid.uuid4()}"


def arguments(verb, params, invocation_id=None, intent="invoke"):
    """Copy, never mutate a caller's semantic arguments; preserve string params."""
    copied = deepcopy(params) if params is not None else {}
    if invocation_id:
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
    return "\n".join(c["text"] for c in obj.get("content", []) if c.get("type") == "text")


def tool_error(result):
    obj = as_dict(result)
    payload = obj.get("structuredContent")
    if not isinstance(payload, dict):
        try:
            payload = json.loads(result_text(obj))
        except (ValueError, TypeError):
            return {}
    error = payload.get("error") if isinstance(payload, dict) else None
    return error if isinstance(error, dict) else {}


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


def not_sent(exc):
    """Only evidence about THIS request, never a stale recovery's original send."""
    leaves = _leaves(exc)
    return all(_not_sent_one(item) for item in leaves)


def _not_sent_one(exc):
    if isinstance(exc, TransportFailure):
        return exc.not_sent
    if isinstance(exc, ConnectionRefusedError) or getattr(exc, "errno", None) == errno.ECONNREFUSED:
        return True
    # Both httpx and the SDK's httpx2 expose connect-only failures this way.
    if type(exc).__name__ in {"ConnectError", "ConnectTimeout", "PoolTimeout"}:
        return True
    error = as_dict(getattr(exc, "error", None))
    # SDKs can preserve the server's JSON-RPC rejection instead of synthesizing
    # "Session terminated" from HTTP 404. Require the invalid-request envelope,
    # not an application/tool error or an exception merely quoting these words.
    message = error.get("message")
    return (error.get("code") == -32600 and isinstance(message, str)
            and message.lower() in {"session terminated", "session not found"})


def transport_loss(exc):
    for item in _leaves(exc):
        status = getattr(getattr(item, "response", None), "status_code", None)
        if (status is not None and 400 <= status < 500) or isinstance(item, ReplyTooLarge):
            continue  # authentication/endpoint errors and unreadable replies are final, not reconnect loops
        if isinstance(item, (TransportFailure, OSError, EOFError, TimeoutError)):
            return True
        if type(item).__module__.split(".")[0] in {"httpx", "httpx2", "httpcore", "httpcore2", "anyio"}:
            return True
        text = str(item).lower()
        if any(s in text for s in ("session terminated", "session task", "connection closed",
                                   "closed resource", "sse stream ended", "failed to parse json response",
                                   "server returned an error response", "timed out", "session is not running", "client is not connected")):
            return True
    return False


def _stream_ended(exc):
    return any("sse stream ended" in str(item).lower() for item in _leaves(exc))


# @beacon[
#   id=workflowy-invocation@connect_with_retry,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Retry adapter initialization with inherited absolute observer checks and clamped recovery sleeps; default unbounded and existing in-flight socket/framing ownership unchanged.,
# ]
async def connect_with_retry(open_once):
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
            # socket budgets; these waits add no execution deadline or refusal.
            await _recovery_sleep(delay)
            delay = min(delay * 2, 30)


# @beacon[
#   id=workflowy-invocation@call_with_recovery,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Both adapters keep one key and sticky recovery across structured session rejections and lost replies; wrapped typed outcomes retain precedence; observer checks bound only added recovery never in-flight work. A reply too large for the SDK clients is final (ReplyTooLarge): at once when the adapter says so, else after STREAM_ENDED_LIMIT stream-ended losses in a row.,
# ]
async def call_with_recovery(client, family, verb, params=None, *, invocation_id=None):
    """One key across session rejection/loss; bound added recovery, never framing.

    A rejection describes only its current attempt; it cannot clear an earlier
    possible send or turn sticky recover intent back into invoke. A reply too
    large to read raises ReplyTooLarge instead of reconnecting forever.
    """
    key = invocation_id or mint_invocation_id()
    params = deepcopy(params)  # bind the invocation before any await or caller mutation
    client.last_invocation_id = key
    client.last_result = None
    intent, delay, ended = "invoke", 1, 0
    read_safe = verb in READ_SAFE.get(family, set())
    while True:
        check_observation_budget()
        await client._wait_connected()
        check_observation_budget()
        generation = client._session_generation
        keyed = client._invocation_capable
        if intent == "recover" and not keyed and not read_safe:
            raise OutcomeUnknown(key, "The reply was lost and this daemon cannot recover invocation receipts; read back before retry.")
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
                await _recovery_sleep(delay)
                delay = min(delay * 2, 30)
                check_observation_budget()
                await client._reopen(generation)
                continue
            else:
                raise
        error = tool_error(result)
        if error.get("code") in {"upstream_outcome_unknown", "invocation_key_conflict"}:
            client.last_result = result
            return result
        if keyed and error.get("code") == "forbidden_parameter" and "_nexus" in json.dumps(error):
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
        client.last_result = result
        return result
