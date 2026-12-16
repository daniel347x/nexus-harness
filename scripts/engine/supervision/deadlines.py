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


def check_in_seconds(role: str, *, path: Path | str | None = None) -> int:
    """Read `[check_in_s].<role>` from `config/seat_roles.toml`; fail closed `check_in_unconfigured`."""
    if not isinstance(role, str) or not role.strip():
        raise StateRefused("invalid_argument", f"role must be a non-empty string, got {role!r}")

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
    value = section.get(role)
    if type(value) is not int or value <= 0:
        raise StateRefused(
            "check_in_unconfigured",
            f"[check_in_s].{role} must be a positive integer in config/seat_roles.toml, got {value!r}",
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


# @beacon[
#   id=engine.supervision.deadlines@Deadlines,
#   slice_labels=opc-engine,opc-mail,opc-seat-lifecycle,
#   kind=ast,
#   comment=Single writer for session_supervision deadline pointers, base-gone pointers, and last_checkin_at (F5, Design §3.15.1-§3.15.2): monotonic deadline:<S>:<n> rings via BoundFillerContext.send_ring (or attested session send_message for checkin), clockless base-gone:<S>:<g> rings on Claude warm bases, has_live_deadline check, and sole last_checkin_at writer checkin() with fail-closed check_in_seconds (zero code default).,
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
    def issue(
        tx: Any,
        session: str,
        until: float,
        cause: str,
        *,
        ctx: BoundFillerContext | None = None,
        sender: str | None = None,
        to: str | None = None,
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

        if to is None:
            srow = tx.execute(
                "SELECT role, seat, started_by_job FROM sessions WHERE id = ?",
                (session,),
            ).fetchone()
            if srow is None:
                raise StateRefused("no_session_row", f"session {session!r} has no row")
            eff_to = reporting_seat_for(
                srow["role"],
                seat=srow["seat"],
                started_by_job=srow["started_by_job"],
            )
        else:
            if to not in ("role:inbox", "role:primary"):
                raise StateRefused(
                    "invalid_argument",
                    f"deadline target must be 'role:inbox' or 'role:primary', got {to!r}",
                )
            eff_to = to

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
            eff_until = ts + check_in_seconds(caller_row["role"], path=seat_roles_path)

        to = reporting_seat_for(
            caller_row["role"],
            seat=caller_row["seat"],
            started_by_job=caller_row["started_by_job"],
        )
        res = Deadlines.issue(
            tx,
            sid,
            eff_until,
            "session check-in",
            ctx=None,
            sender=sid,
            to=to,
            env=env,
            now=ts,
        )
        tx.execute(
            "UPDATE session_supervision SET last_checkin_at = ? WHERE session = ?",
            (ts, sid),
        )
        return {**res, "last_checkin_at": ts}
