"""Session deadline & base-gone ring writers (`Deadlines`, F5, Unit 4 4c-f5, Design §3.15.1–§3.15.2).

Single writer for `session_supervision` deadline pointers (`deadline_n`, `deadline_id`),
`base_gone_id`, and `last_checkin_at` (sole writer `Deadlines.checkin` / `oc.sh checkin`).
Zero code defaults for `check_in_s`: missing or invalid entries in `config/seat_roles.toml`
`[check_in_s]` fail closed with `StateRefused("check_in_unconfigured", ...)`.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import math
from pathlib import Path
import time
from typing import Any

from ..msg import vocab as msg_vocab
from ..state import BoundFillerContext, StateRefused
from ..state import messages as state_messages
from ..state import sessions as state_sessions

STANDING_SEATS: frozenset[str] = frozenset({
    "role:inbox",
    "role:desk",
    "role:allocator",
})
_PRIMARY_REPORTING_ROLES: frozenset[str] = frozenset({
    "standing",
    "inbox",
    "desk",
    "allocator",
    "desk-run",
    "desk-grill",
    "desk-explain",
    "manager_fork",
})
_WORKER_ROUTED_ROLES: frozenset[str] = frozenset({
    "worker",
    "helper",
})


def reporting_seat_for(
    role: str,
    *,
    seat: str | None = None,
    started_by_job: str | None = None,
) -> str:
    """Return the exact reporting seat (`'role:inbox'` or `'role:primary'`) per Design §3.15:30."""
    if not isinstance(role, str) or not role.strip():
        raise StateRefused("invalid_argument", f"role must be a non-empty string, got {role!r}")
    if (
        seat in STANDING_SEATS
        or role in _PRIMARY_REPORTING_ROLES
        or started_by_job is not None
    ):
        return "role:primary"
    if role == "manager":
        return "role:inbox" if seat == "role:primary" else "role:primary"
    return "role:inbox"


def _deadline_target(tx: Any, subject_row: Mapping[str, Any]) -> str:
    """Select the canonical F5 deadline recipient for `subject_row` without storing routing state.

    Workers and helpers reuse `state.messages.resolve_supervisor_targets(..., message_row=None)`;
    all other roles preserve `reporting_seat_for`.
    """
    role = subject_row["role"]
    if role in _WORKER_ROUTED_ROLES:
        targets = state_messages.resolve_supervisor_targets(
            tx,
            failed_session_row=subject_row,
            message_row=None,
        )
        if targets:
            return targets[0]
        if subject_row["seat"] == "role:primary":
            return reporting_seat_for(
                role,
                seat=subject_row["seat"],
                started_by_job=subject_row["started_by_job"],
            )
        raise StateRefused(
            "invalid_argument",
            f"no supervisor target resolved for {subject_row['id']!r}",
        )
    return reporting_seat_for(
        role,
        seat=subject_row["seat"],
        started_by_job=subject_row["started_by_job"],
    )


def _is_seat_recipient(addr: str) -> tuple[str, bool]:
    """Validate `addr` through `engine.msg.vocab.parse_recipient` and classify seat vs direct session."""
    canonical = msg_vocab.parse_recipient(addr)
    is_seat = canonical in msg_vocab.STANDING_SEATS or canonical.startswith("program:")
    return canonical, is_seat


def _parse_original_deadline_until(root: Mapping[str, Any]) -> float:
    """Parse a current F5 deadline root's explicit `at:` wake without falling back to `now`."""
    wake = root.get("wake")
    if not isinstance(wake, str) or not wake.startswith("at:"):
        raise StateRefused(
            "invalid_argument",
            f"current deadline root M-{root.get('id')} lacks explicit at: wake: {wake!r}",
        )
    parsed = state_messages._parse_wake_at(wake[3:].strip())
    if parsed is None or not math.isfinite(parsed):
        raise StateRefused(
            "invalid_argument",
            f"current deadline root M-{root.get('id')} carries invalid at: wake: {wake!r}",
        )
    return float(parsed)


