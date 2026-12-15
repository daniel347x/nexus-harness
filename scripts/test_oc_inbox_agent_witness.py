"""Targeted CQ-H3 tests for `oc_inbox_agent._witness` and `_process_alive` on I-9 (`engine.state.process`).

Note: top-level `import oc_inbox_agent` still hits pre-existing `oc_inbox_agent.py:117` (`engine.seats.batch`,
pending checkpoint `4d`'s full rebuild of `oc_inbox_agent.py`). Per `[ap:VT71R3]` item 1, we NEVER fake any
repository module in `sys.modules`; instead we compile the exact real `_witness` and `_process_alive` function
definitions directly from `scripts/oc_inbox_agent.py` via `ast` and run them against the real `engine.state.process`.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
from typing import Any

import pytest

import engine.state.process as state_process

_INBOX_AGENT_PATH = Path(__file__).resolve().parent / "oc_inbox_agent.py"


def _load_real_functions() -> tuple[dict[str, Any], dict[str, ast.FunctionDef]]:
    source = _INBOX_AGENT_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(_INBOX_AGENT_PATH))
    defs: dict[str, ast.FunctionDef] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in ("_witness", "_process_alive"):
            defs[node.name] = node
    assert set(defs) == {"_witness", "_process_alive"}
    mini_mod = ast.Module(body=[defs["_witness"], defs["_process_alive"]], type_ignores=[])
    ast.fix_missing_locations(mini_mod)
    ns: dict[str, Any] = {}
    exec(compile(mini_mod, str(_INBOX_AGENT_PATH), "exec"), ns)
    return ns, defs


def test_witness_uses_i9_capture_witness_no_swallow(monkeypatch: pytest.MonkeyPatch) -> None:
    ns, defs = _load_real_functions()
    _witness = ns["_witness"]

    # AST contract: zero try/except swallow and zero claude_headless/proc_witness import.
    assert not any(isinstance(n, ast.Try) for n in ast.walk(defs["_witness"]))

    expected = {"pid": os.getpid(), "pid_start": 12345, "boot_id": "boot-cq-h3"}
    calls: list[int] = []

    def _fake_capture(pid: int) -> dict:
        calls.append(pid)
        return dict(expected)

    monkeypatch.setattr(state_process, "capture_witness", _fake_capture)
    assert _witness(os.getpid()) == expected
    assert calls == [os.getpid()]

    # Errors propagate loudly instead of being swallowed into None.
    def _boom(pid: int) -> dict:
        raise RuntimeError("proc_unreadable_boom")

    monkeypatch.setattr(state_process, "capture_witness", _boom)
    with pytest.raises(RuntimeError, match="proc_unreadable_boom"):
        _witness(os.getpid())


def test_witness_returns_none_for_gone_or_invalid_pid() -> None:
    ns, _defs = _load_real_functions()
    _witness = ns["_witness"]

    # Live current PID yields a full I-9 witness dict {pid, pid_start, boot_id}.
    live = _witness(os.getpid())
    assert isinstance(live, dict)
    assert live["pid"] == os.getpid()
    assert isinstance(live["pid_start"], int)
    assert isinstance(live["boot_id"], str) and live["boot_id"]

    # Invalid / impossible PIDs return None cleanly from I-9 capture_witness.
    assert _witness(0) is None
    assert _witness(-5) is None
    assert _witness(999_999_999) is None


def test_process_alive_uses_i9_read_process_no_swallow_or_bare_pid_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ns, defs = _load_real_functions()
    _process_alive = ns["_process_alive"]

    # AST contract: zero try/except swallow and zero proc_witness reference.
    assert not any(isinstance(n, ast.Try) for n in ast.walk(defs["_process_alive"]))
    for node in ast.walk(defs["_process_alive"]):
        if isinstance(node, ast.ImportFrom):
            assert node.module != "proc_witness"
        elif isinstance(node, ast.Import):
            assert all(alias.name != "proc_witness" for alias in node.names)

    # Empty / None entry -> False; bare pid without witness dict -> None (ZERO bare-PID fallback!).
    assert _process_alive(None) is False
    assert _process_alive({}) is False
    assert _process_alive({"pid": os.getpid()}) is None

    # Delegates strictly to engine.state.process.read_process (accepting pid_start and legacy start_ticks).
    seen: list[tuple] = []

    def _make_reader(result: str):
        def _reader(pid, pid_start, boot_id):
            seen.append((pid, pid_start, boot_id))
            return result

        return _reader

    monkeypatch.setattr(state_process, "read_process", _make_reader("alive"))
    assert _process_alive(
        {"pid": 55, "witness": {"pid": 55, "pid_start": 777, "boot_id": "b1"}}
    ) is True

    monkeypatch.setattr(state_process, "read_process", _make_reader("gone"))
    assert _process_alive(
        {"pid": 55, "witness": {"pid": 55, "start_ticks": 777, "boot_id": "b1"}}
    ) is False

    monkeypatch.setattr(state_process, "read_process", _make_reader("not known"))
    assert _process_alive(
        {"pid": 55, "witness": {"pid": 55, "pid_start": 777, "boot_id": "b1"}}
    ) is None

    assert seen == [(55, 777, "b1"), (55, 777, "b1"), (55, 777, "b1")]

    # Errors propagate loudly (zero except Exception swallow).
    def _boom(*_args, **_kwargs):
        raise OSError("unexpected_i9_failure")

    monkeypatch.setattr(state_process, "read_process", _boom)
    with pytest.raises(OSError, match="unexpected_i9_failure"):
        _process_alive({"pid": 55, "witness": {"pid": 55, "pid_start": 777, "boot_id": "b1"}})
