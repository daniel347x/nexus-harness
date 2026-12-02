"""The admission check's production reader (spec [ap:VXED27] §13, S1): may a commitment's seat start now?

What a caller learns: ``read(commitment) → (ok, found)``, read without starting anything. It fails when the allocator
holds the program, when the program's implementer lines are all in use, when the seat's family is closed for the
program or at its wall, or when the launcher's own model ruling refuses the agent; and it fails on doubt (anything it
cannot read), never passes. A helper commitment (its command carries ``--helper`` or ``--parent-seat``) whose family
is closed is not refused: it steps down the helpers ladder to the next open family (``oc_seat_posture.step_down``, the
rung its start takes in ``oc_seat.helper_seat``), and the rest is read for that rung; only no open rung fails.

What it hides: where each fact lives, through the allocator's and the launcher's own readers (none re-implemented):
the status page's hold (``oc_posture.parse_queue``, the one parser); the program's lines (the allocator's last look,
``state.json``, else the program's ``policy.hold_lines`` / ``max_lines``, else the compile's default); the implementers
running now (the allocator's own counter, ``oc_allocator_loop.observe``, over the running view); the agent's family
(``oc_seat_posture.seat_model`` / ``family_of``), its closure for the program (the look's ``hard`` and
``closed_routes``) and its band (``read_bands``: ``wall`` fails); ``gpt62_launch_guard.check_launch``.

Why not §13's wording (the status page's ``closed:`` and ``lines N`` entries): the page carries neither; a program's
lines and closed routes are the allocator's look and its policy (helper [ap:VHV6E7]). The quota guard, the seat cap
and the Kimi gate stay the launcher's: the start itself meets them, and a refused start wakes the Conductor naming it.
"""
from __future__ import annotations

import json

READ_SECONDS = 20.0   # one bounded Workflowy read (the status page, the program's root): the keeper's own deadline is 25 s


def _note(handle: str) -> str:
    from oc_common import Workflowy, run_bounded

    async def read():
        async with Workflowy(lightweight=True) as wf:
            return (await wf.read_note(handle))[1]
    return run_bounded(read, READ_SECONDS)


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
#   comment=The admission check's production reader (spec VXED27 §13): may a commitment's seat start now, read without starting anything: the allocator's hold on the status page, the program's implementer lines (the look's decision, else its policy, else the default) against the implementers running now (the allocator's own observe), the seat's family closed for the program or at its wall, and the launcher's model ruling; doubt fails. A closed family refuses a worker; a helper commitment steps down the helpers ladder instead (the next open rung, whose wall is then read), failing only when no rung is open. §13's source was wrong: the status page carries neither lines nor closed.,
# ]
def read(commitment: dict) -> tuple[bool, str]:
    """(ok, what it read) for one commitment (its ``program`` and ``agent``); any unreadable fact fails, named. A helper
    commitment on a closed family reads as the rung it steps down to, named in what it read."""
    program, agent = commitment.get("program"), commitment.get("agent")
    from oc_allocator_compile import state_dir
    from oc_posture import METER_FAMILIES, QUEUE_PAGE, parse_queue
    from oc_seat_posture import call_families, family_of, read_bands, seat_model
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
    closed = set(rule.get("hard") or ()) | set(rule.get("closed_routes") or {})
    shut = {METER_FAMILIES.get(str(a).split(":", 1)[0]) for a in closed} - {None}
    stepped = ""
    if family in shut:
        named = f"the allocator has {family} closed for {program} ({', '.join(sorted(map(str, closed)))})"
        if not _helper(commitment):
            return False, named
        try:
            rung = _step_down(agent, model, shut, program)
        except Exception as error:  # noqa: BLE001 — doubt fails
            return False, f"{named}, and the helpers ladder could not be read ({' '.join(str(error).split())[:120]})"
        if rung is None:
            return False, f"{named}, and no rung of the helpers ladder is on an open family: no helper seat to start"
        stepped, family = f" · the helper steps down from {agent} to {rung.agent} ({named})", rung.family
    bands, at, why = read_bands()
    if bands is None:
        return False, f"the families' bands could not be read ({why})"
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


def _step_down(agent: str | None, model: str | None, closed: set, program: str | None):
    """The rung a helper commitment steps down to (``oc_seat_posture.step_down`` over the helpers ladder; a company-facing
    program's own order, ``oc_view_research.company_facing``), or None when no rung is open. Raises when the ladder
    cannot be read."""
    from oc_seat_posture import call_families, read_ladders, step_down
    from oc_view_research import company_facing
    ladders, source = read_ladders()
    if not ladders:
        raise RuntimeError(f"{source} is unreadable")
    return step_down(agent or "", closed, ladders, call_families(), model=model,
                     company_facing=company_facing(program))
