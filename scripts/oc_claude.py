#!/usr/bin/env python3
r"""oc_claude.py — Claude Code sessions (seats, quick workers, helpers, Conductors) through the local headless host:
the Claude half behind the oc_* scripts (overnight build U1a, plan [ap:0OP1FK]; routing and quota in oc_backend.py).

A Claude session is ONE host conversation with a non-Manager role, started through the host's own client
(claude_headless.client); its id is `cc-<uuid>`. No Claude behaviour lives in oc_client.py (OpenCode's client).

  start      launch (role worker|helper|base|conductor) → wait until `ready` with the initial settings read back → send
             the first message → wait for Claude's exact echo (acknowledged). Prints `cc-…` as soon as it exists. The
             quota guard runs first (exit 6 quota · 7 seat cap). Nothing here ever times out a Claude turn: the budgets
             below bound only how long this script watches, and an unready seat is reported, never killed. With
             fork_from (oc_seat fork --base cc-…) it starts a native FORK of a base: its whole conversation, same
             cwd, role and stored prompt; `info`/`wait` then name the base and the fork's first-turn cache HIT/MISS.
  status     the computed phase of one session (its turn end, seat_turn.turn_end's Claude adapter _read_turn): starting ·
             running · recovering · done · attention · gone (archived) · unknown
  wait       internal/non-Manager: 0 done (prints the result) · 2 still running · 4 needs attention (an escalation, a failed
             recovery, an input that never completed, a turn that ended on an error) · 5 UNKNOWN (ownership or the host
             unreachable; never "done") ·
              9 a Manager's doorbell handed over to a newer Manager (through oc_seat wait; oc_doorbell.py).
              At a proven Manager CLI boundary, running and handed over instead exit 0 with the outcome first;
              re-arm only running, stop on handover. Real attention and UNKNOWN remain non-zero.
             Surfaces pending escalations, a scheduled recovery (e.g. Max quota exhausted, resets 14:00) and the quota.
  info       everything about one session: labels, model, context (previous completed call), quota, last result
  follow-up  one more message to an IDLE seat (host Send is idle-only): context check first (exit 3 at/past target),
             host `resume` (same UUID) when its process was collected or exited, then send and confirm
  socket     every Claude session ever started on one socket, newest first
  cancel     the fallback switch: cancel a scheduled recovery (it would wake the seat hours later and race the fallback)
             and close the seat's input; a busy seat is refused (interrupting seats is not wired yet)
  resolve    the way out of a stuck seat, one selector: an escalation (--incident, --all-escalations), a recovery with the
             inputs it covered (--recovery), the inputs no process can answer any more (--release-input, never
             replayed), or a durability failure once storage works again (--clear-infrastructure)
  quota      the Max quota line and the busy seats · route AGENT|MODEL → which backend runs it

From WSL: bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh claude ‹verb› …
Point at another host (tests, an isolated smoke host): OC_CLAUDE_HOST_SOCKET=/short/path/host.sock.
Every --prompt, --system-prompt and --note also takes --X-file FILE ('-' is stdin): use it, or a quoted
heredoc, for long prose and for any text holding $, a backtick or a quote.
The task itself is judged from the socket's ## Result, never from exit 0.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from claude_headless.client import list_all
from claude_headless.catalog.rules import has_fault

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_common import prose_flag  # noqa: E402  — the one prose flag funnel
import oc_backend  # noqa: E402
from oc_backend import (_CANONICAL, EXIT_ATTENTION, EXIT_CONTEXT, EXIT_DONE, EXIT_ERROR, EXIT_NO_HOST,  # noqa: E402
                        EXIT_HANDED_OVER, EXIT_RUNNING, EXIT_UNKNOWN, LAUNCH_ROLES, HostConnection, SeatBusy, SeatError, backend_for,
                        claude_launch_choice, account_text, selected_account, asks_questions, busy_sessions,
                        conductor_fork,
                        cursor_seq, host_socket, hhmm, is_claude_handle, load_settings, quota_guard, quota_line,
                        quota_rows, quota_snapshot, question_pages, report, resolve_claude_id, same_socket, seat_busy,
                        start_lock)
import oc_doorbell  # noqa: E402  (the one wake line; imports nothing of this module at load)


def connect(*args, **kwargs):
    """Thin module-level delegate to oc_backend.connect so patches on either oc_claude or oc_backend take effect."""
    return oc_backend.connect(*args, **kwargs)

HINT = "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh claude"
"""How messages name a follow-on command; a wrapping script (oc_seat, U1b) may set its own."""

RULE = "-" * 96
READY_BUDGET = 3600.0  # how long start/follow-up watch a launch become ready before handing it back (never a kill)
UNSENT_GRACE = READY_BUDGET + 300.0   # start's own observation budgets (ready + acknowledgement 120 s) plus margin
BACKGROUND_BUSY_KINDS = frozenset({"background_tasks", "wake_pending", "watches"})


class NotSent(SeatError):
    """Nothing of this message reached the host: a failure before its Send or steer (a resume, the readiness watch, a
    model switch), or that Send or steer itself failed before any write (``lost`` False: never sent, or refused). Its
    caller may send the message again, once (the Door refuses it, freeing its key; ``oc_steer`` says NOT SENT). A call
    that may have written is never this: it stays unknown and is reconciled by its message UUID, never resent."""


def not_sent(error: SeatError, tail: str = "") -> NotSent:
    """``error`` (a SeatError met before anything of the message was written) as NotSent, its words and codes kept."""
    if isinstance(error, NotSent) and not tail:
        return error
    return NotSent(f"{error}{tail}", error.exit_code, code=error.code, error=error.error, backend=error.backend)


def pass_ready_budget(watch: float | None = None) -> float:
    """The readiness watch's budget on a send path: ``READY_BUDGET``, as ever, outside a keeper pass; inside one, the
    caller's own watch (the Door's ``ClaudeAdapter.STEER_WATCH``, which the keeper's relay passes as --deliver-wait),
    never more than ``READY_BUDGET``; ``wait_ready`` then keeps it within what remains on the pass's Claude host leg."""
    from workflowy_invocation import current_pass_deadline
    if watch is None or current_pass_deadline() is None:
        return READY_BUDGET
    return min(float(watch), READY_BUDGET)


# ------------------------------------------------------------------------------------ reading a record

def describe(record: dict) -> str:
    """'worker · ⚡ quick · quick-opus55-high (claude-opus-5-5 · high)'."""
    labels = record.get("labels") or {}
    kind = labels.get("kind") or record.get("role") or "?"
    bits = [str(record.get("role") or "?")]
    if kind != record.get("role"):
        bits.append(str(kind))
    if labels.get("quick"):
        bits.append("⚡ quick")
    model = f"{record.get('requested_model') or '?'} · {record.get('requested_effort') or '?'}"
    bits.append(f"{record.get('agent') or '—'} ({model})")
    return " · ".join(bits)


def _busy_items(record: dict) -> list[tuple[str, str]]:
    """Typed ``(kind, reason)`` pairs for every active work marker on a host record."""
    items: list[tuple[str, str]] = []
    if record.get("state") in ("launching", "initializing"):
        items.append(("starting", "starting (native initialize and settings readback)"))
    if record.get("pending_message_uuids"):
        items.append(("pending_input", "accepted input awaiting its result"))
    if record.get("owner") in ("host", "draining"):
        if record.get("native_session_state") in ("running", "requires_action"):
            items.append(("native_turn", f"native turn {record['native_session_state']}"))
        tasks = record.get("background_tasks") or {}
        if tasks or record.get("background_unsettled"):
            items.append(("background_tasks", f"{len(tasks) or 'unsettled'} background task(s)"))
        elif record.get("native_wake_pending"):
            # The host's marker: a background task ended while the turn was closed, so Claude Code is about to
            # start a wake-up turn for it. Without it the gap before that turn reads as done (the false doorbell).
            items.append(("wake_pending", "a background task ended; its wake-up turn is due"))
        if record.get("native_retry_active"):
            retry = record.get("last_retry") or {}
            items.append(("native_retry",
                          f"native API retry {retry.get('attempt', '?')}/{retry.get('max_retries', '?')} "
                          f"({retry.get('error_status') or 'error'})"))
        if record.get("native_queued_turns"):
            items.append(("queued_turns", f"{record['native_queued_turns']} native queued turn(s)"))
    watched = _owned_watches(record.get("execution_id"))
    if watched:   # stage 2 (spec VXED27 §18): the Switchboard wakes it when a watched session ends, as a background
        items.append(("watches", f"{watched} {WATCHES}"))   # task's end wakes it: it reads exactly as holding a background wait
    return items


def busy_reasons(record: dict) -> list[str]:
    return [reason for _kind, reason in _busy_items(record)]


WATCHES = "open Switchboard watch(es)"
"""Display suffix for stage 2's owned watches; _read_turn reads the typed 'watches' busy kind, never this text."""


def _owned_watches(execution_id: str | None) -> int:
    """engine.switchboard.owned_watches for one session (0 without the engine, or a store it cannot read)."""
    try:
        from engine.switchboard import owned_watches
        return owned_watches(execution_id)
    except Exception:  # noqa: BLE001 — a watch nobody can confirm never hides a stop
        return 0


def released(receipt: dict) -> bool:
    return bool(receipt.get("superseded_by_recovery") or receipt.get("released_by_reconnect")
                or receipt.get("released_by_operator"))


# @beacon[
#   id=oc-claude@undelivered,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Item 108: the pending inputs no process will answer as they stand, read off their receipts: withheld (never written; nothing reached the agent) or uncertain while the session is not working on a turn. Read only while it is not visibly working, so a running turn costs no extra host read; nothing is resent or released.,
# ]
def undelivered(host: HostConnection, eid: str, record: dict, *, wait: bool | None = None) -> list[dict]:
    """The receipts of this session's pending inputs that will not be answered as they stand: every ``withheld`` one
    (never written: nothing reached the agent) and every ``uncertain`` one (it may never have reached it). After a host
    crash, adoption leaves such an input pending and never resends it (item 108), so `pending_message_uuids` alone
    reads "running" for ever. While the process is visibly working on a turn (native running or requires_action),
    nothing is read: that turn answers its own input. Otherwise one receipt read per pending input."""
    pending = record.get("pending_message_uuids") or []
    if not pending or (record.get("owner") in ("host", "draining")
                       and record.get("native_session_state") in ("running", "requires_action")):
        return []
    stuck = []
    for mid in pending:
        receipt = host.call("receipt", execution_id=eid, message_uuid=mid,
                            **({'wait': wait} if wait is not None else {})) or {}
        if receipt.get("status") in ("withheld", "uncertain") and not receipt.get("completed"):
            stuck.append(receipt)
    return stuck


def undelivered_line(record: dict, receipt: dict) -> str:
    """One plain line for one such input, naming the way out: the host's `release_input` (never replayed)."""
    mid, eid = receipt.get("message_uuid"), record.get("execution_id")
    release = f"`{HINT} resolve {eid} --release-input --note-file ‹file›`"
    if receipt.get("status") == "withheld":
        return (f"its input {mid} was never delivered: nothing reached the agent (withheld; never resent). Release it "
                f"({release}), then send it again: a new Send gets a new message UUID")
    return (f"its input {mid} may not have reached the agent (uncertain; never resent): inspect the conversation, then "
            f"release it ({release})")


# @beacon[
#   id=oc-claude@_seat_phase_typed,
#   slice_labels=opc-seat-lifecycle,
#   kind=ast,
#   comment=Core Claude host-record phase decision tree: unknown on host fault or lost ownership, attention on quota_halt/launch failure/stuck inputs/escalations/unsent past grace, recovering on pending recovery, running on _busy_items or draining, else done.,
# ]
def _seat_phase_typed(record: dict, *, recovery: dict | None = None, receipt: dict | None = None,
                      now: float | None = None, stuck: list[dict] | None = None) -> tuple[str, list[str], tuple[str, ...]]:
    """The record's phase, plain reasons, and typed busy kinds (first half of a turn end; ``_read_turn`` adds waiting
    and turn-end errors)."""
    owner, state = record.get("owner"), record.get("state")
    if has_fault(record):  # catalog.rules.has_fault: the one copy, the card's fault column ([ap:BQKQDF] 51)
        return "unknown", [f"host durability failure ({record.get('infrastructure_error') or 'incident unpersisted'}); "
                           "inspect the host's private state. Once storage works again: "
                           f"`{HINT} resolve {record.get('execution_id')} --clear-infrastructure --note-file ‹file›`"], ()
    if owner == "unknown" or state == "ownership_unknown":
        return "unknown", ["ownership unknown: the host lost sight of this Claude process (a host restart or crash); "
                           "its work may still land in Workflowy"], ()
    halt = record.get("quota_halt")
    if isinstance(halt, dict) and halt.get("generation") == record.get("generation"):
        return "attention", [quota_halt_text(record, halt)], ()
    rid = record.get("pending_recovery")
    if rid:
        status = (recovery or {}).get("status")
        if status == "blocked":
            return "attention", [f"automatic recovery {rid} is blocked ({(recovery or {}).get('failure') or 'see incidents'})"], ()
        if status == "scheduled":
            return "recovering", [recovery_text(recovery, record)], ()
        return "recovering", [f"automatic recovery {rid} {status or 'pending'}: the host is sending one `continue`"], ()
    if state in ("launching", "initializing"):
        return "starting", ["native initialize and settings readback"], ()
    if state in ("launch_blocked", "launch_failed"):
        return "attention", [f"launch {state.replace('_', ' ')}" + (" (the native initialize did not confirm Max, or "
                             "overage/API billing was observed)" if state == "launch_blocked" else "")], ()
    if state == "ready" and (record.get("setting_control_pending") or record.get("settings_mismatch")) \
            and not record.get("last_input_uuid"):
        if record.get("settings_mismatch"):
            return "attention", ["the initial settings readback did not verify the requested model/effort"], ()
        return "starting", ["initial settings readback"], ()
    busy_items = _busy_items(record)
    if stuck:  # item 108: pending, yet no process will answer it as it stands (never resent)
        return "attention", [undelivered_line(record, pending) for pending in stuck], ()
    if busy_items:
        return "running", [reason for _kind, reason in busy_items], tuple(kind for kind, _reason in busy_items)
    if owner == "draining":
        return "running", ["the process exited; its output is still draining"], ()
    escalations = record.get("pending_escalations") or []
    if escalations:
        return "attention", [f"{len(escalations)} pending escalation(s) awaiting a disposition (a follow-up is still "
                             "accepted and records them on its receipt)"], ()
    if record.get("recovery_attempt_failed"):
        return "attention", ["an automatic recovery failed; inspect, then resolve it"], ()
    if not record.get("last_input_uuid"):
        launched = record.get("first_launched_at")
        now = time.time() if now is None else now
        if owner == "host" and isinstance(launched, (int, float)) and now - launched < UNSENT_GRACE:
            return "starting", ["ready; its first message is being sent"], ()
        return "attention", ["no input was ever sent to this session"], ()
    if receipt is not None and not receipt.get("completed"):
        return "attention", [_unfinished(receipt)], ()
    if owner == "host" and record.get("native_state_required") and record.get("native_session_state") != "idle":
        return "running", [f"waiting for the native idle state ({record.get('native_session_state') or 'unknown'})"], ()
    return "done", [], ()


