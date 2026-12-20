"""Pure publication metadata; real execution and fencing live in the Boom owner tests."""
from __future__ import annotations

import oc_view_cache as C
import oc_view_run as R

PROGRAM = "12345678-1234-1234-1234-123456789abc"
CONFIG = {"model": "claude-opus-5-5", "effort": "high", "policy": C.POLICY}


def account(at=9000, text="FOR: Useful.\n\nTHE STORY SO FAR: Built the first part.\n\nSTATUS: Checking."):
    return {"status": "ready", "text": text, "at": at, "model": CONFIG["model"], "effort": "high", "seconds": 1.0,
            "usage": {"input_tokens": 100, "output_tokens": 20}, "error": None}


def test_a_prompt_authors_answer_stays_the_authors_only_while_every_ask_was():
    run = {"runId": "r", "program": PROGRAM, "kind": "full", "hint": "Q", "mode": "tools",
           "configuration": CONFIG, "promptAuthor": True}
    assert R._entry_after(run, account(), {})["promptAuthor"] is True
    assert R._entry_after({**run, "promptAuthor": False}, account(), {})["promptAuthor"] is False
