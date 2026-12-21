"""Destination 2 per-claim pass process (`pass_one`, U4-P3) and OpenCode settler (`settle_one`, U4-P4).

Every write runs strictly as `engine` over Unit 2's core `messages` table (`engine.store.Store`) with
I-9 process witnesses (`engine.state.process`), core X11 protected-program claim proof, X-13 halt.lock
preflight + required F8 gate `X21`, bound `X3` claim hooks, native `delivery` forwarding into OpenCode
(`oc_client.oc_prompt`) and Claude/Neon I-12 host `send`, and exact `native_id` OpenCode inbox settlement.
Zero Door, Meta, Seats, Switchboard, or `proc_witness` imports.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import time
from typing import Any
import uuid

import allocator_providers

from .. import identity
from ..state import (
    CoreExtensions,
    StateRefused,
    _write_modules_for,
    check_tx_modules,
    messages as state_messages,
    process as state_process,
    require_executable_filler,
    sessions as state_sessions,
)
from ..store import Store
from .vocab import (
    DELIVERIES,
    STANDING_SEATS,
    InvalidEnvelope,
    InvalidRecipient,
    parse_message_id,
    parse_recipient,
)

DEFAULT_HALT_LOCK = Path("/var/lib/oc-tripwire/halt.lock")
ROOM_ANSWER_CMD = (
    "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh room answer"
)


def read_halt_lock(path: Path | str = DEFAULT_HALT_LOCK) -> tuple[str, str | None]:
    """Read `/var/lib/oc-tripwire/halt.lock` outside SQLite.

    Returns:
      - ``("absent", None)`` strictly on ``FileNotFoundError``.
      - ``("active", incident_id)`` when JSON parses to an object carrying a non-empty string
        ``incident`` (canonical tripwire field) or ``incident_id`` (agreeing if both present).
      - ``("unreadable", None)`` on any other OSError, decode error, or malformed JSON (fail-closed).
    """
    lock_path = Path(path)
    try:
        raw = lock_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ("absent", None)
    except (OSError, UnicodeDecodeError):
        return ("unreadable", None)

    try:
        parsed = json.loads(raw)
    except ValueError:
        return ("unreadable", None)
    if not isinstance(parsed, dict):
        return ("unreadable", None)

    has_inc = "incident" in parsed
    has_inc_id = "incident_id" in parsed
    if has_inc and has_inc_id and parsed["incident"] != parsed["incident_id"]:
        return ("unreadable", None)
    value = parsed.get("incident") if has_inc else parsed.get("incident_id")
    if not isinstance(value, str) or not value.strip():
        return ("unreadable", None)
    return ("active", value.strip())


def _is_seat_address(to_addr: str) -> bool:
    return to_addr in STANDING_SEATS or to_addr.startswith("program:")

def session_deleted(tx: Any, sid: str) -> bool:
    """Read the purge owner's recorded deletion fact through Room only."""
    from ..room import Room
    answer = Room(tx.store).purge(sid, tx=tx)
    if answer.get("code") == "not_found":
        return False
    if not answer.get("ok"):
        raise StateRefused(answer.get("code") or "unknown_coverage", str(answer.get("message")))
    return answer["data"]["state"] == "purged"


def _target_program_lifecycle(tx: Any, to_addr: str, target_session: Mapping[str, Any] | None = None) -> str | None:
    prog_id: str | None = None
    if to_addr.startswith("program:"):
        prog_id = to_addr[len("program:") :]
    elif target_session is not None and target_session.get("program") is not None:
        prog_id = str(target_session["program"])
    if prog_id is None:
        return None
    prow = tx.execute("SELECT lifecycle FROM programs WHERE id = ?", (prog_id,)).fetchone()
    return None if prow is None else prow["lifecycle"]


