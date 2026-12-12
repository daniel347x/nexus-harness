"""Ordinary seat adapter for Antigravity workers and Conductors in the existing local host.

The host owns native execution, readiness, receipts, delivery, fork/resume/load
and phase. This module only calls the locked additive ABI and formats it; it
never parses native history, composes doctrine, starts a service, retries a
possible Send or supervises a process.
"""
from __future__ import annotations

import argparse
import json
import re
import time
import uuid
from typing import Callable

import oc_backend
from oc_backend import SeatError, EXIT_ERROR, EXIT_RUNNING, EXIT_ATTENTION, EXIT_UNKNOWN, EXIT_NO_HOST
from seat_turn import LIVE_PHASES, PHASES, TurnEnd
import session_ids  # the one runtime-session codec

HINT = "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_seat.sh"
# The host's "stored card not yet published" reasons on a phase unknown ([ap:NQ6Z23] §5.7): not a verdict.
CARD_NOT_PUBLISHED = frozenset({"card_pending", "card_stale"})


def connect(socket_path=None, *, wait: bool = True):
    """Use the existing host transport; capability, not a binary version, selects this ABI."""
    host = oc_backend.connect(socket_path, require_seats=False, wait=wait)
    if not supported(host):
        raise SeatError("❌ the running host does not expose the fresh Antigravity worker interface. "
                        "Nothing started; the integration owner activates the host, not this command.", EXIT_NO_HOST)
    return host


def supported(host) -> bool:
    """Whether this host answers Antigravity at all.

    A host object that exposes no `health` attribute (an older host, or a test double standing in for one)
    does not support the interface: saying so is the honest answer, and it must never raise, because callers
    such as `oc_freeze.live_sessions` treat a raised error as "this program's sessions are unclear"."""
    return bool((getattr(host, "health", None) or {}).get("antigravity_interface"))


def supports_only_if_idle(host) -> bool:
    """Piece C's idle-gated send. Same rule as `supported`: an absent `health` means "no", never an exception."""
    return bool((getattr(host, "health", None) or {}).get("antigravity_send_only_if_idle"))


def supports_operation(host, operation: str) -> bool:
    """A named host operation (turn_reply, close, select, fork, resume, load). Absent `health` means 'no'."""
    return operation in ((getattr(host, "health", None) or {}).get("antigravity_operations") or ())


def supports_fork(host) -> bool:
    """Piece F native ACP fork capability."""
    health = getattr(host, "health", None) or {}
    return bool(health.get("antigravity_native_fork")) or supports_operation(host, "fork")


def supports_resume(host) -> bool:
    """Piece F native ACP same-conversation resume capability."""
    health = getattr(host, "health", None) or {}
    return bool(health.get("antigravity_native_resume")) or supports_operation(host, "resume")


def supports_load(host) -> bool:
    """Piece F native ACP same-conversation load capability."""
    health = getattr(host, "health", None) or {}
    return bool(health.get("antigravity_native_load")) or supports_operation(host, "load")


def supports_events_usage(host) -> bool:
    """Whether this host exposes optional DONE PLANNER_RESPONSE usage on events v2 (U06-L5 A5)."""
    return bool((getattr(host, "health", None) or {}).get("antigravity_events_usage"))


def call(host, operation: str, **params):
    """The one section 1.4 method, with no transport-only parameters in the payload."""
    return host.call("antigravity", operation=operation, **params)


# @beacon[
#   id=oc-agy@pages,
#   slice_labels=opc-host-callers,
#   kind=ast,
#   comment=One page follower for the stored Neon reads the host pages (select, list, inputs, delivery; P1 NQ6Z23 §5.8): sends no cursor on the first request, follows has_more with after = next_after, and stops when has_more is false or absent. No retry, cache or limit of its own; a page that does not advance its cursor is malformed.,
# ]
def pages(read):
    """Yield every answer of one paged stored Antigravity read, in order (P1 [ap:NQ6Z23] §5.8).

    `read(**cursor)` asks for one page: the first with no cursor, then `after=next_after` for as long as an answer
    says `has_more`. An answer without `has_more` is the last (`has_more: false`, or an unpaged whole answer such as
    `inputs`). Each page is bounded by the host's own limit. A page that says `has_more` without a new `next_after`
    is malformed: following it would repeat forever."""
    cursor: dict = {}
    while True:
        answer = read(**cursor)
        yield answer
        if not isinstance(answer, dict) or not answer.get("has_more"):
            return
        after = answer.get("next_after")
        if after is None or after == cursor.get("after"):
            raise SeatError("❓ Antigravity page did not advance its cursor (malformed page)", EXIT_UNKNOWN)
        cursor = {"after": after}


def records(host, **params) -> list[dict]:
    """Every stored `list` page (`{rows, has_more, next_after, version}`). The host owns filter admission and its
    coded `unfiltered_list` refusal."""
    rows = []
    for answer in pages(lambda **cursor: call(host, "list", **params, **cursor)):
        page = answer.get("rows") if isinstance(answer, dict) else None
        if not isinstance(page, list) or not all(isinstance(r, dict) for r in page):
            raise SeatError("❓ Antigravity inventory is unavailable or malformed, not an empty list", EXIT_UNKNOWN)
        rows.extend(page)
    return rows


def select(host, by: str, value: str) -> list[dict]:
    """Stored cards selected by the host's index (program, socket, parent, role or execution_id): no `state`, no
    transcript read, every page of them. A host that does not offer `select` is refused, never answered with an
    unfiltered `list`."""
    if not supports_operation(host, "select"):
        raise SeatError("❌ this host does not offer the Antigravity `select` read; activate the current host "
                        "(the unfiltered `list` fallback is retired)", EXIT_NO_HOST)
    rows = []
    for answer in pages(lambda **cursor: call(host, "select", by=by, value=value, **cursor)):
        page = answer.get("rows") if isinstance(answer, dict) else None
        if not isinstance(page, list) or not all(isinstance(r, dict) for r in page):
            raise SeatError("❓ Antigravity select response is malformed", EXIT_UNKNOWN)
        rows.extend(page)
    return rows


def exact_id(handle: str) -> str | None:
    """The exact lower-case `agy-<uuid>` execution id when the handle is one, else None (session_ids decides)."""
    h = str(handle or "").strip().strip("`'\"").lower()
    try:
        return "agy-" + session_ids.parse_agy_id(h)
    except ValueError:
        return None


# @beacon[
#   id=oc-agy@resolve_id,
#   slice_labels=opc-host-callers,
#   kind=ast,
#   comment=Exact agy- id answers with no host call; an explicit agy- prefix makes one host resolve call over the stored UUID index and preserves its coded errors; no list or changes scan.,
# ]
def resolve_id(handle: str, host) -> str:
    """Exact host UUID locally, or one host `resolve` for an explicit agy- prefix; never an inventory scan."""
    if eid := exact_id(handle):
        return eid
    h = str(handle or "").strip().strip("`'\"").lower()
    if not h.startswith("agy-"):
        raise SeatError(f"❌ {handle!r}: use an exact agy- host id or agy- plus 8 to 32 hex characters",
                        code="invalid_handle")
    try:
        flat = session_ids.parse_agy_prefix(h)
    except ValueError as error:
        raise SeatError(f"❌ {handle!r}: use an exact agy- host id or agy- plus 8 to 32 hex characters",
                        code="invalid_handle") from error
    return call(host, "resolve", prefix=flat)["execution_id"]


def state(host, eid: str) -> dict | None:
    record = call(host, "state", execution_id=eid)
    if record is not None and (not isinstance(record, dict) or record.get("execution_id") != eid):
        raise SeatError(f"❓ {eid}: host state has an unmatched identity", EXIT_UNKNOWN)
    return record


def new_execution_id() -> str:
    return "agy-" + str(uuid.uuid4())


def receipt_state(receipt: dict) -> str:
    """Native consumption is separate from durable admission and an eventual response."""
    if receipt.get("completed"):
        return "completed"
    if receipt.get("consumption_unknown"):
        return "consumption_unknown"
    if receipt.get("consumed"):
        return "consumed"
    return str(receipt.get("status") or "unknown")


def matched_receipt(receipt, eid: str, mid: str, text: str) -> dict:
    """A durable input receipt must bind this UUID to the exact recorded bytes."""
    if (not isinstance(receipt, dict) or receipt.get("message_uuid") != mid
            or receipt.get("execution_id", eid) != eid
            or receipt.get("original") != text or receipt.get("submitted") != text):
        raise SeatError(f"❓ {eid}: no exact input receipt for {mid}; Send was NOT repeated",
                        EXIT_UNKNOWN, lost=True)
    return receipt


class McpPreloadFailed(SeatError):
    """A positively logged, closed native start whose first prompt was never written."""
    reason_code = "mcp_preload_failed"

    def __init__(self, eid, failure):
        self.execution_id, self.failure = eid, failure
        super().__init__(
            f"❌ {eid}: mcp_preload_failed: native MCP preload exceeded its deadline; "
            "the failed start is closed and its first prompt was never written.", EXIT_ATTENTION)


