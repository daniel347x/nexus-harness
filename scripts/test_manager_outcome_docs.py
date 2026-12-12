"""Manager outcome wording and Help data, offline; no browser, service or model call."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_catalog  # noqa: E402

from claude_headless import manager


ROOT = Path(__file__).resolve().parents[1]


def _rendered_body(name):
    """The body OpenCode receives for one catalog-rendered agent, without its managed frontmatter."""
    text = agent_catalog.render_opencode_agent_md(name).decode("utf-8")
    return text.split("\n---\n", 1)[1]


def test_both_manager_agents_and_native_prompt_teach_outcomes_not_failure_notices():
    texts = [_rendered_body(name) for name in ("manager", "manager-gpt")]
    texts.append(manager.compose_manager_prompt()["text"])
    for text in texts:
        assert "Normal background outcomes" in text
        assert "Report the outcome in one plain line" in text
        assert "still running is not done" in text
        assert "Conductors' and workers' numeric wait loops are unchanged" in text
    runtime = (ROOT / "agents/prompts/overlays/claude_manager_runtime.md").read_text(encoding="utf-8")
    assert "STEERED, WAITING or ASK DAN exit-4 ring" not in runtime
    assert "reported STEERED, WAITING or ASK DAN route ends cleanly" in runtime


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


def test_cli_help_explains_clean_manager_outcomes_without_changing_other_consumers(capsys):
    import oc_claude
    import oc_seat
    import oc_view
    import oc_view_find

    assert "Managers exit 0 for stopped, still running or handed over" in oc_seat.__doc__
    assert "At a proven Manager CLI boundary, running and handed over instead exit 0" in oc_claude.__doc__
    assert "exit 0 for a proven Manager, 2 for other callers" in oc_view_find.__doc__
    with pytest.raises(SystemExit) as raised:
        oc_view.main(["--help"])
    assert raised.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "pending: 0 Manager, 2 others/JSON" in text
    assert "pending: 0 Manager, 2 others" in text
    ref = (ROOT / "docs/REFERENCE.md").read_text(encoding="utf-8")
    assert "exits 2 (0 for proven Manager text)" in ref
    assert "exit 0 for a proven Manager and 2 for other callers" in ref
