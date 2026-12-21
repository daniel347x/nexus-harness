"""Pure prompt composition checks for project paths and numeric completion wakes."""
from pathlib import Path

import pytest

import prompt_composer


@pytest.mark.parametrize("profile", [
    "opencode_quick_doctrine", "claude_quick_worker", "agy_quick_worker",
])
def test_quick_prompt_does_not_infer_project_or_loading_from_cwd(profile):
    text = prompt_composer.compose(profile, strict=True)["text"]
    assert "Your working directory does not select your project." in text
    assert "folder that exists only to hold these instructions" not in text
    assert "Never write files here." not in text
    assert "repository your prompt names" in text or "project path your prompt names" in text


def test_shared_quick_doctrine_uses_numeric_completion_wake():
    text = (Path(__file__).parent.parent / "agents/prompts/quick_worker_doctrine.md").read_text(
        encoding="utf-8"
    )
    assert "wake='covered:‹helper input number›'" in text
    assert "wake='covered:M-" not in text
    assert "external assignment inputs or idempotent checks" in text
    assert "card --waiting --covers M-‹your input›" in text


def test_quick_helper_role_rule_does_not_depend_on_a_launch_refusal():
    text = (Path(__file__).parent.parent / "agents/prompts/quick_worker_doctrine.md").read_text(
        encoding="utf-8"
    )
    identity = next(line for line in text.splitlines() if line.startswith("**Which one are you?**"))
    assert "the script refuses anyway" not in identity
    assert "**you never start helpers**" in identity
    assert "this role rule does not depend on a launch refusal" in identity


@pytest.mark.parametrize("profile", [
    "opencode_quick_doctrine", "claude_quick_worker", "agy_quick_worker",
])
def test_composed_quick_profiles_keep_the_helper_rule_without_a_refusal_promise(profile):
    text = prompt_composer.compose(profile, strict=True)["text"]
    assert "the script refuses anyway" not in text
    assert "**you never start helpers**" in text
    assert "this role rule does not depend on a launch refusal" in text