# @beacon[
#   id=oc-agy@deliver,
#   slice_labels=opc-claude-seats,opc-neon-host,
#   kind=ast,
#   comment=Submit one recorded input UUID through the existing host ABI with optional only_if_idle SendBusy gating and per-input result_boundary; after a possible write query that exact receipt and never repeat Send. An additive mail_meta rides the send payload verbatim for the host to keep on its receipt.,
# ]
def deliver(host, eid: str, generation: int, text: str, message_uuid: str, stamp=None, *,
            only_if_idle: bool = False, result_boundary: dict | None = None,
            mail_meta: dict | None = None) -> dict:
    """Durable admission is not native consumption; a lost reply is receipt-only recovery."""
    extra = {}
    if stamp is not None:
        extra["stamp"] = stamp
    if only_if_idle:
        extra["only_if_idle"] = True
    if result_boundary is not None:
        extra["result_boundary"] = result_boundary
    if mail_meta is not None:
        extra["mail_meta"] = dict(mail_meta)
    try:
        receipt = call(host, "send", execution_id=eid, generation=generation, message_uuid=message_uuid,
                       original=text, submitted=text, **extra)
    except SeatError as error:
        if not error.lost:
            raise
        try:
            receipt = call(host, "receipt", execution_id=eid, message_uuid=message_uuid)
        except SeatError:
            receipt = None
        if receipt is None:
            raise SeatError(f"❓ {eid}: first input {message_uuid} has an unknown Send outcome. Send was NOT repeated; "
                            "finish_first_input reconciles this same id and UUID.", EXIT_UNKNOWN, lost=True) from None
    return matched_receipt(receipt, eid, message_uuid, text)


def turn_reply(host, eid: str, message_uuid: str | None = None) -> dict | None:
    """Read-only assistant reply text for a completed turn from committed host Store rows (never ~/.gemini)."""
    extra = {"message_uuid": message_uuid} if message_uuid is not None else {}
    return call(host, "turn_reply", execution_id=eid, **extra)


def _validate_events_page(eid: str, page) -> tuple[str, int, list[dict]]:
    """Validate one host `events` v2 page envelope; raises typed SeatError on None or malformed shapes."""
    from claude_headless.errors import EXECUTION_NOT_FOUND
    if page is None:
        raise SeatError(f"❌ no Antigravity host session {eid}", EXIT_ERROR, code=EXECUTION_NOT_FOUND)
    if not isinstance(page, dict) or page.get("execution_id") != eid:
        raise SeatError(f"❓ {eid}: Antigravity events page is malformed", EXIT_UNKNOWN, code="malformed_page")
    epoch = page.get("epoch")
    total = page.get("total")
    rows = page.get("rows")
    if (not isinstance(epoch, str) or not epoch
            or type(total) is not int or total < 0
            or not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows)):
        raise SeatError(f"❓ {eid}: Antigravity events page is malformed", EXIT_UNKNOWN, code="malformed_page")
    return epoch, total, rows


# @beacon[
#   id=oc-agy@events_all,
#   slice_labels=opc-claude-seats,opc-host-callers,opc-neon-host,
#   kind=ast,
#   comment=Finite, epoch-anchored forward page walk over host stored events v2 (events_all), paired with backward-paged events_tail_until and O(1) tool_step: anchors (execution_id, epoch, cut_total) on page 0, follows 1 MiB byte-cut next_offset continuations strictly within the fixed cut, permits at most one full restart on epoch flip or total shrink, and never emits a partial or mixed-epoch prefix as complete.,
# ]
def events_all(host, eid: str, *, page_size: int = 200) -> dict:
    """Read one finite snapshot [0, cut_total) of stored Antigravity `events` v2 under a single epoch (A2)."""
    if type(page_size) is not int or page_size < 1:
        raise ValueError("page_size must be a positive integer")
    for attempt in range(2):
        first = call(host, "events", execution_id=eid, offset=0, limit=page_size)
        cut_epoch, cut_total, page_rows = _validate_events_page(eid, first)
        if cut_total == 0:
            return {"execution_id": eid, "epoch": cut_epoch, "store": first.get("store"),
                    "generation": first.get("generation"), "total": 0, "rows": []}
        if not page_rows:
            raise SeatError(f"❓ {eid}: Antigravity events prefix is incomplete at offset 0",
                            EXIT_UNKNOWN, code="incomplete_prefix")
        rows = list(page_rows[:cut_total])
        if len(rows) >= cut_total:
            return {"execution_id": eid, "epoch": cut_epoch, "store": first.get("store"),
                    "generation": first.get("generation"), "total": cut_total, "rows": rows}
        next_off = first.get("next_offset")
        if next_off is None:
            raise SeatError(f"❓ {eid}: Antigravity events prefix is incomplete at offset 0",
                            EXIT_UNKNOWN, code="incomplete_prefix")
        if type(next_off) is not int or next_off != len(page_rows) or next_off <= 0:
            raise SeatError(f"❓ {eid}: Antigravity events page did not advance at offset 0",
                            EXIT_UNKNOWN, code="malformed_page")
        offset = next_off
        restarted = False
        while len(rows) < cut_total:
            page = call(host, "events", execution_id=eid, offset=offset, limit=min(page_size, cut_total - offset))
            page_epoch, page_total, page_rows = _validate_events_page(eid, page)
            if page_epoch != cut_epoch or page_total < cut_total:
                if attempt == 0:
                    restarted = True
                    break
                raise SeatError(f"❓ {eid}: Antigravity conversation epoch changed during read",
                                EXIT_UNKNOWN, code="epoch_changed")
            if not page_rows:
                raise SeatError(f"❓ {eid}: Antigravity events prefix is incomplete at offset {offset}",
                                EXIT_UNKNOWN, code="incomplete_prefix")
            remaining = cut_total - len(rows)
            rows.extend(page_rows[:remaining])
            if len(rows) >= cut_total:
                break
            next_off = page.get("next_offset")
            if next_off is None:
                raise SeatError(f"❓ {eid}: Antigravity events prefix is incomplete at offset {offset}",
                                EXIT_UNKNOWN, code="incomplete_prefix")
            if type(next_off) is not int or next_off != offset + len(page_rows) or next_off <= offset:
                raise SeatError(f"❓ {eid}: Antigravity events page did not advance at offset {offset}",
                                EXIT_UNKNOWN, code="malformed_page")
            offset = next_off
        if restarted:
            continue
        return {"execution_id": eid, "epoch": cut_epoch, "store": first.get("store"),
                "generation": first.get("generation"), "total": cut_total, "rows": rows}
    raise SeatError(f"❓ {eid}: Antigravity conversation epoch changed during read", EXIT_UNKNOWN, code="epoch_changed")


def events_tail_until(host, eid: str, stop_pred, *, page_size: int = 200) -> dict:
    """Bounded backward page walk over stored `events` v2 anchored at (epoch, cut_total) (A3).

    Anchors (epoch, cut_total) with offset=0, limit=1, then fetches consecutive slices [max(0, hi - page_size), hi)
    walking hi down toward 0 (following any 1 MiB forward next_offset cuts inside each slice under the same epoch,
    with at most 1 full restart on epoch flip/shrink) until stop_pred(rows) returns True or lo == 0.
    `rows` passed to stop_pred and returned is always oldest-first for [lo, cut_total).
    """
    if type(page_size) is not int or page_size < 1:
        raise ValueError("page_size must be a positive integer")
    for attempt in range(2):
        head = call(host, "events", execution_id=eid, offset=0, limit=1)
        cut_epoch, cut_total, head_rows = _validate_events_page(eid, head)
        if cut_total == 0:
            return {"execution_id": eid, "epoch": cut_epoch, "store": head.get("store"),
                    "generation": head.get("generation"), "total": 0, "offset": 0, "complete": True, "rows": []}
        if not head_rows:
            raise SeatError(f"❓ {eid}: Antigravity events prefix is incomplete at offset 0",
                            EXIT_UNKNOWN, code="incomplete_prefix")
        hi = cut_total
        rows: list[dict] = []
        restarted = False
        while hi > 0:
            lo = max(0, hi - page_size)
            slice_rows: list[dict] = []
            if lo == 0 and hi == 1:
                slice_rows = list(head_rows[:1])
            else:
                cur = lo
                while cur < hi:
                    page = call(host, "events", execution_id=eid, offset=cur, limit=hi - cur)
                    page_epoch, page_total, page_rows = _validate_events_page(eid, page)
                    if page_epoch != cut_epoch or page_total < cut_total:
                        if attempt == 0:
                            restarted = True
                            break
                        raise SeatError(f"❓ {eid}: Antigravity conversation epoch changed during tail read",
                                        EXIT_UNKNOWN, code="epoch_changed")
                    if not page_rows:
                        raise SeatError(f"❓ {eid}: Antigravity events tail incomplete at offset {cur}",
                                        EXIT_UNKNOWN, code="incomplete_prefix")
                    need = hi - cur
                    part = page_rows[:need]
                    slice_rows.extend(part)
                    if len(part) >= need:
                        cur = hi
                        break
                    next_off = page.get("next_offset")
                    if next_off is None:
                        raise SeatError(f"❓ {eid}: Antigravity events tail incomplete at offset {cur}",
                                        EXIT_UNKNOWN, code="incomplete_prefix")
                    if type(next_off) is not int or next_off != cur + len(page_rows) or next_off <= cur:
                        raise SeatError(f"❓ {eid}: Antigravity events tail page did not advance at offset {cur}",
                                        EXIT_UNKNOWN, code="malformed_page")
                    cur = next_off
                if restarted:
                    break
            rows = slice_rows + rows
            hi = lo
            if lo == 0 or (stop_pred is not None and stop_pred(rows)):
                return {"execution_id": eid, "epoch": cut_epoch, "store": head.get("store"),
                        "generation": head.get("generation"), "total": cut_total, "offset": lo,
                        "complete": lo == 0, "rows": rows}
        if restarted:
            continue
    raise SeatError(f"❓ {eid}: Antigravity conversation epoch changed during tail read",
                    EXIT_UNKNOWN, code="epoch_changed")


