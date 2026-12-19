"""Targeted source and fresh-composition checks; no native session is started."""

from pathlib import Path

import pytest

import prompt_composer


PROMPTS = Path(__file__).resolve().parents[1] / "agents" / "prompts"


@pytest.mark.parametrize("runtime", ["claude", "antigravity"])
def test_native_helper_collection_reuses_the_existing_completion_ring(runtime):
    text = (PROMPTS / "fragments" / runtime / "quick_native_helper_wait.md").read_text(
        encoding="utf-8"
    )
    assert "already armed the canonical `covered:<n>`" in text
    assert "no duplicate" in text and "custom `--key`" in text
    assert "--waiting --covers" in text
    assert "read the helper's socket `## Result`" in text
    assert "record `oc.sh ring --on" not in text


@pytest.mark.parametrize(
    "name",
    [
        "claude_seat_runtime.md",
        "claude_cast_runtime.md",
        "claude_conductor_runtime.md",
        "agy_quick_runtime.md",
        "agy_conductor_runtime.md",
    ],
)
def test_native_runtime_reuses_session_start_rings_and_keeps_timer_wakes(name):
    text = " ".join((PROMPTS / "overlays" / name).read_text(encoding="utf-8").split())
    assert "canonical `covered:<n>`" in text
    assert "no duplicate" in text and "custom `--key`" in text
    assert "external/ask wakes or idempotent checks" in text
    assert "`oc.sh ring --at" in text
    assert "--waiting --covers" in text
    assert "After starting a helper, record" not in text
    assert "After starting workers or a timer, arm your rings" not in text


def test_native_conductor_wait_fragment_distinguishes_start_rings_from_timers():
    text = (
        PROMPTS / "fragments" / "claude" / "conductor_native_conductor_wait.md"
    ).read_text(encoding="utf-8")
    assert "canonical `covered:<n>`" in text
    assert "no duplicate" in text and "custom `--key`" in text
    assert "`oc.sh ring --at" in text
    assert "covering stop" in text


@pytest.mark.parametrize(
    "profile",
    [
        "claude_quick_worker",
        "claude_cast_worker",
        "claude_conductor",
        "agy_quick_worker",
        "agy_conductor",
    ],
)
def test_fresh_native_composition_keeps_the_actual_input_ring_instruction(profile):
    result = prompt_composer.compose(profile, strict=True)
    text = " ".join(result["text"].split())
    assert "canonical `covered:<n>`" in text
    assert "no duplicate" in text and "custom `--key`" in text
    assert "external/ask wakes or idempotent checks" in text
    assert not result["warnings"]
    assert not prompt_composer.LEAK_RE.search(text)
