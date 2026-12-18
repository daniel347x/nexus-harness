"""Current parser contracts for the repaired operator-guide sections."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "docs" / "REFERENCE.md"


def _section(heading: str) -> str:
    text = REFERENCE.read_text(encoding="utf-8")
    return text.split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]


def test_reading_seat_examples_separate_assignment_from_generation_resume():
    text = _section("Read once, independent seat jobs")
    for obsolete in ("--pre-pass", "--extend", "--line", "sol-fast",
                     "resume RETURNED_BASE_ID --socket"):
        assert obsolete not in text
    assert "--agent AGENT --lead" in text
    assert "oc.sh steer --sid BASE_ID --writes --file F" in text
    assert "does not reassign the recorded socket" in text
    assert "no pre-pass-specific extension" in text


def test_seat_follow_up_reference_uses_real_room_and_input_contract():
    text = _section("Seat bases, follow-ups and live model preflight")
    for obsolete in ("--check-only", 'resume SID --socket', "fork a fresh seat past"):
        assert obsolete not in text
    assert "NO input" in text
    assert "OpenCode has no generation resume" in text
    assert "oc.sh room session SID --json" in text
    assert "not known" in text


def test_manager_fork_reference_names_conditional_boundary_and_title():
    text = _section("Manager forks")
    assert "OpenCode self-forks require" in text
    assert "`oc_self_fork`" in text
    assert "--before MESSAGE_ID" in text
    assert "--fork-self --title 'Short title'" in text
