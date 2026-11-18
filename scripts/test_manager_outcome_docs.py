"""Manager outcome wording and Help data, offline; no browser, service or model call."""
from pathlib import Path
import shutil
import subprocess

import pytest

from claude_headless import manager


ROOT = Path(__file__).resolve().parents[1]


def test_both_manager_agents_and_native_prompt_teach_outcomes_not_failure_notices():
    texts = [(ROOT / "agents/agent" / name).read_text(encoding="utf-8")
             for name in ("manager.md", "manager-gpt.md")]
    texts.append(manager.compose_manager_prompt()["text"])
    for text in texts:
        assert "Normal background outcomes" in text
        assert "Report the outcome in one plain line" in text
        assert "still running is not done" in text
        assert "Conductors' and workers' numeric wait loops are unchanged" in text
    assert "STEERED, WAITING or ASK DAN exit-4 ring" not in manager.NATIVE_RUNTIME
    assert "reported STEERED, WAITING or ASK DAN route ends cleanly" in manager.NATIVE_RUNTIME


def test_help_data_parses_and_its_code_clauses_distinguish_manager_notifications():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is unavailable for the Help data syntax check.")
    path = ROOT / "transcription-pane/static/help-content.js"
    checked = subprocess.run([node, "--check", str(path)], capture_output=True, text=True, timeout=15)
    assert checked.returncode == 0, checked.stderr
    text = path.read_text(encoding="utf-8")
    assert "A reported STEERED, ASK DAN or far-off WAITING route ends cleanly" in text
    assert "Manager text exits 0, other callers and JSON retain 2" in text
    assert "Other callers and internal waits retain 2 running and 9 handed over" in text
    assert "normal outcome, not a failure" not in text
    assert "the call rings with exit 4, because nothing was launched" not in text
