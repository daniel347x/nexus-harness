"""Focused source and fresh-composition checks; no fork or report command runs."""
from pathlib import Path

import pytest

import prompt_composer


ROOT = Path(__file__).resolve().parents[1]


def test_manager_guide_names_typed_report_inputs_and_actual_existing_page():
    source = (ROOT / "docs/claude-headless-manager.md").read_text(encoding="utf-8")
    text = " ".join(source.split("**A job that rests on this conversation:", 1)[1].split(
        "An engage fork already at work", 1,
    )[0].split())
    for required in (
        "--report-json REPORT_JSON --human-file HUMAN_FILE", "--no-human",
        "actual existing", "receipt_ap", "manager_session_num", "manager_session_id",
        "fork_kind", "route_kind", "structured", "programs", "attested caller",
        "does not parse", "mirror failure", "authored", "automatic",
        "page creation", "remain required",
    ):
        assert required in text


@pytest.mark.parametrize("path", [
    "agents/prompts/manager.md",
    "agents/prompts/overlays/claude_manager_runtime.md",
    "agents/prompts/overlays/agy_manager_runtime.md",
])
def test_manager_report_teaching_has_real_inputs_and_separate_commit_effects(path):
    text = " ".join((ROOT / path).read_text(encoding="utf-8").split())
    for required in (
        "--report-json REPORT_JSON --human-file HUMAN_FILE", "--no-human",
        "receipt_ap", "manager_session_num", "manager_session_id", "fork_kind",
        "route_kind", "programs", "attested caller", "does not parse",
        "mirror failure", "Worker, Purpose, Records and Owed", "authored",
        "page creation", "remain required",
    ):
        assert required in text
    assert "omitting `--close` so warm follow-ups stay open" in text


@pytest.mark.parametrize("profile", [
    "opencode_manager", "opencode_manager_gpt", "claude_manager", "agy_manager",
])
def test_fresh_manager_profiles_keep_typed_report_and_authored_account_distinct(profile):
    text = prompt_composer.compose(profile, strict=True)["text"]
    for required in (
        "--report-json REPORT_JSON --human-file HUMAN_FILE", "receipt_ap",
        "attested caller", "mirror failure", "Worker, Purpose, Records and Owed",
        "page creation", "remain required",
    ):
        assert required in text


def test_neon_manager_names_short_assignment_without_claiming_packet_delivery():
    text = " ".join((ROOT / "agents/prompts/overlays/agy_manager_runtime.md").read_text(
        encoding="utf-8",
    ).split())
    assert "Manager self-fork: ‹title›" in text
    assert "not an automatically gathered fresh reading packet" in text
    assert "inherited history is not a fresh policy or health observation" in text
