"""One Conductor-authority fence for the CLIs and all three runtimes (W1-F2 C22).

The retired-Conductor rule lives here once. `Room.holds` is the only authority: an answered read with
`data.ok is True` allows the write, a definitive `data.ok is False` refuses it with the Room's own
canonical reason, and an unreadable engine answers unknown and refuses too. Nothing falls back to
Workflowy YAML, a state file or a cached verdict, and no read here needs the network.

A caller that is not a Conductor is never blocked: the CLI helper reads its own identity first and
returns at once, and each runtime decides eligibility from the birth metadata it already holds, so a
Manager, Desk, worker, helper or ordinary operator command pays nothing beyond that one index read.
If that identity read cannot open the store and no Conductor birth is already known, the CLI remains
unclassified and passes through. Known Conductors never gain permission from an unreadable hold.
Their own bound program governs the fence, including when they create a new, as yet untenured root.
The closed mutating Workflowy verb set below is the same set in all three runtimes; read-only verbs and
read-only tool families are always allowed.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from typing import Callable

from engine.room import Room
from engine.store import StoreError


# The closed mutating Workflowy MCP verbs (spec [ap:HGZ5DZ] §6.3): everything else stays readable.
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


class ConductorHoldUnknown(RuntimeError):
    """The hold answer is unreadable: never a retirement, never a pass for a mutating wait caller."""

    def __init__(self, program: str, why: str):
        self.program, self.why = program, why
        super().__init__(f"holder authority unknown for {program}: {why}")


def _object(value) -> dict | None:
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


def program_handle(program) -> str:
    """The exact `[ap:CORE]` this fence governs, from `[ap:CORE]` or `program:[ap:CORE]`."""
    text = str(program or "").strip()
    if text.lower().startswith("program:"):
        text = text.split(":", 1)[1].strip()
    if not text:
        raise ValueError("a program handle is required")
    return text


def _verb(payload) -> str | None:
    fields = _object(payload)
    verb = fields.get("verb") if fields else None
    return verb.strip() if isinstance(verb, str) and verb.strip() else None


# @beacon[
#   id=conductor-fence@mutating_call,
#   slice_labels=opc-addressing,opc-engine,
#   kind=ast,
#   comment=Reads one native Workflowy tool call (OpenCode workflowy_*, Claude mcp__workflowy__*, Neon mcp_workflowy_* or lazy call_mcp_tool) as its family and verb, answering a mutating call only from the one closed verb set the three runtimes share; read-only verbs and families are never a hit.,
# ]
def mutating_call(tool_name, payload) -> tuple[str, str] | None:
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


def conductor_program(labels, role=None, program=None) -> str | None:
    """The bound program of a Conductor birth (a conductor or its fork), or None for every other session.

    The frozen birth rule is `session_card.lifetime_class`; the registry's `conductor_fork` kind is the
    same Conductor class even on metadata written before that rule knew the kind. A title never decides."""
    from session_card import lifetime_class

    labels = labels if isinstance(labels, dict) else {}
    if lifetime_class(labels, role) != "conductor" and labels.get("kind") != "conductor_fork":
        return None
    text = str(program or labels.get("program") or "").strip()
    return text or None


def _unverifiable(program: str, why: str) -> str:
    return f"Cannot verify Conductor hold for {program}: {why}; refusing write."


def _close(room) -> None:
    try:
        room.store.close()
    except Exception:  # a reader's close never changes the answer already read
        pass


def _hold_answer(program: str, session: str, role: str = "conductor") -> tuple[dict | None, str | None]:
    """One index-only `Room.holds` read for `program:‹handle›`, the reader closed: (answer, failure text)."""
    room = None
    try:
        room = Room.open()
        return room.holds(f"program:{program}", session=session, role=role, index_only=True), None
    except Exception as error:  # any unreadable hold is unknown, never permission
        return None, str(error) or type(error).__name__
    finally:
        if room is not None:
            _close(room)


# @beacon[
#   id=conductor-fence@room_hold_refusal,
#   slice_labels=opc-addressing,opc-engine,
#   kind=ast,
#   comment=One Room.holds answer as a refusal: None only when the envelope and data.ok are both True, the Room's canonical data.refusal for a definitive retirement, and the stated cannot-verify text for an unreadable engine, so no caller can read unknown as permission.,
# ]
def room_hold_refusal(program, session: str, *, role: str = "conductor") -> str | None:
    """None when this session may mutate the program; otherwise the canonical refusal to print."""
    handle = program_handle(program)
    answer, failure = _hold_answer(handle, session, role)
    if failure is not None or answer is None:
        return _unverifiable(handle, failure or "the hold answer is unreadable")
    data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    if answer.get("ok") is True and data.get("ok") is True:
        return None
    if data.get("ok") is False:
        refusal = data.get("refusal")
        return refusal.strip() if isinstance(refusal, str) and refusal.strip() else _unverifiable(
            handle, "the holder authority is unreadable")
    why = (answer.get("error") or {}).get("message") or data.get("refusal") or "the holder authority is unreadable"
    return _unverifiable(handle, why)


def conductor_hold_refusal(program=None, *, session: str | None = None, role: str = "conductor",
                           caller: dict | None = None) -> str | None:
    """Fence the caller's bound program, not a possibly brand-new target.

    ``caller`` is an already known Room identity or Conductor birth context, not a second reader.
    Its session identity is read from ``session`` or the identity's own ``session``/``id``/
    ``execution_id``/``conversation`` key (``caller_identity()`` uses the last).
    Without it, only Room.me/session establishes eligibility. Failure to identify a caller does not
    lock out operators or other roles; failure to verify an identified Conductor always refuses.
    """
    data = caller
    if data is None:
        room = None
        try:
            room = Room.open()
            answer = (room.session(session, index_only=True) if session is not None
                      else room.me(index_only=True))
            data = answer.get("data")
        except (OSError, RuntimeError, ValueError, sqlite3.Error, StoreError):
            return None  # No known birth identity: preserve unclassified non-Conductor pass-through.
        finally:
            if room is not None:
                _close(room)
    data = data if isinstance(data, dict) else {}
    labels = data.get("labels") if isinstance(data.get("labels"), dict) else data
    caller_program = conductor_program(labels, data.get("role"), data.get("program"))
    if caller_program is None and ({data.get("role"), data.get("lifetime_class"), data.get("kind")}
                                   & {"conductor", "conductor_fork"}):
        caller_program = data.get("program")
    if caller_program is None:
        return None
    # Every identity spelling the CLIs hand this fence: Room rows use `session`, and
    # `oc_managers.caller_identity()` (the `oc.sh steer` caller) names it `conversation`.
    caller_sid = (session or data.get("session") or data.get("id") or data.get("execution_id")
                  or data.get("conversation"))
    if not isinstance(caller_sid, str) or not caller_sid:
        return _unverifiable(caller_program, "the known Conductor has no session identity")
    return room_hold_refusal(caller_program, caller_sid, role=role)


# @beacon[
#   id=conductor-fence@require_conductor_hold,
#   slice_labels=opc-addressing,opc-engine,
#   kind=ast,
#   comment=Fence known Conductors and their forks against their own bound program through index-only Room.holds before mutations, including new-root launches and successor binds. False or unreadable holds exit 5; an unidentified CLI caller remains unclassified rather than locking out Managers workers or operators.,
# ]
def require_conductor_hold(program=None, *, session: str | None = None, role: str = "conductor",
                           caller: dict | None = None) -> None:
    """Return for non-Conductors or an active holder; an identified Conductor's false/unknown hold exits 5."""
    refusal = conductor_hold_refusal(program, session=session, role=role, caller=caller)
    if refusal is None:
        return
    print(refusal, file=sys.stderr)
    raise SystemExit(5)


