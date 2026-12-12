"""Doctrine drift fails HERE, at edit time, never at launch (Dan, Manager-Session-185).

The Claude composers adapt four doctrine files by exact-anchor overrides: quick-worker/AGENTS.md (quick workers and
helpers), agents/AGENTS.md (dispatched seats and the Conductor), agents/prompts/conductor.md and
agents/prompts/manager.md. A launch never refuses when an edit rewords an anchor: the composer skips that one override
with a loud DOCTRINE DRIFT warning and the prompt carries the passage in its OpenCode wording. This test is where the
person editing a doctrine sees it: it composes every real prompt and fails, naming each drifted override, until the
anchor in scripts/claude_headless/seat_prompt.py (or manager.py) follows the new wording.

A Conductor's prompt (Unit 2 C2) also drops the worker-only spans of agents/AGENTS.md. Since Unit 6 (C2b) the doctrine
marks them itself, each a whole line ``<!-- worker-only:start … -->`` through ``<!-- worker-only:end -->``, and
unmarked text is what a Conductor reads. A malformed marker set fails here with its own line (a marker fault, never
worded as an override), and so does a Conductor prompt that lost a guardrail or kept a worker-only section; it stays
at most 26,000 UTF-8 bytes. After editing the markers of agents/AGENTS.md, run
``bash scripts/run_tests.sh scripts/test_claude_doctrine_drift.py``.
"""
import pytest

from claude_headless import manager, seat_prompt as sp

WHY = ("A doctrine edit reworded a passage a Claude prompt composer replaces by exact match, so Claude launches now "
       "skip that override and run with the OpenCode wording (loudly, never refused). Update the anchor to the new "
       "wording:\n")
MARKERS = ("A doctrine edit left the worker-only markers of agents/AGENTS.md malformed: an unclosed or nested start, a "
           "stray end, a marker that is not on a line of its own, or no span at all. A marker is a whole line, "
           "<!-- worker-only:start … --> opens a span and <!-- worker-only:end --> closes it; unmarked text is what a "
           "Conductor reads. Fix the markers in agents/AGENTS.md:\n")
LOST = ("A Conductor prompt no longer matches the doctrine's markers. Either a shared guardrail was moved or edited "
        "into a worker-only span (it now vanishes from every Conductor), or a worker-only section lost its markers (it "
        "now flows into every Conductor). Move the text, or the marker lines, in agents/AGENTS.md:\n")
GUARDRAILS = (   # each guardrail's opening: the oracle test_claude_seat_prompt.py holds too
    "**Read before you edit.**", "**Write only where you are allowed to.**", "**Complete, don't delete.**",
    "**Tags, AP-IDs and `record_kind` go through parameters**", "**One heavy refresh at most.**",
    "**Never a mutation and its confirming read in the same parallel batch.**", "**Large outputs and long commands:**",
    "**Never loop `map.refresh`.**", "**A frozen page refuses writes.**", "**Known edges:**",
    "**Words never go inside a command's quotes:**",
    "**A headless Chrome runs through `scripts/headless_chrome.sh`, never naked.**",
)
WORKER_ONLY = (   # a heading and a body phrase of each worker-only section
    ("## 👋 First, a heads-up: the Workflowy tools, and source code", "One habit to change before anything else"),
    ("## Loading an Anchor Point — how every job here begins", "Loading is a context step, not a reply."),
    ("### The calls you actually make", "Grep inside a note"),
    ("### 🗺️ Think: file search = Slice Catalog", "The Slice Catalog *is* your file search."),
    ("### How a worker finishes", "The Primary Worker Clause and your role manual"),
    ("### When context runs low — routine duty for every agent", "Never degrade silently."),
    ("## Oversized tool output", "Paging in `read`:"),
)
CONDUCTORS = [
    pytest.param(sp.compose_conductor_prompt, "conductor", id="claude"),
    pytest.param(sp.compose_agy_conductor_prompt, "agy-conductor", id="antigravity"),
]


def drift_of(composed: dict) -> list[str]:
    return list(composed.get("drift") or [])


@pytest.mark.parametrize("compose", [
    pytest.param(lambda: sp.compose_cast_worker_prompt("opus55"), id="dispatched seat: agents/AGENTS.md"),
    pytest.param(sp.compose_conductor_prompt, id="conductor: agents/prompts/conductor.md + agents/AGENTS.md"),
    pytest.param(sp.compose_agy_conductor_prompt, id="antigravity conductor: agents/prompts/conductor.md + agents/AGENTS.md"),
    pytest.param(manager.compose_manager_prompt, id="manager: agents/prompts/manager.md"),
])
def test_no_doctrine_drift_in_this_repository(compose):
    drift = drift_of(compose())
    assert not drift, WHY + "\n".join(drift)


@pytest.mark.parametrize("compose,_kind", CONDUCTORS)
def test_the_worker_only_markers_of_the_doctrine_are_well_formed(compose, _kind):
    """C2b: the worker-only boundary lives in agents/AGENTS.md as marker lines. A broken pair (an unclosed or nested
    start, a stray end, a marker not on a line of its own) or a doctrine with no span at all fails here, with the marker
    fault's own line, before any Conductor launch carries worker-only doctrine again or bloats on all of it."""
    drift = [line for line in drift_of(compose()) if line.startswith("DOCTRINE DRIFT (worker-only markers)")]
    assert not drift, MARKERS + "\n".join(drift)
    _text, removed, faults, warnings = sp.strip_worker_only_spans(
        sp.CAST_SOURCE.read_text(encoding="utf-8"), path=sp.CAST_SOURCE)
    assert removed and faults == warnings == []