def quota_halt_text(record: dict, halt: dict) -> str:
    """The one line `wait`/`info`/`sessions` give a session halted for a usage-limit lockout (host quota_halt): the
    reset and the follow-up that resumes it on a login with quota. Nothing resumes it automatically."""
    done = {"interrupting": "the host is ending its turn", "failed": "the host could not end its turn yet (see "
            "incidents)", "closing": "its turn ended; its process is closing", "closed": "its turn ended and its "
            "process closed"}.get(halt.get("status"), "its turn ended")
    return (f"⛔ HALTED: Max usage limit reached ({halt.get('rate_limit_type') or '?'}, resets "
            f"{hhmm(halt.get('resets_at'))}); {done}. Nothing resumes it automatically. Once a login with "
            f"quota is active, a follow-up (`oc.sh claude follow-up {record.get('execution_id')} --prompt-file ‹file› "
            "--no-wait`) continues the same conversation as a new generation on that login")


def recovery_text(recovery: dict | None, record: dict) -> str:
    recovery = recovery or {}
    due = recovery.get("due_at")
    when = f"at {hhmm(due)}" if isinstance(due, (int, float)) else "when due"
    reason = recovery.get("reason") or "?"
    info = record.get("last_rate_limit_info") or {}
    if reason == "terminal_error" and info:
        kind = info.get("rateLimitType") or "quota"
        return (f"⏸️ Max quota exhausted ({kind}), resets {hhmm(info.get('resetsAt'))}; the host continues automatically "
                f"{when} (one `continue`). To switch to a fallback instead: `{HINT} cancel {record.get('execution_id')}`")
    if reason == "crash":
        return f"the process exited mid-turn; the host resumes the same conversation and sends one `continue` {when}"
    return f"a terminal capacity/quota error: the host sends one `continue` {when} ({recovery.get('delay_basis') or '?'})"


def _unfinished(receipt: dict) -> str:
    """The one line for an input whose receipt will not complete as it stands: withheld (never delivered), released
    (superseded), or otherwise uncertain."""
    if receipt.get("status") == "withheld":
        return (f"its newest input was never delivered: nothing reached the agent (withheld; never resent)"
                f"{'; it was released' if released(receipt) else ''}")
    if released(receipt):
        return f"its newest input was superseded and never completed (status {receipt.get('status')})"
    return f"its newest input never completed (receipt {receipt.get('status')}); effects uncertain"


def _last_result(receipt: dict | None) -> dict | None:
    """The newest primary (user-origin) result on a receipt; background task notifications are skipped."""
    from claude_headless.supervision import user_origin
    rows = [r for r in (receipt or {}).get("results") or [] if user_origin(r.get("origin"))]
    return rows[-1] if rows else None


def _wake_result(record: dict) -> dict | None:
    """The session's last word when it came from a background-task wake-up (a Conductor's doorbell turn, which has no
    input of its own, so it is on no receipt): the host's `state` answers the newest such result as
    `last_synthetic_result` (an older host kept them all as `synthetic_results`), and the newest result of all is the
    one whose cursor is the record's `last_result_cursor`."""
    last = record.get("last_result_cursor")
    if not last:
        return None
    rows = [record["last_synthetic_result"]] if isinstance(record.get("last_synthetic_result"), dict) else []
    return next((r for r in reversed(rows + list(record.get("synthetic_results") or [])) if r.get("cursor") == last),
                None)


def _turn_error(result: dict | None) -> tuple[dict, str] | None:
    """How a turn whose result is ``result`` ended, when on an error the host recorded (``is_error`` or
    ``terminal_error``): ``({"category", "text"}, line)``, the category the host's classifier recorded
    (supervision.classify_result; ``interrupted`` for an authorized interrupt, ``unknown`` when it recorded none), the
    text the category, native reason and result on one line, the line ``its turn ended on an error (category ·
    reason): text``. None for a clean end or no result. The error's words never decide."""
    if not result or not (result.get("is_error") or result.get("terminal_error")):
        return None
    why = " · ".join(dict.fromkeys(str(k) for k in (result.get("category"), result.get("terminal_reason")) if k))
    why = why or str(result.get("subtype") or "unknown")
    text = " ".join(str(result.get("result") or "").split())[:300]
    return ({"category": str(result.get("category") or "unknown"), "text": why + (f": {text}" if text else "")},
            f"its turn ended on an error ({why})" + (f": {text}" if text else ""))


def _input_turn(receipt: dict):
    """The turn on one input, judged from its receipt alone (nothing is read; a background-task wake-up after it is
    another turn): running until it completes, attention when it will not as it stands (``_unfinished``) or ended on an
    error, else done."""
    from seat_turn import TurnEnd
    result = _last_result(receipt)
    evidence = {"receipt": receipt, "result": result}
    if not receipt.get("completed"):
        if receipt.get("status") in ("withheld", "uncertain", "cancelled", "stale") or released(receipt):
            return TurnEnd("attention", None, (_unfinished(receipt),), evidence)
        return TurnEnd("running", None, (), evidence)
    found = _turn_error(result)
    return TurnEnd("attention", found[0], (found[1],), evidence) if found else TurnEnd("done", None, (), evidence)


# @beacon[
#   id=oc-claude@_read_turn,
#   slice_labels=opc-claude-seats,opc-seat-lifecycle,opc-claude-host-sessions,
#   kind=ast,
#   comment=Full Claude turn-end oracle for seat_turn, status, and wait: maps archived records to gone, reads recovery/undelivered/receipt, runs _seat_phase_typed, promotes idle BACKGROUND_BUSY_KINDS (background_tasks, wake_pending, watches) to waiting, populates owner and resumable, and escalates recorded result errors via _turn_error to attention.,
# ]
def _read_turn(execution_id: str, *, host=None, record: dict | None = None, wait: bool | None = None):
    """How the session's newest turn ended, as a ``seat_turn.TurnEnd``. ``record``: the host record the caller holds
    (else read through ``host``); through ``host`` the rest is read (``wait`` its policy, None the connection's own);
    with a record and no host nothing is read. Raises whatever the host raises: a caller that must never raise asks
    ``_turn_end``."""
    from seat_turn import TurnEnd
    w = {} if wait is None else {"wait": wait}
    if record is None:
        record = host.call("state", execution_id=execution_id, **w)
        if not isinstance(record, dict):
            return TurnEnd("unknown", None, ("the host returned no session record",))
    owner = record.get("owner")
    if record.get("archived"):
        return TurnEnd("gone", None, ("its Claude session is archived",), {"record": record},
                       owner=owner, resumable=False)
    busy, recovery, receipt, stuck = seat_busy(record), None, None, []
    if host is not None:
        recovery = _recovery(host, execution_id, record, wait=wait)
        stuck = undelivered(host, execution_id, record, wait=wait) if busy else []
        receipt = None if busy else _receipt(host, execution_id, record, wait=wait)
    phase, reasons, busy_kinds = _seat_phase_typed(record, recovery=recovery, receipt=receipt, stuck=stuck)
    if (phase == "running" and not record.get("pending_message_uuids")
            and busy_kinds and set(busy_kinds) <= BACKGROUND_BUSY_KINDS
            and (record.get("native_session_state") == "idle" or set(busy_kinds) == {"watches"})):
        phase = "waiting"   # its turn ended on background tasks, a due wake, or owned watches: each wakes it
    result = _wake_result(record) or _last_result(receipt)
    error = None
    if phase in ("done", "attention"):
        found = _turn_error(result)
        if found:   # the host's own attention reading (a halt, an escalation) stays first
            error, phase, reasons = found[0], "attention", [*reasons, found[1]]
    resumable = bool(owner == "gone" and record.get("last_input_uuid")
                     and record.get("state") not in ("launch_failed", "launch_blocked"))
    return TurnEnd(phase, error, tuple(reasons),
                   {"record": record, "receipt": receipt, "recovery": recovery, "result": result,
                    "busy_kinds": busy_kinds},
                   owner=owner, resumable=resumable)


# @beacon[
#   id=oc-claude@_turn_end,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=seat_turn.turn_end for a Claude session, never raising: a given receipt is that input's turn (_input_turn: nothing read); else _read_turn over the given record and host, or through a new connection's one fast attempt when nothing is given. A host that cannot be read is unknown (never done); an id the host does not know is gone.,
# ]
def _turn_end(execution_id: str, *, host=None, record: dict | None = None, receipt: dict | None = None):
    """``seat_turn.turn_end`` for a Claude session (see that module): never raises."""
    from seat_turn import TurnEnd
    if receipt is not None:
        return _input_turn(receipt)
    try:
        if record is None and host is None:
            host = connect(require_seats=False, wait=False)
        return _read_turn(execution_id, host=host, record=record)
    except Exception as error:  # noqa: BLE001 — a host that cannot be read decides nothing
        from claude_headless.errors import EXECUTION_NOT_FOUND, error_code
        if error_code(error) == EXECUTION_NOT_FOUND and not getattr(error, "lost", False):
            return TurnEnd("gone", None, ("its Claude session is gone",))
        return TurnEnd("unknown", None, (f"the Claude host is unreachable: {' '.join(str(error).split())[:200]}",))


def _recovery(host: HostConnection, eid: str, record: dict, *, wait: bool | None = None) -> dict | None:
    rid = record.get("pending_recovery")
    if not rid:
        return None
    return next((r for r in host.call("recoveries", execution_id=eid, **({'wait': wait} if wait is not None else {}))
                 or [] if r.get("recovery_id") == rid), None)


def _receipt(host: HostConnection, eid: str, record: dict, *, wait: bool | None = None) -> dict | None:
    mid = record.get("last_input_uuid")
    return host.call("receipt", execution_id=eid, message_uuid=mid,
                     **({'wait': wait} if wait is not None else {})) if mid else None


def _resolve(handle: str, host: HostConnection | None, *, wait: bool = False) -> tuple[HostConnection, str]:
    host = host or connect(require_seats=False, wait=wait)
    if wait and isinstance(host, HostConnection):
        host.wait = True  # A required operation may have been handed a raw observation connection.
    if not is_claude_handle(handle):
        raise SeatError(f"❌ {handle!r} is not a Claude id (cc-…); OpenCode ids go through oc_seat")
    return host, resolve_claude_id(handle, host, wait=wait)


# @beacon[
#   id=oc-claude@status,
#   slice_labels=opc-claude-seats,opc-seat-lifecycle,
#   kind=ast,
#   comment=Exposes the Claude turn phase and reasons from _read_turn alongside the host busy predicate and retained diagnostics; waiting remains a distinct phase even when busy is true.,
# ]
def status(execution_id: str, *, host: HostConnection | None = None, wait: bool = False) -> dict:
    host, eid = _resolve(execution_id, host, wait=wait)
    turn = _read_turn(eid, host=host, wait=wait)
    record, recovery, receipt = (turn.evidence.get(k) for k in ("record", "recovery", "receipt"))
    if record is None:   # the host answered no record: nothing to describe
        raise SeatError(f"❌ Claude host state for {eid}: {'; '.join(turn.reasons)}", EXIT_UNKNOWN)
    phase, reasons = turn.phase, list(turn.reasons)
    return {"execution_id": eid, "phase": phase, "reasons": reasons, "busy": seat_busy(record),
            "labels": record.get("labels") or {}, "role": record.get("role"), "agent": record.get("agent"),
            "model": record.get("requested_model"), "effort": record.get("requested_effort"),
            "program": record.get("program"), "socket": record.get("socket"), "parent": record.get("parent"),
            "owning_conductor": record.get("owning_conductor"), "generation": record.get("generation"),
            "state": record.get("state"), "owner": record.get("owner"),
            "pending_escalations": record.get("pending_escalations") or [], "recovery": recovery,
            "last_input_uuid": record.get("last_input_uuid"), "last_result": _last_result(receipt),
            "record": record}


# ------------------------------------------------------------------------------------ start

def _validate_launch(*, model: str, effort: str, role: str, cwd: str, prompt: str, system_prompt: str | None,
                     context_target: float | None, labels: dict | None, fork: bool = False) -> dict | None:
    from claude_headless.host import validate_labels
    from claude_headless.launch import EFFORT_LEVELS, _validated_model
    if role not in LAUNCH_ROLES:
        raise SeatError(f"❌ role {role!r}: a script starts {'|'.join(LAUNCH_ROLES)} only (Managers are the pane's)")
    try:
        _validated_model(model)
    except ValueError as e:
        raise SeatError(f"❌ {e}") from None
    if effort not in EFFORT_LEVELS:
        raise SeatError(f"❌ effort {effort!r}: one of {'|'.join(EFFORT_LEVELS)}")
    if not isinstance(prompt, str) or not prompt.strip():
        raise SeatError("❌ the first message is empty: nothing started")
    if not isinstance(system_prompt, str) and not (fork and system_prompt is None):
        raise SeatError("❌ system_prompt must be text (a fork may omit it: its base's is used)")
    if not Path(cwd).is_absolute() or not Path(cwd).is_dir():
        raise SeatError(f"❌ cwd {cwd!r} must be an existing absolute directory")
    if context_target is not None and not (isinstance(context_target, (int, float)) and 0 < context_target <= 1):
        raise SeatError(f"❌ context target {context_target}: a fraction of the window above 0 and at most 1")
    try:
        return validate_labels(labels)
    except ValueError as e:
        raise SeatError(f"❌ {e}") from None


# @beacon[
#   id=oc-claude@wait_ready,
#   slice_labels=opc-claude-seats,opc-claude-host-sessions,
#   kind=ast,
#   comment=Observes launch/settings and Workflowy readiness with fast host attempts inside the existing ready budget; a host gap stays pending. Preserves fixed background forks with no startup turn and legacy result/idle proofs; never kills or resends. Inside a keeper pass the watch is the pass's own: its budget is at most what remains on the pass's Claude host leg, its waiting is charged to that leg, and one that runs out is counted there (host_cut) rather than tripping it, so the caller's step goes again next pass (a spent total still trips the leg, as ever).,
# ]
def wait_ready(host: HostConnection, eid: str, *, budget: float = READY_BUDGET, out: Callable = print,
               poll: float = 0.5, sleep: Callable = time.sleep, clock: Callable = time.monotonic,
               fork_start: bool = False) -> dict:
    """Observe readiness within one budget, including host gaps; never deadline native work.

    Only fork_start also requires native input readiness. A fixed background fork has no
    startup turn; a legacy notice needs its result followed by an idle PUSH.

    Inside a keeper pass (``workflowy_invocation.pass_deadline``) the budget is at most what remains on the pass's
    Claude host leg (callers on the keeper's send path pass ``pass_ready_budget``: the Door's few seconds), the
    watch's time is charged to that leg, and a watch that runs out is counted on it (``host_cut``) rather than tripping
    it: the host answered, the session is not ready yet, nothing was sent, and the caller's step goes again next pass.
    A watch that spends the leg's whole total still trips it, as any spent total does.
    """
    from workflowy_invocation import current_pass_deadline
    deadline = current_pass_deadline()
    if deadline is None:
        return _watch_ready(host, eid, budget, out=out, poll=poll, sleep=sleep, clock=clock, fork_start=fork_start)
    with deadline.host_timed():
        return _watch_ready(host, eid, min(budget, deadline.host_remaining()), out=out, poll=poll, sleep=sleep,
                            clock=clock, fork_start=fork_start, deadline=deadline)


