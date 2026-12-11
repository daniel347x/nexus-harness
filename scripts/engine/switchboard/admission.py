"""Commitment admission through the existing queue, bands and SQLite-backed allocator policy.

The shared posture reader supplies closures and typed line policy without a Workflowy closure read.
Unknown authority fails; helper rung selection remains with step_down and actual execution with observe.
"""
from __future__ import annotations

READ_SECONDS = 20.0   # one Workflowy read outside a keeper pass (the status page, the program's root); inside one the
                      # pass's own deadline bounds it, never this shorter one (the keeper's is 25 s)


def _note(handle: str) -> str:
    """One note (the status page; the program's root, for its policy): bounded by READ_SECONDS outside a keeper pass;
    inside one, the same read under the pass's own deadline, because
    READ_SECONDS is shorter than the pass's and would turn a Workflowy that does not answer into a doubt that fails the
    commitment, where the pass decides nothing."""
    from oc_common import Workflowy, run_bounded
    from workflowy_invocation import current_pass_deadline

    async def read():
        async with Workflowy(lightweight=True) as wf:
            return (await wf.read_note(handle))[1]
    if current_pass_deadline() is None:
        return run_bounded(read, READ_SECONDS)
    import asyncio
    return asyncio.run(read())


def _lines(program: str, closure) -> tuple[int, list]:
    """Typed Room policy decides the cap; the ladder supplies only role words, not program authority."""
    from oc_allocator_compile import LANGUAGE
    from oc_seat_posture import read_ladders
    ladders, _ = read_ladders()
    roles = [r for r, ladder in ((ladders or {}).get("roles") or {}).items() if ladder == "implementers"]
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


# @beacon[
#   id=engine-sb@admission,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Read commitment admission through SQLite-backed closure and line policy plus existing queue and band readers, with a helper's identity and model pin read strictly from its typed commitment columns (seat_kind, parent_seat, model_pinned, pinned_model: zero argv sniffing). Unknown authority fails without a keeper Workflowy closure read; helper selection still delegates to the launcher's shared step_down.,
# ]
def read(commitment: dict) -> tuple[bool, str]:
    """(ok, what it read) for one commitment (its ``program`` and ``agent``); any unreadable fact fails, named, the
    program's recorded allocator line included. A helper commitment reads the same by-room or closed-family rung its
    start will choose, naming a move; an explicit pinned model is not an ordinary by-room request."""
    program, agent = commitment.get("program"), commitment.get("agent")
    from oc_posture import QUEUE_PAGE, parse_queue
    from oc_seat_posture import DEEPSEEK_POOLS, call_families, closed_families, family_of, read_bands, seat_model
    from oc_view_research import company_facing
    try:
        entry = next((e for e in parse_queue(_note(QUEUE_PAGE))["entries"] if e["program"] == program), None)
    except Exception as error:  # noqa: BLE001 — doubt fails
        return False, f"the allocator's status page could not be read ({' '.join(str(error).split())[:120]})"
    if entry and entry.get("held"):
        return False, f"the allocator holds {program}: {entry.get('hold') or 'no reason written'}"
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
    fixed = bool(commitment.get("model_pinned"))
    if fixed and commitment.get("pinned_model"):
        model = str(commitment["pinned_model"])
        family = family_of(model, call_families()) or family
    if _helper(commitment) and (named or family in DEEPSEEK_POOLS and (not fixed or company_facing(program))):
        try:
            rung = _step_down(agent, model, closure.families, program, bands=bands)
        except Exception as error:  # noqa: BLE001 — doubt fails
            return False, f"{named or agent}, and the helpers ladder could not be read ({' '.join(str(error).split())[:120]})"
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
    """A helper commitment, read strictly from its typed commitment columns."""
    return commitment.get("seat_kind") == "helper" or bool(commitment.get("parent_seat"))


def _step_down(agent: str | None, model: str | None, closed: set, program: str | None, *, bands=None):
    """The launcher's shared helper rung with the admission's one band reading and the company-facing ladder.
    None when no rung is open; raises when the ladder cannot be read."""
    from oc_seat_posture import call_families, read_ladders, step_down
    from oc_view_research import company_facing
    ladders, source = read_ladders()
    if not ladders:
        raise RuntimeError(f"{source} is unreadable")
    return step_down(agent or "", closed, ladders, call_families(), model=model,
                     company_facing=company_facing(program), bands=bands)