def tool_step(host, eid: str, native_session_id: str, step_index: int, block: int = 0) -> dict | None:
    """Single O(1) read of one committed Antigravity tool step's arguments and output bodies."""
    return call(host, "tool_step", execution_id=eid, native_session_id=native_session_id,
                step_index=step_index, block=block)


def close(host, eid: str, *, generation: int | None = None, only_if_idle: bool = True,
          force: bool = False, decider: dict | None = None, binding: str | None = None,
          timeout: float = 30.0, **extra) -> dict:
    """Bounded host-owned close; idle-guarded by default, requiring an operator decider to force."""
    if "authority" in extra:
        raise ValueError("authority is replaced by decider")
    if extra:
        raise TypeError(f"close() got unexpected keyword argument(s): {', '.join(sorted(extra))}")
    params = {"execution_id": eid, "only_if_idle": only_if_idle, "force": force, "timeout": timeout}
    if generation is not None:
        params["generation"] = generation
    if decider is not None:
        params["decider"] = decider
    if binding is not None:
        params["binding"] = binding
    return call(host, "close", **params)


# @beacon[
#   id=oc-agy@fork,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Fork an ordinary native conversation after capability admission and the non-Neon background-role policy on both source and child labels; forward the preallocated identity and existing ABI and verify the distinct child without retrying a possible fork.,
# ]
def fork(host, source_eid: str, *, host_uuid: str, model: str | None = None, effort: str | None = None,
         system_prompt: str | None = None, doctrine_source: str | None = None, agent: str | None = None,
         program: str | None = None, socket: str | None = None, parent: str | None = None,
         labels: dict | None = None, context_target: float | None = None,
         fork_self_binding: str | None = None) -> dict:
    """Native ACP session/fork through the host; refuses honestly on an older host without antigravity_native_fork."""
    if not supports_fork(host):
        raise SeatError("❌ the running host does not expose native Antigravity fork (antigravity_native_fork). "
                        "Nothing started; activate the updated host first.", EXIT_NO_HOST)
    from background_seat_policy import check_record
    try:
        check_record(state(host, source_eid) or {})
        check_record({"agent": agent, "labels": labels or {}})
    except ValueError as error:
        raise SeatError(f"❌ {error}") from None
    params: dict = {"execution_id": source_eid, "host_uuid": host_uuid}
    for key, value in (("model", model), ("effort", effort), ("system_prompt", system_prompt),
                       ("doctrine_source", doctrine_source), ("agent", agent), ("program", program),
                       ("socket", socket), ("parent", parent), ("labels", labels),
                       ("context_target", context_target), ("fork_self_binding", fork_self_binding)):
        if value is not None:
            params[key] = value
    record = call(host, "fork", **params)
    expected = "agy-" + host_uuid
    if not isinstance(record, dict) or record.get("execution_id") != expected or record.get("execution_id") == source_eid:
        raise SeatError(f"❓ {expected}: host fork returned an unexpected child identity", EXIT_UNKNOWN)
    return record


# @beacon[
#   id=oc-agy@resume,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Resume the same ordinary native conversation with a new frontend generation and verified choice readback; check capability and refuse retained standing or background executions before creating a generation.,
# ]
def resume(host, eid: str, *, model: str | None = None, effort: str | None = None,
           reopen: bool = False, decider: dict | None = None) -> dict:
    """Attach a new frontend generation to an ended Antigravity execution through ACP session/resume.

    ``reopen`` is Dan's own manual escape hatch from an operator force-close, and ``decider`` is the typed proof
    (``dan`` or ``manager``) the host requires with it. Both are sent only when reopen is True, so every automatic
    caller (the Door's AgyAdapter, oc_steer, the Manager App) keeps today's exact request and can never pass it."""
    if not supports_resume(host):
        raise SeatError("❌ the running host does not expose native Antigravity resume (antigravity_native_resume). "
                        "Nothing started; activate the updated host first.", EXIT_NO_HOST)
    from background_seat_policy import check_record
    try:
        check_record(state(host, eid) or {})
    except ValueError as error:
        raise SeatError(f"❌ {error}") from None
    params: dict = {"execution_id": eid}
    if model is not None:
        params["model"] = model
    if effort is not None:
        params["effort"] = effort
    if reopen:
        if not isinstance(decider, dict):
            raise SeatError("❌ reopen is the operator's manual escape hatch and needs a dan or manager decider. "
                            "Nothing started.")
        params["reopen"] = True
        params["decider"] = decider
    record = call(host, "resume", **params)
    if not isinstance(record, dict) or record.get("execution_id") != eid:
        raise SeatError(f"❓ {eid}: host resume returned an unmatched identity", EXIT_UNKNOWN)
    return record


# @beacon[
#   id=oc-agy@resume_frontend,
#   slice_labels=opc-claude-seats,opc-neon-host,
#   kind=ast,
#   comment=Resume a collected or closed Neon execution's frontend in place for automatic delivery, always with reopen=False on the wire and never the operator's reopen hatch: exact agy id, host resume capability, and the retained-record policy are checked first, and every refusal is a typed resume_failed dict (never a raised policy of its own) so a worker records the failure instead of retrying a send.,
# ]
def resume_frontend(execution_id: str, *, host=None, reopen: bool = False) -> dict:
    """Attach a new frontend generation to a collected/closed execution, typed: never reopens an operator close.

    → ``{ok, code, execution_id, generation, detail}``. ``reopen`` is hard-enforced False (Dan's own escape hatch is
    ``oc.sh agy resume`` with its decider), and the RPC is asked with an explicit ``reopen=False``, so an automatic
    caller can never ask the host for a reopen."""
    refusal = {"ok": False, "code": "resume_failed", "execution_id": str(execution_id),
               "generation": None, "detail": None}
    if reopen is not False:
        return {**refusal, "detail": "reopen=True is forbidden on automatic resume_frontend"}
    eid = exact_id(execution_id)
    if eid is None:
        return {**refusal, "detail": "exact agy-‹uuid› execution_id required"}
    try:
        conn = host if host is not None else connect(wait=False)
    except (SeatError, OSError) as error:
        return {**refusal, "execution_id": eid, "detail": str(error)}
    record = None
    try:
        if not supports_resume(conn):
            return {**refusal, "execution_id": eid,
                    "detail": "the running host does not expose native Antigravity resume (antigravity_native_resume)"}
        record = state(conn, eid)
        if (record is None or record.get("forgotten") or record.get("operator_force_closed")
                or record.get("state") == "ended" or record.get("lifecycle_state") == "ended"):
            return {**refusal, "execution_id": eid,
                    "detail": "the execution is gone, forgotten, operator-closed or ended: resume it by hand"}
        from background_seat_policy import check_record
        try:
            check_record(record)
        except ValueError as error:
            return {**refusal, "execution_id": eid, "generation": record.get("generation"), "detail": str(error)}
        resumed = call(conn, "resume", execution_id=eid, reopen=False)
    except (SeatError, OSError, ValueError) as error:
        return {**refusal, "execution_id": eid, "generation": (record or {}).get("generation")
                if isinstance(record, dict) else None, "detail": str(error)}
    if not isinstance(resumed, dict) or resumed.get("execution_id") != eid:
        return {**refusal, "execution_id": eid, "detail": "host resume returned an unmatched identity"}
    return {"ok": True, "code": None, "execution_id": eid, "generation": resumed.get("generation"),
            "detail": "frontend resumed"}


# @beacon[
#   id=oc-agy@load,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Load the same ordinary native conversation with replay suppressed and verified choice readback; check capability and refuse retained standing or background executions before creating a generation.,
# ]
def load(host, eid: str, *, model: str | None = None, effort: str | None = None,
         reopen: bool = False, decider: dict | None = None) -> dict:
    """Attach a new frontend generation to an ended Antigravity execution through ACP session/load.

    ``reopen`` is Dan's own manual escape hatch from an operator force-close, with its typed ``dan`` or ``manager``
    ``decider``; both are sent only when reopen is True, so no automatic caller can ever pass it."""
    if not supports_load(host):
        raise SeatError("❌ the running host does not expose native Antigravity load (antigravity_native_load). "
                        "Nothing started; activate the updated host first.", EXIT_NO_HOST)
    from background_seat_policy import check_record
    try:
        check_record(state(host, eid) or {})
    except ValueError as error:
        raise SeatError(f"❌ {error}") from None
    params: dict = {"execution_id": eid}
    if model is not None:
        params["model"] = model
    if effort is not None:
        params["effort"] = effort
    if reopen:
        if not isinstance(decider, dict):
            raise SeatError("❌ reopen is the operator's manual escape hatch and needs a dan or manager decider. "
                            "Nothing started.")
        params["reopen"] = True
        params["decider"] = decider
    record = call(host, "load", **params)
    if not isinstance(record, dict) or record.get("execution_id") != eid:
        raise SeatError(f"❓ {eid}: host load returned an unmatched identity", EXIT_UNKNOWN)
    return record


def context_of(host, eid: str, record: dict | None = None) -> dict:
    """Read the host's qualified context report for `eid`'s current generation."""
    rec = record if isinstance(record, dict) else state(host, eid)
    if not isinstance(rec, dict) or type(rec.get("generation")) is not int:
        return {"ok": False, "reason": "host record or generation unavailable"}
    return call(host, "context", execution_id=eid, generation=rec["generation"])