def _watch_ready(host: HostConnection, eid: str, budget: float, *, out: Callable, poll: float, sleep: Callable,
                 clock: Callable, fork_start: bool, deadline=None) -> dict:
    """wait_ready's watch; ``deadline``: the keeper pass's, whose host leg is told of a watch that runs out."""
    t0 = clock()
    shown = 0
    while True:
        try:
            record = host.call("state", execution_id=eid, wait=False)
        except SeatError as error:
            if error.exit_code not in (EXIT_NO_HOST, EXIT_UNKNOWN) and not error.lost:   # a host or Reader gap waits
                raise
            waited = clock() - t0
            if waited >= budget:
                if deadline is not None:
                    deadline.host_cut()
                # This is an observation failure, not a failed fork input. In particular
                # its live-count slot must not be released merely because the host is away.
                raise SeatError(f"❓ {eid}: Claude host UNKNOWN after {budget:.0f}s of readiness observation; "
                                "nothing sent or stopped; inspect the same session when the host returns",
                                EXIT_UNKNOWN) from None
            if waited >= shown + 30:
                shown += 30
                out(f"   … {eid} pending: Claude host unavailable after {waited:.0f}s (not a worker failure)")
            sleep(min(poll, max(0.0, budget - waited)))
            continue
        state = record.get("state")
        if (state == "ready" and not record.get("setting_control_pending") and not record.get("settings_mismatch")
                and (not record.get("workflowy_readiness_required") or record.get("workflowy_ready") is True)
                and (not fork_start or _fork_input_ready(record))):
            if record.get("settings_unverified"):
                out(f"⚠️  {eid}: {record.get('settings_unverified_disclosure') or 'settings unverified'} — sending "
                    f"anyway (nothing names a different model or effort); `{HINT} info {eid}` shows it")
            return record
        if record.get("settings_mismatch"):
            raise SeatError(f"❌ {eid}: the initial settings readback did not verify {record.get('requested_model')} · "
                            f"{record.get('requested_effort')}; nothing was sent. Inspect `{HINT} info {eid}`, then "
                            f"`{HINT} cancel {eid}`.", EXIT_ATTENTION)
        if state not in ("launching", "initializing", "ready"):
            raise SeatError(f"❌ {eid} did not become ready (state {state}, owner {record.get('owner')}); nothing was "
                            f"sent. Inspect `{HINT} info {eid}`.", EXIT_ATTENTION)
        waited = clock() - t0
        if waited >= budget:
            if deadline is not None:
                deadline.host_cut()
            if fork_start:
                raise SeatError(f"❌ {eid}: its fork startup is not ready for input after {budget:.0f}s of observation "
                                f"(host state {state}, native state {record.get('native_session_state') or 'unknown'}, "
                                f"startup turn {'open' if record.get('primary_turn_open') else 'not confirmed finished'}); "
                                "nothing was delivered")
            raise SeatError(f"❌ {eid} is not ready after {budget:.0f}s of observation (state {state}); nothing was "
                            "sent and nothing was stopped. Inspect `{0} info {1}`; `{0} cancel {1}` closes it once ready."
                            .format(HINT, eid), EXIT_UNKNOWN)
        if waited >= shown + 30:
            shown += 30
            mcp = ((record.get('workflowy_status') or {}).get('status') or 'connecting'
                   ) if record.get('workflowy_readiness_required') and not record.get('workflowy_ready') else 'ready'
            out(f"   … {eid} still {state} · Workflowy {mcp} after {waited:.0f}s "
                "(no deadline is applied to the session itself)")
        # inside a pass, never past the watch's end: its last look then still fits the leg's total
        sleep(poll if deadline is None else min(poll, max(0.0, budget - waited)))


def _fork_input_ready(record: dict) -> bool:
    """A foreground copy has no orphan-notice turn; a background copy needs result -> native idle push, unless the
    host's fork notice fix is on and held (claude_headless/fork_notice.py): then no startup turn ever comes."""
    if record.get("native_session_state") != "idle" or record.get("primary_turn_open") is True:
        return False
    if (record.get("labels") or {}).get("fork_mode") != "background":
        return True
    notice = record.get("fork_notice") or {}
    if notice.get("state") == "on" and not notice.get("came_back"):
        return True
    result = cursor_seq(record.get("last_result_cursor"))
    return (record.get("primary_turn_open") is False and result >= 0
            and cursor_seq(record.get("native_state_push_cursor")) > result)


def _fork_input_failure(host: HostConnection, eid: str) -> Path:
    """Failure-only count-release marker, scoped to this host socket and exact fork id; never a job/context file.
    Only a definitively unsent Manager-fork start writes it. An accepted/uncertain Send never does; the live count
    consults it only while last_input_uuid is absent, so an explicit later follow-up counts normally again."""
    return host.socket_path.parent / (host.socket_path.name + ".failed-fork-inputs") / eid


# @beacon[
#   id=oc-claude@deliver,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Waits for Workflowy tools and a pre-send host gap, then sends one exact UUID minted here or pinned by the caller, with its send stamp and idle admission when supported. Inside a keeper pass that readiness watch is the caller's (pass_ready_budget: the Door's few seconds), never READY_BUDGET's hour. A failure before the Send, or a Send that failed before any write, is NotSent (nothing of it reached the host). A lost reply queries only that receipt. The ack watch retains acceptance through UNKNOWN laps without resending; an uncertain or withheld receipt (never written: item 108) stops it with exit 4 and the next step.,
# ]
def deliver(host: HostConnection, eid: str, generation: int, text: str, *, budget: float = 120.0,
            out: Callable = print, poll: float = 0.5, sleep: Callable = time.sleep,
             clock: Callable = time.monotonic, stamp: dict | None = None, only_if_idle: bool = False,
             message_uuid: str | None = None) -> dict:
    # The host repeats the mandatory readiness wait at its own send boundary (pane callers too).
    # Observe first here so callers retain the existing ready budget rather than an opaque IPC wait (inside a keeper
    # pass, the caller's own watch: pass_ready_budget).
    if (getattr(host, 'health', None) or {}).get('workflowy_readiness'):
        try:
            wait_ready(host, eid, budget=pass_ready_budget(budget), out=out, poll=poll, sleep=sleep, clock=clock)
        except SeatError as e:
            raise not_sent(e) from None   # before the Send: nothing of this message reached the host
    mid = message_uuid or str(uuid.uuid4())
    idle_only = {"only_if_idle": True} if only_if_idle and host_sends_only_if_idle(host) else {}
    try:
        receipt = host.call("send", execution_id=eid, generation=generation, mid=mid, submitted=text, original=text,
                            wait=True, **stamp_params(host, stamp), **idle_only)
    except SeatError as e:
        if isinstance(e, SeatBusy):
            raise SeatBusy(f"{e}\n   ({eid}: nothing was delivered)", e.reason, error=e.error) from None
        if not e.lost:   # never written (not sent, or refused before any write): NotSent, so it may go again, once
            raise not_sent(e, f"\n   ({eid}: nothing was delivered)") from None
        try:
            receipt = host.call("receipt", execution_id=eid, message_uuid=mid, wait=True)
        except SeatError:
            receipt = None
        if not receipt:
            raise SeatError(f"❌ {eid}: the Send's outcome is unknown (IPC reply lost; message {mid}). It was NOT "
                            f"repeated. Check `{HINT} info {eid}` before anything else.", EXIT_UNKNOWN) from None
    t0 = clock()
    while not (receipt.get("acknowledged") or receipt.get("completed")):
        if receipt.get("status") == "uncertain":
            raise SeatError(f"❌ {eid}: message {mid} became uncertain before Claude acknowledged it (the host "
                            f"cannot confirm delivery); inspect `{HINT} info {eid}`", EXIT_ATTENTION)
        if receipt.get("status") == "withheld":   # item 108: never written, so nothing reached Claude; never resent
            raise SeatError(f"❌ {eid}: message {mid} was never delivered: nothing reached Claude (withheld; it was "
                            f"NOT resent). Release it (`{HINT} resolve {eid} --release-input --note-file ‹file›`), then send "
                            "it again: a new Send gets a new message UUID", EXIT_ATTENTION)
        if clock() - t0 >= budget:
            out(f"⚠️  {eid}: message {mid} is accepted and durable but not yet acknowledged by Claude after "
                f"{budget:.0f}s (observation only; nothing resent)")
            break
        sleep(poll)
        try:
            receipt = host.call("receipt", execution_id=eid, message_uuid=mid, wait=False) or receipt
        except SeatError as error:
            out(f"   … {eid}: receipt {mid} retained; Claude host observation UNKNOWN "
                f"({str(error).splitlines()[0][:160]}); nothing resent")
    return receipt


def host_send_stamps(host: HostConnection | None) -> bool:
    """The host stores a send stamp on the receipt (health `send_stamp`, from the warm restart after the launch-stamp
    build). A host without it would refuse the unknown parameter (its dispatch passes **params), so nothing sends one."""
    return bool(host is not None and (getattr(host, "health", None) or {}).get("send_stamp"))


def host_sends_only_if_idle(host: HostConnection | None) -> bool:
    """The host's Send takes only_if_idle (health `send_only_if_idle`, from the host build of the boom's tool mode): a
    typed SendBusy before any write, priority "later", the receipt's opened_turn. An older host would refuse the
    unknown parameter, so nothing sends it there; oc_ask gates on the client side until the host's restart."""
    return bool(host is not None and (getattr(host, "health", None) or {}).get("send_only_if_idle"))


def stamp_params(host: HostConnection | None, stamp: dict | None) -> dict:
    """The `stamp` parameter of one host send or steer: present only when there is a stamp and the host takes it; an
    older host is sent exactly today's call (the readers fall back to the message's wording)."""
    return {"stamp": stamp} if stamp and host_send_stamps(host) else {}


def host_steers(host: HostConnection) -> bool:
    """The host accepts a steer mid-turn (its `steer` method); a host started before it refuses one."""
    return "steer" in ((getattr(host, "health", None) or {}).get("implemented") or [])


def host_releases_inputs(host: HostConnection | None) -> bool:
    """The host has `release_input` (a pending input no process can answer is released with a disposition); a host
    started before it keeps the older refusals until Dan's next guarded host restart."""
    return "release_input" in ((getattr(host, "health", None) or {}).get("implemented") or [])


def release_unanswerable(host: HostConnection, eid: str, disposition: str, out: Callable,
                         recovery_id: str | None = None) -> dict:
    """Release every pending input no process of this seat can still answer (its process ended, or an earlier one
    accepted it), never replayed; inputs a live turn may still answer are held. Also dispositions the recovery that
    covered them. → the host's answer ({} on an older host)."""
    if not host_releases_inputs(host):
        return {}
    answer = host.call("release_input", execution_id=eid, disposition=disposition,
                       **({"recovery_id": recovery_id} if recovery_id else {})) or {}
    if answer.get("released"):
        out(f"⚠️  {eid}: {len(answer['released'])} uncertain input(s) no process can answer any more are released "
            "(never replayed; their effects are uncertain, so the next message should ask it to inspect)")
    for row in answer.get("held") or []:
        out(f"   held: input {row.get('message_uuid')}: {row.get('reason')}")
    return answer


def host_records_escalations(host: HostConnection | None) -> bool:
    """The host records a seat's open escalations on the Send's receipt instead of refusing the Send; a host started
    before that change (until Dan's next guarded host restart) still refuses."""
    return ((getattr(host, "health", None) or {}).get("escalations_at_send") == "recorded")


# ------------------------------------------------------------------------------------ switching model / effort

SWITCH_AUTHORITY = "seat-switch:"
"""claude_headless.controls.SEAT_SWITCH_AUTHORITY: the host lets a seat's setters run only under this prefix."""


def host_forks(host: HostConnection | None) -> bool:
    """Whether the host's `launch` takes `fork_from` (health `seat_fork`, from the host build that added native
    forks; an older one activates it at Dan's guarded host restart)."""
    return bool(host is not None and (host.health or {}).get("seat_fork"))


def host_manager_forks(host: HostConnection | None) -> bool:
    """Whether the host's `launch` takes `fork_self_binding` (health `manager_fork`): a Manager forking itself into a
    worker from inside its own turn (oc_seat quick --fork-self); an older host activates it at the guarded restart."""
    return bool(host is not None and (host.health or {}).get("manager_fork"))


def host_conductor_forks(host: HostConnection | None) -> bool:
    """Whether the host's `launch` admits a Conductor's own self-fork (health `conductor_fork`: oc_seat fork --self, a
    worker on the Conductor's binding); an older host activates it at the guarded restart."""
    return bool(host is not None and (host.health or {}).get("conductor_fork"))


def host_return_forks(host: HostConnection | None) -> bool:
    """Whether the host's `launch` admits a return-triggered Conductor fork (health `return_fork`: oc_seat fork
    --return-action, a worker on the engine's proved return action — spec [ap:1AJIEE] §6.3's additive capability);
    an older host activates it at the guarded restart, and the door refuses with exit 8 before any launch."""
    return bool(host is not None and (host.health or {}).get("return_fork"))


FORK_HIT = 0.95
"""A fork's first call HITs the cache when it read at least this share of the base's last occupancy."""


def _kt(n: int | float) -> str:
    return f"{n / 1000:.1f} KT"


# @beacon[
#   id=oc-claude@fork_cache,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=A fork's first-turn cache verdict from its host record: HIT when its first completed call's cache read is ≥ 95% of the base's last occupancy (input + cache read + cache write of the base's last call when it was forked), marked warm: no extra cost; else MISS; not yet / unknown when either call is missing.,
# ]
def fork_cache(record: dict) -> dict | None:
    """None for a session that is not a fork; else {"verdict": HIT · MISS · PENDING · UNKNOWN, "read", "wrote",
    "base", "line"}. The base's occupancy is the same count basis as context_status (input + cache read + cache
    creation of one call); the fork's first call reads that prefix back when the cache is warm (Part A: 69.7 of
    69.8 KT) and writes it again when cold or on another model. Only HIT adds "warm: no extra cost":
    that inherited read is the same read the base would pay for doing the work itself."""
    base_id = record.get("forked_from")
    if not base_id:
        return None
    from claude_headless.context import INPUT_KEYS
    base = ((record.get("fork_base_call") or {}).get("usage")) or {}
    first = ((record.get("fork_first_call") or {}).get("usage")) or {}
    occupancy = sum(int(base.get(k) or 0) for k in INPUT_KEYS)
    head = f"🍴 forked from {base_id} · first-turn cache"
    if not first:
        return {"verdict": "PENDING", "line": f"{head}: not measured yet (no completed model call)"}
    read, wrote = int(first.get("cache_read_input_tokens") or 0), int(first.get("cache_creation_input_tokens") or 0)
    if not occupancy:
        return {"verdict": "UNKNOWN", "read": read, "wrote": wrote,
                "line": f"{head} UNKNOWN: read {_kt(read)}, wrote {_kt(wrote)} (the base's last call was not recorded)"}
    verdict = "HIT" if read >= FORK_HIT * occupancy else "MISS"
    why = " · warm: no extra cost" if verdict == "HIT" else " (the base was written again: cold after an hour, or another model)"
    return {"verdict": verdict, "read": read, "wrote": wrote, "base": occupancy,
            "line": f"{head} {verdict}: read {_kt(read)} of the base's {_kt(occupancy)} ({read / occupancy:.0%}), "
                    f"wrote {_kt(wrote)}{why}"}


def host_switches_settings(host: HostConnection | None) -> bool:
    """The host accepts set_model/apply_effort on a conductor/worker/helper under a seat-switch authority; a host
    started before that change refuses until Dan's next guarded host restart."""
    return bool((getattr(host, "health", None) or {}).get("seat_settings_switch"))


