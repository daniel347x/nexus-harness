"""Doctrine drift fails HERE, at edit time, never at launch (Dan, Manager-Session-185).

The Claude composers adapt four doctrine files by exact-anchor overrides: quick-worker/AGENTS.md (quick workers and
helpers), agents/AGENTS.md (dispatched seats and the Conductor), agents/agent/conductor.md and
agents/agent/manager.md. A launch never refuses when an edit rewords an anchor: the composer skips that one override
with a loud DOCTRINE DRIFT warning and the prompt carries the passage in its OpenCode wording. This test is where the
person editing a doctrine sees it: it composes every real prompt and fails, naming each drifted override, until the
anchor in scripts/claude_headless/seat_prompt.py (or manager.py) follows the new wording.

A Conductor's prompt (Unit 2 C2) also strips seven worker-only sections of agents/AGENTS.md by their exact heading
lines (CONDUCTOR_OMIT_SECTIONS): a renamed heading is the same drift, and a Conductor prompt stays at most 26,000
UTF-8 bytes.
"""
import pytest

from claude_headless import manager, seat_prompt as sp

WHY = ("A doctrine edit reworded a passage a Claude prompt composer replaces by exact match, so Claude launches now "
       "skip that override and run with the OpenCode wording (loudly, never refused). Update the anchor to the new "
       "wording:\n")
CONDUCTOR_HEADINGS = ("A doctrine edit renamed, moved or duplicated a section heading a Conductor prompt strips "
                      "(CONDUCTOR_OMIT_SECTIONS in seat_prompt.py), so Conductors now carry that worker-only section. "
                      "Follow the heading or update the list:\n")


def drift_of(composed: dict) -> list[str]:
    return list(composed.get("drift") or [])


@pytest.mark.parametrize("compose", [
    pytest.param(lambda: sp.compose_cast_worker_prompt("opus55"), id="dispatched seat: agents/AGENTS.md"),
    pytest.param(sp.compose_conductor_prompt, id="conductor: agents/agent/conductor.md + agents/AGENTS.md"),
    pytest.param(sp.compose_agy_conductor_prompt, id="antigravity conductor: agents/agent/conductor.md + agents/AGENTS.md"),
    pytest.param(manager.compose_manager_prompt, id="manager: agents/agent/manager.md"),
])
def test_no_doctrine_drift_in_this_repository(compose):
    drift = drift_of(compose())
    assert not drift, WHY + "\n".join(drift)


@pytest.mark.parametrize("compose", [
    pytest.param(sp.compose_conductor_prompt, id="conductor: agents/AGENTS.md section headings"),
    pytest.param(sp.compose_agy_conductor_prompt, id="antigravity conductor: agents/AGENTS.md section headings"),
])
def test_every_conductor_omit_heading_matches_the_doctrine_exactly_once(compose):
    """C2: the seven sections a Conductor strips are found by their exact heading line. A renamed heading fails here,
    with the section's own drift line, before any Conductor launch carries worker-only doctrine again."""
    drift = [line for line in drift_of(compose()) if "'omit-" in line]
    assert not drift, CONDUCTOR_HEADINGS + "\n".join(drift)
    source = sp.CAST_SOURCE.read_text(encoding="utf-8")
    for _name, heading in sp.CONDUCTOR_OMIT_SECTIONS:
        assert source.count("\n" + heading + "\n") == 1, heading


def test_the_conductor_cut_leaves_no_dead_anchor_and_drops_no_live_one():
    """C2: every override a Conductor applies has its anchor in a section the cut keeps (strict composition would
    drift otherwise), and the three cast overrides whose sections go are gone with them: if one of their passages
    ever moves into a kept section, a Conductor needs it back."""
    kept, applied, skipped, drift = sp.strip_markdown_sections(
        sp.CAST_SOURCE.read_text(encoding="utf-8"), sp.CONDUCTOR_OMIT_SECTIONS, what="worker", path=sp.CAST_SOURCE)
    assert applied == [name for name, _heading in sp.CONDUCTOR_OMIT_SECTIONS] and skipped == drift == []
    kept_names = {name for name, _anchor, _replacement in sp.CONDUCTOR_CAST_OVERRIDES}
    assert kept_names == {"native-context"}
    assert {name for name, _anchor, _replacement in sp.AGY_CONDUCTOR_CAST_OVERRIDES} == kept_names
    for name, anchor, _replacement in (*sp.CONDUCTOR_CAST_OVERRIDES, *sp.AGY_CONDUCTOR_CAST_OVERRIDES):
        assert kept.count(anchor) == 1, name
    for name, anchor, _replacement in (*sp.CAST_OVERRIDES, *sp.AGY_CAST_OVERRIDES):
        if name not in kept_names:
            assert kept.count(anchor) == 0, f"{name}: its passage is in a section a Conductor keeps"
    assert sp.compose_conductor_prompt(strict=True)["drifted"] == []
    assert sp.compose_agy_conductor_prompt(strict=True)["drifted"] == []


@pytest.mark.parametrize("compose,kind", [
    pytest.param(sp.compose_conductor_prompt, "conductor", id="claude"),
    pytest.param(sp.compose_agy_conductor_prompt, "agy-conductor", id="antigravity"),
])
def test_a_conductor_prompt_stays_under_the_unit_2_ceiling(compose, kind):
    """C2 (Unit 2): at most 26,000 UTF-8 bytes, from 41,275 (Claude Code) and 43,017 (Antigravity) before the cut. A
    doctrine edit that grows a Conductor prompt past it fails here: trim, or move the passage to a worker-only section."""
    composed = compose(strict=True)
    assert composed["kind"] == kind and composed["bytes"] <= 26_000, (
        f"the {kind} system prompt is {composed['bytes']:,} B (ceiling 26,000 B)")


def test_no_quick_worker_doctrine_drift():
    """quick-worker/AGENTS.md lives in its own repository; this machine has it beside this one."""
    if not sp.QUICK_SOURCE.is_file():
        pytest.skip(f"the quick-worker doctrine is not on this machine: {sp.QUICK_SOURCE}")
    drift = drift_of(sp.compose_quick_worker_prompt("quick-opus55-high"))
    assert not drift, WHY + "\n".join(drift)


def test_every_override_anchor_names_its_composer():
    """The warning a launch prints must point at the file that holds the anchor."""
    for overrides in (sp.QUICK_OVERRIDES, sp.CAST_OVERRIDES, sp.CONDUCTOR_OVERRIDES,
                      sp.AGY_CONDUCTOR_OVERRIDES, sp.AGY_CAST_OVERRIDES,
                      sp.CONDUCTOR_CAST_OVERRIDES, sp.AGY_CONDUCTOR_CAST_OVERRIDES):
        for name, anchor, _replacement in overrides:
            line = sp.drift_warning("x", name, sp.CAST_SOURCE, 0)
            assert "seat_prompt.py" in line and repr(name) in line and anchor
    for name, heading in sp.CONDUCTOR_OMIT_SECTIONS:      # a drifted section strip points the same way
        line = sp.drift_warning("x", name, sp.CAST_SOURCE, 0)
        assert "seat_prompt.py" in line and repr(name) in line and heading.startswith("#")
    assert all(anchor for _name, anchor, _ in manager.BODY_OVERRIDES)
