"""Commitment admission through the typed allocator queue, holds, ladders and SQLite-backed policy.

The queue, the active hold and the ladder roles come from read-only ``Room.allocator_*`` snapshots; closures and the
program's typed line cap keep coming from the shared posture reader. Unknown authority fails; helper rung selection
remains with step_down and actual execution with observe. ``read_bands`` and ``_running`` stay exactly as they were:
they are this unit's honest external observations, not allocator storage.
"""
from __future__ import annotations


def _lines(program: str, closure) -> tuple[int, list]:
    """Typed Room policy decides the cap; the resolved ladder supplies only role words, not program authority."""
    from oc_allocator_compile import LANGUAGE
    from engine.room import Room
    room = Room.open()
    try:
        answer = room.allocator_ladders(overlay_scope=None, resolved=True)
    finally:
        room.store.close()
    if not answer.get("ok") or answer.get("error"):
        raise RuntimeError("the allocator ladders are unreadable: "
                           + str((answer.get("error") or {}).get("message") or "unknown coverage"))
    roles = [role for role, ladder in ((answer.get("data") or {}).get("roles") or {}).items()
             if ladder == "implementers"]
    return (closure.lines_cap if closure.lines_cap is not None else LANGUAGE["defaults"]["max_lines"]), roles


def _running(program: str, roles: list) -> int:
    """The allocator's own Room-backed observed execution count, never a second running inventory."""
    import asyncio
    from oc_allocator_loop import observe, room_execution
    from oc_running import collect_running
    from oc_running_accounts import build_running_json, resolve_pool_context
    data = asyncio.run(collect_running())
    attribution = build_running_json(data["inventory"], data["active"], notes=data["notes"],
                                    context=resolve_pool_context())
    envelope = room_execution(attribution=attribution)
    if envelope.get("status") != "ok":
        raise RuntimeError(f"the observed execution is {envelope.get('status')}")
    counting = {"schema": "allocator-state/1", "programs": {}}
    observe({"programs": [{"key": program, "program": program, "ladders": {"implementers": {"roles": roles}}}]},
            envelope, counting)
    return int((counting["programs"].get(program) or {}).get("observed_lines") or 0)


def _queue_and_hold(program: str) -> tuple[dict | None, dict | None]:
    """The program's queue entry and its first active hold, from one read-only Room over the live store."""
    from engine.alloc import canonical_program
    from engine.room import Room
    key = canonical_program(program)
    room = Room.open()
    try:
        queue = room.allocator_queue(program=key)
        holds = room.allocator_holds(program=key, active_only=True)
    finally:
        room.store.close()
    if not queue.get("ok") or queue.get("error"):
        raise RuntimeError((queue.get("error") or {}).get("message") or "unknown coverage")
    if not holds.get("ok") or holds.get("error"):
        raise RuntimeError((holds.get("error") or {}).get("message") or "unknown coverage")
    entry = next((row for row in queue.get("items") or () if row.get("program") == key), None)
    hold = (holds.get("items") or [None])[0]
    return entry, hold


