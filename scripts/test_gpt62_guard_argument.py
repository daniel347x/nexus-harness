"""Locked U2-P18 test: gpt62_launch_guard has no environment bypass; allow_gpt62 argument only."""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest

import gpt62_launch_guard as guard


def test_no_environment_bypass(monkeypatch, capsys):
    src = Path(guard.__file__).read_text(encoding="utf-8")
    assert "OC_ALLOW_GPT62" not in src
    assert "environ" not in inspect.signature(guard.check_launch).parameters

    monkeypatch.setattr(guard, "WARNING_ONLY", False)
    monkeypatch.setenv("OC_ALLOW_GPT62", "1")

    # Setting OC_ALLOW_GPT62=1 in the environment MUST NOT bypass the refusal.
    with pytest.raises(SystemExit) as err:
        guard.check_launch("openai/gpt-6.2-sol#high", agent="quick-sol62-high")
    assert "OC_ALLOW_GPT62" not in str(err.value)
    assert "--allow-gpt62" in str(err.value)

    # Explicit allow_gpt62=True argument admits the replay launch cleanly.
    guard.check_launch("openai/gpt-6.2-sol#high", agent="quick-sol62-high", allow_gpt62=True)
    assert capsys.readouterr().out == ""
