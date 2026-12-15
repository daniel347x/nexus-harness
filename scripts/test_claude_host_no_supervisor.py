"""Unit 3 3k (K3) test: scripts/claude_headless/supervision.py deleted whole; zero synthetic recovery injection."""
from __future__ import annotations

import importlib
from pathlib import Path
import sys

import pytest

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))


def test_no_recovery_injection() -> None:
    sup_path = _SCRIPTS / "claude_headless" / "supervision.py"
    assert not sup_path.exists(), f"{sup_path} must be deleted whole"
    sys.modules.pop("claude_headless.supervision", None)
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("claude_headless.supervision")

    forbidden = (
        "RECOVERY_TEXT",
        "LOSS_RECOVERY_TEXT",
        "consider_recovery",
        "recover:",
    )
    targets = sorted((_SCRIPTS / "claude_headless").glob("*.py")) + [_SCRIPTS / "oc_session_recover.py"]
    assert targets
    for path in targets:
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{path.name} must not reference {token!r}"