# @beacon[
#   id=engine-sb@admission,
#   slice_labels=opc-engine,opc-allocator,
#   kind=ast,
#   comment=Read commitment admission through SQLite-backed closure and line policy plus the typed allocator queue, active holds and resolved ladders from read-only Room snapshots. Unknown authority fails without a keeper Workflowy read; helper selection still delegates to the launcher's shared step_down, and read_bands/_running stay unchanged external observations.,
# ]
def read(commitment: dict) -> tuple[bool, str]:
    """(ok, what it read) for one commitment (its ``program`` and ``agent``); any unreadable fact fails, named, the
    program's recorded allocator line included. A helper commitment reads the same by-room or closed-family rung its
    start will choose, naming a move; an explicit --model is not an ordinary by-room request."""
    program, agent = commitment.get("program"), commitment.get("agent")
    from oc_seat_posture import DEEPSEEK_POOLS, call_families, closed_families, family_of, read_bands, seat_model
    from oc_view_research import company_facing
    try:
        entry, hold = _queue_and_hold(program)
    except Exception as error:  # noqa: BLE001 — doubt fails
        return False, f"the allocator's queue could not be read ({' '.join(str(error).split())[:120]})"
    if hold:
        return False, f"the allocator holds {program}: {hold.get('reason_text') or 'no reason written'}"
    try:
        closure = closed_families(program)
    except Exception as error:
        return False, f"allocator authority unreadable: {error}"
    if closure.state in ("paused", "stopped", "halted") or closure.lines_cap == 0:
        return False, f"the allocator holds {program}: {closure.state}, lines {closure.lines_cap}"
    model = seat_model(agent or "")
    family = family_of(model, call_families())
    if not model or not family:
        return False, f"{agent}: no readable agent file, or a provider with no known family"
    try:
        import gpt62_launch_guard
        gpt62_launch_guard.check_launch(model, agent=agent)
    except (Exception, SystemExit) as refused:  # noqa: BLE001 — the launcher would refuse it
        return False, f"the launcher's model ruling refuses {agent} ({' '.join(str(refused).split())[:120]})"
    stepped = ""
    named = ""
    if family in closure.families:
        named = f"the allocator has {family} closed for {program} ({', '.join(closure.where[family])})"
        if not _helper(commitment):
            return False, named
    bands, at, why = read_bands()
    if bands is None:
        return False, f"the families' bands could not be read ({why})"
    command = commitment.get("command") or []
    fixed = any(str(arg) == "--model" or str(arg).startswith("--model=") for arg in command)
    if _helper(commitment) and (named or family in DEEPSEEK_POOLS and (not fixed or company_facing(program))):
        try:
            rung = _step_down(agent, model, closure.families, program, bands=bands)
        except Exception as error:  # noqa: BLE001 — doubt fails
            return False, (f"{named or agent}, and the helpers ladder could not be read "
                           f"({' '.join(str(error).split())[:120]})")
        if rung is None:
            return False, f"{named or agent}, and no rung of the helpers ladder is on an open family: no helper seat to start"
        if rung.agent != agent:
            stepped = (f" · the helper steps down from {agent} to {rung.agent} ({named})" if named else
                       f" · the helper chooses by room from {agent} to {rung.agent}")
        family = rung.family
    if bands.get(family) == "wall":
        return False, f"{family} is at its wall ({at or 'now'})" + stepped
    if entry and entry.get("unlined"):
        return True, (f"{program} is unlined (the allocator sets it no line) · {family} {bands.get(family) or '?'}"
                      + stepped)
    try:
        lines, roles = _lines(program, closure)
        if not roles:
            return False, "the implementers ladder's role words could not be read"
        running = _running(program, roles)
    except Exception as error:  # noqa: BLE001 — doubt fails
        return False, f"{program}'s lines could not be counted ({' '.join(str(error).split())[:120]})"
    if running >= lines:
        return False, f"{program}'s {lines} implementer line(s) are in use ({running} running)"
    return True, f"{running} of {lines} implementer line(s) in use · {family} {bands.get(family) or '?'}" + stepped


def _helper(commitment: dict) -> bool:
    """A helper commitment: its command starts a quick helper (``--helper``, or ``--parent-seat`` naming its lead)."""
    argv = commitment.get("command")
    return isinstance(argv, list) and any(
        str(a) in ("--helper", "--parent-seat") or str(a).startswith("--parent-seat=") for a in argv)


def _step_down(agent: str | None, model: str | None, closed: set, program: str | None, *, bands=None):
    """The launcher's shared helper rung with the admission's one band reading and the resolved global ladders.
    None when no rung is open; raises when the ladder cannot be read."""
    from oc_seat_posture import call_families, step_down
    from oc_view_research import company_facing
    from engine.room import Room
    room = Room.open()
    try:
        answer = room.allocator_ladders(overlay_scope=None, resolved=True)
    finally:
        room.store.close()
    if not answer.get("ok") or answer.get("error"):
        raise RuntimeError("the allocator ladders are unreadable")
    data = answer.get("data") or {}
    if not data.get("ladders"):
        raise RuntimeError("the allocator ladders are unreadable")
    return step_down(agent or "", closed, data["ladders"], call_families(), model=model,
                     company_facing=company_facing(program), bands=bands,
                     cash_routes=frozenset(data.get("cash_routes") or ()))