def _room_session_data(eid: str) -> dict:
    """One session's Room `_session_data` facts (`prompt_drift`, `context`); {} when Room or the session is unreadable."""
    try:
        from engine.room import Room
        room = Room.open()
        try:
            ans = room.session(eid)
        finally:
            room.store.close()
        data = ans.get("data") if isinstance(ans, dict) else None
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def context_line(ctx: dict | None) -> str:
    """One-line context summary for check-only and fork-end reporting."""
    if isinstance(ctx, dict) and "state" in ctx:
        if (ctx.get("state") != "measured"
                or type(ctx.get("occupancy_tokens")) is not int
                or isinstance(ctx.get("occupancy_tokens"), bool)):
            return f"context unknown ({ctx.get('reason') or 'no reading'})"
        occ = ctx["occupancy_tokens"]
        win = ctx.get("window_tokens")
        ref = ((ctx.get("planning_reference") or {}).get("tokens")
               if isinstance(ctx.get("planning_reference"), dict) else None)
        adv = ctx.get("advisory") if isinstance(ctx.get("advisory"), dict) else {}
        frac = adv.get("fraction_used")
        target = adv.get("target_fraction") or 0.90
        if isinstance(ref, int) and ref > 0 and isinstance(frac, (int, float)):
            return f"context {occ:,} / {ref:,} planning ref ({frac:.0%}; target {target:.0%})"
        if isinstance(win, int) and win > 0:
            return f"context {occ:,} / {win:,} ({occ / win:.0%})"
        return f"context {occ:,} (target {target:.0%})"
    if not isinstance(ctx, dict) or not ctx.get("ok"):
        return f"context unknown ({(ctx or {}).get('reason') or 'no reading'})"
    occ = ctx.get("occupancy")
    ref = (ctx.get("planning_reference") or {}).get("tokens") or 498303
    adv = ctx.get("advisory") or {}
    frac = adv.get("fraction_used")
    target = adv.get("target_fraction") or 0.90
    if isinstance(occ, int) and isinstance(frac, (int, float)):
        return f"context {occ:,} / {ref:,} planning ref ({frac:.0%}; target {target:.0%})"
    return f"context {occ} (target {target:.0%})"


def fork_cache(record: dict) -> dict | None:
    """Compute HIT/MISS cache summary for a forked Antigravity seat from source_last_invocation and fork_first_call."""
    prov = record.get("fork_provenance") if isinstance(record, dict) else None
    first = record.get("fork_first_call") if isinstance(record, dict) else None
    if not isinstance(prov, dict) or not isinstance(first, dict):
        return None
    base = prov.get("source_last_invocation")
    cache_read = first.get("cache_read_tokens")
    in_tok = first.get("input_tokens")
    if not isinstance(cache_read, int) or not isinstance(in_tok, int):
        return None
    total = cache_read + in_tok
    if isinstance(base, dict) and isinstance(base.get("input_tokens"), int) and isinstance(base.get("cache_read_tokens"), int):
        base_occ = base["input_tokens"] + base["cache_read_tokens"]
        if base_occ > 0:
            hit = cache_read >= int(base_occ * 0.95)
            verdict = "HIT (warm)" if hit else ("PARTIAL" if cache_read > 0 else "MISS")
            return {"hit": hit, "cache_read": cache_read, "input_tokens": in_tok, "base_occupancy": base_occ,
                    "line": f"fork cache {verdict}: read {cache_read:,} / base {base_occ:,} tokens (+{in_tok:,} uncached)"}
    verdict = "HIT" if cache_read > 0 else "MISS"
    return {"hit": cache_read > 0, "cache_read": cache_read, "input_tokens": in_tok,
            "line": f"fork cache {verdict}: read {cache_read:,} of {total:,} prompt tokens"}


# @beacon[
#   id=oc-agy@wait_ready,
#   slice_labels=opc-host-callers,
#   kind=ast,
#   comment=Launch-local readiness observer reads the same Neon state with 0.25 second sleeps until ready or a typed failure; a phase unknown only because the host's card is not yet published (card_pending or card_stale) keeps polling as starting does; not a resident idle-session poller, and an unproved failed-start owner is never replaced.,
# ]
def wait_ready(host, eid: str, *, sleep: Callable = time.sleep, poll: float = 0.25) -> dict:
    """Observe the same launch; poll an owned closing failed start until closed, never spinning on an interrupted close.
    A ``phase: unknown`` whose only reasons are ``card_pending`` / ``card_stale`` is the host saying its stored card
    has not caught up with the latest write ([ap:NQ6Z23] §5.7): it keeps polling as ``starting`` does, under the same
    (absent) deadline. A host before part 1's R2 never sends those reasons."""
    while True:
        record = state(host, eid)
        if record is None:
            raise SeatError(f"❌ no Antigravity host session {eid}")
        failure = record.get("start_failure") or {}
        if (failure.get("code") == "mcp_preload_failed" and failure.get("never_written") is True
                and failure.get("closed") is True):
            raise McpPreloadFailed(eid, failure)
        if failure and not failure.get("closed") and not record.get("ready"):
            # Native.close is still the sole owner. Do not replace an owner
            # until its own close and process-absence witnesses are committed.
            if (record.get("state") == "closing failed start"
                    and record.get("owner") == "owned"
                    and not record.get("protocol_unknown_reason")):
                sleep(poll)
                continue
        if record.get("ready") is True:
            return record
        phase = record.get("phase") or "unknown"
        reasons = record.get("reasons")
        if phase == "unknown" and isinstance(reasons, list) and reasons and set(reasons) <= CARD_NOT_PUBLISHED:
            sleep(poll)
            continue
        if phase in ("attention", "unknown", "gone"):
            raise SeatError(f"❓ {eid}: setup {phase}: {record.get('reasons') or 'read the retained host record'}",
                            EXIT_ATTENTION if phase == "attention" else EXIT_UNKNOWN)
        sleep(poll)


def _owned_watches(execution_id: str | None) -> int:
    """engine.switchboard.owned_watches for one session (0 without the engine, or a store it cannot read)."""
    try:
        from engine.switchboard import owned_watches
        return owned_watches(execution_id)
    except Exception:  # noqa: BLE001 — a watch nobody can confirm never hides a stop
        return 0


def delivery_results(host, eid: str) -> list[dict]:
    """Every stored delivery result of one execution, from the host's `delivery` pages (P1 §5.8): the detail behind
    the stored card's capped delivery summary. Display, never a decision."""
    results = []
    for answer in pages(lambda **cursor: call(host, "delivery", execution_id=eid, **cursor)):
        page = answer.get("results") if isinstance(answer, dict) else None
        if not isinstance(page, list):
            raise SeatError("❓ Antigravity delivery page is malformed", EXIT_UNKNOWN)
        results.extend(page)
    return results


def delivery_lines(record: dict, *, host=None) -> list[str]:
    """Explicit info inspection keeps the complete host delivery report, not ordinary wait output. The stored report
    (id lists capped, full lengths under `*_count`, no results) is shown with its results read from the host's
    `delivery` pages."""
    report, unread = record.get("delivery"), []
    if isinstance(report, dict):
        base_report = {k: v for k, v in report.items() if k != "results"} if "results" in report else report
        if host is None:
            report = base_report
            unread = ["delivery results: unread from the host's delivery pages (host unavailable)"]
        else:
            try:
                report = {**base_report, "results": delivery_results(host, record["execution_id"])}
            except (SeatError, OSError) as error:
                report = base_report
                unread = [f"delivery results: unread from the host's delivery pages ({_wait_scalar(str(error))})"]
    return ["delivery: " + (json.dumps(report, ensure_ascii=False, sort_keys=True)
                            if report is not None else "unknown; no host delivery report")] + unread


def _wait_scalar(value, limit=240) -> str:
    """Bound a displayed scalar without serializing arbitrary nested native evidence."""
    if value is None:
        return "unknown"
    if isinstance(value, bool):
        return "true" if value else "false"
    if not isinstance(value, (str, int, float)):
        return "[structured details omitted]"
    text = str(value).replace("\n", "\\n").replace("\r", "\\r")
    return text if len(text) <= limit else text[:limit] + "… [truncated; inspect details]"


def _wait_reasons(reasons) -> str:
    """Show a bounded deduplicated reason sample; the full reasons remain in the host record."""
    deduped = _dedupe_reasons(reasons)
    sample = "; ".join(_wait_scalar(reason) for reason in deduped[:3])
    return sample + (f"; {len(deduped) - 3} more reasons omitted" if len(deduped) > 3 else "")


