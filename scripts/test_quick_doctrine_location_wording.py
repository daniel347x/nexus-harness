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
    assert "external/ask wakes or idempotent checks" in text
    assert "card --waiting --covers M-‹your input›" in text
