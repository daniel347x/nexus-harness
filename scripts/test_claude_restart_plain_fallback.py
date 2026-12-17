"""A warm restart whose new host dies at start falls back to one plain start, loudly (C7 fix-forward)."""
from __future__ import annotations

from pathlib import Path
import sys
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from claude_headless import restart


def _run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, warm_code: str, plain: Any) -> tuple[int, list[tuple[str, str]], list[str]]:
    calls: list[str] = []

    def fake_run_restart(kind: str, **_kw: Any) -> dict[str, Any]:
        calls.append(kind)
        raise restart.RestartError(f"{warm_code}: new host died", code=warm_code)

    def fake_start_host(**_kw: Any) -> dict[str, Any]:
        calls.append("start")
        if isinstance(plain, BaseException):
            raise plain
        return plain

    monkeypatch.setattr(restart, "run_restart", fake_run_restart)
    monkeypatch.setattr(restart, "start_host", fake_start_host)
    notes: list[tuple[str, str]] = []
    rc = restart.main(
        ["--state-root", str(tmp_path), "--socket-path", str(tmp_path / "h.sock")],
        notifier=lambda title, text: notes.append((title, text)),
        env={},
    )
    return rc, notes, calls


def test_new_host_died_at_start_runs_one_plain_start(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rc, notes, calls = _run(monkeypatch, tmp_path, warm_code="ready_pipe_eof", plain={"phase": "completed"})
    assert rc == restart.ERROR_EXIT
    assert calls == ["warm", "start"]
    assert notes[0][0] == "Claude host restart: FAILED, host restarted plain"
    assert "Plain start DONE" in notes[0][1]


def test_plain_start_failure_says_no_host_is_running(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rc, notes, calls = _run(
        monkeypatch, tmp_path, warm_code="spawn_failed",
        plain=restart.RestartError("ready_pipe_eof: again", code="ready_pipe_eof"),
    )
    assert rc == restart.ERROR_EXIT
    assert calls == ["warm", "start"]
    assert notes[0][0] == "Claude host restart: FAILED"
    assert "NO CLAUDE HOST IS RUNNING" in notes[0][1]


def test_other_errors_never_start_a_second_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rc, notes, calls = _run(monkeypatch, tmp_path, warm_code="ready_pipe_mismatch", plain={"phase": "completed"})
    assert rc == restart.ERROR_EXIT
    assert calls == ["warm"]
    assert "Plain start" not in notes[0][1]