# @beacon[
#   id=oc-agy@wait_summary,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Format one bounded ordinary wait settlement from existing host facts with delivery counts three priority samples and retained artifact or explicit info pointers; never classify lifecycle or serialize bulk proof arrays. Reads delivery results and proofs exclusively from the host's delivery pages and the incomplete count from incomplete_result_ids_count.,
# ]
def wait_summary(record: dict, *, socket_collection: str, host=None) -> list[str]:
    """Presentation only: exact identities, qualified host facts and at most three result samples. `host`: the
    connection used to read per-result details from the host's `delivery` pages."""
    scalar = _wait_scalar
    tasks = record.get("tasks")
    tasks = tasks if isinstance(tasks, dict) else {}
    items = tasks.get("items")
    pending = record.get("pending_inputs", record.get("pending_message_uuids"))
    lines = [
        f"native settlement: {record['execution_id']} · native id {record.get('native_session_id') or 'unknown'}"
        f" · generation {scalar(record.get('generation'))} · host phase {scalar(record.get('phase'))}",
        f"work: owner {scalar(record.get('owner'))} · durability {scalar(record.get('durability'))}"
        f" · own turn {scalar(record.get('own_turn'))} · fully idle {scalar(record.get('fully_idle'))}"
        f" · active response {scalar(bool(record['active_response']) if 'active_response' in record else None)}"
        f" · tasks {len(items) if isinstance(items, list) else 'unknown'}"
        f" (coverage {scalar(tasks.get('coverage'))}) · wake pending {scalar(record.get('wake_pending'))}"
        f" · pending inputs {len(pending) if isinstance(pending, list) else 'unknown'}",
        f"socket {record.get('socket') or 'unknown'} · first input {record.get('last_input_uuid') or 'unknown'}"
        f" · socket collection: {scalar(socket_collection)}",
    ]
    report = record.get("delivery")
    if not isinstance(report, dict):
        lines.append("delivery: unknown; no usable host delivery report")
    else:
        if "incomplete_result_ids_count" in report:
            count = report["incomplete_result_ids_count"]
            incomplete_count = count if type(count) is int else "unknown"
        else:
            incomplete = report.get("incomplete_result_ids")
            incomplete_count = len(incomplete) if isinstance(incomplete, list) else "unknown"
        results: list = []
        unread = None
        if host is None:
            unread = "delivery results: unread from the host's delivery pages (host unavailable)"
        else:
            try:
                results = delivery_results(host, record["execution_id"])
            except (SeatError, OSError) as error:
                unread = f"delivery results: unread from the host's delivery pages ({scalar(str(error))})"
        total_results = report.get("total_results", None if unread else len(results))
        lines.append(
            f"delivery: total {scalar(total_results)}"
            f" · required_incomplete: {scalar(report.get('required_incomplete'))}"
            f" · required incomplete count {incomplete_count}"
            f" · complete {scalar(report.get('complete'))}"
            f" · hook coverage known {scalar(report.get('hook_coverage_known'))}"
            f" · observation pending {scalar(report.get('observation_pending'))}")
        if unread:
            lines.append(unread)
        states = report.get("states")
        if not isinstance(states, dict):
            states = {}
            for result in results:
                state_name = result.get("state") if isinstance(result, dict) else None
                state_name = state_name if isinstance(state_name, str) else "unknown"
                states[state_name] = states.get(state_name, 0) + 1
        counts = [f"{scalar(key)}={scalar(states[key])}" for key in list(states)[:8]]
        lines.append("delivery states: " + (", ".join(counts) or "none reported")
                     + (f"; {len(states) - 8} more states omitted" if len(states) > 8 else ""))
        for key in ("reason", "observation_reason"):
            if report.get(key):
                lines.append(f"delivery {key}: {scalar(report[key])}")
        if not unread:
            # Prioritize required unresolved results even when they are late in a large
            # inventory, then show the latest remaining results. This is selection for
            # display, not another verdict on required delivery or native settlement.
            selected = []
            for result in results:
                if (isinstance(result, dict) and result.get("required") and
                        (result.get("state") != "delivered" or result.get("observation_pending"))):
                    selected.append(result)
                    if len(selected) == 3:
                        break
            for result in reversed(results):
                if len(selected) == 3:
                    break
                if isinstance(result, dict) and not any(result is item for item in selected):
                    selected.append(result)
            lines.append(f"delivery result sample: showing {len(selected)} of {len(results)}; "
                         "details omitted from ordinary wait; full inventory and proofs via info below")
            for result in selected:
                keys = ("result_id", "native_session_id", "tool_call_id", "tool_name", "state", "required",
                        "source_bytes", "source_sha256", "reason", "residency",
                        "observation_pending", "observation_reason")
                lines.append("  result: " + " · ".join(f"{key} {scalar(result[key])}" for key in keys if key in result))
                proof = result.get("proof")
                if isinstance(proof, dict):
                    lines.append("    proof: " + " · ".join(
                        f"{key} {scalar(proof.get(key))}" for key in ("accepted", "delivered", "intervening_checkpoint")))
                invocation = result.get("delivered_at_invocation") or (
                    proof.get("next_invocation") if isinstance(proof, dict) else None)
                if isinstance(invocation, dict):
                    lines.append("    historical consuming invocation: " + " · ".join(
                        f"{key} {scalar(invocation.get(key))}" for key in ("cursor", "step_index", "model")))
                for key in ("artifact_path", "manifest_path"):
                    if isinstance(result.get(key), str):
                        lines.append(f"    {key}: {result[key]}")
    lines.append(f"retained run artifacts: {record.get('run_dir') or 'unavailable in this host record'}")
    lines.append(f"full retained details (explicit inspection): `{HINT} info {record['execution_id']}`")
    return lines


def _published_card(record: dict):
    """The published card input as ``(body, version, card_version, card_pending, store_identity)``, or None for a
    flat stored execution record.

    A card envelope, card1/agy_version body or card_pending answer is published regardless of other flat fields.
    A card_version-only body without an execution id is published too. A flat execution/state record can carry a
    copied card_version column before publication; that column alone does not replace its execution input form."""
    if not isinstance(record, dict):
        return None
    store = record.get("store") if isinstance(record.get("store"), dict) else {}
    identity = store.get("identity")
    if "card" in record:
        body = record.get("card")
        body = dict(body) if isinstance(body, dict) else {}
        if isinstance(record.get("writer"), dict):
            body = {**body, "writer": record["writer"]}       # the answer's read-path age, never a rebuild
        return (body, record.get("version"), record.get("card_version"),
                bool(record.get("card_pending")), identity)
    if ("card1" in record or "agy_version" in record or "card_pending" in record
            or ("card_version" in record and not record.get("execution_id"))):
        return (record, record.get("version"), record.get("card_version"),
                bool(record.get("card_pending")), identity)
    return None


# @beacon[
#   id=oc-agy@socket_occupied,
#   slice_labels=opc-claude-seats,opc-seat-lifecycle,opc-neon-host,
#   kind=ast,
#   comment=Project the two authorized Neon input forms solely through session_card.socket_occupied: published envelopes and bodies preserve every from_neon_body currency check with no flat-field rescue; flat stored execution records use the existing pure writer once. Card envelopes and pending markers remain published even beside execution fields.,
# ]
def socket_occupied(record: dict) -> bool:
    """Project socket occupancy, not lifecycle, through ``session_card.socket_occupied`` in its two input forms.

    A published card input is read only through ``session_card.from_neon_body`` and its currency checks; nothing
    rebuilds a stale, pending, malformed or missing-card1 published input from flat facts. A flat stored execution
    record is converted once by the host's pure card writer, then judged by the same predicate. No occupancy rule is
    duplicated here, and no process, native observation or recovery is performed.
    """
    import session_card
    published = _published_card(record)
    if published is not None:
        body, version, card_version, pending, identity = published
        try:
            card = session_card.from_neon_body(
                body, version=version, card_version=card_version, card_pending=pending,
                store_identity=identity)
        except (TypeError, ValueError):
            return True                       # a malformed published input is unknown, never rebuilt
        return session_card.socket_occupied(card)
    from claude_headless.card_writer import neon_card
    try:
        return session_card.socket_occupied(neon_card(record if isinstance(record, dict) else {}, source={}))
    except (TypeError, ValueError):
        return True


def result_instructions(boundary: dict) -> str:
    """Report attribution only, not another doctrine composer or a new task grant."""
    return ("When you land this assignment's ## Result or PARTIAL in your socket, put this exact attribution line "
            "immediately after its heading, before any title, gate record or human link:\n"
            + boundary["marker"] + "\n"
            "Append a new current result section and preserve earlier reports as history. This line identifies "
            "this execution and first input; it adds no task or write permission.")


def _result_not_required(record: dict) -> bool:
    value = (record.get("labels") or {}).get("result_required")
    return value is False or (isinstance(value, str) and value.strip().lower() == "false")


_RESULT_FIELD_LINE = re.compile(r"^[ \t]*([A-Za-z][A-Za-z0-9_ -]{0,31}):[ \t]*(\S.*)$")
_RESULT_EXECUTION_LINE = re.compile(
    r"^[ \t]*Result\s+execution:\s*"
    r"(?P<eid>agy-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
    r"\s*(?:[·|,;/—–-]+|\s)\s*(?:(?:first[\s_-]+)?input|message[\s_-]+uuid)\s*:?\s*"
    r"(?P<mid>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\s*$",
    re.IGNORECASE,
)


def _canonical_uuid(value: str) -> str | None:
    text = str(value or "").strip().strip("`'\"")
    try:
        parsed = str(uuid.UUID(text))
    except ValueError:
        return None
    return parsed if text.lower() == parsed else None


