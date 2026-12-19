"""Source and pure-composition checks for self-fork start outcomes."""
from pathlib import Path

import prompt_composer


ROOT = Path(__file__).resolve().parents[1]


def test_claude_manager_reconciles_actual_start_effects_instead_of_a_blanket_certificate():
    text = " ".join((ROOT / "agents/prompts/overlays/claude_manager_runtime.md").read_text(
        encoding="utf-8",
    ).split())
    assert "Refused with `Nothing started`" not in text
    for required in (
        "Start outcomes", "actual caller role", "configured", "fork_context_limit",
        "--override-context", "native creation", "post-create",
        "not a universal `Nothing started` certificate", "actual child and input",
        "generated self-fork keys", "not an idempotent replay",
    ):
        assert required in text


def test_fresh_claude_manager_keeps_start_receipts_distinct_from_completion():
    text = prompt_composer.compose("claude_manager", strict=True)["text"]
    assert "not a universal `Nothing started` certificate" in text
    assert "not an idempotent replay" in text
    assert "actual child and input" in text
    assert "receipt_ap names an actual existing reporting page" in text
    assert "omitting `--close` so warm follow-ups stay open" in text
