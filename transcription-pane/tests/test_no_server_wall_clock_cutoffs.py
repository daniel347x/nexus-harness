"""No wall-clock cutoff decides an App read, a transcript tail or a restart readback.

Three named sites, each tested where it lives: `claude_glance.tail` keeps the newest records whose
own serialized bytes fit `TAIL_LIMIT` (and `glance_messages` bounds the count), `claude_live` names
no deadline or observer budget at all, and `tools/pane_quiet.py` checks systemd once and then
performs exactly one live read — a failed read or a commit mismatch is a named error, never a retry
loop. The code checks below parse the module and read its identifiers, so a comment that mentions a
retired constant is neither proof nor a false failure.
"""
from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path
import sys
import types

import pytest

PANE = Path(__file__).resolve().parents[1]
ROOT = PANE.parent
for _path in (str(PANE), str(ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import claude_glance  # noqa: E402
import claude_records  # noqa: E402
import opencode_programs  # noqa: E402


def named_code(path):
    """Every identifier the module's own code names: names, attributes, def names, kwargs, route strings.

    Docstrings and comments are excluded, so a beacon that *describes* a retired constant never
    reads as the constant itself.
    """
    found = set()
    for node in ast.walk(ast.parse(Path(path).read_text())):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            found.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, ast.arg):
            found.add(node.arg)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("/"):
            found.add(node.value)
    return found


def test_claude_glance_tail_is_bounded_by_bytes_and_messages_only(tmp_path, monkeypatch):
    path = tmp_path / "transcript.jsonl"
    records = [{"i": index, "text": "x" * 100} for index in range(5)]
    lines = [json.dumps(record) + "\n" for record in records]
    path.write_text("".join(lines), encoding="utf-8")
    tail_two = len("".join(lines[-2:]).encode("utf-8"))
    monkeypatch.setattr(claude_glance, "TAIL_LIMIT", tail_two)
    kept, used, size, reached_start = claude_glance.tail(str(path))
    assert (size, reached_start) == (path.stat().st_size, False)
    assert kept == records[-2:], "the newest records inside the file-byte tail window are returned"
    assert used == tail_two and used <= claude_glance.TAIL_LIMIT
    with pytest.raises(claude_records.CopyUnavailableError):
        claude_glance.tail(str(tmp_path / "absent.jsonl"))

    candidates = [("assistant", float(index), f"message {index}") for index in range(9)][::-1]
    count = opencode_programs.GLANCE_MESSAGES
    shown = opencode_programs.glance_messages(candidates)
    assert len(shown) == count
    assert [message["text"] for message in shown] == [f"message {index}"
                                                      for index in range(9 - count, 9)], \
        "newest GLANCE_MESSAGES messages, oldest first"

    code = named_code(PANE / "claude_glance.py")
    assert not code & {"time", "monotonic", "perf_counter", "settimeout", "deadline", "READ_SECONDS",
                       "st_mtime", "scandir", "glob"}, "the tail is bounded by bytes and messages, never a clock"


def test_claude_live_has_no_deadline_or_observer_budget():
    code = named_code(PANE / "claude_live.py")
    banned = {"RECONNECT_OBSERVER_BUDGET", "HOST_GAP_PAUSE_SECONDS", "_through_gap", "settimeout",
              "deadline", "sleep", "st_mtime", "_host_generation_cutoff", "_successors",
              "_record_recency", "ClaudeHostObserver", "_host_context_readout", "_row_context"}
    assert not code & banned, sorted(code & banned)
    text = (PANE / "claude_live.py").read_text()
    assert "launch.json" not in text, "a launch file's mtime is never a generation fact"


def test_pane_quiet_wait_checks_systemd_then_reads_the_app_once(monkeypatch):
    module = pane_quiet_module()
    calls = systemctl(module, monkeypatch)
    reads = []
    monkeypatch.setattr(module, "_read", lambda: reads.append(1) or {"quiet": True, "busy": []})
    assert module.wait() == 0
    assert [call[0] for call in calls] == [["systemctl", "is-active", "oc-manager-app.service"]]
    assert "timeout" not in calls[0][1]
    assert len(reads) == 1


def test_pane_quiet_stopped_unit_is_quiet_without_an_http_read(monkeypatch):
    for state in ("inactive", "failed"):
        module = pane_quiet_module()
        systemctl(module, monkeypatch, active=state)

        def explode():
            raise AssertionError("a stopped unit is quiet without a read")

        monkeypatch.setattr(module, "_read", explode)
        assert module.wait() == 0


def test_pane_quiet_unknown_unit_state_is_a_named_error(monkeypatch):
    module = pane_quiet_module()
    systemctl(module, monkeypatch, active="", returncode=1)
    with pytest.raises(module.QuietReadError, match="pane_unit_state_not_known"):
        module.wait()


def test_pane_quiet_busy_press_is_named_and_refused(monkeypatch, capsys):
    module = pane_quiet_module()
    systemctl(module, monkeypatch)
    monkeypatch.setattr(module, "_read",
                        lambda: {"quiet": False, "busy": ["/api/send request in flight (1)"]})
    assert module.wait() == 1
    assert "/api/send request in flight (1)" in capsys.readouterr().err


def test_pane_quiet_ready_is_one_readback(monkeypatch):
    module = pane_quiet_module()
    reads = []
    replies = [{"companion_source": {"commit": "a" * 40}, "nexus_source": {"commit": "b" * 40}},
               {"companion_source": {"commit": "a" * 40}, "nexus_source": {"commit": "c" * 40}}]

    def read():
        reads.append(1)
        return replies[len(reads) - 1]

    monkeypatch.setattr(module, "_read", read)
    assert module.ready(expect_companion="a" * 40, expect_nexus="b" * 40) == 0
    assert len(reads) == 1
    with pytest.raises(module.QuietReadError, match="pane_source_mismatch: nexus_source"):
        module.ready(expect_companion="a" * 40, expect_nexus="b" * 40)
    assert len(reads) == 2, "one read per call: no retry loop"


def test_pane_quiet_failed_read_is_named_and_never_retried(monkeypatch):
    module = pane_quiet_module()
    reads = []

    def read():
        reads.append(1)
        raise module.QuietReadError("pane_quiet_read_failed: connection refused")

    monkeypatch.setattr(module, "_read", read)
    with pytest.raises(module.QuietReadError, match="pane_quiet_read_failed"):
        module.ready()
    assert len(reads) == 1
    with pytest.raises(module.QuietReadError, match="pane_quiet_read_failed"):
        module.ready()
    assert len(reads) == 2


def test_pane_quiet_main_reports_a_failed_read(monkeypatch, capsys):
    module = pane_quiet_module()
    systemctl(module, monkeypatch)

    def read():
        raise module.QuietReadError("pane_quiet_read_failed: connection refused")

    monkeypatch.setattr(module, "_read", read)
    assert module.main([]) == 1
    assert "pane_quiet_read_failed" in capsys.readouterr().err


def test_pane_quiet_has_no_wall_clock_option_or_retry():
    source = (PANE / "tools" / "pane_quiet.py").read_text()
    for token in ("--max", "quiet_once", "manager_busy", "time.sleep", "timeout=", "LEASE"):
        assert token not in source, token
    module = pane_quiet_module()
    with pytest.raises(SystemExit):
        module.main(["--max", "30"])


def pane_quiet_module():
    """The tool module, loaded fresh per test so no double outlives its test."""
    path = PANE / "tools" / "pane_quiet.py"
    spec = importlib.util.spec_from_file_location("pane_quiet_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def systemctl(module, monkeypatch, *, active="active", returncode=0):
    """Stand in for `systemctl is-active` and keep each call."""
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return types.SimpleNamespace(stdout=active + "\n", stderr="", returncode=returncode)

    monkeypatch.setattr(module, "subprocess", types.SimpleNamespace(run=run))
    return calls