# @beacon[
#   id=oc-agy@read_result_attribution,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The one Result attribution reader immediately after a landed Result or PARTIAL heading: reads typed execution_id and message_uuid header fields first (outside CF-12 code fences and quotes), else parses the single leading Result execution header line into canonical execution_id and message_uuid.,
# ]
def read_result_attribution(note: str, heading_line: int) -> dict[str, str] | None:
    """Extract canonical {execution_id, message_uuid} from the leading header immediately after heading_line."""
    import oc_landing
    lines, _blocks, hidden = oc_landing.scan_note(note or "")
    if heading_line < 0 or heading_line >= len(lines):
        return None
    idx = heading_line + 1
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx >= len(lines) or idx in hidden:
        return None
    fields: dict[str, str] = {}
    first_line = lines[idx]
    while idx < len(lines) and idx not in hidden:
        raw = lines[idx]
        if not raw.strip():
            break
        match = _RESULT_FIELD_LINE.match(raw)
        if match is None:
            break
        key = re.sub(r"[\s-]+", "_", match.group(1).strip().lower())
        val = match.group(2).strip()
        if key in ("execution_id", "execution"):
            canonical = exact_id(val)
            if canonical is None or ("execution_id" in fields and fields["execution_id"] != canonical):
                return None
            fields["execution_id"] = canonical
        elif key in ("message_uuid", "input_uuid", "first_input", "input_id"):
            canonical = _canonical_uuid(val)
            if canonical is None or ("message_uuid" in fields and fields["message_uuid"] != canonical):
                return None
            fields["message_uuid"] = canonical
        elif key == "socket":
            fields["socket"] = val
        else:
            break
        idx += 1
    if fields:
        if "execution_id" in fields and "message_uuid" in fields:
            return {"execution_id": fields["execution_id"], "message_uuid": fields["message_uuid"]}
        return None
    match = _RESULT_EXECUTION_LINE.match(first_line)
    if match is None:
        return None
    eid = exact_id(match.group("eid"))
    mid = _canonical_uuid(match.group("mid"))
    if eid is None or mid is None:
        return None
    return {"execution_id": eid, "message_uuid": mid}


# @beacon[
#   id=oc-agy@collection,
#   slice_labels=opc-claude-seats,opc-seat-lifecycle,opc-neon-host,
#   kind=ast,
#   comment=Qualify required delivery and the current execution/input boundary against the newest attributed socket Result or PARTIAL; callers establish lifecycle done first, result_required=false is refused, and returning a Result never closes the frontend.,
# ]
def collection(record: dict, *, read=None, receipt: dict | None = None) -> tuple[int, str]:
    """Native done additionally needs this input's attributed Result; result_required=false sessions are refused explicitly."""
    if _result_not_required(record):
        return EXIT_ERROR, (
            "This session sets result_required=false and is not collected through one-shot socket collection; "
            "inspect its receipts or turn reply instead.")
    delivery = record.get("delivery")
    if delivery is None:
        return EXIT_UNKNOWN, "Required delivery coverage is unavailable."
    if not isinstance(delivery, dict) or type(delivery.get("required_incomplete")) is not bool:
        return EXIT_UNKNOWN, "Required delivery status is unavailable."
    if delivery["required_incomplete"]:
        return EXIT_ATTENTION, "Required tool delivery is incomplete; inspect the retained delivery report."
    target_mid = (receipt.get("message_uuid") if isinstance(receipt, dict) else None) or record.get("last_input_uuid")
    boundary = None
    if isinstance(receipt, dict) and isinstance(receipt.get("result_boundary"), dict):
        boundary = receipt["result_boundary"]
    elif (isinstance(record.get("last_input_result_boundary"), dict)
          and record["last_input_result_boundary"].get("message_uuid") == target_mid):
        boundary = record["last_input_result_boundary"]
    else:
        raw = (record.get("labels") or {}).get("result_boundary")
        if isinstance(raw, str):
            try:
                boundary = json.loads(raw)
            except ValueError:
                boundary = None
    socket = (boundary.get("socket") if isinstance(boundary, dict) and boundary.get("socket") else None) or record.get("socket")
    if not socket:
        return EXIT_ATTENTION, "The quick worker has no recorded socket."
    try:
        import oc_landing
        expected = oc_landing.result_boundary(record["execution_id"], socket, target_mid)
        if boundary != expected or not target_mid:
            raise ValueError("The input Result boundary does not match this execution and input.")
    except (KeyError, TypeError, ValueError):
        return EXIT_UNKNOWN, "The current execution/input Result boundary is unavailable; old reports remain history."
    import oc_socket_wait
    try:
        note = (read or oc_socket_wait.read_socket)(socket)
    except Exception as error:
        return EXIT_UNKNOWN, f"The socket Result could not be read ({error})."
    mark = oc_socket_wait.landed(note)
    if mark is None:
        return EXIT_ATTENTION, "Native work ended without a current socket Result or PARTIAL."
    # Attribution must be in the leading header right after the actual landed heading, not
    # an old Result's quoted example, a fenced block, a source citation or an unrelated edit.
    attribution = read_result_attribution(note, mark[1])
    if (attribution is None
            or attribution["execution_id"] != boundary["execution_id"]
            or attribution["message_uuid"] != boundary["message_uuid"]):
        return EXIT_ATTENTION, "Native work ended without a Result attributed to this execution and first input."
    return 0, oc_socket_wait.result_tail(note, mark[1], len(note))


def _resolve_prefix(execution_id: str, *, host, deadline: float, clock, superseded, out):
    """Resolve an agy- prefix before follow; hold transient host gaps through seat_turn.changes (no sleep)."""
    import seat_turn
    if eid := exact_id(execution_id):
        return eid, host, None, None
    supplied_host = host
    while True:
        seat_turn._check_handover(superseded)
        try:
            conn = host if host is not None else connect(wait=False)
            return resolve_id(execution_id, conn), conn, None, None
        except (SeatError, OSError) as error:
            if isinstance(error, SeatError) and error.exit_code == EXIT_ERROR:
                out(_wait_scalar(str(error)))
                return None, None, EXIT_ERROR, None
            if supplied_host is None:
                host = None
            if clock() >= deadline:
                return None, None, EXIT_UNKNOWN, error
            seat_turn.changes(None, ids=[execution_id],
                              hold_s=min(seat_turn.HOLD_S_MAX, max(0, deadline - clock())))


# @beacon[
#   id=oc-agy@wait,
#   slice_labels=opc-claude-seats,opc-seat-lifecycle,opc-neon-host,opc-host-callers,
#   kind=ast,
#   comment=Follow stored Neon card versions through the one card verdict, with no state observation or timer; prefix-resolution host gaps hold through changes and return unknown at deadline. Done still requires attributed socket collection and complete required delivery, printing only outcome and final message on done (and deduplicated reasons + info --diagnostics pointer on attention or failure), checking the Manager doorbell on each yield and held return. Never close the process.,
# ]
def wait(execution_id: str, *, max_s: float = 540, host=None, out=print, poll: float = 5,
         sleep=time.sleep, clock=time.monotonic, superseded=None, tail=1500, result_text=None) -> int:
    """Follow existing stored truth; print outcome + collected Result on done, concise reasons + pointer on attention."""
    import seat_turn
    start = clock()
    deadline = start + max_s
    try:
        with seat_turn._watch_holds(superseded, host=host, clock=clock):
            eid, host, early, gap = _resolve_prefix(
                execution_id, host=host, deadline=deadline, clock=clock, superseded=superseded, out=out)
            if early == EXIT_ERROR:
                return EXIT_ERROR
            if early == EXIT_UNKNOWN:
                out(f"❓ UNKNOWN: {execution_id} · {_wait_reasons((str(gap),))}; "
                    f"re-arm `{HINT} wait {execution_id} --max {max_s:.0f}`. Native work was not stopped.")
                return EXIT_UNKNOWN
            if host is None:
                try:
                    host = connect(wait=False)
                except (SeatError, OSError):
                    pass
            with seat_turn._watch_holds(superseded, host=host, clock=clock):
                for current in seat_turn.follow(eid, deadline=deadline):
                    seat_turn._check_handover(superseded)
                    turn = seat_turn.turn_end(eid, record=current, host=host)
                    record = turn.evidence.get("record")
                    phase = turn.phase
                    if phase == "gone":
                        out(f"❌ no Antigravity host session {eid or execution_id}")
                        return EXIT_ERROR
                    if phase == "done":
                        code, text = collection(record or {})
                        icon = "✅" if code == 0 else "❌" if code == EXIT_ERROR else "❓" if code == EXIT_UNKNOWN else "⚠️"
                        label = "done" if code == 0 else "NOT COLLECTED" if code == EXIT_ERROR else "UNKNOWN" if code == EXIT_UNKNOWN else "NEEDS ATTENTION"
                        out(f"{icon} {eid} {label}")
                        out(text[-tail:] if code == 0 else _wait_scalar(text))
                        if code != 0:
                            if record and (dline := _delivery_issue_line(record)):
                                out("   " + dline)
                            out(f"   inspect: oc.sh seat info {eid} --diagnostics")
                        if result_text is not None and code == 0:
                            result_text.append(text)
                        return code
                    if phase == "attention":
                        out(f"⚠️ {eid} NEEDS ATTENTION: {_wait_reasons(turn.reasons)}")
                        if record and (dline := _delivery_issue_line(record)):
                            out("   " + dline)
                        out(f"   inspect: oc.sh seat info {eid} --diagnostics")
                        return EXIT_ATTENTION
    except seat_turn._HandedOver as error:
        out(str(error))
        return oc_backend.EXIT_HANDED_OVER
    turn = seat_turn._card_turn(current, evidence=turn.evidence, watched=seat_turn._watched(eid))
    phase = turn.phase
    code = EXIT_UNKNOWN if phase == "unknown" else EXIT_RUNNING
    out(f"{'❓ UNKNOWN' if code == EXIT_UNKNOWN else '⏳ Still ' + phase}: {eid or execution_id}"
        f" · {_wait_reasons(turn.reasons)}; re-arm `{HINT} wait {eid or execution_id} --max {max_s:.0f}`. "
        "Native work was not stopped.")
    return code