# @beacon[
#   id=msg@inspect_recipient,
#   slice_labels=opc-mail,opc-addressing,opc-data-questions,
#   kind=ast,
#   comment=The one delivery-aware eligibility reader: resolve the address and sealed program, check purged deletion and the standing-tenure stand-down, then live state, first input, generation, process and Neon prompt admission. Stopped Claude/Neon sessions hold for wake; stopped OpenCode sessions remain deliverable.,
# ]
def inspect_recipient(
    tx: Any,
    to_addr: str,
    *,
    delivery: str = "steer",
    message_id: int | None = None,
    read_proc: Callable[..., str] = state_process.read_process,
    boot_id_path: Path = state_process.BOOT_ID_PATH,
) -> dict[str, Any]:
    """Evaluate recipient structural eligibility and delivery-aware admission in exact Priority 1-14 order."""
    canonical_target = parse_recipient(to_addr)
    if not isinstance(delivery, str) or delivery not in DELIVERIES:
        raise InvalidEnvelope(f"delivery must be 'steer' or 'queue', got {delivery!r}")

    if canonical_target.startswith("program:"):
        target_kind = "program"
        prog_id: str | None = canonical_target[len("program:") :]
    elif canonical_target in STANDING_SEATS:
        target_kind = "standing_seat"
        prog_id = None
    else:
        target_kind = "session"
        prog_id = None

    def _result(
        *,
        disposition: str,
        deliverable_now: bool | None,
        action_needed: str,
        claim_reason: str | None,
        program: str | None = prog_id,
        program_lifecycle: str | None = None,
        holder_row: dict[str, Any] | None = None,
        session: dict[str, Any] | None = None,
        blocking_state: str | None = None,
    ) -> dict[str, Any]:
        return {
            "target": canonical_target,
            "target_kind": target_kind,
            "delivery": delivery,
            "disposition": disposition,
            "blocking_state": blocking_state,
            "deliverable_now": deliverable_now,
            "action_needed": action_needed,
            "claim_reason": claim_reason,
            "program": program,
            "program_lifecycle": program_lifecycle,
            "holder": holder_row["id"] if holder_row is not None else None,
            "holder_row": holder_row,
            "session": session,
        }

    program_lifecycle: str | None = None
    sess: dict[str, Any] | None = None

    # Priorities 1-7: target resolution and program lifecycle checks.
    if target_kind == "program":
        assert prog_id is not None
        prow = tx.execute("SELECT lifecycle FROM programs WHERE id = ?", (prog_id,)).fetchone()
        if prow is None:
            return _result(
                disposition="no_program",
                deliverable_now=False,
                action_needed="none",
                claim_reason="no_target_holder",
            )
        program_lifecycle = prow["lifecycle"]
        if program_lifecycle == "sealed":
            return _result(
                disposition="program_sealed",
                deliverable_now=False,
                action_needed="reopen_and_resume",
                claim_reason="no_target_holder",
                program_lifecycle="sealed",
            )
        if program_lifecycle != "open":
            return _result(
                disposition="lifecycle_not_recorded",
                deliverable_now=False,
                action_needed="declare_lifecycle",
                claim_reason="no_target_holder",
                program_lifecycle=program_lifecycle,
            )
        srow = tx.execute(
            "SELECT * FROM sessions WHERE seat = ? AND holds_seat = 1",
            (canonical_target,),
        ).fetchone()
        if srow is None:
            return _result(
                disposition="no_holder",
                deliverable_now=False,
                action_needed="resume_required",
                claim_reason="no_target_holder",
                program_lifecycle="open",
            )
        sess = dict(srow)
    elif target_kind == "standing_seat":
        srow = tx.execute(
            "SELECT * FROM sessions WHERE seat = ? AND holds_seat = 1",
            (canonical_target,),
        ).fetchone()
        if srow is None:
            return _result(
                disposition="no_holder",
                deliverable_now=False,
                action_needed="seat_recovery_or_launch",
                claim_reason="no_target_holder",
            )
        sess = dict(srow)
        prog_id = sess.get("program")
    else:
        srow = tx.execute("SELECT * FROM sessions WHERE id = ?", (canonical_target,)).fetchone()
        if srow is None:
            return _result(
                disposition="no_session_row",
                deliverable_now=False,
                action_needed="none",
                claim_reason="no_target_holder",
            )
        sess = dict(srow)
        if sess.get("program") is not None:
            prog_id = str(sess["program"])
            prow = tx.execute("SELECT lifecycle FROM programs WHERE id = ?", (prog_id,)).fetchone()
            if prow is None:
                return _result(
                    disposition="no_program",
                    deliverable_now=False,
                    action_needed="none",
                    claim_reason="no_target_holder",
                    program=prog_id,
                    program_lifecycle=None,
                    holder_row=sess,
                    session=None,
                )
            program_lifecycle = prow["lifecycle"]
            if program_lifecycle == "sealed":
                return _result(
                    disposition="program_sealed",
                    deliverable_now=False,
                    action_needed="none",
                    claim_reason="no_target_holder",
                    program=prog_id,
                    program_lifecycle="sealed",
                    holder_row=sess,
                    session=None,
                )
            if program_lifecycle != "open":
                return _result(
                    disposition="lifecycle_not_recorded",
                    deliverable_now=False,
                    action_needed="none",
                    claim_reason="no_target_holder",
                    program=prog_id,
                    program_lifecycle=program_lifecycle,
                    holder_row=sess,
                    session=None,
                )

    assert sess is not None

    # Deletion is orthogonal to running state. No pending, planned or deleting fence.
    if session_deleted(tx, sess["id"]):
        return _result(
            disposition="target_deleted",
            deliverable_now=False,
            action_needed="none",
            claim_reason="session_deleted",
            program=prog_id,
            program_lifecycle=program_lifecycle,
            holder_row=sess,
            session=sess,
        )

    from ..room import Room
    if target_kind == "standing_seat" and Room(tx.store).stood_down(sess, tx=tx):
        return _result(
            disposition="stood_down",
            deliverable_now=False,
            action_needed="wait",
            claim_reason="stood_down",
            program=prog_id,
            program_lifecycle=program_lifecycle,
            holder_row=sess,
            session=sess,
        )
    if sess["engine"] in ("claude", "antigravity") and sess["live_state"] == "stopped":
        return _result(
            disposition="stopped", deliverable_now=False, action_needed="wake",
            claim_reason="session_stopped", program=prog_id, program_lifecycle=program_lifecycle,
            holder_row=sess, session=sess,
        )

    # Priority 9: first-input gate (§5.2) on held seats (message_id == seat_input bypasses).
    if sess["holds_seat"] == 1:
        seat_input_id = sess["seat_input"]
        if seat_input_id is None:
            return _result(
                disposition="awaiting_first_input",
                deliverable_now=False,
                action_needed="wait",
                claim_reason="nothing_claimed_while_seat_input_null",
                program=prog_id,
                program_lifecycle=program_lifecycle,
                holder_row=sess,
                session=sess,
            )
        seat_input_row = tx.execute(
            "SELECT state FROM messages WHERE id = ?",
            (seat_input_id,),
        ).fetchone()
        if seat_input_row is None or seat_input_row["state"] != "passed":
            if message_id is None or int(message_id) != int(seat_input_id):
                return _result(
                    disposition="awaiting_first_input",
                    deliverable_now=False,
                    action_needed="wait",
                    claim_reason="first_input_gate",
                    program=prog_id,
                    program_lifecycle=program_lifecycle,
                    holder_row=sess,
                    session=sess,
                )

    # Priorities 10-12 & engine validation (strictly from sessions.engine, never id prefix).
    engine = sess["engine"]
    if engine in ("claude", "antigravity"):
        if sess["generation"] is None:
            return _result(
                disposition="generation_not_recorded",
                deliverable_now=False,
                action_needed="wait_or_inspect",
                claim_reason="generation_not_recorded",
                program=prog_id,
                program_lifecycle=program_lifecycle,
                holder_row=sess,
                session=sess,
            )
        if read_proc is state_process.read_process and boot_id_path is not state_process.BOOT_ID_PATH:
            pstate = read_proc(sess["pid"], sess["pid_start"], sess["boot_id"], boot_id_path=boot_id_path)
        else:
            pstate = read_proc(sess["pid"], sess["pid_start"], sess["boot_id"])
        if pstate == "gone":
            return _result(
                disposition="stopped",
                deliverable_now=False,
                action_needed="wake",
                claim_reason="session_stopped",
                program=prog_id,
                program_lifecycle=program_lifecycle,
                holder_row=sess,
                session=sess,
            )
        if pstate != "alive":
            return _result(
                disposition="process_not_known",
                deliverable_now=None,
                action_needed="inspect",
                claim_reason=f"process_{pstate.replace(' ', '_')}",
                program=prog_id,
                program_lifecycle=program_lifecycle,
                holder_row=sess,
                session=sess,
            )
    elif engine == "opencode":
        # Stored-fact check only: OpenCode OS process is not known; zero read_proc call.
        pass
    else:
        return _result(
            disposition="unknown_engine",
            deliverable_now=False,
            action_needed="none",
            claim_reason="unknown_engine",
            program=prog_id,
            program_lifecycle=program_lifecycle,
            holder_row=sess,
            session=sess,
        )

    # Priority 13: 38d5b2e59 delivery-aware Neon prompt hold.
    # Native Neon steers may overlap already-passed prompts; uncertainty ('not known') and
    # in-flight writes ('passing') hold every delivery kind; explicit 'queue' waits for replies.
    if engine == "antigravity":
        blocking = tx.execute(
            """SELECT state FROM messages
               WHERE passed_to = ? AND generation = ?
                 AND (state IN ('passing', 'not known') OR (state = 'passed' AND replied_at IS NULL))
                 AND (? = 'queue' OR state != 'passed')
               ORDER BY CASE state WHEN 'not known' THEN 0 WHEN 'passing' THEN 1 ELSE 2 END
               LIMIT 1""",
            (sess["id"], sess["generation"], delivery),
        ).fetchone()
        if blocking is not None:
            bstate = str(blocking["state"])
            return _result(
                disposition="neon_prompt_open",
                blocking_state=bstate,
                deliverable_now=False,
                action_needed="inspect" if bstate == "not known" else "wait",
                claim_reason="neon_prompt_open",
                program=prog_id,
                program_lifecycle=program_lifecycle,
                holder_row=sess,
                session=sess,
            )

    # Priority 14: deliverable now.
    return _result(
        disposition="deliverable",
        deliverable_now=True,
        action_needed="none",
        claim_reason=None,
        program=prog_id,
        program_lifecycle=program_lifecycle,
        holder_row=sess,
        session=sess,
    )