def switch_choice(model: str | None = None, variant: str | None = None) -> dict:
    """`--model anthropic/…[#level]` and/or `--variant level` → {"model": host name | None, "effort": level | None}.
    Both None = no switch asked. A #level that differs from --variant is a conflict."""
    from claude_headless.launch import EFFORT_LEVELS, _validated_model
    from oc_backend import model_parts
    name, effort = None, variant or None
    if model:
        parts = model_parts(model)
        if parts["provider"] != "anthropic":
            raise SeatError(f"❌ --model {model}: a Claude session switches to an anthropic/* model only")
        if variant and parts["variant"] and parts["variant"] != variant:
            raise SeatError("❌ --model #thinking conflicts with --variant; choose one thinking level")
        try:
            name = _validated_model(parts["model"])
        except ValueError:
            raise SeatError(f"❌ {parts['model']}: the Claude host admits haiku/sonnet/opus/fable or "
                            "claude-(haiku|sonnet|opus|fable)-N names only") from None
        effort = effort or parts["variant"]
    if effort is not None and effort not in EFFORT_LEVELS:
        raise SeatError(f"❌ thinking level {effort!r} is not a Claude Code effort ({'|'.join(EFFORT_LEVELS)})")
    return {"model": name, "effort": effort}


def current_settings(record: dict) -> dict:
    """The session's model and effort now: the last verified native readback, else the requested launch choice."""
    eff = record.get("controls_effective") if isinstance(record.get("controls_effective"), dict) else {}
    return {"model": record.get("actual_model") or eff.get("model") or record.get("requested_model"),
            "effort": record.get("actual_effort") or eff.get("effort") or record.get("requested_effort")}


def settings_line(record: dict) -> str:
    """'model: claude-opus-5-5 · xhigh (native readback) · switched from launch claude-fable-5-1 · xhigh' for info."""
    now = current_settings(record)
    verified = "native readback" if record.get("actual_model") and record.get("actual_effort") else "requested"
    launch = record.get("launch") if isinstance(record.get("launch"), dict) else {}
    first = (launch.get("model"), launch.get("effort"))
    switched = (f" · switched from launch {first[0]} · {first[1]}"
                if all(first) and first != (record.get("requested_model"), record.get("requested_effort")) else "")
    return f"model: {now['model']} · {now['effort']} ({verified}){switched}"


def known_window(host: HostConnection, model: str, record: dict | None = None) -> int | None:
    """The measured native window for `model`: the session's own first, then any session's. A host that answers the
    questions is asked `session` with `window_for` (contract rev 1 §4, its one stated exception: a window measured
    only under a model its session has since left answers unknown); an older host keeps today's read of every full
    record. A host that cannot be read leaves only the session's own windows."""
    from claude_headless.controls import compare_model

    def own(row):
        return next((window for name, window in ((row or {}).get("context_windows") or {}).items()
                     if type(window) is int and window > 0 and compare_model(model, name) == "match"), None)
    if asks_questions(host) and (record or {}).get("execution_id"):
        from claude_headless.client import ask_session
        try:
            return ask_session(host.call, record["execution_id"], window_for=model).get("window")
        except SeatError:
            return own(record)
    rows = [record or {}]
    try:
        rows += list_all(host.call, all=True)
    except SeatError:
        pass
    return next((window for row in rows if (window := own(row)) is not None), None)


# @beacon[
#   id=oc-claude@plan_switch,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Checks a requested model/effort switch BEFORE anything is resumed or sent: what differs from the session's verified settings, a host that supports seat switches, a non-base role, and the current occupancy against the target model's measured window (refused when it would not fit).,
# ]
def plan_switch(host: HostConnection, eid: str, record: dict, choice: dict, *, ctx: dict | None = None,
                out: Callable = print) -> dict:
    """→ {"model"?: …, "effort"?: …} holding only what must change ({} = nothing to switch). Raises SeatError (nothing
    resumed, nothing sent) when the host predates seat switches, the role cannot switch, or the session's current
    occupancy exceeds the target model's window."""
    from claude_headless.controls import compare_effort, compare_model
    if not (choice or {}).get("model") and not (choice or {}).get("effort"):
        return {}
    now = current_settings(record)
    changes = {}
    if choice.get("model") and compare_model(choice["model"], now["model"]) != "match":
        changes["model"] = choice["model"]
    if choice.get("effort") and compare_effort(choice["effort"], now["effort"]) != "match":
        changes["effort"] = choice["effort"]
    if not changes:
        out(f"🔀 {eid}: already on {now['model']} · {now['effort']}; no switch needed")
        return {}
    if record.get("role") not in ("conductor", "worker", "helper"):
        raise SeatError(f"❌ {eid}: a {record.get('role')!r} session cannot switch model or thinking level; nothing sent")
    if not host_switches_settings(host):
        raise SeatError(f"❌ {eid}: this Claude host was started before seat model/level switches; they go live at "
                        "Dan's next guarded host restart. Nothing resumed, nothing sent (re-run without --model/"
                        "--variant to follow up on the current model).", EXIT_ERROR)
    if "model" in changes:
        ctx = ctx if ctx is not None else context_report(host, eid, record)
        used = (ctx or {}).get("occupancy_tokens") if (ctx or {}).get("ok") else None
        window = known_window(host, changes["model"], record)
        if isinstance(used, int) and window and used >= window:
            raise SeatError(f"⛔ {eid}: its context ({used:,} tokens) does not fit {changes['model']}'s window "
                            f"({window:,}); nothing sent. Start a fresh seat on that model with the continuation.",
                            EXIT_CONTEXT)
        if not window:
            out(f"   (no {changes['model']} window measured on this host yet; the occupancy check is skipped)")
    target = {**now, **changes}
    out(f"🔀 {eid}: switching {now['model']} · {now['effort']} → {target['model']} · {target['effort']} (same "
        "conversation; the first call on a new model re-writes the prompt cache once)")
    return changes


# @beacon[
#   id=oc-claude@apply_switch,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Applies a planned switch on a READY idle seat through the host's correlated setters (set_model, then apply_effort, seat-switch: authority), each verified by the native get_settings readback; prints the readback, and refuses to send on anything but applied (a mismatch or uncertain setter leaves Send blocked).,
# ]
def apply_switch(host: HostConnection, eid: str, record: dict, changes: dict, *, why: str = "follow-up",
                 out: Callable = print) -> dict:
    """→ the fresh host record once every change is verified by readback. Raises SeatError otherwise (nothing sent);
    each setter's readback also checks that the dimension it did not name stayed as it was."""
    for method, key in (("set_model", "model"), ("apply_effort", "effort")):
        if key not in changes:
            continue
        try:
            rec = host.call(method, execution_id=eid, generation=record.get("generation"),
                            authority=f"{SWITCH_AUTHORITY}{why}", **{key: changes[key]})
        except SeatError as e:
            raise SeatError(f"❌ {eid}: {method} {changes[key]} failed: {str(e).splitlines()[0][:300]}. Nothing sent; "
                            f"inspect `{HINT} info {eid}`.", EXIT_ATTENTION if e.lost else e.exit_code,
                            lost=e.lost, code=e.code, error=e.error) from None
        state = (rec or {}).get("state")
        read = (rec or {}).get("readback") or {}
        if state not in ("applied", "no_op_applied", "applied_unverified"):
            why_not = (rec or {}).get("disclosure") or "no disclosure"
            raise SeatError(f"❌ {eid}: {method} {changes[key]} is {state} ({why_not}); native readback {read.get('model')} · {read.get('effort')}. Nothing sent; "
                            f"inspect `{HINT} info {eid}`.", EXIT_ATTENTION)
        note = " (UNVERIFIED: the readback names nothing different)" if state == "applied_unverified" else ""
        out(f"   ✓ {method} {changes[key]}: native readback applied.model={read.get('model')} · "
            f"applied.effort={read.get('effort')}{note}")
        record = host.call("state", execution_id=eid)
    out(f"🔀 {eid}: now {record.get('requested_model')} · {record.get('requested_effort')} (verified by readback)")
    return record


# @beacon[
#   id=oc-claude@steer,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=One steer UUID, minted here or pinned by the caller, after a connect-only host wait. Queued and delivered stay receipt facts with the caller's stamp when supported. A steer that failed before any write is NotSent (nothing of it reached the host). A lost reply queries the same receipt and UNKNOWN ack laps keep acceptance; uncertain, cancelled or withheld (never written: item 108) stop it with exit 4; never resends.,
# ]
def steer(host: HostConnection, eid: str, generation: int, text: str, *, budget: float = 120.0,
          out: Callable = print, poll: float = 0.5, sleep: Callable = time.sleep,
          clock: Callable = time.monotonic, stamp: dict | None = None, message_uuid: str | None = None) -> dict:
    """→ the receipt as last observed: `delivered` true once Claude echoed it, else still queued after `budget`
    seconds of watching (it lands when the command in flight finishes). Raises NotSent when it failed before any write
    (never sent, or refused by the host), SeatError when it became uncertain (the host cannot confirm delivery), was
    cancelled (an interrupt dropped it) or was withheld (never written after a host restart: nothing reached Claude)
    before delivery."""
    mid = message_uuid or str(uuid.uuid4())
    try:
        receipt = host.call("steer", execution_id=eid, generation=generation, mid=mid, submitted=text, original=text,
                            wait=True, **stamp_params(host, stamp))
    except SeatError as e:
        if not e.lost:   # never written: NotSent, so it may go again, once
            raise not_sent(e, f"\n   ({eid}: nothing was delivered)") from None
        try:
            receipt = host.call("receipt", execution_id=eid, message_uuid=mid, wait=True)
        except SeatError:
            receipt = None
        if not receipt:
            raise SeatError(f"❌ {eid}: the steer's outcome is unknown (IPC reply lost; message {mid}). It was NOT "
                            f"repeated. Check `{HINT} info {eid}` before anything else.", EXIT_UNKNOWN) from None
    t0 = clock()
    said_queued = False
    while True:
        delivered = bool(receipt.get("delivered") or receipt.get("acknowledged") or receipt.get("completed"))
        if receipt.get("queued") and not said_queued:
            out(f"⏳ queued: Claude Code holds message {mid} for its next tool step")
            said_queued = True
        if delivered:
            out(f"✅ delivered: Claude received message {mid}" + (" (mid-turn)" if receipt.get("turn_open_at_send")
                                                                   else ""))
            return receipt
        if receipt.get("status") == "uncertain":
            raise SeatError(f"❌ {eid}: steer {mid} became uncertain before delivery (the host cannot confirm "
                            f"delivery); it was NOT resent. Inspect `{HINT} info {eid}`", EXIT_ATTENTION)
        if receipt.get("status") == "withheld":   # item 108: never written, so nothing reached Claude; never resent
            raise SeatError(f"❌ {eid}: steer {mid} was never delivered: nothing reached Claude (withheld; it was NOT "
                            f"resent). Steer it again (a new message UUID); release this one with `{HINT} resolve "
                            f"{eid} --release-input --note-file ‹file›`", EXIT_ATTENTION)
        if receipt.get("status") == "cancelled":
            raise SeatError(f"❌ {eid}: steer {mid} was dropped from Claude's queue before the model saw it (an "
                            f"interrupt cancelled it); it was NOT resent", EXIT_ATTENTION)
        if clock() - t0 >= budget:
            return receipt
        sleep(poll)
        try:
            receipt = host.call("receipt", execution_id=eid, message_uuid=mid, wait=False) or receipt
        except SeatError as error:
            out(f"   … {eid}: receipt {mid} retained; Claude host observation UNKNOWN "
                f"({str(error).splitlines()[0][:160]}); nothing resent")


def new_execution_id() -> str:
    """A fresh `cc-<uuid>` for start(execution_id=…): a quick worker's first message names its own id (its helpers
    get it as --parent-seat), so the caller composes that message before the launch."""
    return "cc-" + str(uuid.uuid4())


# @beacon[
#   id=oc-claude@_start_manager_fork_input,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=First input of this exact Manager fork: preserve fixed no-startup-turn readiness and complete one confirmed-undelivered own-turn refusal only. A host-gap UNKNOWN never releases its live-count slot; accepted or ambiguous input is never repeated or relabelled as unsent.,
# ]
def _start_manager_fork_input(host: HostConnection, eid: str, prompt: str, *, ready_budget: float,
                              ack_budget: float, out: Callable, poll: float, sleep: Callable,
                              clock: Callable, stamp: dict | None = None) -> tuple[dict, dict]:
    """Scoped startup delivery, not a general Send retry. A lost/uncertain Send keeps deliver's exact receipt rule.
    Only host-confirmed pre-admission own_turn_busy refusals can be sent once more; no receipt existed for them.
    Readiness and any post-refusal wait share READY_BUDGET, with no fixed delay. A definite unsent failure writes
    an exact-id count-release marker before reporting failure: close_input cannot close a still-running startup.
    The marker contains no prompt/job and is ignored as soon as any input is accepted."""
    deadline = clock() + ready_budget
    may_have_delivered = False
    undelivered = f"\n   ({eid}: nothing was delivered)"

    def ready():
        return wait_ready(host, eid, budget=max(0.0, deadline - clock()), out=out, poll=poll, sleep=sleep,
                          clock=clock, fork_start=True)

    def send(record):
        nonlocal may_have_delivered
        may_have_delivered = True
        try:
            return deliver(host, eid, record["generation"], prompt, budget=ack_budget, out=out, poll=poll,
                           sleep=sleep, clock=clock, stamp=stamp)
        except SeatError as error:
            # Pre-admission refusal codes from NativeSession.send, before a receipt or stdin write.
            # Other errors (including journal/transport errors after acceptance) do not prove non-delivery.
            from claude_headless.errors import INPUT_PREADMISSION_CODES
            if not error.lost and error.code in INPUT_PREADMISSION_CODES:
                may_have_delivered = False
            raise

    try:
        record = ready()
        try:
            receipt = send(record)
        except SeatError as error:
            from claude_headless.errors import OWN_TURN_BUSY
            if may_have_delivered or error.code != OWN_TURN_BUSY or clock() >= deadline:
                raise
            record = ready()
            if clock() >= deadline:
                raise error
            receipt = send(record)  # exactly one completion of a confirmed-undelivered Send, never a new launch
        return record, receipt
    except SeatError as error:
        if may_have_delivered or error.exit_code in (EXIT_NO_HOST, EXIT_UNKNOWN):
            raise  # accepted/uncertain outcomes are never resent, closed or relabelled as undelivered
        reason = str(error).split(undelivered)[0].replace("the Manager", "the fork")
        marker = _fork_input_failure(host, eid)
        try:
            marker.parent.mkdir(mode=0o700, exist_ok=True)
            marker.touch(mode=0o600, exist_ok=True)
        except OSError as marker_error:
            raise SeatError(f"{reason}\n   ({eid}: nothing was delivered; its live-fork slot could not be released: "
                            f"{marker_error}. Inspect `{HINT} info {eid}`.)", EXIT_ERROR) from None
        raise SeatError(f"{reason}\n   ({eid}: nothing was delivered; its live-fork slot was released)", EXIT_ERROR) from None


# @beacon[
#   id=oc-claude@account_admission,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Pass the host's exact account and optional credential binding through to quota and the same launch ticket. Show any safe admission warning without a gate. Older hosts retain default admission and release never retries uncertain work. The seat cap's precondition goes wherever quota_guard applies the cap: never for a Conductor fork (labels fork_source conductor).,
# ]
def launch_preconditions(host, *, role: str, settings: dict | None, socket: str | None,
                         enforce_quota: bool, labels: dict | None = None) -> dict | None:
    """The launch's own preconditions (contract rev 1 §5) on a host whose health announces them, today's checks moved
    under the host's launch lock: the seat cap (``seats_below``) wherever quota_guard applies it (never for a Conductor
    fork, oc_backend.conductor_fork of ``labels``), and ``socket_idle`` where the caller's socket guard ran
    (``socket``). None on a host that does not announce them."""
    from oc_backend import SEAT_ROLES, conductor_fork
    if not (getattr(host, "health", None) or {}).get("launch_preconditions"):
        return None
    preconditions = {}
    if enforce_quota and role in SEAT_ROLES and not conductor_fork(labels):
        preconditions["seats_below"] = (load_settings() if settings is None else settings)["claude_max_seats"]
    if socket:
        preconditions["socket_idle"] = socket
    return preconditions or None