def check_in_seconds(
    role: str,
    *,
    seat: str | None = None,
    path: Path | str | None = None,
) -> int:
    """Read `[check_in_s].<key>` from `config/seat_roles.toml`; fail closed `check_in_unconfigured`.

    When `role == 'standing'` and `seat` is `'role:<name>'`, reads `[check_in_s].<name>`;
    otherwise reads `[check_in_s].<role>`.
    """
    if not isinstance(role, str) or not role.strip():
        raise StateRefused("invalid_argument", f"role must be a non-empty string, got {role!r}")

    key = role
    if role == "standing" and isinstance(seat, str) and seat.startswith("role:"):
        seat_role = seat[len("role:") :]
        if seat_role:
            key = seat_role

    import seat_roles

    try:
        document = seat_roles.load_seat_roles(path=path)
    except seat_roles.InvalidSeatRolesConfig as err:
        raise StateRefused("check_in_unconfigured", str(err)) from None

    section = document.get("check_in_s")
    if not isinstance(section, Mapping):
        raise StateRefused(
            "check_in_unconfigured",
            "[check_in_s] table is not configured in config/seat_roles.toml",
        )
    value = section.get(key)
    if type(value) is not int or value <= 0:
        raise StateRefused(
            "check_in_unconfigured",
            f"[check_in_s].{key} must be a positive integer in config/seat_roles.toml, got {value!r}",
        )
    return value


def _validate_finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise StateRefused("invalid_argument", f"{name} must be a finite number, got {value!r}")
    return float(value)


def _format_deadline_body(session: str, until: float, cause: str) -> str:
    """Factual dated deadline ring body at issuance (Design §3.15:28; claim-time uncovered list composed at claim)."""
    until_iso = datetime.fromtimestamp(until, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        f"{session}'s recorded deadline {until_iso} (epoch {until:.3f}) passed without a later "
        f"recorded renewal (cause: {cause})."
    )


def _evaluate_adoption_candidate(
    tx: Any,
    session_id: str,
    expected_deadline_id: int,
) -> dict[str, Any] | None:
    """Evaluate §2.8's complete current-head root/carry adoption predicate inside `tx` or snapshot."""
    head = tx.execute(
        "SELECT * FROM session_supervision WHERE session = ?",
        (session_id,),
    ).fetchone()
    if head is None or head["deadline_id"] is None or int(head["deadline_id"]) != expected_deadline_id:
        return None

    root_msg = tx.execute(
        "SELECT * FROM messages WHERE id = ?",
        (expected_deadline_id,),
    ).fetchone()
    if root_msg is None:
        raise StateRefused(
            "not_found",
            f"session_supervision.deadline_id M-{expected_deadline_id} for {session_id!r} not found",
        )

    report = Deadlines.current_report(tx, root_msg, root_row=root_msg)
    if report is None:
        return None
    subject = report["subject"]
    root = report["root"]
    if subject["id"] != session_id or int(report["head"]["deadline_id"]) != expected_deadline_id:
        return None

    # Condition 1: open, not automatically primary-exempt, and actually owes work.
    if subject["close_requested_at"] is not None:
        return None
    if subject["seat"] == "role:primary":
        return None
    if not state_sessions.owes_work(tx, session_id):
        return None

    # Condition 2 (root state): R must still be the current passed non-superseded F5 root.
    if root["state"] != "passed":
        return None
    root_id = int(root["id"])
    if state_messages.is_superseded(tx, root_id):
        return None

    # Exact root-scoped report set: {R} U {carry_of = R.id} via idx_messages_carry_of.
    carries = [
        dict(r)
        for r in tx.execute(
            "SELECT * FROM messages WHERE carry_of = ? ORDER BY id ASC",
            (root_id,),
        ).fetchall()
    ]
    members = [root, *carries]

    canonical_root_to, is_seat = _is_seat_recipient(root["to"])

    has_covered_member = False
    for member in members:
        m_state = member["state"]
        # Condition 3: no waiting (including refused), passing, or not known member remains.
        if m_state in ("waiting", "passing", "not known"):
            return None
        if m_state == "returned":
            continue
        if m_state != "passed":
            raise StateRefused(
                "invalid_state",
                f"unexpected state {m_state!r} on deadline report member M-{member['id']}",
            )
        passed_to = member["passed_to"]
        passed_seq = member["passed_seq"]
        if (
            not isinstance(passed_to, str)
            or not passed_to.strip()
            or passed_seq is None
            or isinstance(passed_seq, bool)
        ):
            raise StateRefused(
                "invalid_state",
                f"passed deadline report member M-{member['id']} lacks passed_to/passed_seq",
            )
        rec_row = tx.execute(
            "SELECT id, covered_seq FROM sessions WHERE id = ?",
            (passed_to,),
        ).fetchone()
        if rec_row is None or rec_row["covered_seq"] is None:
            raise StateRefused(
                "no_session_row",
                f"passed deadline report member M-{member['id']} recipient {passed_to!r} missing session/covered_seq",
            )
        if int(rec_row["covered_seq"]) >= int(passed_seq):
            has_covered_member = True
        else:
            # Condition 4: no passed member remains uncovered at the actual current recipient.
            if is_seat:
                is_current = state_sessions.holds(tx, passed_to, canonical_root_to)
            else:
                is_current = passed_to == canonical_root_to
            if is_current:
                return None

    if not has_covered_member:
        return None

    orig_until = _parse_original_deadline_until(root)
    return {
        "subject": subject,
        "head": report["head"],
        "root": root,
        "until": orig_until,
    }


