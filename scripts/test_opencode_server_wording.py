"""Check emitted restart teaching without executing a service operation."""

import ast
from pathlib import Path


SOURCE = Path(__file__).with_name("opencode_server.py")
SOURCE_TEXT = SOURCE.read_text(encoding="utf-8")
TREE = ast.parse(SOURCE_TEXT)
HELP = ast.get_docstring(TREE)
FUNCTIONS = {
    node.name: ast.get_source_segment(SOURCE_TEXT, node)
    for node in TREE.body
    if isinstance(node, ast.FunctionDef)
}


def test_restart_help_describes_directory_plugins_and_legacy_removal():
    assert "copy-only, never deletes an installed file" not in HELP
    assert "removes legacy copied companion plugins" in HELP
    assert "preserves foreign plugins" in HELP


def test_restart_help_keeps_move_aside_effects_after_a_later_refusal():
    assert "and in that case nothing is moved" not in HELP
    assert "before the final candidate judgment" in HELP
    assert "later refusal does not undo an earlier move" in HELP


def test_restart_help_distinguishes_maintenance_stop_and_direct_admission():
    assert "otherwise `opencode service restart` runs" not in HELP
    assert "offline maintenance can select the verified stop" in HELP
    assert "no running-Manager or all-session-idle admission check" in HELP
    assert "separate stop-gated request" in HELP


def test_restart_help_distinguishes_tcp_warning_from_post_start_mcp_outcome():
    assert 'and ends "READY WITHOUT WORKFLOWY MCP"' not in HELP
    for current in (
        "initial remote-daemon check was unreachable",
        "degraded",
        "exit 0",
        "other disconnected cases raise",
    ):
        assert current in HELP


def test_warm_status_does_not_claim_automatic_native_turn_recovery():
    body = FUNCTIONS["replace_service"]
    assert "interrupted turns resume automatically at boot" not in body
    assert "native turn recovery is not verified by this wrapper" in body


def test_activate_status_separates_installation_from_native_instruction_loading():
    body = FUNCTIONS["_run_service_operation"]
    assert "Installation does not attest effective native instruction loading" in body
    assert "actual Location, loaded agent and admitted instruction state" in body
    assert "agent updates reach running sessions at their next turn" not in body
    assert "existing sessions keep instructions they already read" not in body


def test_degraded_mcp_remedy_names_location_state_not_another_process_restart():
    body = FUNCTIONS["_run_service_operation"]
    assert "affected Location" in body
    assert "reconnect if it remains disconnected" in body
    assert "then restart OpenCode again" not in body


def test_pre_start_handoff_status_names_preparation_not_shell_continuity():
    body = FUNCTIONS["replace_service"]
    assert "they keep running" not in body
    assert "In-flight shells are cancelled" not in body
    assert "PTY handoff prepared" in body
    assert "job visibility is checked after startup" in body
    assert "Shell continuity was not established" in body


def test_handoff_report_names_job_visibility_not_takeover_or_foreground_proof():
    body = FUNCTIONS["report_handoff"]
    assert "took over all" not in body
    assert "foreground shell calls are handed over too" not in body
    assert "lists all" in body
    assert "visibility, not completion or continuity proof" in body
    assert "foreground shell-call continuity is not measured here" in body


def test_reference_warm_restart_sentence_does_not_guarantee_running_workers():
    reference = (SOURCE.parents[1] / "docs" / "REFERENCE.md").read_text(
        encoding="utf-8"
    )
    text = reference.split("ceiling proof. Install agents/config", 1)[1].split(
        "The shared GPT-6.2 launch guard", 1
    )[0]
    assert "a warm restart keeps workers running" not in text
    assert "replaces the OpenCode process" in text
    assert "not proof of native-turn or background-work continuity" in text
