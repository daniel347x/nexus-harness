"""One Conductor-authority fence for the CLIs and all three runtimes on I-3 + Room.seat.

`engine.identity.session_identity` + `Room.seat("program:<handle>")` are the sole authority:
an answered read with `status == 'held'`, `holder == session`, `close_requested_at is None` and no park
(`parked_reason is None`: any park is treated like the flag, spec [ap:8A9S5O] rev 14) allows the write; any other
holder, empty seat, close request, park, or unreadable Room/store refuses
fail-closed by name. Zero exception swallows, zero Workflowy YAML or cached verdicts.
"""
from __future__ import annotations

import json
import sys
from typing import Any, Callable, Mapping

from engine import identity
from engine.identity import IdentityRefused
from engine.room import Room


# The closed mutating Workflowy MCP verbs: everything else stays readable.
MUTATING_VERBS: dict[str, frozenset[str]] = {
    "node": frozenset({"edit", "update_emoji", "prepend_emoji", "append_emoji", "append_note",
                       "prepend_note", "etch", "move", "complete", "uncomplete", "delete", "freeze",
                       "unfreeze", "pin", "unpin"}),
    "anchor": frozenset({"dock.create", "dock.update", "dock.promote", "dock.demote", "point.capture",
                        "point.extract", "point.assign_id", "point.remove_id", "point.touch",
                        "point.promote"}),
    "tag": frozenset({"add", "remove", "rename", "batch", "purge.apply"}),
}
NATIVE_PREFIXES = ("mcp__workflowy__", "mcp_workflowy_", "workflowy_")
_CONDUCTOR_ROLES = frozenset({"conductor", "conductor_fork"})


class ConductorHoldUnknown(RuntimeError):
    """The hold answer is unreadable: never a retirement, never a pass for a mutating caller."""

    def __init__(self, program: str, why: str):
        self.program, self.why = program, why
        super().__init__(f"holder authority unknown for {program}: {why}")


