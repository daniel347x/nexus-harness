"""Wording-only checks for numeric Room wakes versus CLI display message ids."""
from pathlib import Path

import pytest

import prompt_composer


@pytest.mark.parametrize("relative,min_numeric", [
    ("conductor.md", 2),
    ("manager.md", 1),
    ("overlays/claude_manager_runtime.md", 0),
    ("overlays/agy_manager_runtime.md", 0),
])
def test_maintained_manager_and_conductor_wakes_are_numeric(relative, min_numeric):
    text = (Path(__file__).parent.parent / "agents/prompts" / relative).read_text(
        encoding="utf-8"
    )
    assert "wake='covered:M-" not in text
    assert text.count("wake='covered:‹n›'") >= min_numeric
    assert "oc.sh ring --on M-‹n›" in text
    if relative in ("conductor.md", "manager.md"):
        assert "oc.sh ring --at ‹TIME›" in text


@pytest.mark.parametrize("profile", [
    "opencode_conductor", "claude_conductor", "agy_conductor",
    "opencode_manager", "opencode_manager_gpt", "claude_manager", "agy_manager",
])
def test_fresh_manager_and_conductor_composition_keeps_numeric_wakes(profile):
    text = prompt_composer.compose(profile, strict=True)["text"]
    assert "wake='covered:M-" not in text
    assert "wake='covered:‹n›'" in text
    assert "oc.sh ring --on M-‹n›" in text
    assert "oc.sh card --" in text
