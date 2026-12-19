"""Source wording checks for the actual short fork input and separate report page."""
from pathlib import Path

import prompt_composer


def test_claude_manager_overlay_does_not_promise_an_automatic_reading_packet():
    text = (Path(__file__).parent.parent /
            "agents/prompts/overlays/claude_manager_runtime.md").read_text(encoding="utf-8")
    assert "The first input is the short title assignment" in text
    assert "its first message carries the" not in text
    assert "not an automatically collected fresh policy/health packet" in text


def test_claude_manager_overlay_does_not_print_an_invented_result_page():
    text = (Path(__file__).parent.parent /
            "agents/prompts/overlays/claude_manager_runtime.md").read_text(encoding="utf-8")
    report = text.split("**What comes back.**", 1)[1].split("- **Steering and asks:**", 1)[0]
    assert "and its result Anchor Point (`🍴 Result" not in report
    assert "receipt_ap names an actual existing reporting page" in report
    assert "not a page inferred from those printed ids" in report
    assert "omitting `--close` so warm follow-ups stay open" in report


def test_fresh_claude_manager_retains_the_delivery_and_reporting_distinction():
    text = prompt_composer.compose("claude_manager", strict=True)["text"]
    assert "The first input is the short title assignment" in text
    assert "receipt_ap names an actual existing reporting page" in text
    assert "oc.sh seat report" in text
    assert "oc.sh seat close" in text
