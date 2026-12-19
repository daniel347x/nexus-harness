"""Catalog-authority wording checks without launching a seat or reading live usage."""
from pathlib import Path

import pytest

import oc_backend
import prompt_composer


ROOT = Path(__file__).resolve().parents[1]


def test_quick_doctrine_names_the_catalog_model_source():
    text = (ROOT / "agents/prompts/quick_worker_doctrine.md").read_text(encoding="utf-8")
    line = next(line for line in text.splitlines() if line.startswith("**A subscription agent name"))
    assert "from its agent file" not in line
    for required in ("catalog entry", "config/agents.toml", "agent_catalog", "--model"):
        assert required in line


@pytest.mark.parametrize("profile", [
    "opencode_quick_doctrine", "claude_quick_worker", "agy_quick_worker",
])
def test_fresh_quick_profiles_keep_catalog_authority_without_rewriting_helper_policy(profile):
    text = prompt_composer.compose(profile, strict=True)["text"]
    assert "from its agent file" not in text
    assert "catalog entry" in text
    assert "config/agents.toml" in text
    assert "Known program closures still bind an explicit model" in text
    assert "CAST [ap:DDXU5A] owns the helper models and their order" in text


def test_missing_claude_model_hint_names_a_registered_catalog_entry():
    with pytest.raises(oc_backend.SeatError) as refused:
        oc_backend.claude_launch_choice()
    assert "catalog entry supplies a model" in str(refused.value)
    assert "whose file" not in str(refused.value)
    assert refused.value.exit_code == oc_backend.EXIT_ERROR