def launch_refusal(host, error: SeatError, *, socket: str | None, role: str, settings: dict | None,
                   account: dict | None) -> SeatError:
    """A host's LaunchRefused in today's words and exit codes: the seat cap's (exit 7, journaled, the busy seats
    listed) or the socket guard's (exit 1); any other error unchanged. Only a launch that raced another reaches it."""
    from claude_headless.errors import SEAT_CAP, SOCKET_BUSY
    from oc_backend import busy_sessions, counted_seat, seat_cap_refusal
    if error.code == SEAT_CAP:
        try:
            busy = [r for r in busy_sessions(host) if counted_seat(r)]
        except SeatError:
            busy = []
        return seat_cap_refusal(busy, (load_settings() if settings is None else settings)["claude_max_seats"],
                                role=role, account=account)
    if error.code == SOCKET_BUSY:
        rows = busy_on_socket(socket or "", host=host)[1]
        blocking = (error.extra or {}).get("sessions") or []
        first = rows[0]["id"] if rows else (str(blocking[0]) if blocking else "")
        listing = "\n".join(f"   {s['id']} · {(s.get('title') or '')[:80]} · BUSY" for s in rows) or f"   {first} · BUSY"
        return SeatError(f"❌ refusing to start: socket {socket} already has a session that is still running:\n{listing}\n"
                         f"   Wait for it (`oc_seat wait {first}`), or `--force` only if you are certain.",
                         EXIT_ERROR, code=SOCKET_BUSY, error=error.error)
    return error


# @beacon[
#   id=oc-claude@account_admission_all_forks,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=One account and route capture for quota and launch: plain seat forks use the same parent rule as self-forks on a capable host; older hosts retain their default with a warning. Release bookkeeping never retries an uncertain launch.,
# ]
@contextmanager
def account_admission(host, eid, *, fork_from=None, fork_self_binding=None, model=None, login=None,
                      resume=False, out=print):
    """One quota/launch capture, including any host-projected binding, never a selector inference."""
    health = getattr(host, 'health', {}) or {}
    params = {}
    legacy = False
    if fork_from is not None or resume:
        supported = health.get('fork_login') if fork_self_binding is not None or resume else health.get('seat_fork_login')
        if supported:
            params = ({'resume': True} if resume else
                      {'fork_from': fork_from, 'model': model,
                       **({'fork_self_binding': fork_self_binding, 'login': login or 'parent'}
                          if fork_self_binding is not None else {})})
        else:
            legacy = True
            if login not in (None, 'parent', 'default'):
                from oc_backend import account_for_label
                account_for_label(login)  # Even an old host never starts an invalid explicit label.
    admission = (host.call('admit_account', execution_id=eid, **params) if health.get('account_admission') else None)
    if legacy:
        label = ((admission or {}).get('account') or {}).get('label') or 'chosen by the legacy host at launch'
        out(f'⚠️ fork login: {label} · this host predates fork login selection; using the default for new work '
            '(legacy behavior, override not applied)')
    try:
        warning = (admission or {}).get("admission_warning")
        if isinstance(warning, str) and warning:
            out(f"⚠️ {warning}")
        yield admission or {}
    finally:
        if admission:
            try:
                host.call('release_account_admission', admission_id=admission['admission_id'])
            except SeatError:
                pass  # release is bookkeeping, never a retry or replacement of an uncertain launch


# @beacon[
#   id=oc-claude@_admission_after_gap,
#   slice_labels=opc-claude-restart,opc-claude-seats,
#   kind=ast,
#   comment=Completes one exact pre-spawn missing-admission refusal: query the same UUID, then only if this launch or resume made no generation take one fresh admission/quota attempt. Lost replies never re-admit; a second refusal reports, with no loop or persisted ticket.,
# ]
def _admission_after_gap(host, eid, method, attempt, *, previous_generation=None):
    """§10.3a only: one completion after the host proves the expired ticket had no effect.

    A resume's old ended row exists already; no result of that attempt means it still
    names that exact, gone generation. A newer/live/unknown owner is query-only.
    ``attempt`` is the existing owner's admission + quota + one RPC, not a replay engine.
    """
    from claude_headless.errors import ADMISSION_MISSING, EXECUTION_NOT_FOUND
    try:
        return attempt()
    except SeatError as error:
        if error.lost or error.code != ADMISSION_MISSING:
            raise
    try:
        current = host.call('state', execution_id=eid, wait=True)
    except SeatError as error:
        if error.lost or error.code != EXECUTION_NOT_FOUND:
            raise
        current = None
    if current is None:
        return attempt()  # one fresh admission/quota check; any second refusal propagates
    if (isinstance(current, dict) and previous_generation is not None
            and current.get('execution_id') == eid and current.get('generation') == previous_generation
            and current.get('owner') == 'gone'):
        return attempt()  # no resumed generation was created; the ended conversation is not absent history
    return current  # An existing generation is observed, never re-admitted or launched again.


# @beacon[
#   id=oc-claude@start,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Start with one captured quota and credential admission, carrying the report writer's RESEARCH.explain row into the existing quota guard so paid extra usage cannot admit support. Preserve native fork affinity, fresh defaults, self and return proofs, preconditions, cap exceptions and query-only loss handling. After accepted input enroll only intended fork bases in the commissioned warmth timer. Ordinary first messages retain the caller-pinned UUID when given.,
# ]
def start(*, model: str, effort: str, system_prompt: str | None, prompt: str | Callable[[], str], role: str, cwd: str,
          socket: str | None = None, program: str | None = None, parent: str | None = None, agent: str | None = None,
          owning_conductor: str | None = None, context_target: float | None = None, labels: dict | None = None,
          execution_id: str | None = None, host: HostConnection | None = None, settings: dict | None = None,
          enforce_quota: bool = True, on_id: Callable[[str, dict], None] | None = None, out: Callable = print,
          ready_budget: float = READY_BUDGET, ack_budget: float = 120.0, poll: float = 0.5,
          sleep: Callable = time.sleep, clock: Callable = time.monotonic, fork_from: str | None = None,
          fork_self_binding: str | None = None, fork_return_proof: dict | None = None,
          precheck: Callable[[HostConnection], None] | None = None,
          stamp: dict | None = None, login: str | None = None, socket_guard: bool = False,
          message_uuid: str | None = None) -> dict:
    """→ {"execution_id", "generation", "message_uuid", "acknowledged", "receipt"}. Raises SeatError (exit codes in
    oc_backend). `execution_id` (from new_execution_id) preallocates the id when the system prompt or the first
    message must name it; omitted, one is allocated here. The id is announced (on_id, else one 🚀 line) as soon as
    the host has registered it, before the first message is sent, so a later failure still leaves it on screen.
    `fork_from` (a base's cc- id) starts a FORK of that base: a new session holding its whole conversation, in the
    base's cwd and role, from its stored snapshot (system_prompt None = the base's; the host checks the rest). The
    quota guard and the seat cap apply exactly as to any start, except that a Conductor fork (labels `fork_source:
    conductor`) is left out of the seat cap, counted and refused alike (oc_backend.conductor_fork).
    `fork_self_binding` (with fork_from = the caller's own Manager id) is its CC_CONTEXT_BINDING: the proof that a
    Manager forks itself from inside its own turn (oc_seat quick --fork-self), or a Conductor does (oc_seat fork
    --self, on a host whose health has `conductor_fork`, else exit 8); never logged or printed.
    `fork_return_proof` (with fork_from = the armed return action's base) is the distinct proof of a
    return-triggered Conductor fork (oc_seat fork --return-action, spec [ap:1AJIEE] §6.3: the engine's armed return
    action's identity facts, validated by the host against its own base record; on a host whose health has
    `return_fork`, else exit 8): never combined with fork_self_binding — a return fork is no self-call, the base is
    idle — and never logged or printed. `precheck`
    (called with the host inside the start lock, before the quota guard) is the caller's own admission check counted
    where a burst cannot overrun it (oc_seat's live Manager forks and one fork per call); a precheck that raises
    leaves nothing launched. `prompt` may be a callable: it is called once, after the start lock, so that a first
    message can say what the precheck read inside it (a Conductor fork's beside line). Only `fork_self_binding` also
    waits for native startup completion and may finish one confirmed-undelivered own-turn refusal once within the same
    ready budget; definite unsent failures release this exact fork's live-count slot. An accepted or uncertain Send
    never takes that path.
    A capable host captures one account before quota admission and consumes it at launch. All native forks
    follow their base's login and credential route through the existing affinity rule; ``login``
    is parent (the default), default, or an enrolled label on a Manager self-fork only; its selection
    never changes the default or the account of any fresh launch made from inside the fork.
    Only a proved pre-spawn expired-ticket refusal can complete once after querying this
    UUID, with fresh admission/quota under the same account-selection rule; ambiguous losses never re-admit.
    `stamp` (the caller's send stamp, kind `launch`) rides on the first message when the host takes it.
    `message_uuid` (an ordinary start's; a Manager self-fork's input keeps its own) is the first message's UUID,
    chosen and recorded by the caller before the start (oc_seat.record_first_input), so a later call can finish that
    same input by its receipt (oc_seat.finish_first_input); omitted, deliver mints one as before.
    On a host whose health announces `launch_preconditions` the launch carries them (contract rev 1 §5): the seat
    cap where the quota guard applies it and, with `socket_guard` (the caller ran its socket guard on `socket`),
    socket_idle; the host judges them under its launch lock, so two racing launches admit one, and its refusal is
    shown in the guard's own words and exit code (launch_refusal)."""
    labels = _validate_launch(model=model, effort=effort, role=role, cwd=cwd,
                              prompt="composed after the start lock" if callable(prompt) else prompt,
                              system_prompt=system_prompt, context_target=context_target, labels=labels,
                              fork=fork_from is not None)
    eid = new_execution_id() if execution_id is None else execution_id
    sid = eid[3:] if isinstance(eid, str) and eid.startswith("cc-") else ""
    if not _CANONICAL.fullmatch(sid):
        raise SeatError(f"❌ execution_id {execution_id!r}: a fresh cc-<canonical uuid> (oc_claude.new_execution_id)")
    host = host or connect()
    if login is not None and fork_self_binding is None:
        raise SeatError('❌ --login belongs only to a Claude Manager self-fork. Nothing started.')
    if isinstance(host, HostConnection):
        host.wait = True
    if fork_from is not None:
        if not host_forks(host):
            raise SeatError("❌ this Claude host predates native forks (its health has no `seat_fork`): they activate "
                            "at Dan's next guarded host restart. Nothing started.", EXIT_NO_HOST)
        if fork_self_binding is not None and not host_manager_forks(host):
            raise SeatError("❌ this Claude host predates Manager forks (its health has no `manager_fork`): they "
                            "activate at Dan's next guarded host restart. Nothing started.", EXIT_NO_HOST)
        if fork_self_binding is not None and conductor_fork(labels) and not host_conductor_forks(host):
            raise SeatError("❌ this Claude host predates Conductor forks (its health has no `conductor_fork`): they "
                            "activate at the next guarded host restart. Nothing started.", EXIT_NO_HOST)
        if fork_return_proof is not None and fork_self_binding is not None:
            raise SeatError("❌ fork_return_proof and fork_self_binding are distinct proofs (a return fork is no "
                            "self-call): give one. Nothing started.")
        if fork_return_proof is not None and not host_return_forks(host):
            raise SeatError("❌ this Claude host predates return forks (its health has no `return_fork`): they "
                            "activate at Dan's next guarded host restart. Nothing started.", EXIT_NO_HOST)
        fork_from = resolve_claude_id(fork_from, host)
    if parent and is_claude_handle(parent):
        parent = resolve_claude_id(parent, host)
    prechecked = False
    def attempt():
        nonlocal prechecked
        with account_admission(host, eid, fork_from=fork_from, fork_self_binding=fork_self_binding,
                               model=model, login=login, out=out) as admission:
            if precheck is not None and not prechecked:
                precheck(host)
                prechecked = True
            if enforce_quota:
                quota_guard(host, role=role, settings=settings, out=out,
                            account=admission.get("account"), credential_binding=admission.get("credential_binding"),
                            **({"labels": labels} if conductor_fork(labels)
                               or (labels or {}).get("row") == "RESEARCH.explain" else {}))
            preconditions = launch_preconditions(host, role=role, settings=settings, enforce_quota=enforce_quota,
                                                 socket=socket if socket_guard else None, labels=labels)
            try:
                return host.call("launch", native_uuid=sid, cwd=cwd, model=model, effort=effort,
                                 system_prompt=system_prompt, role=role, agent=agent, program=program,
                                 socket_handle=socket, parent=parent, owning_conductor=owning_conductor,
                                 context_target=context_target, labels=labels, wait=True,
                                 **({'admission_id': admission['admission_id']} if admission else {}),
                                 **({"fork_from": fork_from} if fork_from is not None else {}),
                                 **({"fork_self_binding": fork_self_binding} if fork_self_binding is not None else {}),
                                 **({"fork_return_proof": fork_return_proof} if fork_return_proof is not None else {}),
                                 **({"preconditions": preconditions} if preconditions else {}))
            except SeatError as error:
                if not preconditions or error.lost:
                    raise
                raise launch_refusal(host, error, socket=socket, role=role, settings=settings,
                                     account=admission.get("account")) from None
    with start_lock(host):
        try:
            record = _admission_after_gap(host, eid, 'launch', attempt)
        except SeatError as e:
            if e.lost:
                try:
                    record = host.call('state', execution_id=eid, wait=True)
                except SeatError:
                    record = None
                if not isinstance(record, dict) or record.get('execution_id') != eid or record.get('native_uuid') != sid:
                    raise SeatError(f"❌ {eid}: the launch's outcome is unknown (IPC reply lost). Check `{HINT} info {eid}`; "
                                    "never relaunch the same id.", EXIT_UNKNOWN) from None
            else:
                raise SeatError(f"{e}\n   (nothing started)", e.exit_code,
                                code=e.code, error=e.error) from None
    if callable(prompt):
        prompt = prompt()
    if on_id:
        on_id(eid, record)
    else:
        out(f"🚀 CLAUDE {role.upper()} {eid} · {agent or '—'} ({model} · {effort}) · socket {socket or '—'}"
            + (f" · parent {parent}" if parent else "") + (f" · fork of {fork_from}" if fork_from else ""))
    if line := fork_login_line(record):
        out(line)
    if line := fork_notice_line(record):
        out(line)
    if line := channels_warning_line(record):
        out(line)
    if warning := ((record.get("auth") or {}).get("login") or {}).get("warning"):
        out(f"⚠️ {warning}")
    if fork_self_binding is not None:
        ready, receipt = _start_manager_fork_input(host, eid, prompt, ready_budget=ready_budget,
                                                  ack_budget=ack_budget, out=out, poll=poll, sleep=sleep, clock=clock,
                                                  stamp=stamp)
    else:
        ready = wait_ready(host, eid, budget=ready_budget, out=out, poll=poll, sleep=sleep, clock=clock)
        receipt = deliver(host, eid, ready["generation"], prompt, budget=ack_budget, out=out, poll=poll, sleep=sleep,
                          clock=clock, stamp=stamp, message_uuid=message_uuid)
    try:
        from oc_base_warm import register_start
        register_start(host, eid, fork_from=fork_from, labels=labels, program=program,
                       owner=owning_conductor or parent, out=out)
    except Exception as error:
        out(f"⚠️ fork base warmth was not armed: {error}")
    return {"execution_id": eid, "generation": ready["generation"], "message_uuid": receipt["message_uuid"],
            "acknowledged": bool(receipt.get("acknowledged") or receipt.get("completed")), "receipt": receipt}