@pytest.mark.parametrize("compose,kind", CONDUCTORS)
def test_a_conductor_prompt_keeps_every_guardrail_and_loses_every_worker_only_section(compose, kind):
    """C2b: the markers are the authority, so this is the line that catches a shared guardrail moved or edited into a
    worker-only span and a worker-only section that lost its markers. Composed without ``strict`` on purpose: the loss
    itself is named here, whatever the drift lines say."""
    text = compose(strict=False)["text"]
    for opening in GUARDRAILS:
        assert opening in text, LOST + f"missing from the {kind} prompt: {opening}"
    assert "`record_kind` go through parameters" in text and "config/record_kinds.toml" in text
    for heading, phrase in WORKER_ONLY:
        assert heading not in text and phrase not in text, LOST + f"reaches the {kind} prompt: {heading}"


def test_the_conductor_cut_leaves_no_dead_anchor_and_drops_no_live_one():
    """C2: every override a Conductor applies has its anchor in text the cut keeps (strict composition would drift
    otherwise), and the three cast overrides whose passages lie inside worker-only spans are gone with them: if one of
    those passages ever moves into kept text, a Conductor needs it back (the residual watchlist warns until then)."""
    kept, applied, skipped, warnings = sp.strip_worker_only_spans(
        sp.CAST_SOURCE.read_text(encoding="utf-8"), path=sp.CAST_SOURCE)
    assert applied and skipped == warnings == []
    kept_names = {name for name, _anchor, _replacement in sp.CONDUCTOR_CAST_OVERRIDES}
    assert kept_names == {"native-context"}
    assert {name for name, _anchor, _replacement in sp.AGY_CONDUCTOR_CAST_OVERRIDES} == kept_names
    for name, anchor, _replacement in (*sp.CONDUCTOR_CAST_OVERRIDES, *sp.AGY_CONDUCTOR_CAST_OVERRIDES):
        assert kept.count(anchor) == 1, name
    for name, anchor, _replacement in (*sp.CAST_OVERRIDES, *sp.AGY_CAST_OVERRIDES):
        if name not in kept_names:
            assert kept.count(anchor) == 0, f"{name}: its passage is in a worker-only span"
    assert sp.compose_conductor_prompt(strict=True)["drifted"] == []
    assert sp.compose_agy_conductor_prompt(strict=True)["drifted"] == []


@pytest.mark.parametrize("compose,kind", CONDUCTORS)
def test_a_conductor_prompt_stays_under_the_unit_2_ceiling(compose, kind):
    """C2 (Unit 2): at most 26,000 UTF-8 bytes, from 41,275 (Claude Code) and 43,017 (Antigravity) before the cut. A
    doctrine edit that grows a Conductor prompt past it fails here: trim, or move the passage into a worker-only span."""
    composed = compose(strict=True)
    assert composed["kind"] == kind and composed["bytes"] <= 26_000, (
        f"the {kind} system prompt is {composed['bytes']:,} B (ceiling 26,000 B)")


def test_no_quick_worker_doctrine_drift():
    """quick-worker/AGENTS.md lives in its own repository; this machine has it beside this one."""
    if not sp.QUICK_SOURCE.is_file():
        pytest.skip(f"the quick-worker doctrine is not on this machine: {sp.QUICK_SOURCE}")
    drift = drift_of(sp.compose_quick_worker_prompt("quick-opus55-high"))
    assert not drift, WHY + "\n".join(drift)


def test_every_drift_line_names_where_it_is_repaired():
    """A drifted override is repaired in the composer's file, a marker fault in the doctrine: each line says which."""
    for overrides in (sp.QUICK_OVERRIDES, sp.CAST_OVERRIDES, sp.CONDUCTOR_OVERRIDES,
                      sp.AGY_CONDUCTOR_OVERRIDES, sp.AGY_CAST_OVERRIDES,
                      sp.CONDUCTOR_CAST_OVERRIDES, sp.AGY_CONDUCTOR_CAST_OVERRIDES):
        for name, anchor, _replacement in overrides:
            line = sp.drift_warning("x", name, sp.CAST_SOURCE, 0)
            assert line.startswith("DOCTRINE DRIFT (OpenCode wording override): ")
            assert "seat_prompt.py" in line and repr(name) in line and anchor
    for name in ("worker-only:start-without-end", "worker-only:end-without-start", "worker-only:nested-start",
                 "worker-only:no-spans", "worker-only:inline-marker"):
        line = sp.drift_warning("", name, sp.CAST_SOURCE, problem="what the stripper did instead")
        assert line.startswith("DOCTRINE DRIFT (worker-only markers): ")
        assert str(sp.CAST_SOURCE) in line and repr(name) in line and "test_claude_doctrine_drift.py" in line
        assert "seat_prompt.py" not in line and "override" not in line
    assert all(anchor for _name, anchor, _ in manager.BODY_OVERRIDES)
