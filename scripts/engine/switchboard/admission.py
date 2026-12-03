"""The admission check's production reader (spec [ap:VXED27] §13, S1): may a commitment's seat start now?

What a caller learns: ``read(commitment) → (ok, found)``, read without starting anything. It fails when the allocator
holds the program, when the program's implementer lines are all in use, when the seat's family is closed for the
program or at its wall, or when the launcher's own model ruling refuses the agent; and it fails on doubt (anything it
cannot read, the program's recorded allocator line included), never passes. A helper commitment (its command carries
``--helper`` or ``--parent-seat``) uses the start's existing rung choice: ordinary DeepSeek subscription names choose
by room, with a wall or program closure skipped, while an explicit --model keeps a deliberate pool unless closed.
``oc_seat_posture.step_down`` owns that choice for both admission and ``oc_seat.helper_seat``; the rest is read for
that rung, and only no open rung fails.

What it hides: where each fact lives, through the allocator's and the launcher's own readers (none re-implemented):
the status page's hold (``oc_posture.parse_queue``, the one parser); the program's lines (the allocator's last look,
``state.json``, else the program's ``policy.hold_lines`` / ``max_lines``, else the compile's default); the implementers
running now (the allocator's own counter, ``oc_allocator_loop.observe``, over the running view); the agent's family
(``oc_seat_posture.seat_model`` / ``family_of``), its closure for the program and its band (``read_bands``: ``wall``
fails); ``gpt62_launch_guard.check_launch``. The closure is the live set ``oc_seat_posture.closed_families`` reads:
the look's ``hard`` and ``closed_routes`` (none while its loop is retired: no ``state.json`` is no look, never doubt),
unioned with the line in force the program's Conductor records (its ConductorState ``allocator:``, a quick program's
``quick_state.allocator``). Where closed_families warns and closes nothing (a helper start goes on as asked), admission
fails, naming the line it could not read. Inside a keeper pass the status page, the program's policy and that line are
read under the pass's own deadline, never cut shorter, so a Workflowy that does not answer is the pass's miss and
``checks.run`` decides nothing.

Why not §13's wording (the status page's ``closed:`` and ``lines N`` entries): the page carries neither; a program's
lines are the allocator's look and its policy (helper [ap:VHV6E7]), its closed families the look and the line its
Conductor records. The quota guard, the seat cap and the Kimi gate stay the launcher's: the start itself meets them,
and a refused start wakes the Conductor naming it.
"""
from __future__ import annotations

import json

READ_SECONDS = 20.0   # one Workflowy read outside a keeper pass (the status page, the program's root); inside one the
                      # pass's own deadline bounds it, never this shorter one (the keeper's is 25 s)


def _note(handle: str) -> str:
    """One note (the status page; the program's root, for its policy): bounded by READ_SECONDS outside a keeper pass;
    inside one, the same read under the pass's own deadline, as ``_recorded`` reads the closed set, because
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


def _recorded(program: str) -> list:
    """The program's recorded allocator blocks for ``closed_families``: its own reader (``recorded_blocks``) outside a
    keeper pass; inside one, the same read (``_recorded_blocks``) under the pass's own deadline, as the checks' own
    note reads are, because recorded_blocks' bound is shorter than the pass's and would turn a Workflowy that does not
    answer into a doubt that fails the commitment, where the pass decides nothing."""
    from oc_seat_posture import _recorded_blocks, recorded_blocks
    from workflowy_invocation import current_pass_deadline
    if current_pass_deadline() is None:
        return recorded_blocks(program)
    import asyncio
    return asyncio.run(_recorded_blocks(program))


def _lines(program: str, rule: dict) -> tuple[int, list]:
    """(the program's implementer lines, the implementers ladder's role words): the look's decision first, else the
    program's own policy, else the compile's default; the role words from the ladders (the page, else its cache)."""
    from oc_allocator_compile import LANGUAGE
    from oc_common import extract_yaml_block
    from oc_seat_posture import read_ladders
    ladders, _ = read_ladders()
    roles = [r for r, ladder in ((ladders or {}).get("roles") or {}).items() if ladder == "implementers"]
    if rule.get("lines"):
        return int(rule["lines"]), roles
    policy = (extract_yaml_block(_note(program), "policy") or {}).get("policy") or {}
    return int(policy.get("hold_lines") or policy.get("max_lines") or LANGUAGE["defaults"]["max_lines"]), roles


def _running(program: str, roles: list) -> int:
    """The program's implementers running now, by the allocator's own rule (observe), over the running view."""
    import asyncio
    from oc_allocator_loop import observe
    from oc_running import collect_running
    from oc_running_accounts import build_running_json, resolve_pool_context
    data = asyncio.run(collect_running())
    envelope = build_running_json(data["inventory"], data["active"], notes=data["notes"], context=resolve_pool_context())
    if envelope.get("status") != "ok":
        raise RuntimeError(f"the running view is {envelope.get('status')}")
    counting = {"schema": "allocator-state/1", "programs": {}}
    observe({"programs": [{"key": program, "program": program, "ladders": {"implementers": {"roles": roles}}}]},
            envelope, counting)
    return int((counting["programs"].get(program) or {}).get("observed_lines") or 0)


# @beacon[
#   id=engine-sb@admission,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Read a commitment's existing hold lines closures bands and model ruling without starting it; doubt fails and Workflowy reads retain the keeper pass deadline. Workers on closed families are refused. Helpers use the launcher's shared step_down choice: ordinary DeepSeek subscription names choose the coldest open pool by room and ladder order before the wall check; explicit --model stays deliberate unless closed, and company-facing keeps its own ladder. No second selector or stored pool choice.,
# ]
def read(commitment: dict) -> tuple[bool, str]:
    """(ok, what it read) for one commitment (its ``program`` and ``agent``); any unreadable fact fails, named, the
    program's recorded allocator line included. A helper commitment reads the same by-room or closed-family rung its
    start will choose, naming a move; an explicit --model is not an ordinary by-room request."""
    program, agent = commitment.get("program"), commitment.get("agent")
    from oc_allocator_compile import state_dir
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
        state = json.loads((state_dir() / "state.json").read_text(encoding="utf-8"))
        rule = ((state.get("programs") or {}).get(program) or {}).get("rule") or {}
    except (OSError, ValueError):
        rule = {}                                   # no look has run: the program's policy decides its lines
    model = seat_model(agent or "")
    family = family_of(model, call_families())
    if not model or not family:
        return False, f"{agent}: no readable agent file, or a provider with no known family"
    try:
        import gpt62_launch_guard
        gpt62_launch_guard.check_launch(model, agent=agent)
    except (Exception, SystemExit) as refused:  # noqa: BLE001 — the launcher would refuse it
        return False, f"the launcher's model ruling refuses {agent} ({' '.join(str(refused).split())[:120]})"
    closure = closed_families(program, recorded=_recorded)
    if closure.warning:   # doubt fails: closing nothing on an unreadable line is a helper start's rule, never this one
        return False, closure.warning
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
        lines, roles = _lines(program, rule)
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
    """The launcher's shared helper rung with the admission's one band reading and the company-facing ladder.
    None when no rung is open; raises when the ladder cannot be read."""
    from oc_seat_posture import call_families, read_ladders, step_down
    from oc_view_research import company_facing
    ladders, source = read_ladders()
    if not ladders:
        raise RuntimeError(f"{source} is unreadable")
    return step_down(agent or "", closed, ladders, call_families(), model=model,
                     company_facing=company_facing(program), bands=bands)
