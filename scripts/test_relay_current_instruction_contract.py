"""Source-data checks for the relay guide's current stage and root teaching."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _text(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_relay_opening_describes_explicit_stage_steps():
    opening = _text("docs/relay.md").split("## Commands", 1)[0]
    assert "explicit Conductor stage steps" in opening
    assert "`start` arms" in opening
    assert "autonomous whole-series progression remains required" in opening
    source = _text("scripts/oc_relay.py")
    assert "def step_series(" in source
    assert "returns for explicit Conductor" in source


def test_relay_root_teaching_uses_the_session_chain_adapter():
    guide = _text("docs/relay.md")
    roots = guide.split("The `relay-leg-guard` plugin", 1)[1].split(
        "## Forms and evidence", 1
    )[0]
    assert "nearest-first `parentID` chain" in roots
    assert "room relay roots --chain" in roots
    assert "`own_sessions_json` included" not in roots
    adapter = _text("scripts/oc_room.py")
    assert "chain_ans = room.session_chain(chain)" in adapter
    assert 'row.get("role") != "relay-leg"' in adapter
    assert "roots_ans = room.relay_roots(leg_id)" in adapter


def test_relay_resume_and_prescreen_do_not_teach_a_daemon_owner():
    guide = _text("docs/relay.md")
    resume = guide.split("The working resume", 1)[1].split(
        "With no usable step-up seat", 1
    )[0]
    assert "the next explicit step retries its start" in resume
    assert "the owner retries its start" not in resume
    standalone = guide.split("The standalone command reads", 1)[1].split(
        "The owner fills only", 1
    )[0]
    assert "including beside a live owner" not in standalone
    source = _text("scripts/oc_relay.py")
    assert "commit_resume(run, args, admitted" in source
    assert "Relay resumed:" in source


def test_relay_report_verdict_list_includes_no_go():
    guide = _text("docs/relay.md")
    report = guide.split("**Series report:**", 1)[1].split(
        "## Writes and lifetime", 1
    )[0]
    assert "`GO`, `AMEND`, `NO-GO`" in report
    assert "`deferred`" in report
    assert "`running`" in report
    assert "`none`" in report
    schema = ast.parse(_text("scripts/engine/relay/schema.py"))
    verdicts = next(
        node.value
        for node in schema.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "VERDICTS"
    )
    assert ast.literal_eval(verdicts) == ("GO", "AMEND", "NO-GO")


def test_boom_summary_display_names_readiness_hints_not_socket_waits():
    source = _text("scripts/oc_view_summary.py")
    tree = ast.parse(source)
    display = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "summary_lines"
    )
    teaching = ast.get_docstring(display)
    assert "socket wait" not in teaching
    assert "readiness hints" in teaching
    assert "Rerun the same view to check readiness (or use --wait)" in source


def test_relay_prescreen_distinguishes_retained_process_rows_from_fresh_scans():
    guide = _text("docs/relay.md")
    prescreen = guide.split("- **Pre-screen:**", 1)[1].split(
        "```yaml", 1
    )[0]
    assert "Process and effort rows project retained evaluation evidence" in prescreen
    assert "not a fresh process scan" in prescreen
    assert "Complete timing, attribution and observation coverage remains required" in prescreen
    source = _text("scripts/oc_relay.py")
    assert 'context.ledger = Evidence("n/a", detail="Legacy session telemetry is retired")' in source


def test_boom_summary_display_does_not_label_every_writer_as_max():
    source = _text("scripts/oc_view_summary.py")
    tree = ast.parse(source)
    display = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "summary_lines"
    )
    assert " on Max" not in ast.get_source_segment(source, display)
    assert '"sealed_opencode"' in source
