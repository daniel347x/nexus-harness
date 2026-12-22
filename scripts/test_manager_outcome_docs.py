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
        assert "For workers, forks and timers, record `oc.sh ring` and end your turn rather than keeping a shell wait loop." in text
    runtime = (ROOT / "agents/prompts/overlays/claude_manager_runtime.md").read_text(encoding="utf-8")
    assert "STEERED, WAITING or ASK DAN exit-4 ring" not in runtime
    assert "oc.sh ring --on M-‹n›" in runtime
    assert "Refused with `Nothing started`" not in runtime
    assert "not a universal `Nothing started` certificate" in runtime
    assert "generated self-fork keys are not an idempotent replay" in " ".join(runtime.split())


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
    assert "normal outcome, not a failure" not in text
    assert "the call rings with exit 4, because nothing was launched" not in text


def test_cli_help_explains_clean_manager_outcomes_without_changing_other_consumers(capsys):
    import oc_view

    with pytest.raises(SystemExit) as raised:
        oc_view.main(["--help"])
    assert raised.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "Docs: docs/REFERENCE.md (The boom)." in text
    assert "--wait SECONDS wait for build completion" in text
    assert "--find QUESTION find programs" in text
    ref = (ROOT / "docs/REFERENCE.md").read_text(encoding="utf-8")
    assert (
        "On the NOW route, a nonnegative `--wait SECONDS` enables Room's event wait; it is not a deadline of that\n"
        "many seconds, and `--wait 0` also enables it. Selected pending runs are awaited until ready, failed or\n"
        "cancelled, then the view is read again. There is no automatic 30-second Manager foreground escape." in ref
        and "Text reports waited failure/cancellation with exit 4. Exit 2 can instead describe a partial observation or\n"
        "argument error; it is not a universal pending-answer receipt." in ref
    )
    assert "exit 0 for a proven Manager and 2 for other callers" in ref


@pytest.mark.parametrize(("path", "required", "removed"), [
    ("docs/nexus-data.md", ['room program-meta set "[ap:P]" --kind quick|full'], ["room declare-kind"]),
    ("docs/program-cards.md", [
        '--owed-item-file F --owed-owners OWNERS', '--owed none',
        'room card get "[ap:P]"', 'room reports list',
    ], ["--owed-none"]),
    ("docs/backup.md", ["--by-role ROLE --by-ref REF --reason-file F --apply PATH"], []),
    ("docs/delete-guard.md", ["--by-role ROLE --by-ref REF --reason-file F --apply PATH"], []),
    ("docs/memory.md", [
        "desk rule --run RUN --file F --deliver answer", "desk finish --run RUN",
        "desk run-close RUN --reason timed_out|superseded", "desk relay --items M-‹n› --key K",
        "desk ask-proxy --run RUN --round-file F",
    ], []),
    ("docs/claude-headless-manager.md", [
        'seat cancel "$ID" --note-file F', 'steer --sid ‹its id› --asks --file F',
    ], ["oc.sh seat fork-reads"]),
    ("docs/claude-headless-host.md", ["`install`, `disable`, `arm`, `release SESSION`"], []),
    ("docs/REFERENCE.md", [
        "--exclusions EXCLUSIONS --authority-file A", "`config/allocator-providers.json` `rows`",
        "The optional `--row` codebook code",
        'quick --ladder prose_writers --socket "[ap:‹report›]"',
        'launch "[ap:P]" --resume --model MODEL --variant LEVEL',
        "required when Room.program has no recorded `notes_ap`",
    ], ["allocator solve --file", "allocator pools [", "allocator check --allocation", "scripts/oc_stamp.py"]),
])
def test_repository_command_guides_name_current_inputs(path, required, removed):
    text = (ROOT / path).read_text(encoding="utf-8")
    for phrase in required:
        assert phrase in text
    for phrase in removed:
        assert phrase not in text
