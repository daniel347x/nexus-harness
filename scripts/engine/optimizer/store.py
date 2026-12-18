"""The single writer for explicit optimizer pass declarations (F4 §3.14.5)."""
from __future__ import annotations

from collections.abc import Mapping
import time
from typing import Any

from ..room import Room, _ap_handle
from ..state import StateRefused, sessions
from ..store import Store


def _validate_event(
    *, program: str, kind: str, session: str | None, hot_list: str | None,
    next_at: float | None, skip_until: float | None, why: str | None, at: float,
) -> None:
    try:
        canonical = _ap_handle(program)
    except ValueError as error:
        raise StateRefused("invalid_argument", str(error)) from None
    if program != canonical:
        raise StateRefused("invalid_argument", "program must be a canonical [ap:CORE] handle")
    if kind not in ("done", "skip", "skip_clear", "release"):
        raise StateRefused("invalid_argument", "kind must be done, skip, skip_clear or release")
    for name, value in (("session", session), ("hot_list", hot_list), ("why", why)):
        if value is not None and not isinstance(value, str):
            raise StateRefused("invalid_argument", f"{name} must be text or null")
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        raise StateRefused("invalid_argument", "now must be a numeric epoch")
    for name, value in (("next_at", next_at), ("skip_until", skip_until)):
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, (int, float)) or not value > at
        ):
            raise StateRefused("invalid_argument", f"{name} must be a numeric epoch greater than at")
    absent = {
        "done": ("skip_until",),
        "skip": ("next_at", "hot_list", "session"),
        "skip_clear": ("next_at", "skip_until", "hot_list", "session"),
        "release": ("next_at", "skip_until", "hot_list"),
    }[kind]
    values = {"next_at": next_at, "skip_until": skip_until, "hot_list": hot_list, "session": session}
    for name in absent:
        if values[name] is not None:
            raise StateRefused("invalid_argument", f"{name} must be null for {kind}")
    if kind == "release" and session is None:
        raise StateRefused("invalid_argument", "session is required for release")
    if (kind in ("skip", "release") or (kind == "done" and next_at is None)) and (
        why is None or not why.strip(" ")
    ):
        raise StateRefused("invalid_argument", f"why must be non-empty for {kind} without a next_at")


# @beacon[
#   id=engine.optimizer.store@record_pass_event,
#   slice_labels=opc-optimizer-clock,opc-data-map,
#   kind=ast,
#   comment=The one optimizer writer: attests the caller, checks the locked event shape, program, unified core sessions.holds_program_authority(allow_desk_run=True, allow_role_desk=False) (admitting program:<P>, role:primary, and attested open non-legacy desk-run while excluding standing role:desk; plus unseated caller row == ANALYST.wallclock for done), and any exact wallclock session id (target row == ANALYST.wallclock; historical pre-fix NULL rows stay honestly refused with no_authority/wrong_row) inside one Store.write('optimizer'), then appends and returns one declaration; no start row, scheduling, release CAS, updates or deletes.,
# ]
def record_pass_event(
    store: Store, *, program: str, kind: str, session: str | None = None,
    hot_list: str | None = None, next_at: float | None = None,
    skip_until: float | None = None, why: str | None = None,
    caller: str | None = None, env: Mapping[str, str] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Append one declaration, validating the supplied session id without coercion."""
    with store.write("optimizer") as tx:
        caller_row = sessions.check_caller(tx, caller, env)
        caller_id = caller_row["id"]
        at = time.time() if now is None else now
        _validate_event(
            program=program, kind=kind, session=session, hot_list=hot_list,
            next_at=next_at, skip_until=skip_until, why=why, at=at,
        )
        room = Room.over(store)
        if not room.program(program, tx=tx, live=False)["ok"]:
            raise StateRefused("not_found", f"program not found: {program}")
        holder = sessions.holds_program_authority(
            tx,
            caller_row,
            program,
            allow_desk_run=True,
            allow_role_desk=False,
        )
        clock_pass = (
            caller_row["program"] == program
            and caller_row["seat"] is None
            and caller_row["row"] == "ANALYST.wallclock"
        )
        if not holder and not (kind == "done" and clock_pass):
            raise StateRefused("no_authority", f"caller {caller_id} cannot declare {kind} for {program}")
        if kind == "done" and clock_pass and session is None:
            session = caller_id
        if session is not None:
            answer = room.session(session, tx=tx, live=False)
            if not answer["ok"] or answer["data"]["id"] != session:
                raise StateRefused("no_session_row", f"session {session} has no readable row")
            target = answer["data"]
            if target["program"] != program:
                raise StateRefused("wrong_program", f"session {session} does not belong to {program}")
            if target["row"] != "ANALYST.wallclock":
                raise StateRefused("wrong_row", f"session {session} is not an ANALYST.wallclock pass")
        row = tx.execute(
            """INSERT INTO optimizer_passes
               (program, kind, session, hot_list, next_at, skip_until, why, at, by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *""",
            (program, kind, session, hot_list, next_at, skip_until, why, at, caller_id),
        ).fetchone()
        return dict(row)