# @beacon[
#   id=oc-agy@wait_turn,
#   slice_labels=opc-claude-seats,opc-host-callers,
#   kind=ast,
#   comment=Follow one socketless Neon's stored card versions with no state read or timer, holding prefix-resolution host gaps through changes to unknown at deadline, then collect its committed turn_reply on done after required delivery (waiting on a targeted message_uuid when given). Prints only outcome and reply on done (deduplicated reasons + info --diagnostics pointer on attention), checks the Manager doorbell on yields and held returns, and never closes or reaps the session.,
# ]
def wait_turn(execution_id: str, *, max_s: float = 540, host=None, out=print, poll: float = 5,
              sleep=time.sleep, clock=time.monotonic, superseded=None, tail: int = 1500,
              result_text=None, message_uuid: str | None = None) -> int:
    """Follow a socketless turn and collect its committed reply; result_text leaves the report verdict to its caller."""
    import seat_turn
    start = clock()
    deadline = start + max_s
    waiting_input = False
    try:
        with seat_turn._watch_holds(superseded, host=host, clock=clock):
            eid, host, early, gap = _resolve_prefix(
                execution_id, host=host, deadline=deadline, clock=clock, superseded=superseded, out=out)
            if early == EXIT_ERROR:
                return EXIT_ERROR
            if early == EXIT_UNKNOWN:
                out(f"❓ UNKNOWN: {execution_id} · {_wait_reasons((str(gap),))}; "
                    f"re-arm `{HINT} wait --fork {execution_id} --max {max_s:.0f}`.")
                return EXIT_UNKNOWN
            if host is None:
                try:
                    host = connect(wait=False)
                except (SeatError, OSError):
                    pass
            with seat_turn._watch_holds(superseded, host=host, clock=clock):
                for current in seat_turn.follow(eid, deadline=deadline):
                    waiting_input = False
                    seat_turn._check_handover(superseded)
                    turn = seat_turn.turn_end(eid, record=current, host=host)
                    record = turn.evidence.get("record")
                    phase = turn.phase
                    if phase == "gone":
                        out(f"❌ no Antigravity host session {eid or execution_id}")
                        return EXIT_ERROR
                    if phase == "done":
                        delivery = record.get("delivery") if isinstance(record, dict) else None
                        if not isinstance(delivery, dict) or type(delivery.get("required_incomplete")) is not bool:
                            out(f"❓ {eid} UNKNOWN: required delivery coverage is unavailable")
                            return EXIT_UNKNOWN
                        if delivery["required_incomplete"]:
                            out(f"⚠️ {eid} NEEDS ATTENTION: required tool delivery is incomplete")
                            if record and (dline := _delivery_issue_line(record)):
                                out("   " + dline)
                            out(f"   inspect: oc.sh seat info {eid} --diagnostics")
                            return EXIT_ATTENTION
                        target_mid = message_uuid or record.get("last_input_uuid")
                        try:
                            reply = turn_reply(host or connect(wait=False), eid, target_mid)
                        except (SeatError, OSError) as error:
                            out(f"❓ {eid} UNKNOWN: could not read turn reply ({error})")
                            return EXIT_UNKNOWN
                        if message_uuid and (not isinstance(reply, dict) or not reply.get("completed")):
                            waiting_input = True
                            continue
                        text = (reply or {}).get("text") if isinstance(reply, dict) and reply.get("completed") else ""
                        text = text.strip() if isinstance(text, str) else ""
                        if not text:
                            out(f"⚠️ {eid} NEEDS ATTENTION: turn completed without committed assistant reply text")
                            out(f"   inspect: oc.sh seat info {eid} --diagnostics")
                            return EXIT_ATTENTION
                        out(f"✅ {eid} done" if result_text is None else f"· {eid} turn ended")
                        out(text[-tail:])
                        if result_text is not None:
                            result_text.append(text)
                        return 0
                    if phase == "attention":
                        out(f"⚠️ {eid} NEEDS ATTENTION: {_wait_reasons(turn.reasons)}")
                        if record and (dline := _delivery_issue_line(record)):
                            out("   " + dline)
                        out(f"   inspect: oc.sh seat info {eid} --diagnostics")
                        return EXIT_ATTENTION
    except seat_turn._HandedOver as error:
        out(str(error))
        return oc_backend.EXIT_HANDED_OVER
    if waiting_input:
        out(f"⏳ Still waiting for input {message_uuid}: {eid}; re-arm `{HINT} wait --fork {eid} --max {max_s:.0f}`.")
        return EXIT_RUNNING
    turn = seat_turn._card_turn(current, evidence=turn.evidence, watched=seat_turn._watched(eid))
    phase = turn.phase
    code = EXIT_UNKNOWN if phase == "unknown" else EXIT_RUNNING
    out(f"{'❓ UNKNOWN' if code == EXIT_UNKNOWN else '⏳ Still ' + phase}: {eid or execution_id}"
        f" · {_wait_reasons(turn.reasons)}; re-arm `{HINT} wait --fork {eid or execution_id} --max {max_s:.0f}`.")
    return code


def _dedupe_reasons(reasons) -> list[str]:
    counts: dict[str, int] = {}
    for reason in reasons or ():
        text = str(reason)
        counts[text] = counts.get(text, 0) + 1
    return [f"{text} (×{n})" if n > 1 else text for text, n in counts.items()]


def _hhmm(ts) -> str:
    if isinstance(ts, (int, float)) and ts > 0:
        return time.strftime("%H:%M", time.localtime(ts))
    return "—"


def _delivery_issue_line(record: dict) -> str | None:
    report = record.get("delivery")
    if report is None:
        return "⚠️ delivery: unavailable · --diagnostics"
    if not isinstance(report, dict):
        return "⚠️ delivery: unreadable · --diagnostics"
    req_inc = report.get("required_incomplete")
    complete = report.get("complete")
    pending = report.get("observation_pending")
    if req_inc is False and complete is True and not pending:
        return None
    results = report.get("results") if isinstance(report.get("results"), list) else []
    total = report.get("total_results") if type(report.get("total_results")) is int else len(results)
    inc = report.get("incomplete_result_ids_count")
    if type(inc) is not int:
        ids = report.get("incomplete_result_ids")
        if isinstance(ids, list):
            inc = len(ids)
        else:
            inc = sum(1 for r in results if isinstance(r, dict) and r.get("state") != "delivered")
    states = report.get("states") if isinstance(report.get("states"), dict) else {}
    if not states and results:
        states = {}
        for r in results:
            if isinstance(r, dict):
                st = str(r.get("state") or "unknown")
                states[st] = states.get(st, 0) + 1
    state_str = ", ".join(f"{k}={v}" for k, v in list(states.items())[:5])
    if req_inc is True or complete is False:
        detail = f"{inc}/{total}" + (f": {state_str}" if state_str else "")
        return f"⚠️ delivery: incomplete ({detail}) · --diagnostics"
    if pending:
        return f"⏳ delivery: observation pending ({state_str or f'total={total}'}) · --diagnostics"
    if req_inc is None or complete is None:
        reason = report.get("reason") or report.get("observation_reason") or "status unknown"
        return f"⚠️ delivery: {reason} · --diagnostics"
    return None


def _is_committed_prose(row: dict) -> bool:
    return (isinstance(row, dict)
            and row.get("native_type") == "PLANNER_RESPONSE"
            and row.get("native_source") == "MODEL"
            and row.get("native_status") == "DONE"
            and isinstance(row.get("text"), str)
            and bool(row["text"].strip()))


def _tail_unavailable_reason(error: Exception) -> str:
    from claude_headless.errors import EVENT_NOT_RETAINED, ORDER_PENDING
    if isinstance(error, SeatError):
        if error.code == EVENT_NOT_RETAINED:
            return "conversation was forgotten"
        if error.code == ORDER_PENDING:
            return "order_pending"
    first = str(error).splitlines()[0][:180] if str(error) else ""
    return first or type(error).__name__


