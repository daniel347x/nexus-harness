"""Doctrine drift fails HERE, at edit time, never at launch (Dan, Manager-Session-185).

The Claude composers are thin routes onto :mod:`prompt_composer`: exact-anchor English-sentence overrides are gone, and
the doctrine files themselves declare their replaceable passages as ``<!-- @slot:… -->`` … ``<!-- @end:… -->`` markers
in ``agents/prompts/{worker_doctrine,quick_worker_doctrine,manager,conductor}.md``. A launch never refuses when an edit
breaks a marker: the composer recovers in place with a loud ``PROMPT SLOT DRIFT`` line, the prompt carries the surviving
text, and this test is where the person editing a doctrine sees it — it composes every real prompt strictly and fails,
naming each faulted slot, until the marker in the doctrine follows. ``prompt_composer.check_all_profiles()`` is the
all-14-profile oracle; the per-caller composers below prove the routes that launch seats, workers and Managers use.

A Conductor's prompt drops the worker-only spans because its profile maps ``worker_only_1..6`` to ``omit``: the seven
worker-only sections must not reach it, every shared guardrail must, and the prompt stays at most 26,000 UTF-8 bytes.
After editing a doctrine's markers, run ``bash scripts/run_tests.sh scripts/test_claude_doctrine_drift.py``.
"""
import re
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import prompt_composer as pc  # noqa: E402  (path set above)
from claude_headless import manager, seat_prompt as sp  # noqa: E402  (path set above)

REPO = sp.REPO
PROMPTS = REPO / "agents" / "prompts"
WORKER_DOCTRINE = PROMPTS / "worker_doctrine.md"
QUICK_DOCTRINE = PROMPTS / "quick_worker_doctrine.md"
MANAGER_DOCTRINE = PROMPTS / "manager.md"
CONDUCTOR_DOCTRINE = PROMPTS / "conductor.md"

WHY = ("A doctrine edit broke an @slot marker, so a Claude launch now composes that passage with a loud drift warning "
       "(never refused). Repair the marker in the doctrine file, where the PROMPT SLOT DRIFT line names it:\n")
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


def read(path):
    return path.read_text(encoding="utf-8")


def drift_of(composed: dict) -> list[str]:
    return list(composed.get("drifted") or [])


def test_prompt_composer_reports_no_drift_across_all_fourteen_profiles():
    """The one all-profile oracle: every declared route composes strictly, carries no leaked marker and reports no
    residual OpenCode mechanics in adapted doctrine."""
    assert pc.check_all_profiles() == []


@pytest.mark.parametrize("compose", [
    pytest.param(lambda: sp.compose_quick_worker_prompt("quick-opus55-high"), id="quick worker: quick_worker_doctrine"),
    pytest.param(lambda: sp.compose_cast_worker_prompt("opus55"), id="dispatched seat: worker_doctrine"),
    pytest.param(sp.compose_conductor_prompt, id="conductor: conductor + worker_doctrine"),
    pytest.param(sp.compose_agy_conductor_prompt, id="antigravity conductor: conductor + worker_doctrine"),
    pytest.param(manager.compose_manager_prompt, id="manager: manager.md"),
    pytest.param(manager.compose_agy_manager_prompt, id="antigravity manager: manager.md"),
])
def test_no_slot_drift_in_this_repository(compose):
    composed = compose()
    drift = drift_of(composed)
    assert not drift, WHY + "\n".join(drift)
    assert not [w for w in composed["warnings"] if "PROMPT SLOT DRIFT" in w], WHY + "\n".join(composed["warnings"])


def test_the_doctrines_are_the_tracked_slot_marked_documents():
    """The sources are the real tracked files (no copy, no English anchors): the worker doctrine still marks all six
    worker-only containers and its four inner native slots, the quick and Manager doctrines mark theirs, and the
    retired ``agents/AGENTS.md`` is gone."""
    worker = read(WORKER_DOCTRINE)
    for slot in ("worker_only_1", "worker_only_2", "worker_only_3", "worker_only_4", "worker_only_5", "worker_only_6",
                 "native_workflowy_tools", "native_grep_glob", "native_context", "native_oversized_output"):
        assert f"<!-- @slot:{slot} -->" in worker and f"<!-- @end:{slot} -->" in worker, slot
    quick = read(QUICK_DOCTRINE)
    for slot in ("native_workdir", "native_workflowy_tools", "native_grep_glob", "native_helper_wait",
                 "native_context", "native_oversized_output"):
        assert f"<!-- @slot:{slot} -->" in quick and f"<!-- @end:{slot} -->" in quick, slot
    manager_md = read(MANAGER_DOCTRINE)
    for slot in ("native_workflowy_tools", "native_mcp_discovery", "native_context", "native_oversized_output",
                 "native_grep_glob", "manager_gpt_bridge"):
        assert f"<!-- @slot:{slot} -->" in manager_md and f"<!-- @end:{slot} -->" in manager_md, slot
    conductor = read(CONDUCTOR_DOCTRINE)
    assert "<!-- @slot:native_context -->" in conductor and "<!-- @slot:native_conductor_wait -->" in conductor
    assert sp.CAST_SOURCE == WORKER_DOCTRINE and sp.QUICK_SOURCE == QUICK_DOCTRINE
    assert manager.MANAGER_PATH == MANAGER_DOCTRINE
    assert not (REPO / "agents" / "AGENTS.md").exists()
    assert not (REPO / "agents" / "AGENTS_CONDUCTOR.md").exists()


