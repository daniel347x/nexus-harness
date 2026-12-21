"""F5 CoreExtensions filler factory (`build_f5_fillers`, Unit 4 4c-f5, Design §3.15 & §12.3).

Registered in `config/field_ownership.toml` under `piece = "F5"`,
`factory = "engine.supervision.hooks:build_f5_fillers"`,
`interfaces = ["X1", "X2", "X3", "X5", "X6", "X13", "X19", "X20", "X22"]`,
`store_modules = ["supervision"]`, and `message_key_families` `["deadline:", "base-gone:"]`.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import math
from typing import Any

from ..room import Room
from ..state import BoundFillerContext, StateRefused
from ..state import sessions as state_sessions
from .deadlines import STANDING_SEATS, Deadlines, check_in_seconds

_DEFAULT_AUTO_RESUME_ROLES: frozenset[str] = frozenset({
    "conductor",
    "conductor_fork",
    "worker",
    "helper",
    "seat",
    "relay-leg",
    "relay-auditor",
    "manager_fork",
})


def _parse_auto_resume_override(start_args: Mapping[str, Any] | None) -> int | None:
    if start_args is None:
        return None
    if not isinstance(start_args, Mapping):
        raise StateRefused("invalid_argument", "start_args must be a mapping or None")
    auto_flag = start_args.get("auto_resume")
    no_auto_flag = start_args.get("no_auto_resume")
    if auto_flag is not None and not isinstance(auto_flag, bool):
        raise StateRefused("invalid_argument", f"start_args.auto_resume must be bool, got {auto_flag!r}")
    if no_auto_flag is not None and not isinstance(no_auto_flag, bool):
        raise StateRefused("invalid_argument", f"start_args.no_auto_resume must be bool, got {no_auto_flag!r}")
    if auto_flag and no_auto_flag:
        raise StateRefused("invalid_argument", "auto_resume and no_auto_resume are mutually exclusive")

    explicit = start_args.get("auto_resume_on_mail")
    if explicit is not None:
        if isinstance(explicit, bool) or explicit not in (0, 1):
            raise StateRefused(
                "invalid_argument",
                f"start_args.auto_resume_on_mail must be 0 or 1, got {explicit!r}",
            )
        if auto_flag and explicit != 1:
            raise StateRefused("invalid_argument", "start_args.auto_resume conflicts with auto_resume_on_mail=0")
        if no_auto_flag and explicit != 0:
            raise StateRefused("invalid_argument", "start_args.no_auto_resume conflicts with auto_resume_on_mail=1")
        return int(explicit)

    if auto_flag:
        return 1
    if no_auto_flag:
        return 0
    return None


def _parse_until_override(start_args: Mapping[str, Any] | None) -> float | None:
    if start_args is None:
        return None
    raw = start_args.get("until")
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(float(raw)):
        raise StateRefused("invalid_argument", f"start_args.until must be a finite number, got {raw!r}")
    return float(raw)


def _birth_default_auto_resume(
    *,
    engine: str,
    role: str,
    seat: str | None,
    started_by_job: str | None,
) -> int:
    """Desk D-711 / Dan M-208 launch-act default for `session_supervision.auto_resume_on_mail`."""
    if engine == "opencode":
        return 0
    if started_by_job is not None:
        return 0
    if seat in STANDING_SEATS:
        return 0
    if role in _DEFAULT_AUTO_RESUME_ROLES:
        return 1
    return 0


# @beacon[
#   id=engine.supervision.hooks@build_f5_fillers,
#   slice_labels=opc-engine,opc-mail,opc-seat-lifecycle,opc-session-lifecycle,
#   kind=ast,
#   comment=F5 preserves its own deadline, base-gone and crash-recovery pointers and gates. Automatic deadline issuance skips displaced_from_seat alongside role:primary via Deadlines._automatic_exempt; X5 also skips ended_by_act subjects; X22 retires deadline_id on explicit close and unowed stops while keeping one Rule C owed-work alarm for job:oc-lifecycle; X7 retires both heads at seal. Deletion reads use Room.purge and propagate coverage failures, with no private purge reader or recipient-close reissue.,
# ]
def build_f5_fillers(ctx: BoundFillerContext) -> dict[str, Callable[..., Any]]:
    """Build F5's bound Core hooks, using Room deletion facts and Core's cause for fresh deadline issuance."""

    def x1_start_or_resume(
        tx: Any,
        *,
        phase: str,
        mode: str,
        engine: str,
        role: str,
        session: str | None,
        generation: int | None,
        model: str | None,
        requested_model: str | None,
        requested_ladder: str | None,
        requested_rung: int | None,
        parent: str | None,
        program: str | None,
        seat: str | None,
        caller: str | None,
        start_args: Mapping[str, Any] | None,
        native_source: str | None,
        preflight: Mapping[str, Any] | None,
        start_key: str | None,
        now: float,
    ) -> None:
        if mode == "pre_effect" or session is None:
            return None

        override = _parse_auto_resume_override(start_args)
        until_override = _parse_until_override(start_args)
        if phase != "record":
            return None

        if engine in ("claude", "antigravity"):
            ring_sender: str | None = "claude-host"
        elif caller is not None:
            ring_sender = caller
        elif role in ("manager", "manager_sub"):
            ring_sender = session
        else:
            raise StateRefused(
                "invalid_argument",
                f"OpenCode X1 requires an attested caller outside role='manager'/'manager_sub' bootstrap (role={role!r})",
            )

        srow = tx.execute(
            "SELECT seat, seat_number, holds_seat, started_by_job FROM sessions WHERE id = ?",
            (session,),
        ).fetchone()
        eff_seat = srow["seat"] if srow is not None else seat
        started_by_job = srow["started_by_job"] if srow is not None else None
        ts = float(now)

        if mode == "start":
            auto_resume = (
                override
                if override is not None
                else _birth_default_auto_resume(
                    engine=engine,
                    role=role,
                    seat=eff_seat,
                    started_by_job=started_by_job,
                )
            )
            tx.execute(
                """INSERT INTO session_supervision (
                    session, deadline_n, deadline_id, base_gone_id, auto_resume_on_mail, last_checkin_at
                ) VALUES (?, 0, NULL, NULL, ?, NULL)""",
                (session, auto_resume),
            )
            if role == "base":
                if engine == "claude":
                    assert generation is not None
                    Deadlines.issue_base_gone(
                        tx,
                        session,
                        int(generation),
                        ctx=ctx,
                        sender=ring_sender,
                        now=ts,
                    )
                return None
            if eff_seat == "role:primary":
                return None

            eff_until = (
                until_override
                if until_override is not None
                else (ts + check_in_seconds(role, seat=eff_seat))
            )
            Deadlines.issue(
                tx,
                session,
                eff_until,
                "session start",
                ctx=ctx,
                sender=ring_sender,
                now=ts,
            )
            return None

        if mode == "resume":
            if caller == "job:oc-session-recover":
                if generation is None or isinstance(generation, bool) or int(generation) < 2:
                    raise StateRefused(
                        "invalid_argument",
                        f"automatic recovery resume requires integer generation >= 2, got {generation!r}",
                    )
                gen_int = int(generation)
                tx.execute(
                    "INSERT INTO recovered_generations (session, generation, source_generation) VALUES (?, ?, ?)",
                    (session, gen_int, gen_int - 1),
                )

            existing = tx.execute(
                "SELECT session FROM session_supervision WHERE session = ?",
                (session,),
            ).fetchone()
            if existing is None:
                tx.execute(
                    """INSERT INTO session_supervision (
                        session, deadline_n, deadline_id, base_gone_id, auto_resume_on_mail, last_checkin_at
                    ) VALUES (?, 0, NULL, NULL, ?, NULL)""",
                    (session, override),
                )
            elif override is not None:
                tx.execute(
                    "UPDATE session_supervision SET auto_resume_on_mail = ? WHERE session = ?",
                    (override, session),
                )

            if role == "base":
                if engine == "claude":
                    assert generation is not None
                    Deadlines.issue_base_gone(
                        tx,
                        session,
                        int(generation),
                        ctx=ctx,
                        sender=ring_sender,
                        now=ts,
                    )
                return None
            if (
                Deadlines._automatic_exempt(srow)
                if srow is not None
                else eff_seat == "role:primary"
            ):
                return None

            if state_sessions.owes_work(tx, session) and not Deadlines.has_live_deadline(tx, session):
                eff_until = (
                    until_override
                    if until_override is not None
                    else (ts + check_in_seconds(role, seat=eff_seat))
                )
                Deadlines.issue(
                    tx,
                    session,
                    eff_until,
                    f"session resume generation {generation}",
                    ctx=ctx,
                    sender=ring_sender,
                    now=ts,
                )
            return None

        return None

    def x2_seating(
        tx: Any,
        *,
        seat: str,
        session: str,
        previous: str | None,
        case: int,
        caller: str | None,
        now: float,
    ) -> None:
        if caller is not None:
            ring_sender = caller
        elif case == 4 and seat == "role:primary":
            ring_sender = session
        else:
            raise StateRefused(
                "invalid_argument",
                f"X2 requires attested caller outside case 4 role:primary (case={case!r}, seat={seat!r})",
            )

        # Retire any waiting deadline still held by the displaced outgoing holder
        # (no-op when X22 already returned it as 'retired' via handoff_close_outgoing=True).
        if previous is not None and previous != session:
            prev_sup = tx.execute(
                "SELECT deadline_id FROM session_supervision WHERE session = ?",
                (previous,),
            ).fetchone()
            if prev_sup is not None and prev_sup["deadline_id"] is not None:
                prev_msg = tx.execute(
                    "SELECT key FROM messages WHERE id = ?",
                    (int(prev_sup["deadline_id"]),),
                ).fetchone()
                if prev_msg is not None:
                    ctx.return_waiting(tx, key=prev_msg["key"], why="retired")

        srow = tx.execute(
            "SELECT role, started_by_job FROM sessions WHERE id = ?",
            (session,),
        ).fetchone()
        if srow is None or srow["role"] == "base":
            return None
        if seat == "role:primary":
            Deadlines._ensure_row(tx, session)
            sup = tx.execute(
                "SELECT deadline_id FROM session_supervision WHERE session = ?",
                (session,),
            ).fetchone()
            if sup is not None and sup["deadline_id"] is not None:
                msg = tx.execute(
                    "SELECT key FROM messages WHERE id = ?",
                    (int(sup["deadline_id"]),),
                ).fetchone()
                if msg is not None:
                    ctx.return_waiting(tx, key=msg["key"], why="retired")
            return None
        if Deadlines.has_live_deadline(tx, session):
            return None

        ts = float(now)
        Deadlines._ensure_row(tx, session)
        eff_until = ts + check_in_seconds(srow["role"], seat=seat)
        Deadlines.issue(
            tx,
            session,
            eff_until,
            f"seating on {seat}",
            ctx=ctx,
            sender=ring_sender,
            now=ts,
        )
        return None

    def x3_claim(
        tx: Any,
        *,
        message: Mapping[str, Any],
        root: Mapping[str, Any],
        session: Mapping[str, Any],
        generation: int | None,
        program: str | None,
        now: float,
    ) -> None:
        if message.get("sender") == "job:oc-base-warm" or root.get("sender") == "job:oc-base-warm":
            return None
        if Deadlines._automatic_exempt(session):
            return None
        sid = session["id"]
        if Deadlines.has_live_deadline(tx, sid):
            return None

        ts = float(now)
        Deadlines._ensure_row(tx, sid)
        role = session["role"]
        eff_until = ts + check_in_seconds(role, seat=session.get("seat"))
        Deadlines.issue(
            tx,
            sid,
            eff_until,
            f"claim of M-{message['id']}",
            ctx=ctx,
            sender="engine",
            now=ts,
        )
        return None

    def x5_stop(
        tx: Any,
        *,
        caller: str,
        kind: str,
        covers: int,
        previous_covered_seq: int,
        owes_work: bool,
        close: bool,
        now: float,
    ) -> None:
        ts = float(now)
        covers_row = tx.execute(
            "SELECT passed_seq FROM messages WHERE id = ?",
            (covers,),
        ).fetchone()
        if covers_row is None or covers_row["passed_seq"] is None:
            raise StateRefused(
                "covers_not_passed",
                f"X5 covers message M-{covers} lacks passed_seq",
            )
        Deadlines.after_report_coverage(
            tx,
            recipient=caller,
            after_seq=int(previous_covered_seq),
            through_seq=int(covers_row["passed_seq"]),
            ctx=ctx,
            now=ts,
        )

        srow = tx.execute(
            "SELECT engine, live_state, generation, stop_act_generation, role, seat, seat_number, holds_seat, started_by_job "
            "FROM sessions WHERE id = ?",
            (caller,),
        ).fetchone()
        if srow is None:
            return None
        purge_ans = Room.over(tx.store).purge(caller, tx=tx)
        if not purge_ans["ok"] and purge_ans["code"] != "not_found":
            raise StateRefused(purge_ans["code"], purge_ans["message"])
        if purge_ans["ok"] and purge_ans["data"]["state"] == "purged":
            return None

        if owes_work:
            if state_sessions.ended_by_act(srow):
                return None
            if Deadlines._automatic_exempt(srow):
                return None
            if Deadlines.has_live_deadline(tx, caller):
                return None
            Deadlines._ensure_row(tx, caller)
            eff_until = ts + check_in_seconds(srow["role"], seat=srow["seat"])
            Deadlines.issue(
                tx,
                caller,
                eff_until,
                f"stop ({kind}, covers M-{covers})",
                ctx=ctx,
                sender=caller,
                now=ts,
            )
            return None

        sup = tx.execute(
            "SELECT deadline_id FROM session_supervision WHERE session = ?",
            (caller,),
        ).fetchone()
        if sup is not None and sup["deadline_id"] is not None:
            msg = tx.execute(
                "SELECT key FROM messages WHERE id = ?",
                (int(sup["deadline_id"]),),
            ).fetchone()
            if msg is not None:
                ctx.return_waiting(tx, key=msg["key"], why="covered")
        return None

    def _retire_heads(tx: Any, session: str, pointers: tuple[str, ...], why: str) -> None:
        sup = tx.execute(
            "SELECT deadline_id, base_gone_id FROM session_supervision WHERE session = ?",
            (session,),
        ).fetchone()
        if sup is None:
            return None
        for pointer in pointers:
            mid = sup[pointer]
            if mid is not None:
                msg = tx.execute("SELECT key FROM messages WHERE id = ?", (int(mid),)).fetchone()
                if msg is not None:
                    ctx.return_waiting(tx, key=msg["key"], why=why)
        return None

    # @beacon[
    #   id=engine.supervision.hooks@x7_seal_retire,
    #   slice_labels=opc-session-lifecycle,opc-mail,opc-seat-lifecycle,
    #   kind=ast,
    #   comment=At seal retire every member's waiting deadline_id and base_gone_id as sealed, through F5's own primary-key pointers. Include stopped members and leave already returned rows unchanged.,
    # ]
    def x7_seal_retire(
        tx: Any,
        *,
        program: str,
        caller: str,
        door: str | None,
        now: float,
    ) -> None:
        for row in tx.execute(
            "SELECT id FROM sessions INDEXED BY idx_sessions_program_live_state WHERE program = ?", (program,),
        ).fetchall():
            _retire_heads(tx, row["id"], ("deadline_id", "base_gone_id"), "sealed")

    # @beacon[
    #   id=engine.supervision.hooks@x22_act_stop,
    #   slice_labels=opc-session-lifecycle,opc-mail,opc-seat-lifecycle,
    #   kind=ast,
    #   comment=Retires base_gone_id as retired and retires deadline_id as retired on every explicit close and unowed stop; keeps deadline_id only when job:oc-lifecycle idle-evicts an owing session. Runs no retirement for cause='gone'.,
    # ]
    def x22_act_stop(
        tx: Any,
        *,
        session: str,
        parker: str,
        now: float,
    ) -> None:
        keep_deadline = parker == "job:oc-lifecycle" and state_sessions.owes_work(tx, session)
        pointers: tuple[str, ...] = (
            ("base_gone_id",)
            if keep_deadline
            else ("base_gone_id", "deadline_id")
        )
        return _retire_heads(tx, session, pointers, "retired")

    def x13_host_read(
        tx: Any,
        *,
        session: str,
        role: str,
        generation: int,
        context_tokens: int | None,
        context_window: int | None,
        context_at: float | None,
        neon_replies: tuple[Any, ...],
        wire_refusal: Mapping[str, Any] | None,
        owes_work: bool,
        now: float,
        read_offset: int | None = None,
    ) -> None:
        """Explicit no-op: X13 returns nothing from a completed Claude call (Design §3.15:38)."""
        return None

    def x19_seat_cutoff_gate(
        tx: Any,
        *,
        session_id: str,
        seat: str,
        now: float,
        cutoff_s: int,
    ) -> None:
        """Read-only Cohort A seat-cutoff check-in gate via Room.deadline (packet-sw1-b, §12 X19)."""
        ans = Room(tx.store).deadline(session_id, tx=tx)
        if not ans.get("ok"):
            code = str(ans.get("code") or "unknown_coverage")
            if code == "not_found":
                return None
            raise StateRefused(code, str(ans.get("message") or "Room.deadline failed"))
        last_checkin = (ans.get("data") or {}).get("last_checkin_at")
        if last_checkin is None:
            return None
        if (float(now) - float(last_checkin)) < float(cutoff_s):
            raise StateRefused(
                "cutoff_not_elapsed",
                f"session {session_id!r} last_checkin_at {last_checkin} is within {cutoff_s}s of {now}",
            )
        return None

    def x20_recovery_gate(
        tx: Any,
        *,
        session: str,
        expected_generation: int,
        attested_peer: str,
    ) -> None:
        """Read-only automatic-recovery gate via Room (CQ-K4, packet-chrsw-b, §12 X20; zero writes)."""
        intent_ans = Room(tx.store).auto_resume_intent(session, tx=tx)
        if not intent_ans.get("ok"):
            code = str(intent_ans.get("code") or "unknown_coverage")
            if code == "not_found":
                raise StateRefused(
                    "auto_resume_not_enabled",
                    f"session {session!r} has no recorded auto_resume_on_mail intent",
                )
            raise StateRefused(code, str(intent_ans.get("message") or "Room.auto_resume_intent failed"))
        intent_val = (intent_ans.get("data") or {}).get("auto_resume_on_mail")
        if intent_val != 1:
            raise StateRefused(
                "auto_resume_not_enabled",
                f"session {session!r} auto_resume_on_mail is {intent_val!r}, not 1",
            )

        rec_ans = Room(tx.store).recovered_generation(session, expected_generation, tx=tx)
        if rec_ans.get("ok"):
            raise StateRefused(
                "already_auto_recovered",
                f"session {session!r} generation {expected_generation} was itself an automatic recovery",
            )
        code = str(rec_ans.get("code") or "unknown_coverage")
        if code != "not_found":
            raise StateRefused(code, str(rec_ans.get("message") or "Room.recovered_generation failed"))
        return None

    return {
        "X1": x1_start_or_resume,
        "X2": x2_seating,
        "X3": x3_claim,
        "X5": x5_stop,
        "X7": x7_seal_retire,
        "X13": x13_host_read,
        "X19": x19_seat_cutoff_gate,
        "X20": x20_recovery_gate,
        "X22": x22_act_stop,
    }