# @beacon[
#   id=oc-agy@info,
#   slice_labels=opc-neon-host,opc-claude-seats,
#   kind=ast,
#   comment=Concise status for one Antigravity execution: Room-sourced neutral DOCTRINE DRIFT and ordinary context with zero host context RPC, while raw records, delivery pages and the explicit host context RPC stay behind --diagnostics.,
# ]
def info(execution_id: str, *, host=None, turn: TurnEnd | None = None, out=print,
         tail: int = 0, diagnostics: bool = False) -> dict | None:
    """Concise status formatter for an Antigravity execution; raw host diagnostics require diagnostics=True."""
    import seat_turn
    from claude_headless.errors import EXECUTION_NOT_FOUND
    if turn is None:
        try:
            eid, backend, turn = seat_turn.read_state(execution_id, host=host)
        except seat_turn.HandleError as e:
            raise SeatError(e.message, code=e.code) from None
        out(seat_turn.format_state_line(eid, backend, turn))
        for reason in _dedupe_reasons(turn.reasons):
            out(f"   - {reason}")
        record = (turn.evidence or {}).get("record")
        if record is None:
            if turn.phase == "gone":
                raise SeatError(f"❌ no Antigravity host session {eid}", code=EXECUTION_NOT_FOUND)
            return None
    else:
        eid = exact_id(execution_id) or execution_id
        record = (turn.evidence or {}).get("record")
        if record is None:
            return None
    labels = record.get("labels") if isinstance(record.get("labels"), dict) else {}
    room_data = _room_session_data(eid)
    if labels.get("title"):
        out(f"   {labels['title']}")
    choices = record.get("choices") if isinstance(record.get("choices"), dict) else {}
    model_name = choices.get("applied_model") or choices.get("requested_model") or choices.get("native_model_id")
    effort = choices.get("applied_effort") or choices.get("requested_effort")
    model_str = f"{model_name} · {effort}" if (model_name and effort) else (model_name or None)
    bits = [f"socket={record.get('socket') or '—'}"]
    if record.get("program"):
        bits.append(f"program={record['program']}")
    if record.get("parent"):
        bits.append(f"parent={record['parent']}")
    if model_str:
        bits.append(f"model={model_str}")
    if record.get("generation") is not None:
        bits.append(f"gen {record['generation']}")
    launched = _hhmm(record.get("first_launched_at"))
    last_in = _hhmm(record.get("last_input_at"))
    if launched != "—":
        bits.append(f"launched {launched}")
    if last_in != "—":
        bits.append(f"last input {last_in}")
    usage = record.get("usage") if isinstance(record.get("usage"), dict) else {}
    inv = usage.get("invocation") if isinstance(usage.get("invocation"), dict) else {}
    if type(inv.get("step_index")) is int:
        bits.append(f"step {inv['step_index']}")
    if isinstance(usage.get("as_of"), (int, float)):
        active_hm = _hhmm(usage["as_of"])
        if active_hm != "—" and active_hm != last_in:
            bits.append(f"active {active_hm}")
    out("   " + " · ".join(bits))
    drift = room_data.get("prompt_drift")
    if isinstance(drift, (list, tuple)) and drift:
        out("   ⚠️  DOCTRINE DRIFT at launch (skipped prompt overrides or worker-only marker faults): "
            + ", ".join(str(x) for x in drift))
    room_ctx = room_data.get("context")
    if room_ctx is not None:
        out("   " + context_line(room_ctx))
    if fork := fork_cache(record):
        out("   " + fork["line"])
    if turn.error:
        out(f"   ❌ ended on error ({turn.error.get('category', 'unknown')}): {turn.error.get('text', '')}")
    work = record.get("work") if isinstance(record.get("work"), dict) else {}
    tasks_obj = work.get("tasks") if isinstance(work.get("tasks"), dict) else (
        record.get("tasks") if isinstance(record.get("tasks"), dict) else {})
    task_items = tasks_obj.get("items") if isinstance(tasks_obj.get("items"), list) else []
    running_tasks = [t for t in task_items if isinstance(t, dict) and t.get("state") in ("running", "pending", "unknown")]
    pending = record.get("pending_message_uuids")
    if pending is None:
        pending = record.get("pending_inputs")
    pending_n = len(pending) if isinstance(pending, list) else 0
    if running_tasks or pending_n:
        wbits = []
        if running_tasks:
            wbits.append(f"{len(running_tasks)} running task(s)")
        if pending_n:
            wbits.append(f"{pending_n} pending input(s)")
        out("   work: " + " · ".join(wbits))
    if dline := _delivery_issue_line(record):
        out("   " + dline)
    if tail and tail > 0:
        try:
            conn = host or connect(wait=False)
            last_mid = record.get("last_input_uuid")
            reply = turn_reply(conn, eid, last_mid) if last_mid else None
            reply_completed = isinstance(reply, dict) and reply.get("completed") is True
            reply_text = str(reply.get("text") or "").strip() if reply_completed else ""
            reply_end_step = reply.get("end_step") if reply_completed else None
            reply_gen = reply.get("generation") if isinstance(reply, dict) else record.get("generation")

            if reply_completed and reply_text:
                out("---")
                out(reply_text[-tail:])
                if type(reply_end_step) is int:
                    def _stop_wake(rows: list[dict]) -> bool:
                        return any(
                            r.get("generation") == reply_gen
                            and type(r.get("step_index")) is int
                            and r["step_index"] <= reply_end_step
                            for r in rows
                        )

                    tail_page = events_tail_until(conn, eid, _stop_wake)
                    wake_prose = None
                    for r in tail_page["rows"]:
                        if r.get("generation") != reply_gen or type(r.get("step_index")) is not int:
                            continue
                        if r["step_index"] <= reply_end_step:
                            continue
                        if (r.get("native_type"), r.get("native_source")) == ("USER_INPUT", "USER_EXPLICIT"):
                            break
                        if _is_committed_prose(r):
                            wake_prose = r["text"].strip()
                    if wake_prose:
                        out("---")
                        out("   after a background-task wake-up (its last word):")
                        out(wake_prose[-tail:])
            else:
                def _stop_prose(rows: list[dict]) -> bool:
                    return any(_is_committed_prose(r) for r in rows)

                tail_page = events_tail_until(conn, eid, _stop_prose)
                newest = next((r["text"].strip() for r in reversed(tail_page["rows"])
                               if _is_committed_prose(r)), None)
                in_progress = isinstance(reply, dict) and reply.get("completed") is False
                tool_only_done = reply_completed and not reply_text
                if newest:
                    if in_progress:
                        out("   (current turn in progress; latest committed reply:)")
                    elif tool_only_done:
                        out("   (last turn had no prose reply; previous committed reply:)")
                    else:
                        out("   (latest committed reply:)")
                    out("---")
                    out(newest[-tail:])
                else:
                    if in_progress:
                        out("   (current turn in progress; no committed prose reply in session)")
                    elif tool_only_done:
                        out("   (last turn had no prose reply; no committed prose reply in session)")
                    else:
                        out("   (no committed prose reply in session)")
        except (SeatError, OSError) as error:
            out(f"   (tail unavailable: {_tail_unavailable_reason(error)})")
    if diagnostics:
        out("--- diagnostics ---")
        out(f"native id {record.get('native_session_id') or 'unknown'} · socket {record.get('socket')} · "
            f"generation {record.get('generation')} · cwd {record.get('cwd')}")
        if isinstance(drift, (list, tuple)) and drift:
            out(f"prompt_drift: {', '.join(str(x) for x in drift)}")
        for key in ("choices", "hook_coverage", "last_input_uuid", "pending_message_uuids", "work", "usage"):
            out(f"{key}: {json.dumps(record.get(key), ensure_ascii=False)}")
        report = record.get("delivery")
        diag_host = host
        if diag_host is None and isinstance(report, dict):
            try:
                diag_host = connect(wait=False)
            except (SeatError, OSError):
                diag_host = None
        for line in delivery_lines(record, host=diag_host):
            out(line)
        diag_ctx = record.get("context")
        if diag_ctx is None and record.get("generation") is not None:
            try:
                dconn = diag_host or connect(wait=False)
                diag_ctx = call(dconn, "context", execution_id=eid, generation=record["generation"])
            except (SeatError, OSError) as error:
                diag_ctx = {"ok": False, "reason": str(error)}
        if diag_ctx is not None and not (diag_ctx.get("ok") is False and record.get("context") is None):
            out("context: " + json.dumps(diag_ctx, ensure_ascii=False, sort_keys=True))
        elif record.get("context") is None:
            out(f"context: unknown ({(diag_ctx or {}).get('reason') or 'unavailable'})")
    return record


def sessions_on_socket(socket: str, *, host=None) -> list[dict]:
    host = host or oc_backend.connect(require_seats=False, wait=False)
    if not supported(host):
        return []  # An older host has no native records; do not send it an unknown method.
    return sorted([r for r in records(host, socket=socket) if oc_backend.same_socket(r.get("socket"), socket)],
                  key=lambda r: r.get("created_at") or r.get("first_launched_at") or 0, reverse=True)


def deferred(handle: str, operation: str, *, out=print) -> int:
    """Honest refusal when a caller hits an older host lacking the requested Antigravity lifecycle operation."""
    out(f"Antigravity native {operation} is unavailable on this host. "
        f"The existing id {handle}, socket Result and host evidence are retained. Nothing was replaced, replayed "
        f"or sent to another backend; inspect `{HINT} info {handle}`.")
    return EXIT_ERROR


# @beacon[
#   id=oc-agy@main,
#   slice_labels=opc-claude-seats,opc-neon-host,
#   kind=ast,
#   comment=The `oc.sh agy` command line: one verb per library entry, so the CLI never carries a second implementation. resume-frontend calls resume_frontend with its typed dict result, prints it as JSON on --json or as one status line, and exits 1 on any refusal.,
# ]
def main(argv=None) -> int:
    """``oc.sh agy ‹verb› …``: the library entry behind each command, and its typed result."""
    parser = argparse.ArgumentParser(prog="oc.sh agy", description="Antigravity native seat commands")
    verbs = parser.add_subparsers(dest="verb", required=True)
    resume = verbs.add_parser("resume-frontend",
                              help="resume a closed execution's frontend in place (reopen is never requested)")
    resume.add_argument("execution_id")
    resume.add_argument("--json", action="store_true", help="print the typed result as JSON")
    args = parser.parse_args(argv)
    if args.verb == "resume-frontend":
        result = resume_frontend(args.execution_id, reopen=False)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        elif result.get("ok"):
            print(f"✅ {result['execution_id']}: frontend resumed (generation {result.get('generation')})")
        else:
            print(f"❌ {result['execution_id']}: resume_failed: {result.get('detail')}; nothing was sent")
        return 0 if result.get("ok") else 1
    parser.error(f"unknown verb {args.verb!r}")
    return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