# @beacon[
#   id=msg@format_delivery_disposition,
#   slice_labels=opc-mail,
#   kind=ast,
#   comment=Single disposition formatter for CLI Mail callers: preserve uncertainty, queue, in-flight, sealed, active flood_held/flood_global_stop (including empty piles with episode, remaining count, underlying state, and release command) and advisory wording; stopped unheld sessions wake on mail, deleted targets cannot resume and stood-down seat mail remains held.,
# ]
def format_delivery_disposition(
    disp: Mapping[str, Any],
    message_row: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Format a Room.recipient_disposition dict + optional committed message row into one CLI notice, or None."""
    target = str(disp.get("target") or "")
    target_kind = str(disp.get("target_kind") or "")
    holder = disp.get("holder")
    delivery = disp.get("delivery")
    blocking_state = disp.get("blocking_state")
    action_needed = disp.get("action_needed")
    disposition = str(disp.get("disposition") or "")
    advisories = list(disp.get("advisories") or ())
    holder_clause = f" (current holder {holder})" if target_kind != "session" and holder else ""

    mid = message_row.get("id") if isinstance(message_row, Mapping) else None
    kind = message_row.get("kind") if isinstance(message_row, Mapping) else None
    msg_state = message_row.get("state") if isinstance(message_row, Mapping) else None
    if mid is not None:
        label = f"answer M-{mid}" if kind == "answer" else f"M-{mid}"
    else:
        label = "answer" if kind == "answer" else "message"

    def _pack(code: str, message: str, *, action: Any = action_needed) -> dict[str, Any]:
        return {
            "code": code,
            "target": target,
            "holder": holder,
            "delivery": delivery,
            "blocking_state": blocking_state,
            "action_needed": action,
            "message": message,
        }

    # Message-state guards when a committed row is supplied.
    if message_row is not None:
        if msg_state in ("passed", "passing"):
            return None
        if msg_state == "not known":
            mid_token = f"M-{mid}" if mid is not None else "M-<id>"
            return _pack(
                "delivery_not_known",
                f"⚠️ delivery_not_known: {label} to {target}{holder_clause} is in state 'not known'; "
                f"resolve explicitly (oc.sh room mail resolve {mid_token} drop|resend)",
                action="inspect",
            )
        if msg_state == "returned":
            why = message_row.get("returned_why") or "returned"
            if target_kind == "session" and disposition == "target_deleted":
                return _pack(
                    "target_deleted",
                    f"⚠️ target_deleted: direct target {target} is deleted; {label} is returned ({why})",
                )
            if disposition == "program_sealed":
                return _pack(
                    "program_sealed",
                    f"⚠️ program_sealed: {label} returned ({why}) — {target} is sealed; reopen requires Dan's words",
                )
            return _pack(
                "returned",
                f"⚠️ returned: {label} to {target}{holder_clause} is returned ({why})",
            )

    if disposition == "deliverable":
        if not advisories:
            return None
        adv = str(advisories[0])
        return _pack(
            adv,
            f"⚠️ {adv}: {label} to {target}{holder_clause} is deliverable, but holder's last turn failed; inspect holder",
            action="inspect",
        )

    if disposition in ("flood_global_stop", "flood_held"):
        fh = disp.get("flood_hold") if isinstance(disp.get("flood_hold"), Mapping) else {}
        ep = fh.get("episode")
        ep_txt = f"episode {ep}" if ep is not None else "active"
        rem = fh.get("remaining_waiting")
        rem_txt = f"{rem} waiting" if isinstance(rem, int) else "waiting pile held"
        release_cmd = fh.get("release_command") or (
            "oc.sh room flood release --global"
            if disposition == "flood_global_stop"
            else f"oc.sh room flood release {target}"
        )
        underlying = f"; underlying state: {blocking_state}" if blocking_state else ""
        if disposition == "flood_global_stop":
            return _pack(
                "flood_global_stop",
                f"⚠️ flood_global_stop: {label} stored (waiting), NOT delivered — Keeper global flood stop active "
                f"({ep_txt}, {rem_txt} on {target}{holder_clause}{underlying}); inspect with `oc.sh room flood status` "
                f"and release with `{release_cmd}`",
            )
        return _pack(
            "flood_held",
            f"⚠️ flood_held: {label} stored (waiting), NOT delivered — Keeper flood hold active on {target}{holder_clause} "
            f"({ep_txt}, {rem_txt}{underlying}); inspect with `oc.sh room flood status` and release with `{release_cmd}`",
        )

    prog_ap = disp.get("program") or (target[len("program:") :] if target.startswith("program:") else target)
    if disposition == "stopped":
        return _pack(
            "stopped", f"{label} stored (waiting) — {target}{holder_clause} is stopped; the session wakes to take it",
        )
    if disposition == "stood_down":
        return _pack(
            "stood_down", f"{label} stored (waiting) — {target}{holder_clause} is stood down",
        )
    if disposition == "no_holder":
        if target_kind == "program":
            return _pack(
                "no_holder",
                f"⚠️ no_holder: {label} stored (waiting), NOT delivered — {target} has no Conductor; "
                f'resume required (oc.sh launch "{prog_ap}" --resume ...)',
            )
        return _pack(
            "no_holder",
            f"⚠️ no_holder: {label} stored (waiting), NOT delivered — {target} has no holder; "
            "awaiting standing recovery or seating",
        )
    if disposition == "program_sealed":
        return _pack(
            "program_sealed",
            f"⚠️ program_sealed: {label} stored (waiting), NOT delivered — {target} is sealed; reopen requires Dan's words",
        )
    if disposition == "lifecycle_not_recorded":
        return _pack(
            "lifecycle_not_recorded",
            f"⚠️ lifecycle_not_recorded: {label} stored (waiting), NOT delivered — {target} lifecycle is not recorded; "
            "declare lifecycle before delivery",
        )
    if disposition == "target_deleted":
        return _pack(
            "target_deleted",
            f"⚠️ target_deleted: target {target} is deleted; {label} will be returned session_deleted",
        )
    if disposition == "neon_prompt_open":
        if blocking_state == "passed":
            return _pack(
                "neon_prompt_open",
                f"⚠️ neon_prompt_open: {label} to {target}{holder_clause} is queued for the next turn boundary "
                "(self-close guarded by waiting_mail_pending; not delivered mid-turn)",
            )
        if blocking_state == "not known":
            return _pack(
                "neon_prompt_open",
                f"⚠️ neon_prompt_open: {label} to {target}{holder_clause} is waiting — prior Neon delivery on this "
                "generation is not known; holds all deliveries until resolved (oc.sh room mail resolve)",
            )
        if blocking_state == "passing":
            return _pack(
                "neon_prompt_open",
                f"⚠️ neon_prompt_open: {label} to {target}{holder_clause} is waiting — another write is currently "
                "passing to this Neon generation; delivers once that write settles",
            )
        return _pack(
            "neon_prompt_open",
            f"⚠️ neon_prompt_open: {label} to {target}{holder_clause} is waiting (blocking_state={blocking_state})",
        )
    if disposition == "process_not_known":
        return _pack(
            "process_not_known",
            f"⚠️ process_not_known: {label} to {target}{holder_clause} cannot verify OS process liveness "
            "(process is not known); inspect holder",
        )
    if disposition == "awaiting_first_input":
        return _pack(
            "awaiting_first_input",
            f"⚠️ awaiting_first_input: {label} stored (waiting) — {target}{holder_clause} is awaiting its first input (seat_input)",
        )
    if disposition == "generation_not_recorded":
        return _pack(
            "generation_not_recorded",
            f"⚠️ generation_not_recorded: {label} stored (waiting) — {target}{holder_clause} has no recorded generation yet",
        )
    return _pack(
        disposition or "not_deliverable",
        f"⚠️ {disposition or 'not_deliverable'}: {label} stored (waiting), NOT delivered — {target}{holder_clause}",
    )


def resolve_target_session(tx: Any, to_addr: str) -> dict[str, Any] | None:
    """Resolve a canonical message `to` address to its current target `sessions` row via inspect_recipient, or None."""
    try:
        return inspect_recipient(tx, to_addr, delivery="steer")["session"]
    except InvalidRecipient:
        return None


def _read_effective_exclusions(tx: Any, target_session: Mapping[str, Any]) -> tuple[list[str] | None, str | None]:
    """Return (exclusions_list, error_code) for target_session; fails closed on unrecorded program exclusions."""
    prog_id = target_session.get("program")
    if prog_id is not None:
        prow = tx.execute(
            "SELECT lifecycle, excluded_families FROM programs WHERE id = ?",
            (prog_id,),
        ).fetchone()
        if prow is None:
            return None, "no_program"
        if prow["lifecycle"] != "open":
            return None, "program_not_open"
        raw = prow["excluded_families"]
        if raw is None:
            return None, "not_recorded"
    else:
        raw = target_session.get("excluded_families")
        if raw is None:
            return [], None

    if isinstance(raw, list):
        if not all(isinstance(x, str) and x.strip() for x in raw):
            return None, "invalid_exclusions"
        return [x.strip() for x in raw], None
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return None, "invalid_exclusions"
        if not isinstance(parsed, list) or not all(isinstance(x, str) and x.strip() for x in parsed):
            return None, "invalid_exclusions"
        return [x.strip() for x in parsed], None
    return None, "invalid_exclusions"


# Single authoritative wake evaluator lives in engine.state.messages (SkyView Rule 1).
evaluate_wake = state_messages.evaluate_wake


# @beacon[
#   id=msg@check_claim_predicates,
#   slice_labels=opc-mail,opc-away,
#   kind=ast,
#   comment=Every claim predicate in its existing order: away_internal first, supersession, recipient close/idle/first-input/native gates, X21 and one passing row, X11, evaluate_wake, ManagerAway.delivery_hold, step 11 O(1) FloodGuard.delivery_hold, and step 12 FIFO per literal address delegating held-target bypass to FloodGuard.waiting_exempt_rows (zero exemption SQL here).,
# ]
def check_claim_predicates(
    tx: Any,
    row: Mapping[str, Any],
    *,
    now: float,
    active_halt_incident: str | None = None,
    exts: CoreExtensions | None = None,
    read_proc: Callable[..., str] = state_process.read_process,
    boot_id_path: Path = state_process.BOOT_ID_PATH,
    catalog: Mapping[str, Any] | None = None,
) -> tuple[bool, str | None, dict[str, Any] | None, str | None, str | None]:
    """Evaluate existing claim gates plus the internal-row exclusion, away hold, flood hold and bypass-aware FIFO.

    Returns ``(admitted, reason_code, target_session, rang_on, gone_detail)``.
    Raises ``StateRefused('required_piece_missing:F8', ...)`` when ``active_halt_incident`` is
    set and F8's X21 filler is absent.
    """
    from .away import ManagerAway
    from .flood import FloodGuard

    if row["kind"] == "away":
        return False, "away_internal", None, None, None
    if row["state"] != "waiting":
        return False, "not_waiting", None, None, None

    root = state_messages.root_of(tx, row)
    if state_messages.is_superseded(tx, int(root["id"])):
        return False, "superseded", None, None, None

    try:
        insp = inspect_recipient(
            tx,
            row["to"],
            delivery=row["delivery"],
            message_id=int(row["id"]),
            read_proc=read_proc,
            boot_id_path=boot_id_path,
        )
    except InvalidRecipient:
        return False, "no_target_holder", None, None, None

    sess = insp["session"]
    if sess is None:
        return False, "no_target_holder", None, None, None
    if insp["claim_reason"] == "session_deleted":
        return False, "session_deleted", None, None, None

    # X-13: required F8 gate X21 when halt.lock holds live incident I.
    if active_halt_incident is not None:
        x21 = require_executable_filler("F8", "X21", registry=exts)
        try:
            x21(tx, resolved_to=sess["id"], incident_id=active_halt_incident)
        except StateRefused as err:
            return False, err.code, None, None, None

    # At most one passing row per target session.
    passing = tx.execute(
        "SELECT 1 FROM messages WHERE passed_to = ? AND state = 'passing' LIMIT 1",
        (sess["id"],),
    ).fetchone()
    if passing is not None:
        return False, "session_has_passing", None, None, None

    # Priorities 9-13 from single evaluator inspect_recipient (first_input_gate, generation,
    # I-9 process checks, unknown_engine, and 38d5b2e59 delivery-aware neon_prompt_open).
    if insp["claim_reason"] is not None:
        return False, insp["claim_reason"], None, None, None

    engine = sess["engine"]

    # Protected-program X11 claim predicate (D4-19; Dan [ap:JN7YK8]).
    exclusions, ex_err = _read_effective_exclusions(tx, sess)
    if ex_err is not None:
        return False, ex_err, None, None, None
    if exclusions:
        proof = state_sessions.x11_prove_claim(
            exclusions,
            engine=engine,
            model=sess["model"],
            requested_model=sess["requested_model"],
            requested_ladder=sess["requested_ladder"],
            catalog=catalog,
        )
        if not proof["proved"]:
            return False, proof["code"] or "not_proved", None, None, None

    is_due, rang_on, gone_detail = evaluate_wake(
        tx,
        row,
        now=now,
        read_proc=read_proc,
        boot_id_path=boot_id_path,
    )
    if not is_due:
        return False, "wake_not_due", None, None, None

    hold = ManagerAway.delivery_hold(tx, row)
    if hold != "none":
        return False, "manager_away" if hold == "away_held" else hold, None, None, None

    # Step 11: O(1) Keeper flood guard hold (operations.flood_holds + is_flood_exempt).
    flood_hold = FloodGuard.delivery_hold(tx, row)
    if flood_hold != "none":
        return False, flood_hold, None, None, None

    bypass = root["key"].startswith(("emergency:", "catch-up:"))

    # Step 12: FIFO per address and delivery class on Neon: a held queue must not strand a steer.
    # The holder's own seat_input still leads all other messages.
    # Under an active flood hold, exempt rows check only earlier exempt rows via FloodGuard.waiting_exempt_rows.
    if sess["seat_input"] is None or int(row["id"]) != int(sess["seat_input"]):
        hold_scope = FloodGuard.hold_scope(tx, str(row["to"]))
        if hold_scope is not None:
            global_is_held = hold_scope == "global"
            if FloodGuard.is_flood_exempt(tx, row, global_only=global_is_held):
                earlier_rows = FloodGuard.waiting_exempt_rows(
                    tx,
                    to=str(row["to"]),
                    before_id=int(row["id"]),
                    global_only=global_is_held,
                )
            else:
                earlier_rows = tx.execute(
                    'SELECT * FROM messages WHERE "to" = ? AND state = \'waiting\' AND id < ? ORDER BY id ASC',
                    (row["to"], int(row["id"])),
                ).fetchall()
        else:
            earlier_rows = tx.execute(
                'SELECT * FROM messages WHERE "to" = ? AND state = \'waiting\' AND id < ? ORDER BY id ASC',
                (row["to"], int(row["id"])),
            ).fetchall()
        for erow in earlier_rows:
            if erow["kind"] == "away":
                continue
            if bypass and ManagerAway.delivery_hold(tx, erow) != "none":
                continue
            if engine == "antigravity" and row["delivery"] == "steer" and erow["delivery"] == "queue":
                continue
            eroot = int(erow["carry_of"]) if erow["carry_of"] is not None else int(erow["id"])
            if state_messages.is_superseded(tx, eroot):
                continue
            edue, _erang, _egone = evaluate_wake(
                tx,
                erow,
                now=now,
                read_proc=read_proc,
                boot_id_path=boot_id_path,
            )
            if edue:
                return False, "not_oldest_due", None, None, None

    return True, None, sess, rang_on, gone_detail


def _parse_deadline_key(key: Any) -> tuple[str, int] | None:
    """Return ``(session_id, deadline_n)`` for a canonical ``deadline:<S>:<n>`` key, else None."""
    if not isinstance(key, str) or not key.startswith("deadline:"):
        return None
    rest = key[len("deadline:") :]
    session_id, sep, raw_n = rest.rpartition(":")
    if not sep or not session_id or not raw_n.isascii() or not raw_n.isdigit() or int(raw_n) <= 0:
        return None
    return session_id, int(raw_n)


def _read_deadline_claim_evidence(
    tx: Any,
    row: Mapping[str, Any],
    root: Mapping[str, Any],
    *,
    claim_ts: float,
) -> dict[str, Any] | None:
    """Read claim-time uncovered inputs for a ``deadline:<S>:<n>`` ring inside the claim tx via idx_messages_owes_work."""
    if row["kind"] != "ring" and root["kind"] != "ring":
        return None
    parsed = _parse_deadline_key(root.get("key"))
    if parsed is None:
        return None
    subject_sid, deadline_n = parsed
    wake = root.get("wake")
    until_raw = wake[3:].strip() if isinstance(wake, str) and wake.startswith("at:") else None
    until = state_messages._parse_wake_at(until_raw) if until_raw else None

    uncovered: list[str] = []
    subj = tx.execute(
        "SELECT covered_seq, seat, seat_number, holds_seat, seat_input FROM sessions WHERE id = ?",
        (subject_sid,),
    ).fetchone()
    if subj is not None:
        exclude_to: str | None = None
        exclude_id: int | None = None
        if state_sessions.displaced_from_seat(subj):
            exclude_to = str(subj["seat"])
            exclude_id = int(subj["seat_input"]) if subj["seat_input"] is not None else None
        owed_rows = state_sessions._owed_messages(
            tx,
            subject_sid,
            after_seq=int(subj["covered_seq"]),
            exclude_to=exclude_to,
            exclude_id=exclude_id,
        )
        for prow in owed_rows:
            if prow["state"] == "passed":
                uncovered.append(f"M-{int(prow['id'])}")
        for prow in owed_rows:
            if prow["state"] == "passing" and int(prow["id"]) != int(row["id"]):
                uncovered.append(f"M-{int(prow['id'])} (passing)")

    return {
        "session": subject_sid,
        "deadline_n": deadline_n,
        "until": until,
        "until_raw": until_raw,
        "claim_ts": float(claim_ts),
        "uncovered": uncovered,
    }


def _read_fork_report_for_ring(
    tx: Any,
    row: Mapping[str, Any],
    root: Mapping[str, Any],
) -> dict[str, str | None] | None:
    """Read recorded single-store `seats_fork_reports` handles for a covered-target manager_fork ring."""
    if row["kind"] != "ring" and root["kind"] != "ring":
        return None
    mid = state_messages.covered_target_message_id(root.get("wake"))
    if mid is None:
        return None
    origin = tx.execute(
        'SELECT id, "to", passed_to FROM messages WHERE id = ?',
        (mid,),
    ).fetchone()
    if origin is None:
        return None
    fork_sid = origin["passed_to"] or origin["to"]
    if not isinstance(fork_sid, str) or not fork_sid:
        return None
    srow = tx.execute("SELECT role FROM sessions WHERE id = ?", (fork_sid,)).fetchone()
    if srow is None or srow["role"] != "manager_fork":
        return None
    try:
        rep = tx.execute(
            "SELECT receipt_ap, human_page_ap FROM seats_fork_reports WHERE fork_session = ?",
            (fork_sid,),
        ).fetchone()
    except sqlite3.OperationalError as err:
        if "no such table" in str(err).lower():
            return None
        raise
    if rep is None:
        return None
    receipt_ap = rep["receipt_ap"].strip() if isinstance(rep["receipt_ap"], str) and rep["receipt_ap"].strip() else None
    human_page_ap = (
        rep["human_page_ap"].strip()
        if isinstance(rep["human_page_ap"], str) and rep["human_page_ap"].strip()
        else None
    )
    if receipt_ap is None and human_page_ap is None:
        return None
    return {"receipt_ap": receipt_ap, "human_page_ap": human_page_ap}


def _read_covered_stop_note(
    tx: Any, row: Mapping[str, Any], root: Mapping[str, Any],
) -> str | None:
    """Read the covered target session's current last-stop scalar, not a per-input history."""
    if row["kind"] != "ring" and root["kind"] != "ring":
        return None
    mid = state_messages.covered_target_message_id(root.get("wake"))
    if mid is None:
        return None
    origin = tx.execute(
        'SELECT id, carry_of, passed_to FROM messages WHERE id = ?', (mid,),
    ).fetchone()
    if origin is None:
        return None
    root_id = origin["carry_of"] if origin["carry_of"] is not None else origin["id"]
    carry = tx.execute(
        "SELECT passed_to FROM messages WHERE carry_of = ? ORDER BY id DESC LIMIT 1", (root_id,),
    ).fetchone()
    target = carry if carry is not None else origin
    if target["passed_to"] is None:
        return None
    session = tx.execute("SELECT stop_note FROM sessions WHERE id = ?", (target["passed_to"],)).fetchone()
    if session is None:
        return None
    note = session["stop_note"]
    return note if isinstance(note, str) and note.strip() else None


# @beacon[
#   id=msg@compose_delivered_text,
#   slice_labels=opc-mail,
#   kind=ast,
#   comment=Compose the delivered M-id prefix and blank line, claim-time deadline evidence and held rang_on (noting on covered:waiting that the single-shot ring is spent and will not fire again); append the covered session's current stop_note only on covered rings, never gone/closed/returned/time. Preserve Manager report handles, ask answer command and stored reply_to correlation on answers and carried answers.,
# ]
def compose_delivered_text(
    row: Mapping[str, Any],
    root: Mapping[str, Any],
    *,
    rang_on: str | None = None,
    gone_detail: str | None = None,
    deadline_claim: Mapping[str, Any] | None = None,
    fork_report: Mapping[str, Any] | None = None,
    stop_note: str | None = None,
    tx: Any = None,
) -> str:
    """Compose input, correlation and claim-time evidence; covered rings may carry the current last-stop note."""
    prefix = f"[M-{row['id']}]"
    if deadline_claim is not None:
        uncovered_items = list(deadline_claim.get("uncovered") or ())
        uncovered_str = ", ".join(uncovered_items) if uncovered_items else "none"
        claim_iso = datetime.fromtimestamp(float(deadline_claim["claim_ts"]), timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        due_at = deadline_claim.get("until")
        if due_at is not None:
            until_iso = datetime.fromtimestamp(float(due_at), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            deadline_label = f"{until_iso} (epoch {float(due_at):.3f})"
        else:
            deadline_label = str(deadline_claim.get("until_raw") or "unknown")
        body = (
            f"{deadline_claim['session']}'s recorded deadline {deadline_label} "
            f"passed without a later recorded renewal; "
            f"as of this claim ({claim_iso}), uncovered inputs: {uncovered_str}."
        )
    else:
        body = row["body"] or ""
    text = f"{prefix}\n\n{body}" if body else prefix
    eff_rang_on = rang_on if rang_on is not None else row.get("rang_on")
    if (row["kind"] == "ring" or root["kind"] == "ring") and eff_rang_on:
        if eff_rang_on == "gone" and gone_detail:
            condition_line = f"(rang_on: gone) ({gone_detail})"
        elif eff_rang_on == "covered:waiting":
            condition_line = (
                "(rang_on: covered:waiting) "
                "(intermediate stop; this single-shot ring is spent and will not fire again)"
            )
        else:
            condition_line = f"(rang_on: {eff_rang_on})"
        if condition_line not in text:
            text = f"{text}\n{condition_line}"
        if eff_rang_on.startswith("covered:"):
            current_note = stop_note
            if current_note is None and tx is not None:
                current_note = _read_covered_stop_note(tx, row, root)
            if isinstance(current_note, str) and current_note.strip():
                text = f"{text}\nstop_note: {current_note}"
    eff_fork_report = fork_report
    if eff_fork_report is None and tx is not None:
        eff_fork_report = _read_fork_report_for_ring(tx, row, root)
    if (row["kind"] == "ring" or root["kind"] == "ring") and eff_fork_report:
        report_parts: list[str] = []
        receipt_ap = eff_fork_report.get("receipt_ap")
        human_page_ap = eff_fork_report.get("human_page_ap")
        if isinstance(receipt_ap, str) and receipt_ap.strip():
            report_parts.append(f"receipt_ap: {receipt_ap.strip()}")
        if isinstance(human_page_ap, str) and human_page_ap.strip():
            report_parts.append(f"human_page_ap: {human_page_ap.strip()}")
        if report_parts:
            report_line = " · ".join(report_parts)
            if report_line not in text:
                text = f"{text}\n{report_line}"
    if row["kind"] == "ask" or root["kind"] == "ask":
        answer_line = f"Answer this ask by running: {ROOM_ANSWER_CMD} M-{root['id']} --file <path>"
        text = f"{text}\n{answer_line}"
    if row["kind"] == "answer" or root["kind"] == "answer":
        eff_reply_to = row.get("reply_to") if row.get("reply_to") is not None else root.get("reply_to")
        if eff_reply_to is not None:
            reply_line = f"Answer to ask M-{int(eff_reply_to)} (kind=answer · reply_to=M-{int(eff_reply_to)})"
            text = f"{text}\n{reply_line}"
    return text


def _mint_native_id(engine: str, message_id: int, next_claims: int, now: float) -> str:
    if engine == "opencode":
        import oc_client

        return oc_client.new_message_id(now * 1000.0)
    if engine == "claude":
        return str(uuid.uuid4())
    return f"msg-{message_id}-c{next_claims}-{uuid.uuid4().hex[:8]}"


def _default_host_send(engine: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    from claude_headless.client import Client

    client = Client()
    if engine == "claude":
        return client.call("send", **payload)
    if engine == "antigravity":
        return client.call("antigravity", operation="send", **payload)
    raise ValueError(f"unsupported host engine: {engine!r}")


def _next_passed_seq(tx: Any, session_id: str) -> int:
    row = tx.execute(
        "SELECT COALESCE(MAX(passed_seq), 0) AS max_seq FROM messages WHERE passed_to = ?",
        (session_id,),
    ).fetchone()
    return int(row["max_seq"]) + 1


def _maybe_carry_on_holder_change(
    tx: Any,
    row: Mapping[str, Any],
    passed_to: str,
    *,
    now: float,
) -> dict[str, Any] | None:
    to_addr = row["to"]
    if not _is_seat_address(to_addr):
        return None
    holder = tx.execute(
        "SELECT id FROM sessions WHERE seat = ? AND holds_seat = 1",
        (to_addr,),
    ).fetchone()
    if holder is not None and holder["id"] != passed_to:
        carried = state_messages.carry(tx, int(row["id"]), now=now)
        if carried is not None:
            return carried[0]
    return None


# @beacon[
#   id=msg@_record_passed,
#   slice_labels=opc-mail,opc-away,
#   kind=ast,
#   comment=The one passed transition for pass_one, settle_one and Mail.step._settle_neon, under each caller's witness CAS. A catch-up report to the current role:primary holder first passes its waiting members and aliases, then itself last with the highest sequence, and completes the control; then the holder-change carry.,
# ]
def _record_passed(tx, *, row, passed_to, cas, now):
    """Record one witness-proven outcome and any batch block atomically; no native witness is copied."""
    from .away import ManagerAway

    predicate, args = cas
    fresh = tx.execute(
        f"SELECT * FROM messages WHERE id=? AND ({predicate})", (row["id"], *args),
    ).fetchone()
    if fresh is None:
        return None
    root = state_messages.root_of(tx, fresh)
    operation = root["key"][9:] if root["key"].startswith("catch-up:") else None
    batch = operation is not None and state_sessions.holds(tx, passed_to, "role:primary")
    if batch:
        members, aliases = ManagerAway.batch_outcome_rows(tx, operation, passed_to)
        for member in (*members, *aliases):
            seq = _next_passed_seq(tx, passed_to)
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to=?, passed_at=?, passed_seq=? "
                "WHERE id=? AND state='waiting'", (passed_to, now, seq, member["id"]),
            )
    seq = _next_passed_seq(tx, passed_to)
    tx.execute(
        "UPDATE messages SET state = 'passed', passed_to=?, passed_at=?, passed_seq=? "
        f"WHERE id=? AND ({predicate})", (passed_to, now, seq, row["id"], *args),
    )
    if batch:
        ManagerAway.complete(tx, operation, now=now)
    carried = _maybe_carry_on_holder_change(tx, fresh, passed_to, now=now)
    return {"passed_seq": seq, "carry_id": None if carried is None else int(carried["id"])}


def _record_not_known_with_notice(
    tx: Any,
    row: Mapping[str, Any],
    *,
    claim_witness: Mapping[str, Any],
    reason: str,
    now: float,
) -> bool:
    cur = tx.execute(
        """UPDATE messages
              SET state = 'not known'
            WHERE id = ? AND state = 'passing'
              AND claim_pid = ? AND claim_start = ? AND claim_boot = ?""",
        (
            int(row["id"]),
            claim_witness["pid"],
            claim_witness["pid_start"],
            claim_witness["boot_id"],
        ),
    )
    if cur.rowcount != 1:
        return False
    bypass = state_messages.root_of(tx, row)["key"].startswith(("emergency:", "catch-up:"))
    caller_key = f"not-known:{row['id']}:{row['claims']}"
    state_messages.notice(
        tx,
        key=state_messages.emergency_key("engine", caller_key) if bypass else caller_key,
        sender="engine",
        to="role:primary",
        body=(
            f"Message M-{row['id']} (claim {row['claims']}, target {row['passed_to']}) "
            f"entered 'not known': {reason}. Decide drop or resend via oc.sh room mail resolve."
        ),
        now=now,
        _mint=state_messages._EMERGENCY_MINT if bypass else None,
    )
    return True


# @beacon[
#   id=msg@pass_one,
#   slice_labels=opc-mail,
#   kind=ast,
#   comment=Per-claim Mail delivery preserves native, exclusion, first-input, wake, halt and witness gates; admits stopped OpenCode through X1 at mark, touches successful activity and returns HTTP 404 as session_deleted. Written evidence keeps the shared _record_passed owner and catch-up batches.,
# ]
def pass_one(
    store: Store,
    message_id: int | str,
    *,
    halt_incident: str | None = None,
    halt_lock_path: Path | str = DEFAULT_HALT_LOCK,
    host_send: Callable[[str, Mapping[str, Any]], Any] | None = None,
    opencode_prompt: Callable[..., tuple[int, Any]] | None = None,
    read_proc: Callable[..., str] = state_process.read_process,
    capture_self_witness: Callable[..., dict[str, Any] | None] = state_process.capture_witness,
    boot_id_path: Path = state_process.BOOT_ID_PATH,
    exts: CoreExtensions | None = None,
    catalog: Mapping[str, Any] | None = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Claim and deliver once; admit stopped OpenCode at mark and touch successful activity."""
    mid = parse_message_id(message_id)

    # 1. X-13 preflight read of halt.lock OUTSIDE SQLite (never holds SQLite writer).
    lock_state, lock_incident = read_halt_lock(halt_lock_path)
    if halt_incident is None:
        if lock_state != "absent":
            return {
                "claimed": False,
                "outcome": "halted",
                "message_id": mid,
                "reason": "halt_lock_present" if lock_state == "active" else "halt_lock_unreadable",
            }
        active_halt_incident: str | None = None
    else:
        if lock_state == "unreadable":
            return {
                "claimed": False,
                "outcome": "halted",
                "message_id": mid,
                "reason": "halt_lock_unreadable",
            }
        if lock_state == "active":
            if lock_incident != halt_incident:
                return {
                    "claimed": False,
                    "outcome": "halted",
                    "message_id": mid,
                    "reason": "halt_incident_mismatch",
                }
            active_halt_incident = lock_incident
        else:
            # Halt already lifted: proceed normally without invoking X21.
            active_halt_incident = None

    # Whole-or-none self process witness (never claim without a complete I-9 witness).
    witness = capture_self_witness(os.getpid())
    if (
        not isinstance(witness, Mapping)
        or witness.get("pid") is None
        or witness.get("pid_start") is None
        or not witness.get("boot_id")
    ):
        raise StateRefused("witness_unavailable", "cannot capture complete I-9 process witness for pass-one")

    loaded_exts = identity.load_extension_fillers() if exts is None else exts
    eff_catalog = allocator_providers.load_provider_data() if catalog is None else catalog
    claim_modules = _write_modules_for(("X3",), exts=loaded_exts)
    ts = float(clock())

    # 2. Claim transaction: CAS waiting -> passing rechecking every predicate + X21 + X3 hooks.
    claimed_row: dict[str, Any] | None = None
    root_row: dict[str, Any] | None = None
    target_session: dict[str, Any] | None = None
    rang_on: str | None = None
    gone_detail: str | None = None
    deadline_claim: dict[str, Any] | None = None
    fork_report: dict[str, str | None] | None = None
    stop_note: str | None = None
    claim_refused_reason: str | None = None

    try:
        with store.write(claim_modules) as tx:
            check_tx_modules(tx, loaded_exts, ("X3",))
            raw = tx.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
            if raw is None:
                return {"claimed": False, "outcome": "not_found", "message_id": mid}
            row = dict(raw)
            admitted, reason, sess, r_on, g_detail = check_claim_predicates(
                tx,
                row,
                now=ts,
                active_halt_incident=active_halt_incident,
                exts=loaded_exts,
                read_proc=read_proc,
                boot_id_path=boot_id_path,
                catalog=eff_catalog,
            )
            if not admitted or sess is None:
                return {
                    "claimed": False,
                    "outcome": "not_admitted",
                    "message_id": mid,
                    "reason": reason,
                }

            next_claims = int(row["claims"]) + 1
            native_id = _mint_native_id(sess["engine"], mid, next_claims, ts)
            target_gen = sess["generation"] if sess["engine"] in ("claude", "antigravity") else None

            try:
                cur = tx.execute(
                    """UPDATE messages
                          SET state = 'passing',
                              claims = ?,
                              passed_to = ?,
                              generation = ?,
                              native_id = ?,
                              claim_pid = ?,
                              claim_start = ?,
                              claim_boot = ?,
                              rang_on = ?,
                              marked_at = NULL,
                              refused_at = NULL,
                              refused_why = NULL
                        WHERE id = ? AND state = 'waiting' AND claims = ?""",
                    (
                        next_claims,
                        sess["id"],
                        target_gen,
                        native_id,
                        witness["pid"],
                        witness["pid_start"],
                        witness["boot_id"],
                        r_on,
                        mid,
                        int(row["claims"]),
                    ),
                )
            except sqlite3.IntegrityError:
                return {
                    "claimed": False,
                    "outcome": "not_admitted",
                    "message_id": mid,
                    "reason": "session_has_passing",
                }
            if cur.rowcount != 1:
                return {
                    "claimed": False,
                    "outcome": "not_admitted",
                    "message_id": mid,
                    "reason": "claim_race_lost",
                }

            claimed_row = dict(tx.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone())
            root_row = state_messages.root_of(tx, claimed_row)
            target_session = sess
            rang_on = r_on
            gone_detail = g_detail
            deadline_claim = _read_deadline_claim_evidence(tx, claimed_row, root_row, claim_ts=ts)
            fork_report = _read_fork_report_for_ring(tx, claimed_row, root_row)
            if rang_on is not None and rang_on.startswith("covered:"):
                stop_note = _read_covered_stop_note(tx, claimed_row, root_row)

            for _piece, hook in loaded_exts.hooks_for("X3"):
                hook(
                    tx,
                    message=claimed_row,
                    root=root_row,
                    session=target_session,
                    generation=target_gen,
                    program=target_session["program"],
                    now=ts,
                )
    except StateRefused as err:
        # Required-piece missing propagates loudly (fail-closed); X3 gate refusals abort claim cleanly.
        if err.code.startswith("required_piece_missing:"):
            raise
        claim_refused_reason = err.code
        return {
            "claimed": False,
            "outcome": "refused_by_gate",
            "message_id": mid,
            "reason": claim_refused_reason,
            "detail": err.message,
        }

    assert claimed_row is not None and root_row is not None and target_session is not None
    delivered_text = compose_delivered_text(
        claimed_row,
        root_row,
        rang_on=rang_on,
        gone_detail=gone_detail,
        deadline_claim=deadline_claim,
        fork_report=fork_report,
        stop_note=stop_note,
    )

    # 3. Mark transaction BEFORE calling any adapter (CAS on own witness).
    # For OpenCode, recheck X11 write-half against the current session row inside the mark tx
    # so an in-flight switch that nulled requested_model refuses cleanly before mark/write.
    mark_ts = float(clock())
    with store.write(_write_modules_for(("X1",), exts=loaded_exts) if target_session["engine"] == "opencode" else "state") as tx:
        if target_session["engine"] == "opencode":
            fresh_row = tx.execute("SELECT * FROM sessions WHERE id = ?", (target_session["id"],)).fetchone()
            if fresh_row is None or session_deleted(tx, target_session["id"]):
                return {"claimed": True, "outcome": "target_unavailable_before_mark", "message_id": mid}
            fresh_sess = dict(fresh_row)
            exclusions, ex_err = _read_effective_exclusions(tx, fresh_sess)
            if ex_err is not None:
                proof_ok, proof_why = False, ex_err
            elif exclusions:
                proof = state_sessions.x11_prove_claim(
                    exclusions,
                    engine="opencode",
                    model=fresh_sess["model"],
                    requested_model=fresh_sess["requested_model"],
                    requested_ladder=fresh_sess["requested_ladder"],
                    catalog=eff_catalog,
                )
                proof_ok, proof_why = bool(proof["proved"]), proof["code"] or "not_proved"
            else:
                proof_ok, proof_why = True, None
            if proof_ok:
                try:
                    state_sessions.mark_running(
                        tx, session=target_session["id"], actor="engine", exts=loaded_exts, now=mark_ts,
                    )
                except StateRefused as exc:
                    if exc.code.startswith("required_piece_missing:"):
                        raise
                    proof_ok, proof_why = False, exc.code
            if not proof_ok:
                tx.execute(
                    """UPDATE messages
                          SET state = 'waiting', passed_to = NULL, generation = NULL, native_id = NULL,
                              claim_pid = NULL, claim_start = NULL, claim_boot = NULL, rang_on = NULL,
                              marked_at = NULL, refused_at = ?, refused_why = ?
                        WHERE id = ? AND state = 'passing'
                          AND claim_pid = ? AND claim_start = ? AND claim_boot = ? AND marked_at IS NULL""",
                    (mark_ts, proof_why, mid, witness["pid"], witness["pid_start"], witness["boot_id"]),
                )
                return {
                    "claimed": True,
                    "outcome": "refused",
                    "message_id": mid,
                    "refused_why": proof_why,
                }
        cur = tx.execute(
            """UPDATE messages
                  SET marked_at = ?
                WHERE id = ? AND state = 'passing'
                  AND claim_pid = ? AND claim_start = ? AND claim_boot = ?
                  AND marked_at IS NULL""",
            (
                mark_ts,
                mid,
                witness["pid"],
                witness["pid_start"],
                witness["boot_id"],
            ),
        )
        if cur.rowcount != 1:
            return {
                "claimed": True,
                "outcome": "claim_lost_before_mark",
                "message_id": mid,
            }
        claimed_row["marked_at"] = mark_ts

    # 4. Adapter write outside SQLite (I-12).
    engine = target_session["engine"]
    write_status: str
    write_detail: str | None = None

    if engine == "opencode":
        if opencode_prompt is None:
            import oc_client

            prompt_fn = oc_client.oc_prompt
        else:
            prompt_fn = opencode_prompt
        try:
            http_status, data = prompt_fn(
                target_session["id"],
                delivered_text,
                delivery=claimed_row["delivery"],
                id=claimed_row["native_id"],
            )
        except Exception as err:  # noqa: BLE001 — uncertain post-mark transport failure -> not known
            write_status = "not_known"
            write_detail = f"{type(err).__name__}: {err}"
        else:
            if 200 <= int(http_status) < 300:
                write_status = "written"
            elif int(http_status) == 404:
                write_status = "deleted"
                write_detail = f"http_404: {str(data)[:240]}"
            elif 400 <= int(http_status) < 500:
                write_status = "refused"
                write_detail = f"http_{http_status}: {str(data)[:240]}"
            else:
                write_status = "not_known"
                write_detail = f"http_{http_status}: {str(data)[:240]}"
    else:
        send_fn = _default_host_send if host_send is None else host_send
        payload = {
            "execution_id": target_session["id"],
            "generation": claimed_row["generation"],
            "message_id": mid,
            "native_id": claimed_row["native_id"],
            "witness": dict(witness),
            "delivery": claimed_row["delivery"],
            "text": delivered_text,
        }
        try:
            reply = send_fn(engine, payload)
        except Exception as err:  # noqa: BLE001 — classify proved pre-write vs post-mark uncertain
            from claude_headless.client import HostError, HostNotSent, HostReplyLost

            if isinstance(err, HostNotSent):
                write_status = "refused"
                write_detail = f"host_not_sent: {err}"
            elif isinstance(err, HostReplyLost):
                write_status = "not_known"
                write_detail = f"host_reply_lost: {err}"
            elif isinstance(err, HostError):
                write_status = "refused"
                write_detail = f"{err.code}: {err}"
            else:
                write_status = "not_known"
                write_detail = f"{type(err).__name__}: {err}"
        else:
            status_val = reply.get("status") if isinstance(reply, Mapping) else None
            if status_val == "written":
                write_status = "written"
            elif status_val in ("refused", "not_written"):
                code = reply.get("code") or status_val
                detail = reply.get("detail") or ""
                write_status = "refused"
                write_detail = f"{code}: {detail}".strip(": ")
            elif status_val == "stdin_ended_mid_frame":
                write_status = "not_known"
                write_detail = f"stdin_ended_mid_frame: {reply.get('detail') or ''}".strip(": ")
            else:
                write_status = "not_known"
                write_detail = f"unexpected_host_reply: {reply!r}"

    # 5. Outcome recording transaction (CAS on own claim witness).
    end_ts = float(clock())
    with store.write("state") as tx:
        if write_status == "written":
            recorded = _record_passed(
                tx, row=claimed_row, passed_to=target_session["id"], now=end_ts,
                cas=("state='passing' AND claim_pid=? AND claim_start=? AND claim_boot=?",
                     (witness["pid"], witness["pid_start"], witness["boot_id"])),
            )
            if recorded is None:
                return {"claimed": True, "outcome": "claim_lost_after_write", "message_id": mid}
            state_sessions.touch_activity(tx, target_session["id"], end_ts)
            return {
                "claimed": True,
                "outcome": "passed",
                "message_id": mid,
                "passed_to": target_session["id"],
                **recorded,
                "native_id": claimed_row["native_id"],
                "delivery": claimed_row["delivery"],
            }

        if write_status == "deleted":
            cur = tx.execute(
                "UPDATE messages SET state = 'returned', returned_why = 'session_deleted' "
                "WHERE id = ? AND state = 'passing' AND claim_pid = ? AND claim_start = ? AND claim_boot = ?",
                (mid, witness["pid"], witness["pid_start"], witness["boot_id"]),
            )
            if cur.rowcount:
                state_sessions.mark_stopped(tx, session=target_session["id"], cause="gone", actor="engine")
                notify_session_deleted(tx, claimed_row, now=end_ts)
            return {"claimed": True, "outcome": "returned" if cur.rowcount else "claim_lost",
                    "message_id": mid, "returned_why": "session_deleted"}

        if write_status == "refused":
            lifecycle = _target_program_lifecycle(tx, claimed_row["to"], target_session)
            if lifecycle == "sealed":
                cur = tx.execute(
                    """UPDATE messages
                          SET state = 'returned',
                              returned_why = 'sealed',
                              passed_to = NULL,
                              generation = NULL,
                              native_id = NULL,
                              claim_pid = NULL,
                              claim_start = NULL,
                              claim_boot = NULL,
                              rang_on = NULL,
                              marked_at = NULL,
                              refused_at = ?,
                              refused_why = ?
                        WHERE id = ? AND state = 'passing'
                          AND claim_pid = ? AND claim_start = ? AND claim_boot = ?""",
                    (
                        end_ts,
                        write_detail,
                        mid,
                        witness["pid"],
                        witness["pid_start"],
                        witness["boot_id"],
                    ),
                )
                return {
                    "claimed": True,
                    "outcome": "returned" if cur.rowcount == 1 else "claim_lost",
                    "returned_why": "sealed",
                    "message_id": mid,
                    "refused_why": write_detail,
                }
            cur = tx.execute(
                """UPDATE messages
                      SET state = 'waiting',
                          passed_to = NULL,
                          generation = NULL,
                          native_id = NULL,
                          claim_pid = NULL,
                          claim_start = NULL,
                          claim_boot = NULL,
                          rang_on = NULL,
                          marked_at = NULL,
                          refused_at = ?,
                          refused_why = ?
                    WHERE id = ? AND state = 'passing'
                      AND claim_pid = ? AND claim_start = ? AND claim_boot = ?""",
                (
                    end_ts,
                    write_detail,
                    mid,
                    witness["pid"],
                    witness["pid_start"],
                    witness["boot_id"],
                ),
            )
            return {
                "claimed": True,
                "outcome": "refused" if cur.rowcount == 1 else "claim_lost",
                "message_id": mid,
                "refused_why": write_detail,
            }

        # Uncertain / stdin_ended_mid_frame -> not known + engine notice to role:primary.
        recorded = _record_not_known_with_notice(
            tx,
            claimed_row,
            claim_witness=witness,
            reason=write_detail or "uncertain post-mark delivery outcome",
            now=end_ts,
        )
        return {
            "claimed": True,
            "outcome": "not known" if recorded else "claim_lost",
            "message_id": mid,
            "detail": write_detail,
        }


# @beacon[
#   id=msg@settle_one,
#   slice_labels=opc-mail,
#   kind=ast,
#   comment=OpenCode dead-marked-claim settler: keeps the I-9 and exact inbox native-id evidence, then calls the shared _record_passed with its dead witness and mark CAS, including batch outcomes. Missing exact evidence keeps the existing not-known notice path.,
# ]
def settle_one(
    store: Store,
    message_id: int | str,
    *,
    opencode_inbox: Callable[[str], list[dict[str, Any]]] | None = None,
    read_proc: Callable[..., str] = state_process.read_process,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Prove an exact native inbox match, then settle through the shared passed owner under the dead witness."""
    mid = parse_message_id(message_id)

    with store.read_snapshot() as snap:
        rows = snap.read("SELECT * FROM messages WHERE id = ?", (mid,))
        if not rows:
            return {"settled": False, "outcome": "not_found", "message_id": mid}
        row = dict(rows[0])
        if row["state"] != "passing" or row["marked_at"] is None or not row["passed_to"]:
            return {"settled": False, "outcome": "not_marked_passing", "message_id": mid}
        srows = snap.read("SELECT id, engine FROM sessions WHERE id = ?", (row["passed_to"],))
        if not srows or srows[0]["engine"] != "opencode":
            return {"settled": False, "outcome": "not_opencode", "message_id": mid}

    pstate = read_proc(row["claim_pid"], row["claim_start"], row["claim_boot"])
    if pstate != "gone":
        return {
            "settled": False,
            "outcome": "claim_not_gone",
            "message_id": mid,
            "process": pstate,
        }

    if opencode_inbox is None:
        import oc_client

        inbox_fn = oc_client.oc_inbox
    else:
        inbox_fn = opencode_inbox

    inbox_items = inbox_fn(row["passed_to"])
    matched = any(
        isinstance(item, Mapping) and item.get("id") == row["native_id"]
        for item in inbox_items
    )

    dead_witness = {
        "pid": row["claim_pid"],
        "pid_start": row["claim_start"],
        "boot_id": row["claim_boot"],
    }
    ts = float(clock())

    with store.write("state") as tx:
        if matched:
            recorded = _record_passed(
                tx, row=row, passed_to=row["passed_to"], now=ts,
                cas=("state='passing' AND claim_pid=? AND claim_start=? AND claim_boot=? AND marked_at IS NOT NULL",
                     (dead_witness["pid"], dead_witness["pid_start"], dead_witness["boot_id"])),
            )
            if recorded is None:
                return {"settled": False, "outcome": "already_settled", "message_id": mid}
            return {
                "settled": True,
                "outcome": "passed",
                "message_id": mid,
                "passed_to": row["passed_to"],
                **recorded,
            }

        recorded = _record_not_known_with_notice(
            tx,
            row,
            claim_witness=dead_witness,
            reason=f"dead marked OpenCode claim had no exact native_id {row['native_id']!r} in session inbox",
            now=ts,
        )
        if not recorded:
            return {"settled": False, "outcome": "already_settled", "message_id": mid}
        return {
            "settled": True,
            "outcome": "not known",
            "message_id": mid,
            "passed_to": row["passed_to"],
        }


# @beacon[
#   id=msg@notify_session_deleted,
#   slice_labels=opc-mail,
#   kind=ast,
#   comment=The shared deleted-target notice for stored purged rows and OpenCode HTTP 404: preserve sender routing, the carry set and covered-ring suppression, with one session-deleted key.,
# ]
def notify_session_deleted(tx: Any, row: Mapping[str, Any], *, now: float) -> None:
    """Keep the existing sender notice and covered-ring suppression on a deleted target."""
    if row["kind"] not in ("steer", "ask", "answer", "carry") or row["sender"] == "job:oc-base-warm":
        return
    target = state_messages.resolve_sender_notice_target(
        tx, row["sender"], exclude_to=row["to"], fallback_if_excluded=None,
    )
    if target is None:
        return
    mid = int(row["id"])
    root_id = int(row["carry_of"]) if row["carry_of"] is not None else mid
    carry_ids = [int(item["id"]) for item in tx.execute(
        "SELECT id FROM messages WHERE carry_of = ? ORDER BY id ASC", (root_id,),
    ).fetchall()]
    wakes = tuple(f"covered:{item}" for item in sorted({root_id, mid, *carry_ids}))
    addresses = [target]
    sender = tx.execute("SELECT id, seat, holds_seat FROM sessions WHERE id = ?", (row["sender"],)).fetchone()
    if sender is not None and sender["holds_seat"] == 1 and sender["seat"] == target and sender["id"] != target:
        addresses.append(sender["id"])
    placeholders = ", ".join("?" for _ in wakes)
    for address in addresses:
        for ring in tx.execute(
            f'SELECT id, carry_of FROM messages WHERE "to" = ? AND state = \'waiting\' '
            f"AND kind = 'ring' AND wake IN ({placeholders}) ORDER BY id ASC", (address, *wakes),
        ).fetchall():
            if not state_messages.is_superseded(
                tx, int(ring["carry_of"]) if ring["carry_of"] is not None else int(ring["id"]),
            ):
                return
    state_messages.notice(
        tx, key=f"session-deleted:{mid}:{target}", sender="engine", to=target,
        body=f"Message M-{mid} ({row['kind']}) to deleted session {row['to']} was not delivered (returned: session_deleted)",
        now=now,
    )


# @beacon[
#   id=msg@MailWorker,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=Destination 2 thin facade over pass_one and settle_one; holds store and clock only.,
# ]
class MailWorker:
    """Thin Destination 2 worker facade over `pass_one` and `settle_one`."""

    def __init__(self, store: Store, *, clock: Callable[[], float] = time.time) -> None:
        self.store = store
        self.clock = clock

    def pass_one(self, message_id: int | str, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("clock", self.clock)
        return pass_one(self.store, message_id, **kwargs)

    def settle_one(self, message_id: int | str, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("clock", self.clock)
        return settle_one(self.store, message_id, **kwargs)
