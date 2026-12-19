"""Check emitted restart teaching without executing a service operation."""

import ast
from pathlib import Path


SOURCE = Path(__file__).with_name("opencode_server.py")
HELP = ast.get_docstring(ast.parse(SOURCE.read_text(encoding="utf-8")))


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
