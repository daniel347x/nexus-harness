"""Source-data checks for host metrics teaching; no host or native operation is imported."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_metrics_teaching_names_the_current_connection_timer_not_reader_handoffs():
    text = (ROOT / "scripts/claude_headless/metrics.py").read_text(encoding="utf-8")
    assert "parsed request through reply writing" in text
    assert "Reader handoffs bypass the core verb timer" not in text
    assert "requests handed to the Reader never enter them" not in text
    assert "packet caller labels are not attested identities" in text


def test_metrics_reader_formatting_is_described_as_supplied_legacy_data():
    text = (ROOT / "scripts/claude_headless/metrics.py").read_text(encoding="utf-8")
    tree = ast.parse(text)
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    assert "supplied legacy" in ast.get_docstring(functions["render"])
    assert "supplied legacy" in ast.get_docstring(functions["render_reader"])
    assert "not evidence that the current host runs a Reader" in ast.get_docstring(functions["render_reader"])
    assert "if health.get('reader'):" in text


def test_host_client_oversize_hint_keeps_no_resend_without_a_raw_route():
    text = (ROOT / "scripts/claude_headless/client.py").read_text(encoding="utf-8")
    assert "IPC response lost: oversize response; never resend" in text
    assert "use raw slices" not in text


def test_host_wire_oversize_hint_does_not_teach_removed_raw_reads():
    text = (ROOT / "scripts/claude_headless/wire.py").read_text(encoding="utf-8")
    assert "'IPC response exceeds 64 MiB'" in text
    assert "use raw slice reads" not in text