# ------------------------------------------------------------------------------------ wait / info

def fork_login_line(record: dict) -> str | None:
    """The fork-only, generation-owned choice; never infer a process account from today's selector.

    A kept parent login also names the parent's credential route the fork took (its monthly sign-in or its
    annual token: the two start each other cold) and any relabel since the parent's launch."""
    decision = record.get('fork_login')
    if not isinstance(decision, dict):
        return None
    route = {'stored_oauth': ' · on its monthly sign-in, as the parent runs',
             'annual_oauth': ' · on its annual token, as the parent runs'}.get(decision.get('route'), '')
    relabel = (f" · the parent's login, labelled {decision['relabelled_from']} at its launch"
               if decision.get('relabelled_from') else '')
    return (f"🔑 fork login: {(record.get('account') or {}).get('label') or decision.get('label') or 'unknown'} · "
            f"{decision.get('source') or 'default'}: {decision.get('reason') or 'recorded fork choice'}{route}{relabel}")


def fork_notice_line(record: dict) -> str | None:
    """The one warning when a fork's false "tasks stopped" notice was not prevented, else None: the fix is off on this
    binary (it failed its check, claude_headless/fork_notice.py), or the notice came anyway. Both are harmless: the fork's
    first message explains the notice. A host without the fix writes no fork_notice and gets no line."""
    notice = record.get("fork_notice") or {}
    version = str(notice.get("claude_code_version") or "unknown").split(" ")[0]
    if notice.get("state") == "off":
        return (f"⚠️  fork notice fix off: Claude Code {version} failed its check ({notice.get('reason')}), so this fork "
                "may show the false \"tasks stopped\" notice. Harmless: its first message explains it. Tell Dan.")
    if notice.get("came_back"):
        return (f"⚠️  fork notice: this fork got the false \"tasks stopped\" notice with the fix on (Claude Code {version}). "
                "Harmless: its first message explains it. Tell Dan if forks keep showing this.")
    return None


def channels_warning_line(record: dict) -> str | None:
    """The generation's own pipe-fallback disclosure; never infer its lane from the current binary's proof."""
    reason = record.get('channels_off_reason')
    if record.get('channels') == 1 or not reason:
        return None
    reason = ' '.join(str(reason).splitlines())
    return (f'⚠️  warm reboot unavailable for this generation: pipe transport ({reason}); '
            'a host restart interrupts it. Tell Dan.')


def _escalation_lines(host: HostConnection, eid: str, record: dict) -> list[str]:
    lines = []
    for iid in record.get("pending_escalations") or []:
        try:
            body = host.call("incident", execution_id=eid, incident_id=iid, wait=False) or {}
        except SeatError:
            body = {}
        detail = body.get("detail") or {}
        what = detail.get("result") or detail.get("reason") or detail.get("failure") or json.dumps(detail)[:200]
        target = (body.get("escalation") or {}).get("target") or "?"
        lines.append(f"   ⚠️  escalation {iid[:12]}: {body.get('category', '?')} · {body.get('handler', '?')} · "
                     f"for {target} · {str(what)[:240]}")
        lines.append(f"       after inspecting: `{HINT} resolve {eid} --incident {iid[:12]} --note-file ‹file›`")
    return lines


def _result_lines(result: dict | None, tail: int, record: dict | None = None) -> list[str]:
    """The newest input's result; then, when the session spoke last from a background-task wake-up (a Conductor
    collecting its worker), that last word too, labelled."""
    lines = _one_result_lines(result, tail)
    wake = _wake_result(record or {})
    if wake:
        wake_lines = [line for line in _one_result_lines(wake, tail) if line != "---"]
        if wake_lines:
            lines += ["---", "   after a background-task wake-up (its last word):"] + wake_lines
    return lines


def _one_result_lines(result: dict | None, tail: int) -> list[str]:
    if not result:
        return []
    lines = []
    if result.get("terminal_error"):
        lines.append(f"   ❌ ended on an error: {result.get('category')} ({result.get('handler')}) · "
                     f"{result.get('terminal_reason') or result.get('subtype')}")
    denials = result.get("permission_denials") or []
    if denials:
        lines.append(f"   ⚠️  {len(denials)} permission denial(s) on this turn (receipts, not a task verdict)")
    text = str(result.get("result") or "").strip()
    if text and tail and tail > 0:
        lines += ["---", text[-tail:]]
    return lines


def exact_id(handle: str, host: HostConnection | None = None) -> str:
    """The exact `cc-<uuid>` `wait` observes: a canonical id as given (no host call), else the cc- router's match."""
    h = (handle or "").strip().strip("`'\"")
    body = (h[3:] if h.startswith("cc-") else h).lower()
    return "cc-" + body if _CANONICAL.fullmatch(body) else _resolve(handle, host)[1]


def process_account(record: dict) -> dict:
    """The generation's actual login; missing legacy attribution is unknown, never the new default."""
    return record.get('account') or {'label': 'unknown', 'identity': 'unattributed-process', 'epoch': None}


def _quota(host: HostConnection, record: dict | None = None) -> str:
    """A generation's own quota from the quota row source (one fast attempt); socket observers label the new-work
    default."""
    try:
        account = process_account(record) if record is not None else selected_account()
        binding = (record or {}).get("credential_binding")
        line = quota_line(quota_snapshot(quota_rows(host, account=account, credential_binding=binding, wait=False),
                                         account=account, credential_binding=binding))
        return line if record is not None else 'default for new work (not a process reading): ' + line
    except SeatError:
        return "🔋 Max quota: unavailable"


# @beacon[
#   id=oc-claude@wait,
#   slice_labels=opc-basic,opc-claude-seats,opc-seat-lifecycle,opc-host-callers,
#   kind=ast,
#   comment=Observe Claude lifecycle through state and conditional recovery, receipt or input reads with 5 s sleeps; UNKNOWN retries to the caller deadline and done never closes the process. Final-text collectors announce turn end rather than report success; preserve waiting and 0/2/4/5/9 exits.,
# ]
def wait(execution_id: str, *, max_s: float = 540, host: HostConnection | None = None, out: Callable = print,
          poll: float = 5.0, tail: int = 1500, sleep: Callable = time.sleep, clock: Callable = time.monotonic,
          superseded: Callable[[], str | None] | None = None, result_text: list[str] | None = None) -> int:
    """Observe until done / attention, or until max_s; exit codes as above. A host that cannot be reached is UNKNOWN,
    observed again until max_s (a restarting host reconciles its records), never "done". `superseded` (a Manager's
    doorbell, oc_doorbell) returns the handed-over line once a newer Manager has taken it: printed, exit 9.
    Quota lines describe this generation's account, including after a default-only switch.
    Typed end facts are available through seat_turn.turn_end, not a prompt-bound side channel."""
    h = (execution_id or "").strip().strip("`'\"")
    body = (h[3:] if h.startswith("cc-") else h).lower()
    if _CANONICAL.fullmatch(body):
        eid = "cc-" + body
    else:
        host, eid = _resolve(execution_id, host)
    t0, seen, channel_notice = clock(), None, None
    while True:
        gone = superseded() if superseded else None
        if gone:
            out(gone)
            return EXIT_HANDED_OVER
        record = receipt = recovery = None
        try:
            host = host or connect(require_seats=False, wait=False)
            turn = _read_turn(eid, host=host, wait=False)
            record, receipt, recovery = (turn.evidence.get(k) for k in ("record", "receipt", "recovery"))
            phase, reasons = turn.phase, list(turn.reasons)
        except SeatError as e:
            from claude_headless.errors import EXECUTION_NOT_FOUND
            if e.code == EXECUTION_NOT_FOUND and not e.lost:
                raise SeatError(f"❌ no Claude session {eid} on the host. Copy the id from the tool output.",
                                code=EXECUTION_NOT_FOUND) from None
            phase, reasons = "unknown", [f"the Claude host is unreachable: {str(e).splitlines()[0][:200]}"]
            if e.exit_code == EXIT_NO_HOST:
                host = None
        if phase == "gone":   # archived: trimmed into History, as OpenCode's deleted session ends its wait
            raise SeatError(f"❌ {eid}: {'; '.join(reasons)}; nothing more will happen there")
        notice = channels_warning_line(record) if record else None
        if notice and notice != channel_notice:
            out("   " + notice)
            channel_notice = notice
        if phase == "done":
            result = _last_result(receipt)
            final = str((turn.evidence.get("result") or {}).get("result") or "").strip()
            if result_text is not None:
                result_text.append(final)
            if (record.get("labels") or {}).get("fork_source") in ("manager", "conductor") and not final:
                out(f"⚠️ needs attention: {eid} ended without a final Result.")
                return EXIT_ATTENTION
            out((f"✅ {eid} done" if result_text is None else f"· {eid} turn ended")
                + f" · {describe(record)} · socket {record.get('socket') or '—'} · generation "
                f"{record.get('generation')} · Max subscription (no per-call charge)")
            out("   " + _quota(host, record))
            if fork := fork_cache(record):
                out("   " + fork["line"])
            if notice := fork_notice_line(record):
                out("   " + notice)
            for line in _escalation_lines(host, eid, record) + _result_lines(result, tail, record):
                out(line)
            return EXIT_DONE
        if phase == "attention":
            out(f"⚠️  {eid} NEEDS ATTENTION · {describe(record)} · socket {record.get('socket') or '—'}")
            for reason in reasons:
                out(f"   - {reason}")
            if record.get("pending_recovery") and (recovery or {}).get("status") == "blocked":
                out(f"   after inspecting: `{HINT} resolve {eid} --recovery {record['pending_recovery']} --note-file ‹file›`")
            for line in _escalation_lines(host, eid, record) + _result_lines(_last_result(receipt), tail, record):
                out(line)
            return EXIT_ATTENTION
        key = (phase, reasons[0] if phase in ("recovering", "unknown") else None)
        if key != seen:
            seen = key
            icon = {"starting": "🛫", "running": "⚙️ ", "waiting": "⏳", "recovering": "⏸️ ", "unknown": "❓"}.get(phase, "·")
            out(f"{icon} {eid} {phase}: {'; '.join(reasons)}")
            if phase == "recovering" and host is not None:
                out("   " + _quota(host, record))
        if clock() - t0 >= max_s:
            if phase == "unknown":
                out(f"❓ {eid} UNKNOWN after {max_s:.0f}s: {'; '.join(reasons)}. Never treat it as done; read its socket "
                    f"for landed work, and call `{HINT} wait {eid} --max {max_s:.0f}` again.")
                return EXIT_UNKNOWN
            out(f"⏳ {eid} still {phase} after {max_s:.0f}s — call `{HINT} wait {eid} --max {max_s:.0f}` again")
            return EXIT_RUNNING
        sleep(max(0.0, min(poll, max_s - (clock() - t0))))


def _context_line(report_: dict) -> str:
    if not report_ or not report_.get("ok"):
        return f"context: UNKNOWN ({(report_ or {}).get('reason') or 'no reading'})"
    target = report_.get("target") or {}
    window = report_.get("window_tokens")
    used = report_.get("occupancy_tokens")
    pct = f" ({report_['fraction_used']:.0%})" if isinstance(report_.get("fraction_used"), float) else ""
    tgt = (f" · target {target.get('fraction'):.0%} ({target.get('source')}){' CROSSED' if target.get('crossed') else ''}"
           if target else "")
    return f"context: {used:,} / {window:,}{pct}{tgt} · {report_.get('label') or ''}".rstrip(" ·") \
        if isinstance(window, int) else f"context: {used:,} tokens (window unknown) · {report_.get('label') or ''}"


def context_report(host: HostConnection, eid: str, record: dict, *, wait: bool | None = None) -> dict:
    try:
        return host.call("get_context_usage", execution_id=eid, generation=record.get("generation"),
                         **({'wait': wait} if wait is not None else {}))
    except SeatError as e:
        return {"ok": False, "reason": str(e).splitlines()[0][:200]}


def context_of(execution_id: str, *, host: HostConnection | None = None) -> dict:
    """The seat's context reading (input of its previous completed model call, the role/launch target, advice) plus a
    one-line `line`: what follow_up checks first, for a wrapper's `resume --check-only`. ok False = UNKNOWN, not 0."""
    host, eid = _resolve(execution_id, host, wait=True)
    report_ = context_report(host, eid, host.call("state", execution_id=eid, wait=True), wait=True)
    return {**report_, "line": _context_line(report_)}


def _dedupe_reasons(reasons) -> list[str]:
    counts: dict[str, int] = {}
    for reason in reasons or ():
        text = str(reason)
        counts[text] = counts.get(text, 0) + 1
    return [f"{text} (×{n})" if n > 1 else text for text, n in counts.items()]


# @beacon[
#   id=oc-claude@info,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=`info cc-…` stays a fast gap observer and prints concise status (phase, deduplicated reasons, socket/program/model/context, actual login vs different new-work default, fork/escalation/pipe warnings, last message only when --tail > 0); raw labels and quota diagnostics stay behind --diagnostics.,
# ]
def info(execution_id: str, *, tail: int = 0, host: HostConnection | None = None,
         turn=None, out: Callable = print, diagnostics: bool = False) -> dict:
    """Concise status for a Claude execution; raw host labels/quota diagnostics require diagnostics=True."""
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
        record, recovery, receipt = (turn.evidence.get(k) for k in ("record", "recovery", "receipt"))
        if record is None:
            if turn.phase == "gone":
                raise SeatError(f"❌ no Claude session {eid} on the host", code=EXECUTION_NOT_FOUND)
            raise SeatError(f"❌ Claude host state for {eid}: {'; '.join(turn.reasons)}", EXIT_UNKNOWN)
    else:
        eid = execution_id
        record, recovery, receipt = (turn.evidence.get(k) for k in ("record", "recovery", "receipt"))
        if record is None:
            return {"execution_id": eid, "phase": turn.phase, "reasons": list(turn.reasons), "record": None}
    labels = record.get("labels") or {}
    phase, reasons = turn.phase, list(turn.reasons)
    s = {"execution_id": eid, "phase": phase, "reasons": reasons, "busy": seat_busy(record),
         "labels": labels, "role": record.get("role"), "agent": record.get("agent"),
         "model": record.get("requested_model"), "effort": record.get("requested_effort"),
         "program": record.get("program"), "socket": record.get("socket"), "parent": record.get("parent"),
         "owning_conductor": record.get("owning_conductor"), "generation": record.get("generation"),
         "state": record.get("state"), "owner": record.get("owner"),
         "pending_escalations": record.get("pending_escalations") or [], "recovery": recovery,
         "last_input_uuid": record.get("last_input_uuid"), "last_result": _last_result(receipt),
         "record": record}
    out(f"   {labels.get('title') or describe(record)}")
    meta = [f"socket={record.get('socket') or '—'}", f"program={record.get('program') or '—'}"]
    if record.get("parent"):
        meta.append(f"parent={record['parent']}")
    if record.get("owning_conductor"):
        meta.append(f"conductor={record['owning_conductor']}")
    meta.append(f"gen {record.get('generation')}")
    meta.append(f"launched {hhmm(record.get('first_launched_at'))}")
    meta.append(f"last input {hhmm(record.get('last_input_at'))}")
    out("   " + " · ".join(meta))
    out("   " + settings_line(record))
    if fork := fork_cache(record):
        out("   " + fork["line"])
    if notice := fork_notice_line(record):
        out("   " + notice)
    if notice := channels_warning_line(record):
        out("   " + notice)
    if record.get("settings_unverified"):
        out(f"   ⚠️  {record.get('settings_unverified_disclosure') or 'settings unverified'}")
    if labels.get("prompt_drift"):
        out(f"   ⚠️  DOCTRINE DRIFT at launch: these prompt overrides were skipped (their passages kept the OpenCode "
            f"wording): {labels['prompt_drift']}")
    conn = host
    if conn is None:
        try:
            conn = connect(require_seats=False, wait=False)
        except SeatError:
            conn = None
    if conn is not None:
        out("   " + _context_line(context_report(conn, eid, record, wait=False)))
    else:
        out("   context: UNKNOWN (Claude host unavailable)")
    proc_text = account_text(process_account(record))
    out("   process login: " + proc_text)
    try:
        sel_text = account_text(selected_account())
    except SeatError:
        sel_text = None
    if sel_text is None:
        out("   default for new work: unavailable")
    elif sel_text != proc_text or diagnostics:
        out("   default for new work: " + sel_text)
    if conn is not None:
        for line in _escalation_lines(conn, eid, record) + _result_lines(s["last_result"], tail, record):
            out(line)
    else:
        for line in _result_lines(s["last_result"], tail, record):
            out(line)
    if diagnostics:
        out("--- diagnostics ---")
        out(f"   state={record.get('state')} · owner={record.get('owner')} · "
            f"last_input_uuid={record.get('last_input_uuid') or '—'}")
        extra = {k: v for k, v in labels.items() if k not in ("title",)}
        if extra:
            out("   labels: " + ", ".join(f"{k}={v}" for k, v in sorted(extra.items())))
        if conn is not None:
            out("   " + _quota(conn, record))
    return s