@pytest.mark.parametrize("compose,kind", CONDUCTORS)
def test_a_conductor_prompt_keeps_every_guardrail_and_loses_every_worker_only_section(compose, kind):
    """The markers are the authority: this is the line that catches a shared guardrail edited into a worker-only span
    (it vanishes from every Conductor) and a worker-only section that lost its markers (it flows into every Conductor).
    Composed without ``strict`` on purpose: the loss itself is named here, whatever the drift lines say."""
    text = compose(strict=False)["text"]
    for opening in GUARDRAILS:
        assert opening in text, f"missing from the {kind} prompt: {opening}"
    assert "`record_kind` go through parameters" in text and "config/record_kinds.toml" in text
    for heading, phrase in WORKER_ONLY:
        assert heading not in text and phrase not in text, f"reaches the {kind} prompt: {heading}"


@pytest.mark.parametrize("compose,kind", CONDUCTORS)
def test_a_conductor_prompt_stays_under_the_unit_2_ceiling(compose, kind):
    """C2 (Unit 2): at most 26,000 UTF-8 bytes, from 41,275 (Claude Code) and 43,017 (Antigravity) before the cut. A
    doctrine edit that grows a Conductor prompt past it fails here: trim, or move the passage into a worker-only slot."""
    composed = compose(strict=True)
    assert composed["kind"] == kind and composed["bytes"] <= 26_000, (
        f"the {kind} system prompt is {composed['bytes']:,} B (ceiling 26,000 B)")


def test_a_broken_slot_marker_is_loud_and_names_where_it_is_repaired(tmp_path):
    """Dan, Manager-Session-185: a doctrine edit never stops a launch. A mismatched outer marker skips only that slot,
    every later guardrail still composes, the drift line names the doctrine file and the exact fault, and ``strict``
    raises the typed error with machine-readable faults."""
    source = tmp_path / "worker_doctrine.md"
    source.write_text(read(WORKER_DOCTRINE).replace(
        "<!-- @end:worker_only_3 -->", "<!-- @end:wrong_outer -->", 1), encoding="utf-8")
    composed = sp.compose_conductor_prompt(source=source)
    assert "slot_id_mismatch:worker_only_3:wrong_outer" in composed["drifted"]
    assert any("PROMPT SLOT DRIFT" in warning for warning in composed["drift"])
    assert all(warning in composed["warnings"] for warning in composed["drift"])
    assert any(f"PROMPT SLOT DRIFT: {source}: line " in warning
               and "slot_id_mismatch:worker_only_3:wrong_outer" in warning
               for warning in composed["drift"])
    assert "**Read before you edit.**" in composed["text"]
    assert not re.search(r"<!--\s*@(?:slot|end):", composed["text"])
    assert "slot_id_mismatch:worker_only_3:wrong_outer" in sp.drift_label(composed)
    with pytest.raises(pc.PromptSlotError) as error:
        sp.compose_conductor_prompt(source=source, strict=True)
    assert "slot_id_mismatch:worker_only_3:wrong_outer" in error.value.faults
    assert issubclass(pc.PromptSlotError, ValueError)


def test_an_unclosed_inner_slot_is_loud_and_leaks_nothing_into_a_conductor(tmp_path):
    """An inner native slot that lost its end marker keeps a worker's copy of its passage verbatim, loudly; a
    Conductor still omits the whole worker-only container that holds it (default-keep: a leaked worker passage is the
    expensive failure; the valid outer ``omit`` is what keeps it out)."""
    source = tmp_path / "worker_doctrine.md"
    source.write_text(read(WORKER_DOCTRINE).replace(
        "<!-- @end:native_workflowy_tools -->", "", 1), encoding="utf-8")
    for compose in (sp.compose_conductor_prompt, sp.compose_agy_conductor_prompt):
        composed = compose(source=source)
        assert "slot_unclosed:native_workflowy_tools" in composed["drifted"]
        assert "## Loading an Anchor Point" not in composed["text"]
        assert sp.drift_label(composed)
        with pytest.raises(pc.PromptSlotError):
            compose(source=source, strict=True)
    worker = sp.compose_cast_worker_prompt("opus55", source=source)
    assert "slot_unclosed:native_workflowy_tools" in worker["drifted"]
    assert "Check that the Workflowy MCP tool" in worker["text"]


def test_no_quick_worker_doctrine_drift():
    """The quick doctrine is tracked in this repository now: every quick agent composes from it with zero drift."""
    assert sp.QUICK_SOURCE.is_file()
    for agent in ("quick-opus55-high", "quick-fable52-max"):
        assert drift_of(sp.compose_quick_worker_prompt(agent)) == [], agent