def _object(value: Any) -> dict | None:
    """A JSON object as given, or its JSON text decoded; anything else is no object."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            return None
        return decoded if isinstance(decoded, dict) else None
    return None


def program_handle(program: Any) -> str:
    """The exact `[ap:CORE]` this fence governs, from `[ap:CORE]` or `program:[ap:CORE]`."""
    text = str(program or "").strip()
    if text.lower().startswith("program:"):
        text = text.split(":", 1)[1].strip()
    if not text:
        raise ValueError("a program handle is required")
    return text


def _verb(payload: Any) -> str | None:
    fields = _object(payload)
    verb = fields.get("verb") if fields else None
    return verb.strip() if isinstance(verb, str) and verb.strip() else None


# @beacon[
#   id=conductor-fence@mutating_call,
#   slice_labels=opc-addressing,opc-engine,
#   kind=ast,
#   comment=Reads one native Workflowy tool call (OpenCode workflowy_*, Claude mcp__workflowy__*, Neon mcp_workflowy_* or lazy call_mcp_tool) as its family and verb, answering a mutating call only from the one closed verb set the three runtimes share; read-only verbs and families are never a hit.,
# ]
def mutating_call(tool_name: Any, payload: Any) -> tuple[str, str] | None:
    """(family, verb) when this call is one the retired-Conductor guard stops, else None."""
    name = tool_name if isinstance(tool_name, str) else ""
    family, args = None, payload
    if name == "call_mcp_tool":
        fields = _object(payload)
        if not fields or fields.get("ServerName") != "workflowy":
            return None
        family, args = fields.get("ToolName"), fields.get("Arguments")
    else:
        for prefix in NATIVE_PREFIXES:
            if name.startswith(prefix):
                family = name[len(prefix):]
                break
    if not isinstance(family, str):
        return None
    verb = _verb(args)
    if verb is not None and verb in MUTATING_VERBS.get(family, ()):
        return family, verb
    return None


def conductor_program(labels: Any, role: str | None = None, program: str | None = None) -> str | None:
    """The bound program of a Conductor birth (`conductor` or `conductor_fork`), or None for every other session."""
    labels_map = labels if isinstance(labels, dict) else {}
    effective_role = role or labels_map.get("role")
    if effective_role not in _CONDUCTOR_ROLES and labels_map.get("kind") != "conductor_fork":
        return None
    text = str(program or labels_map.get("program") or "").strip()
    return text or None


def _unverifiable(program: str, why: str) -> str:
    return f"Cannot verify Conductor hold for {program}: {why}; refusing write."


def _close(room: Any) -> None:
    try:
        room.store.close()
    except Exception:  # a reader's close never changes the answer already read
        pass


def _seat_answer(program: str, *, room: Room | None = None) -> tuple[dict | None, str | None]:
    """One `Room.seat("program:<handle>")` read: (answer, failure_text)."""
    opened = None
    try:
        target_room = room
        if target_room is None:
            opened = Room.open()
            target_room = opened
        return target_room.seat(f"program:{program}"), None
    except Exception as error:  # noqa: BLE001 — fail closed on every Room/store error, never swallow
        return None, f"{type(error).__name__}: {error}" if str(error) else type(error).__name__
    finally:
        if opened is not None:
            _close(opened)


def _session_answer(session_id: str, *, room: Room | None = None) -> tuple[dict | None, str | None]:
    """One `Room.session(session_id, live=False)` read: (answer, failure_text)."""
    opened = None
    try:
        target_room = room
        if target_room is None:
            opened = Room.open()
            target_room = opened
        return target_room.session(session_id, live=False), None
    except Exception as error:  # noqa: BLE001 — fail closed on every Room/store error, never swallow
        return None, f"{type(error).__name__}: {error}" if str(error) else type(error).__name__
    finally:
        if opened is not None:
            _close(opened)


# @beacon[
#   id=conductor-fence@room_hold_refusal,
#   slice_labels=opc-addressing,opc-engine,
#   kind=ast,
#   comment=One Room.seat answer as a refusal: None only when ok is True, status is held, holder equals session, close_requested_at is None and parked_reason is None (any park treated like the flag, spec [ap:8A9S5O] rev 14); refuses non-holder, empty seat, close_requested, parked, or any unreadable Room/store error by name.,
# ]
def room_hold_refusal(
    program: Any,
    session: str,
    *,
    role: str = "conductor",
    room: Room | None = None,
) -> str | None:
    """None when `session` actively holds `program:<handle>`; otherwise the canonical refusal."""
    _ = role  # retained for signature compatibility; authority is Room.seat('program:<handle>')
    handle = program_handle(program)
    answer, failure = _seat_answer(handle, room=room)
    if failure is not None or answer is None:
        return _unverifiable(handle, failure or "Room.seat answer is unreadable")
    if answer.get("ok") is not True:
        err = answer.get("error") or {}
        why = f"{err.get('code') or 'room_error'}: {err.get('message') or 'unreadable seat answer'}"
        return _unverifiable(handle, why)
    data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    status = data.get("status")
    holder = data.get("holder")
    if status == "held" and holder == session and data.get("close_requested_at") is None and data.get("parked_reason") is None:
        return None
    if status == "held" and holder == session and data.get("close_requested_at") is not None:
        return f"Conductor {session} for {handle} has close_requested_at set; refusing write."
    if status == "held" and holder == session:
        return f"Conductor {session} for {handle} is {data.get('parked_reason')}-parked; refusing write."
    if status == "held":
        return f"Conductor {session} no longer holds program:{handle} (current holder: {holder}); refusing write."
    if status == "no_holder":
        return f"program:{handle} has no active holder (caller {session}); refusing write."
    return _unverifiable(handle, f"unexpected Room.seat status {status!r}")


def conductor_hold_refusal(
    program: Any = None,
    *,
    session: str | None = None,
    role: str = "conductor",
    caller: dict | None = None,
    environ: Mapping[str, Any] | None = None,
    room: Room | None = None,
) -> str | None:
    """Fence the caller's bound program via I-3 (`session_identity`) + `Room.seat`, with zero exception swallow.

    Non-session operator calls (`IdentityRefused('no_session_identity')`) pass through when `session` and `caller`
    are omitted. Multiple/malformed session identities, unreadable Room/store errors, or retired Conductor holds
    all refuse loudly by name.
    """
    data = caller
    caller_sid = session
    if data is None:
        if caller_sid is None:
            try:
                caller_sid = identity.session_identity(environ)
            except IdentityRefused as err:
                if err.code == "no_identity":
                    return None
                return f"Cannot verify caller identity ({err.code}): {err.message}; refusing write."
        ans, failure = _session_answer(caller_sid, room=room)
        if failure is not None or ans is None:
            target = program_handle(program) if program else caller_sid
            return _unverifiable(target, failure or "Room.session answer is unreadable")
        if ans.get("ok") is not True:
            err = ans.get("error") or {}
            code = err.get("code") or "room_error"
            msg = err.get("message") or "unreadable session answer"
            target = program_handle(program) if program else caller_sid
            return _unverifiable(target, f"{code}: {msg}")
        data = ans.get("data")

    data = data if isinstance(data, dict) else {}
    labels = data.get("labels") if isinstance(data.get("labels"), dict) else data
    caller_program = conductor_program(labels, data.get("role"), data.get("program"))
    if caller_program is None and data.get("role") in _CONDUCTOR_ROLES:
        caller_program = data.get("program")
    if caller_program is None:
        return None
    resolved_sid = caller_sid or data.get("id") or data.get("session")
    if not isinstance(resolved_sid, str) or not resolved_sid:
        return _unverifiable(caller_program, "the known Conductor has no session identity")
    return room_hold_refusal(caller_program, resolved_sid, role=role, room=room)


# @beacon[
#   id=conductor-fence@require_conductor_hold,
#   slice_labels=opc-addressing,opc-engine,
#   kind=ast,
#   comment=Fence Conductors and their forks against their own bound program via I-3 session_identity and Room.seat before mutations; retired holds, identity conflicts, and Room/store errors exit 5 with zero swallow.,
# ]
def require_conductor_hold(
    program: Any = None,
    *,
    session: str | None = None,
    role: str = "conductor",
    caller: dict | None = None,
    environ: Mapping[str, Any] | None = None,
    room: Room | None = None,
) -> None:
    """Return for non-Conductors or an active holder; any refusal or Room/store error exits 5."""
    refusal = conductor_hold_refusal(
        program,
        session=session,
        role=role,
        caller=caller,
        environ=environ,
        room=room,
    )
    if refusal is None:
        return
    print(refusal, file=sys.stderr)
    raise SystemExit(5)


def workflowy_refusal(
    record: Any,
    session: str,
    tool_name: Any,
    payload: Any,
    *,
    room: Room | None = None,
) -> str | None:
    """The runtime-side check for one session record and one Workflowy call, or None to allow it."""
    if mutating_call(tool_name, payload) is None:
        return None
    rec = record if isinstance(record, dict) else {}
    labels = rec.get("labels") if isinstance(rec.get("labels"), dict) else {}
    prog = conductor_program(labels, rec.get("role"), rec.get("program"))
    if prog is None:
        return None
    return room_hold_refusal(prog, session, room=room)


# @beacon[
#   id=conductor-fence@conductor_wait_superseded,
#   slice_labels=opc-addressing,opc-engine,
#   kind=ast,
#   comment=Room.seat-backed superseded callback: returns False while caller holds program:<handle> with close_requested_at None and no park, True when another holder holds it or seat is empty/closed/parked, and raises ConductorHoldUnknown on any Room/store error.,
# ]
def conductor_wait_superseded(
    program: Any,
    caller_sid: str,
    *,
    role: str = "conductor",
    room: Room | None = None,
) -> Callable[[], bool]:
    """Check whether a Conductor seat has moved on; any Room/store error raises ConductorHoldUnknown."""
    _ = role
    handle = program_handle(program)

    def superseded() -> bool:
        answer, failure = _seat_answer(handle, room=room)
        if failure is not None or answer is None or answer.get("ok") is not True:
            err = (answer or {}).get("error") or {}
            why = failure or f"{err.get('code') or 'room_error'}: {err.get('message') or 'unreadable seat answer'}"
            raise ConductorHoldUnknown(handle, why)
        data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
        if (
            data.get("status") == "held"
            and data.get("holder") == caller_sid
            and data.get("close_requested_at") is None
            and data.get("parked_reason") is None
        ):
            return False
        if data.get("status") in ("held", "no_holder"):
            return True
        raise ConductorHoldUnknown(handle, f"unexpected Room.seat status {data.get('status')!r}")

    return superseded