# ------------------------------------------------------------------------------------ follow-up

def _await_gone(host: HostConnection, eid: str, *, budget: float, sleep: Callable, clock: Callable) -> dict:
    t0 = clock()
    while True:
        try:
            record = host.call("state", execution_id=eid, wait=False)
        except SeatError as error:
            if error.exit_code not in (EXIT_NO_HOST, EXIT_UNKNOWN) and not error.lost:   # a host or Reader gap waits
                raise
            if clock() - t0 >= budget:
                raise SeatError(f"❓ {eid}: Claude host UNKNOWN while observing process close; "
                                "no second close or resume was attempted", EXIT_UNKNOWN) from None
            sleep(.5)
            continue
        if record.get("owner") == "gone":
            return record
        if record.get("owner") == "unknown" or clock() - t0 >= budget:
            raise SeatError(f"❌ {eid}: its process is still closing (state {record.get('state')}, owner "
                            f"{record.get('owner')}); try the follow-up again shortly", EXIT_RUNNING)
        sleep(0.5)


# @beacon[
#   id=oc-claude@follow_up,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Follow-up guards the live generation's actual credential or exact resume ticket, preserving fork affinity and defaults. Carry a report writer's RESEARCH.explain row so paid extra usage cannot admit a new support input. Other weekly-only warnings and exact input, context, recovery and uncertain reply handling stay in place. An optional message_uuid sends the follow-up under an input id its caller chose before the send (P3 E1.3: the result boundary oc_seat stamps on it).,
# ]
def follow_up(execution_id: str, prompt: str, *, host: HostConnection | None = None, force: bool = False,
              check_context: bool = True, settings: dict | None = None, enforce_quota: bool = True,
              switch: dict | None = None, switch_why: str = "oc_seat resume", out: Callable = print, ready_budget: float = READY_BUDGET, ack_budget: float = 120.0, poll: float = 0.5,
              sleep: Callable = time.sleep, clock: Callable = time.monotonic, stamp: dict | None = None,
              only_if_idle: bool = False, message_uuid: str | None = None) -> dict:
    """→ {"execution_id", "generation", "message_uuid", "acknowledged", "resumed", "context", "superseded_recovery"}.
    A still-scheduled automatic recovery is superseded (the follow-up replaces its `continue`); one that is claimed or
    accepted is sending right now, so the follow-up waits for it (exit 2). Open escalations never refuse it: the
    Conductor writing is their addressee, and the host records them on the receipt. `switch` (switch_choice:
    {"model", "effort"}) switches the same conversation's model and/or thinking level first: planned before anything
    is resumed (plan_switch), applied once the seat is ready and verified by readback (apply_switch), then sent.
    A live follow-up checks/reports the process account. Each ended-resume admission pins
    the default, or a Manager fork's own login with room, for its quota check and launch. Only the exact pre-spawn expired-ticket
    refusal can complete once with a fresh admission after observing no new generation;
    a lost/ambiguous reply only queries and never re-admits."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise SeatError("❌ the follow-up message is empty")
    host = host or connect()
    host, eid = _resolve(execution_id, host, wait=True)
    record = host.call("state", execution_id=eid)
    if record.get("role") == "Manager":
        raise SeatError(f"❌ {eid} is a Manager conversation: Dan writes to it through the pane, never a script")
    if record.get("owner") == "unknown" or record.get("state") == "ownership_unknown":
        raise SeatError(f"❌ {eid}: ownership unknown; no second writer. Wait for the host to reconcile it.", EXIT_UNKNOWN)
    rid = record.get("pending_recovery")
    recovery = _recovery(host, eid, record) if rid else None
    if rid and (recovery or {}).get("status") in ("claimed", "accepted"):
        from claude_headless.errors import RECOVERY_ACTIVE
        raise SeatError(f"❌ {eid}: automatic recovery {rid} is sending its `continue` right now; `{HINT} wait {eid}`, "
                        "then follow up", EXIT_RUNNING, code=RECOVERY_ACTIVE)
    if record.get("pending_message_uuids"):
        # An input its ended (or replaced) process can never answer is released by the follow-up itself, as the pane's
        # reconnect does for a Manager (never replayed, effects uncertain); one a live turn may still answer stays, so
        # the seat is busy below. The recovery that covered a released input is dispositioned with it.
        if release_unanswerable(host, eid, "superseded by an oc_claude follow-up (it carries the next instruction)",
                                out).get("released"):
            record = host.call("state", execution_id=eid)
            rid = record.get("pending_recovery")
            recovery = _recovery(host, eid, record) if rid else None
    # A scheduled (or blocked) recovery is superseded below, so it is not "busy" here.
    busy_view = {**record, "pending_recovery": None} if rid else record
    if seat_busy(busy_view):
        from claude_headless.errors import OWN_TURN_BUSY
        raise SeatError(f"❌ {eid} is busy ({'; '.join(busy_reasons(busy_view)) or record.get('state')}): a follow-up "
                        f"goes only to an idle seat; `{HINT} wait {eid}` first (Claude Send is idle-only).",
                        code=OWN_TURN_BUSY)
    escalations = record.get("pending_escalations") or []
    if escalations and not host_records_escalations(host):
        raise SeatError(f"❌ {eid} has {len(escalations)} pending escalation(s), and this Claude host (started before "
                        "escalations stopped blocking a seat's Send; that activates at Dan's next guarded host restart) "
                        f"withholds the Send until they are dispositioned (`{HINT} info {eid}`, then `{HINT} resolve …`).",
                        EXIT_ATTENTION)
    if escalations:
        out(f"⚠️  {eid}: {len(escalations)} open escalation(s) go on this follow-up's receipt (`{HINT} info {eid}`); "
            "resolve them once handled")
    if record.get("state") == "launch_failed" or not record.get("initialized") and record.get("owner") == "gone" \
            and not record.get("last_input_uuid"):
        raise SeatError(f"❌ {eid} never started (state {record.get('state')}); start a fresh seat instead.")
    ctx = context_report(host, eid, record) if check_context else None
    if ctx is not None:
        out(f"🧮 {eid} · {_context_line(ctx)}")
        if ctx.get("ok") and (ctx.get("target") or {}).get("crossed") and not force:
            raise SeatError(f"⛔ {eid} is at or past its context target: do NOT follow up. Start a fresh seat with the "
                            "continuation as its task (or pass force).", EXIT_CONTEXT)
    changes = plan_switch(host, eid, record, switch, ctx=ctx, out=out) if switch else {}
    resumed = False
    superseded = None
    with start_lock(host):
        if rid:
            # The follow-up replaces the scheduled `continue`: cancel it first (the host refuses if it has just
            # been claimed), so it can neither race the resume below nor wake the seat a second time.
            host.call("resolve_recovery", execution_id=eid, recovery_id=rid,
                      disposition="superseded by an oc_claude follow-up (the follow-up replaces its continue)")
            superseded = rid
            out(f"⏭️  {eid}: automatic recovery {rid} ({(recovery or {}).get('status') or '?'}) superseded by this "
                "follow-up")
            record = host.call("state", execution_id=eid)
        if record.get("state") == "launch_blocked" and record.get("owner") == "host":
            # Blocked at launch (its native initialize did not confirm Max, e.g. an expired login): closing it is the
            # safe direction, and the resume below checks the login again.
            out(f"↻ {eid}: its process is blocked at launch; closing it to resume the same conversation")
            host.call("close_input", execution_id=eid, generation=record.get("generation"))
            record = _await_gone(host, eid, budget=60.0, sleep=sleep, clock=clock)
        halt = record.get("quota_halt")
        if (isinstance(halt, dict) and halt.get("generation") == record.get("generation")
                and record.get("state") == "ready" and record.get("owner") == "host"):
            # Halted for a usage limit: its process still holds the login it started with. Close it so the resume
            # below starts on the current login; if the host cannot close it yet, the follow-up goes to it as before.
            out(f"↻ {eid}: halted for a usage limit; closing its process so it resumes on the current login")
            try:
                host.call("close_input", execution_id=eid, generation=record.get("generation"))
                record = _await_gone(host, eid, budget=60.0, sleep=sleep, clock=clock)
            except SeatError as e:
                out(f"⚠️  {eid}: its process could not be closed ({str(e).splitlines()[0][:200]}); following up on it")
                record = host.call("state", execution_id=eid)
        if record.get("state") == "input_closing" or record.get("owner") == "draining":
            record = _await_gone(host, eid, budget=60.0, sleep=sleep, clock=clock)
        if record.get("owner") == "gone":
            out(f"↻ {eid}: its process ended (state {record.get('state')}); resuming the same conversation")
            def attempt():
                with account_admission(host, eid, resume=bool(record.get('fork_login') or
                        (record.get('labels') or {}).get('fork_source') == 'manager'), out=out) as admission:
                    if enforce_quota:
                        quota_guard(host, role=record.get("role") or "worker", settings=settings, exclude=eid, out=out,
                                    follow_up=True, account=admission.get("account"),
                                    credential_binding=admission.get("credential_binding"),
                                    **({"labels": record["labels"]} if conductor_fork(record.get("labels"))
                                       or (record.get("labels") or {}).get("row") == "RESEARCH.explain" else {}))
                    return host.call("resume", execution_id=eid, wait=True,
                                     **({'admission_id': admission['admission_id']} if admission else {}))
            try:
                _admission_after_gap(host, eid, 'resume', attempt, previous_generation=record.get('generation'))
            except SeatError as error:
                if not error.lost:
                    raise
                try:
                    resumed_record = host.call('state', execution_id=eid, wait=True)
                except SeatError:
                    resumed_record = None
                if (not isinstance(resumed_record, dict) or resumed_record.get('execution_id') != eid
                        or resumed_record.get('generation', 0) <= record.get('generation', 0)):
                    raise SeatError(f"❓ {eid}: resume outcome UNKNOWN; inspect this exact UUID/generation. "
                                    "Nothing was repeated or sent", EXIT_UNKNOWN) from None
            resumed = True
        elif record.get("state") != "ready":
            raise SeatError(f"❌ {eid}: state {record.get('state')} (owner {record.get('owner')}); nothing sent")
        elif enforce_quota:
            quota_guard(host, role=record.get("role") or "worker", settings=settings, exclude=eid, out=out,
                        follow_up=True, account=process_account(record),
                        credential_binding=record.get("credential_binding"),
                        **({"labels": record["labels"]} if (record.get("labels") or {}).get("row")
                           == "RESEARCH.explain" else {}))
    ready = wait_ready(host, eid, budget=ready_budget, out=out, poll=poll, sleep=sleep, clock=clock)
    if resumed and (line := fork_login_line(ready)):
        out(line)
    if changes:
        ready = apply_switch(host, eid, ready, changes, why=switch_why, out=out)
    receipt = deliver(host, eid, ready["generation"], prompt, budget=ack_budget, out=out, poll=poll, sleep=sleep,
                      clock=clock, stamp=stamp, **({"only_if_idle": True} if only_if_idle else {}),
                      message_uuid=message_uuid)   # the caller's chosen input id (P3 E1.3), else deliver's own
    out(f"📨 FOLLOW-UP sent to {eid} (generation {ready['generation']}{', resumed' if resumed else ''}"
        f"{', on ' + str(ready.get('requested_model')) + ' · ' + str(ready.get('requested_effort')) if changes else ''})"
        f" · process login: {account_text(process_account(ready))}")
    return {"execution_id": eid, "generation": ready["generation"], "message_uuid": receipt["message_uuid"],
            "acknowledged": bool(receipt.get("acknowledged") or receipt.get("completed")), "resumed": resumed,
            "context": ctx, "superseded_recovery": superseded, "switched": changes,
            "account": process_account(ready)}


# ------------------------------------------------------------------------------------ sockets

# The card body's base rule lives in claude_headless/catalog/rules.py (contract rev 1 §2, §3: one copy).
from claude_headless.catalog.rules import card_of as session_row  # noqa: E402,F401


# @beacon[
#   id=oc-claude@sessions_on_socket,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Fast socket inventory: inventory by socket (cards, session_row's shape) on a host that answers the questions, else the shared full-record page reader with old-host fallback; AP-core match and newest-first normalized rows stay unchanged, while an unreadable host remains UNKNOWN.,
# ]
def sessions_on_socket(socket: str, *, host: HostConnection | None = None) -> list[dict]:
    host = host or connect(require_seats=False, wait=False)
    call = lambda method, **params: host.call(method, wait=False, **params)  # noqa: E731
    # "Ever started": every record on the socket, at any age (the default list is two weeks plus live/busy).
    if asks_questions(host):
        from claude_headless.client import ask_inventory
        rows = [r for r in question_pages(ask_inventory, call, "socket", socket) if same_socket(r.get("socket"), socket)]
    else:
        rows = [session_row(r) for r in list_all(call, all=True, socket=socket) if same_socket(r.get("socket"), socket)]
    return sorted(rows, key=lambda r: r.get("created") or 0, reverse=True)


# @beacon[
#   id=oc-claude@busy_on_socket,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Fast one-session-per-socket Claude observation: seat_facts' busy_on_socket on a host that answers the questions, else every default-window page; recovery/unknown ownership count as busy, but an unavailable host (including an absent socket during restart) is UNKNOWN, never evidence that no sessions exist.,
# ]
def busy_on_socket(socket: str, *, host: HostConnection | None = None) -> tuple[bool, list[dict]]:
    """(status known?, busy Claude sessions). A missing/refused host is unknown, not quiet."""
    if host is None:
        try:
            host = connect(require_seats=False, wait=False)
        except SeatError as e:
            return False, []
    call = lambda method, **params: host.call(method, wait=False, **params)  # noqa: E731
    try:
        if asks_questions(host) and (socket or "").strip():
            from claude_headless.client import ask_seat_facts
            return True, [c for c in ask_seat_facts(call, socket)["busy_on_socket"]
                          if same_socket(c.get("socket"), socket) and c.get("role") != "Manager"]
        rows = list_all(call)
    except SeatError:
        return False, []
    return True, [session_row(r) for r in rows if same_socket(r.get("socket"), socket)
                  and r.get("role") != "Manager" and seat_busy(r)]


# ------------------------------------------------------------------------------------ cancel / resolve

# @beacon[
#   id=oc-claude@cancel,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Required fallback switch waits for the host before releasing unanswerable inputs, cancelling a pending recovery and closing input; never replays an uncertain control, and retains busy/already-sending refusals.,
# ]
def cancel(execution_id: str, note: str, *, host: HostConnection | None = None, out: Callable = print) -> dict:
    if not isinstance(note, str) or not note.strip():
        raise SeatError("❌ cancel needs a note (why: e.g. 'switched to the cast row's fallback')")
    host, eid = _resolve(execution_id, host, wait=True)
    record = host.call("state", execution_id=eid)
    if record.get("role") == "Manager":
        raise SeatError(f"❌ {eid} is a Manager conversation; scripts never close it")
    actions = []
    rid = record.get("pending_recovery")
    recovery = (_recovery(host, eid, record) or {}) if rid else {}
    if recovery.get("status") in ("claimed", "accepted"):
        raise SeatError(f"❌ {eid}: recovery {rid} is sending its continue right now; `{HINT} wait {eid}`, then "
                        "cancel again", EXIT_RUNNING)
    if record.get("pending_message_uuids") or rid:
        # Inputs its ended process can never answer are abandoned with the cancel (released, never replayed), and the
        # recovery that would have continued them is cancelled with them.
        answer = release_unanswerable(host, eid, f"cancelled by oc_claude: {note}", lambda _: None)
        if answer.get("released"):
            actions.append(f"{len(answer['released'])} uncertain input(s) released (never replayed)")
        if answer.get("recovery"):
            actions.append(f"recovery {rid} ({recovery.get('status') or '?'}) cancelled")
            rid = None
        if answer:
            record = host.call("state", execution_id=eid)
    if rid:
        host.call("resolve_recovery", execution_id=eid, recovery_id=rid, disposition=f"cancelled by oc_claude: {note}")
        actions.append(f"recovery {rid} ({recovery.get('status') or '?'}) cancelled")
        record = host.call("state", execution_id=eid)
    state, owner = record.get("state"), record.get("owner")
    if owner == "host" and state in ("ready", "launch_blocked"):
        if seat_busy(record):
            raise SeatError(f"❌ {eid} is busy ({'; '.join(busy_reasons(record))}): it cannot be closed mid-turn. Wait "
                            "for it to end, then cancel again (interrupting a seat is not wired yet)."
                            + (f" Done so far: {'; '.join(actions)}." if actions else ""), EXIT_RUNNING)
        host.call("close_input", execution_id=eid, generation=record.get("generation"))
        actions.append("input closed (the process exits once Claude finishes)")
    elif owner == "gone":
        actions.append("its process had already ended")
    elif state == "input_closing":
        actions.append("its input was already closing")
    else:
        actions.append(f"process left as it is (state {state}, owner {owner})")
    out(f"🛑 {eid} cancelled: " + " · ".join(actions))
    if record.get("pending_escalations"):
        out(f"   {len(record['pending_escalations'])} escalation(s) stay open: `{HINT} info {eid}`")
    return {"execution_id": eid, "actions": actions}


# @beacon[
#   id=oc-claude@resolve,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Required operator disposition waits before connect for an escalation, recovery, unanswerable input release or infrastructure clear; original selectors/IDs stay exact and a possibly written control is never repeated.,
# ]
def resolve(execution_id: str, *, note: str, incident: str | None = None, recovery: str | None = None,
            all_escalations: bool = False, release_inputs: bool = False, clear_infrastructure: bool = False,
            host: HostConnection | None = None, out: Callable = print) -> list[dict]:
    if sum(bool(x) for x in (incident, recovery, all_escalations, release_inputs, clear_infrastructure)) != 1:
        raise SeatError("❌ resolve exactly one of --incident ID, --recovery ID, --all-escalations, --release-input "
                        "or --clear-infrastructure")
    if not isinstance(note, str) or not note.strip():
        raise SeatError("❌ resolve needs a disposition note (what you inspected and decided)")
    host, eid = _resolve(execution_id, host, wait=True)
    record = host.call("state", execution_id=eid)
    done = []
    if (release_inputs or clear_infrastructure) and not host_releases_inputs(host):
        raise SeatError(f"❌ {eid}: this Claude host predates release_input / clear_infrastructure_error; they arrive "
                        "with Dan's next guarded host restart (scripts/claude_restart.sh)", EXIT_ATTENTION)
    if clear_infrastructure:
        answer = host.call("clear_infrastructure_error", execution_id=eid, disposition=note) or {}
        line = (f"✔️  {eid}: durability failure " + ("cleared, the gap journaled" if answer.get("cleared")
                                                       else "was not set") + f" (state {answer.get('state')})")
        if answer.get("pending_message_uuids"):
            line += f"; inputs the gap may have answered: `{HINT} resolve {eid} --release-input --note-file ‹file›`"
        out(line)
        return [answer]
    if release_inputs:
        answer = release_unanswerable(host, eid, note, out)
        if answer.get("held") and not answer.get("released"):
            raise SeatError(f"❌ {eid}: nothing released: its pending input(s) may still be answered (held, above)",
                            EXIT_RUNNING)
        out(f"✔️  {eid}: {len(answer.get('released') or [])} input(s) released"
            + (f" · recovery {answer['recovery'].get('recovery_id')} {answer['recovery'].get('status')}"
               if answer.get("recovery") else "")
            + (f" · {len(answer['acknowledged_escalations'])} escalation(s) about them answered"
               if answer.get("acknowledged_escalations") else ""))
        return [answer]
    if recovery:
        if host_releases_inputs(host):
            answer = release_unanswerable(host, eid, note, out, recovery_id=recovery)
            if answer.get("recovery") is None and answer.get("held"):
                raise SeatError(f"❌ {eid}: recovery {recovery} stays: its input(s) may still be answered (held, "
                                "above)", EXIT_RUNNING)
            done.append(answer.get("recovery") or {"recovery_id": recovery, "status": "already dispositioned"})
        else:
            done.append(host.call("resolve_recovery", execution_id=eid, recovery_id=recovery, disposition=note))
        out(f"✔️  {eid}: recovery {recovery} dispositioned ({done[-1].get('status')})")
        return done
    pending = record.get("pending_escalations") or []
    if all_escalations:
        ids = list(pending)
        if not ids:
            out(f"   {eid}: no pending escalations")
    else:
        hits = [i for i in pending if i.startswith(incident)] if len(incident) >= 8 else []
        ids = hits if len(hits) == 1 else [incident]
        if len(hits) > 1:
            raise SeatError(f"❌ incident prefix {incident!r} is ambiguous among the pending escalations; give more")
    for iid in ids:
        done.append(host.call("resolve_incident", execution_id=eid, incident_id=iid, disposition=note))
        out(f"✔️  {eid}: incident {iid[:12]} ({done[-1].get('category')}) dispositioned")
    return done


# ------------------------------------------------------------------------------------ CLI

def _labels(items: list[str] | None) -> dict | None:
    if not items:
        return None
    labels = {}
    for item in items:
        key, sep, raw = item.partition("=")
        if not sep:
            raise SeatError(f"❌ --label {item!r}: key=value")
        try:
            value = json.loads(raw)
            if isinstance(value, (dict, list)):
                value = raw
        except ValueError:
            value = raw
        labels[key.strip()] = value
    return labels


def _rang(eid: str, code: int) -> int:
    """A return that leaves `eid` running (2 still running, 5 UNKNOWN): the one wake line, the code passed through."""
    if code in (EXIT_RUNNING, EXIT_UNKNOWN):
        print(oc_doorbell.seat_wake_line(eid, oc_doorbell.WAIT_ENDED))
    if code == EXIT_RUNNING:
        return oc_doorbell.Outcome(code, f"⏳ still running: {eid}; re-arm with "
                                  f"`{oc_doorbell.SEAT} wait {eid} --max {oc_doorbell.WAKE_MAX}`.")
    return code


def _cli_wait(eid: str, maximum: float) -> int:
    """Normalize a proven Manager's notification only; native wait() and admission exceptions keep raw codes."""
    caller, note = oc_doorbell.identify_caller("Manager doorbell")
    if note:
        print(note)
    return oc_doorbell.manager_notice(lambda: _rang(eid, wait(eid, max_s=maximum)),
                                      manager=caller is not None, target=eid)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start", help="launch one Claude session and send its first message")
    s.add_argument("--agent", help="agent file whose model/level apply unless --model/--variant")
    s.add_argument("--model", help="anthropic/claude-…[#level] (or a bare host model name with --variant)")
    s.add_argument("--variant", help="thinking level (low|medium|high|xhigh|max)")
    s.add_argument("--role", required=True, choices=LAUNCH_ROLES)
    s.add_argument("--cwd", required=True, help="absolute working directory")
    prose_flag(s, "--prompt", strip=False, allow_empty=True, help="the first message")
    prose_flag(s, "--system-prompt", strip=False, allow_empty=True,
               help="the system prompt; a fork may omit it to inherit its base's")
    s.add_argument("--socket"); s.add_argument("--program"); s.add_argument("--parent")
    s.add_argument("--owning-conductor"); s.add_argument("--target", type=float)
    s.add_argument("--label", action="append", help="key=value provenance label (repeatable)")
    s.add_argument("--no-wait", action="store_true"); s.add_argument("--max", type=float, default=540)
    st = sub.add_parser("status"); st.add_argument("id")
    w = sub.add_parser("wait"); w.add_argument("id"); w.add_argument("--max", type=float, default=540)
    i = sub.add_parser("info"); i.add_argument("id"); i.add_argument("--tail", type=int, default=0)
    i.add_argument("--diagnostics", action="store_true")
    f = sub.add_parser("follow-up"); f.add_argument("id")
    prose_flag(f, "--prompt", strip=False, allow_empty=True, help="the message to send")
    f.add_argument("--force", action="store_true", help="send even at/past the context target")
    f.add_argument("--no-wait", action="store_true"); f.add_argument("--max", type=float, default=540)
    so = sub.add_parser("socket"); so.add_argument("socket")
    c = sub.add_parser("cancel"); c.add_argument("id")
    prose_flag(c, "--note", required=True, help="why (e.g. switched to the cast row's fallback)")
    r = sub.add_parser("resolve"); r.add_argument("id")
    prose_flag(r, "--note", required=True, help="what you inspected and decided")
    r.add_argument("--incident"); r.add_argument("--recovery"); r.add_argument("--all-escalations", action="store_true")
    r.add_argument("--release-input", action="store_true",
                   help="release the pending input(s) no process can answer any more (never replayed)")
    r.add_argument("--clear-infrastructure", action="store_true",
                   help="clear a host durability failure once storage works again (the gap is journaled)")
    sub.add_parser("quota")
    he = sub.add_parser("health", help="the host's verbs table (count, time, largest reply), its steps over 50 ms and "
                                       "the Reader's hand-offs")
    he.add_argument("--json", action="store_true", help="print health's verbs, slow_steps and reader as JSON")
    ro = sub.add_parser("route"); ro.add_argument("agent_or_model")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "start":
            spec = a.model
            if spec and "/" not in spec:
                spec = "anthropic/" + spec
            choice = claude_launch_choice(agent=a.agent, model=spec, variant=a.variant)
            prompt = a.prompt
            system = a.system_prompt or ""
            res = start(model=choice["model"], effort=choice["effort"], system_prompt=system, prompt=prompt or "",
                        role=a.role, cwd=a.cwd, socket=a.socket, program=a.program, parent=a.parent, agent=a.agent,
                        owning_conductor=a.owning_conductor, context_target=a.target, labels=_labels(a.label))
            print(f"   message {res['message_uuid']} · {'acknowledged' if res['acknowledged'] else 'accepted'}")
            if a.no_wait:
                print(oc_doorbell.seat_wake_line(res["execution_id"], oc_doorbell.NO_NOTICE))
                return EXIT_DONE
            return _cli_wait(res["execution_id"], a.max)
        if a.cmd == "status":
            s_ = status(a.id)
            print(json.dumps({k: v for k, v in s_.items() if k != "record"}, indent=2, default=str))
            return EXIT_DONE
        if a.cmd == "wait":
            return _cli_wait(a.id, a.max)
        if a.cmd == "info":
            info(a.id, tail=a.tail, diagnostics=a.diagnostics)
            return EXIT_DONE
        if a.cmd == "follow-up":
            res = follow_up(a.id, a.prompt or "", force=a.force)
            if a.no_wait:
                print(oc_doorbell.seat_wake_line(res["execution_id"], oc_doorbell.NO_NOTICE))
                return EXIT_DONE
            return _cli_wait(res["execution_id"], a.max)
        if a.cmd == "socket":
            rows = sessions_on_socket(a.socket)
            if not rows:
                print(f"(no Claude session was ever started on {a.socket})")
            for row in rows:
                print(f"{row['id']} · {'BUSY' if row['busy'] else 'idle'} · {row['kind'] or '?'}"
                      f"{' · quick' if row['quick'] else ''} · created {hhmm(row['created'])} · "
                      f"{(row['title'] or row['agent'] or '')[:90]}")
            return EXIT_DONE
        if a.cmd == "cancel":
            cancel(a.id, a.note)
            return EXIT_DONE
        if a.cmd == "resolve":
            resolve(a.id, note=a.note, incident=a.incident, recovery=a.recovery, all_escalations=a.all_escalations,
                    release_inputs=a.release_input, clear_infrastructure=a.clear_infrastructure)
            return EXIT_DONE
        if a.cmd == "quota":
            host = connect(require_seats=False, wait=False)
            if asks_questions(host):   # the quota row source and the busy set, never the default window
                rows = quota_rows(host, wait=False)
                busy = [r for r in busy_sessions(host, wait=False) if r.get("role") != "Manager"]
            else:
                rows = list_all(lambda method, **params: host.call(method, wait=False, **params))
                busy = [r for r in rows if r.get("role") != "Manager" and seat_busy(r)]
            print(quota_line(quota_snapshot(rows, include_extra_usage=True)))
            settings = load_settings()
            print(f"   busy Claude sessions (non-Manager): {len(busy)} · seat cap {settings['claude_max_seats']} · "
                  f"weekly threshold {settings['claude_quota_seven_day']:.0%} (usable extra usage admits beyond it)")
            for row in busy:
                print(f"   {row.get('execution_id')} · {row.get('role')} · {row.get('socket') or '—'}")
            return EXIT_DONE
        if a.cmd == "health":
            # Line F's table printer: one fast health observation; verbs, slow_steps and line B's reader (its
            # hand-off counts, item 37) ride in health itself.
            from claude_headless.metrics import render
            health = getattr(connect(require_seats=False, wait=False), "health", None) or {}
            print(json.dumps({key: health.get(key) for key in ("verbs", "slow_steps", "reader")}, indent=1) if a.json
                  else render(health))
            return EXIT_DONE
        if a.cmd == "route":
            backend = backend_for(a.agent_or_model)
            print(backend)
            if backend == "claude":
                agent = None if "/" in a.agent_or_model else a.agent_or_model
                model = a.agent_or_model if agent is None else None
                print(json.dumps(claude_launch_choice(agent=agent, model=model)))
            return EXIT_DONE
    except SeatError as e:
        return report(e)
    except KeyboardInterrupt:
        print("interrupted: observation stopped; nothing was cancelled or resent", file=sys.stderr)
        return 130
    return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