def workflowy_refusal(record, session: str, tool_name, payload) -> str | None:
    """The runtime-side check for one host session record and one Workflowy call, or None to allow it."""
    if mutating_call(tool_name, payload) is None:
        return None
    labels = record.get("labels") if isinstance(record, dict) and isinstance(record.get("labels"), dict) else {}
    program = conductor_program(labels, (record or {}).get("role") if isinstance(record, dict) else None,
                                (record or {}).get("program") if isinstance(record, dict) else None)
    if program is None:
        return None
    return room_hold_refusal(program, session)


# @beacon[
#   id=conductor-fence@conductor_wait_superseded,
#   slice_labels=opc-addressing,opc-engine,
#   kind=ast,
#   comment=The poll-lap callback a Conductor wait arms: True only for a definitive data.ok False (a successor holds the program), False while it still holds it, and a named ConductorHoldUnknown when the answer is unreadable so no wait is ever ended on a fabricated handover.,
# ]
def conductor_wait_superseded(program, caller_sid: str,
                              *, role: str = "conductor") -> Callable[[], bool]:
    """(`superseded`) for one Conductor wait: True hands the wait over; unknown raises."""
    handle = program_handle(program)

    def superseded() -> bool:
        answer, failure = _hold_answer(handle, caller_sid, role)
        data = answer.get("data") if answer is not None and isinstance(answer.get("data"), dict) else {}
        if failure is None and answer is not None and answer.get("ok") is True and data.get("ok") is not None:
            return data.get("ok") is False
        why = (failure or ((answer or {}).get("error") or {}).get("message") or data.get("refusal")
               or "the holder authority is unreadable")
        raise ConductorHoldUnknown(handle, why)

    return superseded
