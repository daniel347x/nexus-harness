"""Source-only checks for ordinary Manager quick-seat completion instructions."""

from pathlib import Path


SOURCE = (
    Path(__file__).resolve().parents[1] / "docs" / "claude-headless-manager.md"
).read_text(encoding="utf-8")
QUICK = " ".join(
    SOURCE.split("**Top-level quick workers and helpers", 1)[1]
    .split("**A job that rests on this conversation:", 1)[0]
    .split()
)


def test_manager_quick_collection_reuses_the_dispatcher_completion_ring():
    assert "the dispatcher already arms the canonical" in QUICK
    assert "`covered:<n>`" in QUICK
    assert "held seat, or its raw session id when unseated" in QUICK
    assert "rather than adding a duplicate or a custom-key ring" in QUICK
    assert "After starting a seat, arm a Mail ring" not in QUICK


def test_manager_quick_no_wait_does_not_mean_assignment_completion():
    assert "`--no-wait` returns after the commit" in QUICK
    assert "first-input delivery, not task completion" in QUICK
    assert "Read the actual Result and covering stop" in QUICK
    assert "`oc.sh room` / `oc.sh seat info <SID>`" in QUICK


def test_manager_quick_existing_key_does_not_claim_another_start_or_ring():
    assert "An existing assignment key returns its recorded input" in QUICK
    assert "without another native start or a new ring" in QUICK