# @beacon[
#   id=engine.supervision.deadlines@Deadlines,
#   slice_labels=opc-engine,opc-mail,opc-seat-lifecycle,opc-session-lifecycle,
#   kind=ast,
#   comment=Single writer for session_supervision deadline pointers, base-gone pointers, and last_checkin_at (F5, [ap:2NMN5L] rev 3): current-head recognition (current_report), worker/helper shared supervisor routing via resolve_supervisor_targets, exact waiting-head preservation, coverage/recipient-close recurrence (after_report_coverage, after_recipient_close), finite handled-root/carry startup adoption with current Mail work taking priority, clockless base-gone rings, and checkin() as sole last_checkin_at writer with fail-closed check_in_seconds.,
# ]
class Deadlines:
    """Single-owner writer of `session_supervision` deadline & base-gone rings (`supervision` + `state`)."""

    @staticmethod
    def _ensure_row(tx: Any, session: str, *, auto_resume_on_mail: int | None = None) -> None:
        tx.execute(
            """INSERT OR IGNORE INTO session_supervision (
                session, deadline_n, deadline_id, base_gone_id, auto_resume_on_mail, last_checkin_at
            ) VALUES (?, 0, NULL, NULL, ?, NULL)""",
            (session, auto_resume_on_mail),
        )

    @staticmethod
    def has_live_deadline(tx: Any, session: str) -> bool:
        """Return True iff `session_supervision.deadline_id` points to a `messages` row in state `'waiting'`."""
        sup = tx.execute(
            "SELECT deadline_id FROM session_supervision WHERE session = ?",
            (session,),
        ).fetchone()
        if sup is None or sup["deadline_id"] is None:
            return False
        msg = tx.execute(
            "SELECT state FROM messages WHERE id = ?",
            (int(sup["deadline_id"]),),
        ).fetchone()
        return msg is not None and msg["state"] == "waiting"

    @staticmethod
    def current_report(
        tx: Any,
        message_row: Mapping[str, Any],
        *,
        root_row: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Return `{subject, head, root}` iff `message_row`'s root is the ring named by `session_supervision.deadline_id`."""
        if root_row is not None:
            raw_root = dict(root_row)
            root = (
                state_messages.root_of(tx, raw_root)
                if raw_root.get("carry_of") is not None
                else raw_root
            )
        else:
            root = state_messages.root_of(tx, message_row)
        if root.get("kind") != "ring":
            return None

        head = tx.execute(
            "SELECT * FROM session_supervision WHERE deadline_id = ?",
            (int(root["id"]),),
        ).fetchone()
        if head is None:
            return None

        subject = tx.execute(
            "SELECT * FROM sessions WHERE id = ?",
            (head["session"],),
        ).fetchone()
        if subject is None:
            raise StateRefused(
                "no_session_row",
                f"session_supervision subject {head['session']!r} for M-{root['id']} has no session row",
            )
        return {
            "subject": dict(subject),
            "head": dict(head),
            "root": dict(root),
        }

    @staticmethod
    def issue(
        tx: Any,
        session: str,
        until: float,
        cause: str,
        *,
        ctx: BoundFillerContext | None = None,
        sender: str | None = None,
        env: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Issue monotonic `deadline:<session>:<n>` superseding prior deadline and update `session_supervision`."""
        if not isinstance(session, str) or not session.strip():
            raise StateRefused("invalid_argument", f"session must be a non-empty string, got {session!r}")
        if not isinstance(cause, str) or not cause.strip():
            raise StateRefused("invalid_argument", f"cause must be a non-empty string, got {cause!r}")
        until_f = _validate_finite(until, "until")
        ts = time.time() if now is None else _validate_finite(now, "now")

        srow = tx.execute(
            "SELECT * FROM sessions WHERE id = ?",
            (session,),
        ).fetchone()
        if srow is None:
            raise StateRefused("no_session_row", f"session {session!r} has no row")
        eff_to = _deadline_target(tx, srow)

        Deadlines._ensure_row(tx, session)
        head = tx.execute(
            "SELECT deadline_n, deadline_id FROM session_supervision WHERE session = ?",
            (session,),
        ).fetchone()
        current_n = int(head["deadline_n"])
        prior_id = int(head["deadline_id"]) if head["deadline_id"] is not None else None
        next_n = current_n + 1
        key = f"deadline:{session}:{next_n}"
        wake = f"at:{until_f}"
        body = _format_deadline_body(session, until_f, cause.strip())

        if ctx is not None:
            msg, created = ctx.send_ring(
                tx,
                sender=sender,
                key=key,
                to=eff_to,
                wake=wake,
                body=body,
                supersedes=prior_id,
                now=ts,
            )
        else:
            msg, created = state_messages.send_message(
                tx,
                kind="ring",
                delivery="steer",
                sender=sender,
                to=eff_to,
                key=key,
                wake=wake,
                body=body,
                supersedes=prior_id,
                env=env,
                now=ts,
            )

        msg_id = int(msg["id"])
        tx.execute(
            "UPDATE session_supervision SET deadline_n = ?, deadline_id = ? WHERE session = ?",
            (next_n, msg_id, session),
        )
        return {
            "session": session,
            "deadline_n": next_n,
            "deadline_id": msg_id,
            "key": msg["key"],
            "to": eff_to,
            "until": until_f,
            "supersedes": prior_id,
            "created": bool(created),
        }

    @staticmethod
    def after_report_coverage(
        tx: Any,
        *,
        recipient: str,
        after_seq: int,
        through_seq: int,
        ctx: BoundFillerContext,
        now: float,
    ) -> list[dict[str, Any]]:
        """Re-arm still-owed subjects whose current deadline reports fell in `(after_seq, through_seq]`."""
        if not isinstance(recipient, str) or not recipient.strip():
            raise StateRefused("invalid_argument", f"recipient must be a non-empty string, got {recipient!r}")
        if isinstance(after_seq, bool) or not isinstance(after_seq, int):
            raise StateRefused("invalid_argument", f"after_seq must be an int, got {after_seq!r}")
        if isinstance(through_seq, bool) or not isinstance(through_seq, int):
            raise StateRefused("invalid_argument", f"through_seq must be an int, got {through_seq!r}")
        ts = _validate_finite(now, "now")
        if through_seq <= after_seq:
            return []

        rows = tx.execute(
            """SELECT * FROM messages
               WHERE passed_to = ?
                 AND state = 'passed'
                 AND (sender IS NULL OR sender != 'job:oc-base-warm')
                 AND passed_seq > ?
                 AND passed_seq <= ?
               ORDER BY passed_seq ASC, id ASC""",
            (recipient, after_seq, through_seq),
        ).fetchall()

        issued: list[dict[str, Any]] = []
        seen_subjects: set[str] = set()
        for raw in rows:
            report = Deadlines.current_report(tx, raw)
            if report is None:
                continue
            root = report["root"]
            canonical_to, is_seat = _is_seat_recipient(root["to"])
            if is_seat:
                if not state_sessions.holds(tx, recipient, canonical_to):
                    continue
            else:
                if raw["passed_to"] != recipient or canonical_to != recipient:
                    continue

            subject = report["subject"]
            subject_id = str(subject["id"])
            if subject_id in seen_subjects:
                continue
            seen_subjects.add(subject_id)

            if subject["close_requested_at"] is not None:
                continue
            if subject["seat"] == "role:primary":
                continue
            if not state_sessions.owes_work(tx, subject_id):
                continue

            # Recheck current head in the same transaction before issuing.
            fresh = Deadlines.current_report(tx, raw)
            if fresh is None or int(fresh["head"]["deadline_id"]) != int(root["id"]):
                continue

            next_until = ts + check_in_seconds(subject["role"], seat=subject["seat"])
            res = Deadlines.issue(
                tx,
                subject_id,
                next_until,
                f"report M-{raw['id']} covered by {recipient}",
                ctx=ctx,
                sender="engine",
                now=ts,
            )
            issued.append(res)
        return issued

    @staticmethod
    def after_recipient_close(
        tx: Any,
        *,
        recipient: str,
        ctx: BoundFillerContext,
        now: float,
    ) -> list[dict[str, Any]]:
        """Preserve current F5 reports stranded by closing `recipient` at their original due time."""
        if not isinstance(recipient, str) or not recipient.strip():
            raise StateRefused("invalid_argument", f"recipient must be a non-empty string, got {recipient!r}")
        ts = _validate_finite(now, "now")

        rec_row = tx.execute(
            "SELECT id, covered_seq, seat, holds_seat FROM sessions WHERE id = ?",
            (recipient,),
        ).fetchone()
        if rec_row is None:
            return []
        covered_seq = int(rec_row["covered_seq"])

        # Bounded discovery strictly from closing recipient's direct waiting & uncovered passed relations.
        waiting_direct = tx.execute(
            'SELECT * FROM messages WHERE "to" = ? AND state = \'waiting\' ORDER BY id ASC',
            (recipient,),
        ).fetchall()
        uncovered_passed = tx.execute(
            """SELECT * FROM messages
               WHERE passed_to = ?
                 AND state = 'passed'
                 AND (sender IS NULL OR sender != 'job:oc-base-warm')
                 AND passed_seq > ?
               ORDER BY passed_seq ASC, id ASC""",
            (recipient, covered_seq),
        ).fetchall()

        issued: list[dict[str, Any]] = []
        seen_subjects: set[str] = set()
        for raw in (*waiting_direct, *uncovered_passed):
            report = Deadlines.current_report(tx, raw)
            if report is None:
                continue
            root = report["root"]
            root_id = int(root["id"])
            subject = report["subject"]
            subject_id = str(subject["id"])
            if subject_id in seen_subjects:
                continue

            if subject["close_requested_at"] is not None:
                continue
            if subject["seat"] == "role:primary":
                continue
            if not state_sessions.owes_work(tx, subject_id):
                continue

            # Never clobber an in-flight passing/not-known carry or a passed uncovered carry already at another current holder.
            canonical_to, is_seat = _is_seat_recipient(root["to"])
            carries = tx.execute(
                "SELECT id, state, passed_to, passed_seq FROM messages WHERE carry_of = ? ORDER BY id ASC",
                (root_id,),
            ).fetchall()
            blocked_by_active_member = False
            for member in (root, *carries):
                if int(member["id"]) == int(raw["id"]):
                    continue
                if member["state"] in ("passing", "not known"):
                    blocked_by_active_member = True
                    break
                if (
                    is_seat
                    and member["state"] == "passed"
                    and isinstance(member["passed_to"], str)
                    and member["passed_to"] != recipient
                    and member["passed_seq"] is not None
                    and state_sessions.holds(tx, member["passed_to"], canonical_to)
                ):
                    other_row = tx.execute(
                        "SELECT covered_seq FROM sessions WHERE id = ?",
                        (member["passed_to"],),
                    ).fetchone()
                    if other_row is not None and int(other_row["covered_seq"]) < int(member["passed_seq"]):
                        blocked_by_active_member = True
                        break
            if blocked_by_active_member:
                continue

            # Recheck current head in-tx before issuing.
            fresh = Deadlines.current_report(tx, raw)
            if fresh is None or int(fresh["head"]["deadline_id"]) != root_id:
                continue

            seen_subjects.add(subject_id)
            orig_until = _parse_original_deadline_until(root)
            res = Deadlines.issue(
                tx,
                subject_id,
                orig_until,
                f"recipient {recipient} closed",
                ctx=ctx,
                sender="engine",
                now=ts,
            )
            issued.append(res)
        return issued

    # @beacon[
    #   id=engine.supervision.deadlines@Deadlines.adopt_covered_reports,
    #   slice_labels=opc-session-lifecycle,opc-mail,
    #   kind=ast,
    #   comment=Finite F5 startup adoption of handled current report sets; read each current root and its indexed carries, require actual member coverage without pending/uncertain/current uncovered work, recheck the complete set and holds in owner transactions, and issue at the original due time without changing last_checkin_at.,
    # ]
    @staticmethod
    def adopt_covered_reports(
        store: Any,
        *,
        ctx: BoundFillerContext,
        now: float,
    ) -> list[dict[str, Any]]:
        """Finite F5 startup adoption of quiet handled current deadline report sets (§2.8)."""
        if not isinstance(ctx, BoundFillerContext):
            raise StateRefused(
                "required_piece_missing:F5",
                "adopt_covered_reports requires a valid F5 BoundFillerContext",
                details={"piece": "F5", "interface": "adopt_covered_reports"},
            )
        ts = _validate_finite(now, "now")

        # Phase 1: One finite read snapshot over current F5 heads, closed before any write transaction.
        candidates: list[tuple[str, int]] = []
        with store.read_snapshot() as snap:
            rtx = state_sessions._SnapshotTx(snap)
            head_rows = rtx.execute(
                "SELECT session, deadline_id FROM session_supervision "
                "WHERE deadline_id IS NOT NULL ORDER BY session ASC"
            ).fetchall()
            for hrow in head_rows:
                sid = str(hrow["session"])
                did = int(hrow["deadline_id"])
                if _evaluate_adoption_candidate(rtx, sid, did) is not None:
                    candidates.append((sid, did))

        # Phase 2: Per-candidate serialized owner transactions rechecking pointer, full set, coverage, holds & owes_work.
        adopted: list[dict[str, Any]] = []
        for sid, expected_did in candidates:
            with store.write(("state", "supervision")) as tx:
                match = _evaluate_adoption_candidate(tx, sid, expected_did)
                if match is None:
                    continue
                res = Deadlines.issue(
                    tx,
                    sid,
                    match["until"],
                    f"startup adoption of handled report M-{expected_did}",
                    ctx=ctx,
                    sender="engine",
                    now=ts,
                )
                adopted.append(res)
        return adopted

    @staticmethod
    def issue_base_gone(
        tx: Any,
        session: str,
        generation: int,
        *,
        ctx: BoundFillerContext,
        sender: str | None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Issue clockless `base-gone:<session>:<generation>` ring (`wake='gone:<session>'`) to `role:inbox`."""
        if not isinstance(session, str) or not session.strip():
            raise StateRefused("invalid_argument", f"session must be a non-empty string, got {session!r}")
        if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
            raise StateRefused("invalid_argument", f"generation must be a positive integer, got {generation!r}")
        ts = time.time() if now is None else _validate_finite(now, "now")

        Deadlines._ensure_row(tx, session, auto_resume_on_mail=0)
        head = tx.execute(
            "SELECT base_gone_id FROM session_supervision WHERE session = ?",
            (session,),
        ).fetchone()
        prior_id = int(head["base_gone_id"]) if head["base_gone_id"] is not None else None
        key = f"base-gone:{session}:{generation}"
        wake = f"gone:{session}"
        body = (
            f"Warm base {session} generation {generation} native process reported gone by I-9; "
            f"inspect via Room."
        )
        msg, created = ctx.send_ring(
            tx,
            sender=sender,
            key=key,
            to="role:inbox",
            wake=wake,
            body=body,
            supersedes=prior_id,
            now=ts,
        )
        msg_id = int(msg["id"])
        tx.execute(
            "UPDATE session_supervision SET base_gone_id = ? WHERE session = ?",
            (msg_id, session),
        )
        return {
            "session": session,
            "generation": generation,
            "base_gone_id": msg_id,
            "key": msg["key"],
            "to": "role:inbox",
            "supersedes": prior_id,
            "created": bool(created),
        }

    @staticmethod
    def checkin(
        tx: Any,
        *,
        caller: str | None = None,
        until: float | None = None,
        env: Mapping[str, Any] | None = None,
        now: float | None = None,
        seat_roles_path: Path | str | None = None,
    ) -> dict[str, Any]:
        """Attest I-3 caller, renew monotonic deadline, and stamp `last_checkin_at` (sole writer, packet-sw1-b)."""
        caller_row = state_sessions.check_caller(tx, caller, env)
        sid = caller_row["id"]
        ts = time.time() if now is None else _validate_finite(now, "now")
        if until is not None:
            eff_until = _validate_finite(until, "until")
        else:
            eff_until = ts + check_in_seconds(
                caller_row["role"],
                seat=caller_row["seat"],
                path=seat_roles_path,
            )

        res = Deadlines.issue(
            tx,
            sid,
            eff_until,
            "session check-in",
            ctx=None,
            sender=sid,
            env=env,
            now=ts,
        )
        tx.execute(
            "UPDATE session_supervision SET last_checkin_at = ? WHERE session = ?",
            (ts, sid),
        )
        return {**res, "last_checkin_at": ts}
