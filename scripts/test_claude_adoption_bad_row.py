"""A host start survives one bad engine row: the row is reported uncertain and adoption goes on (C7 fix-forward)."""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from claude_headless import adoption, channels, host as host_mod, restart_record


class _EngineStore:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def read(self, _sql: str) -> list[dict[str, Any]]:
        return self.rows


class _StubNativeSession:
    def __init__(self, _host: Any, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.ready = False


def _row(session_id: str, model: Any, tmp_path: Path) -> dict[str, Any]:
    run_dir = tmp_path / session_id / "g000001"
    run_dir.mkdir(parents=True)
    return {
        "id": session_id,
        "engine": "claude",
        "generation": 1,
        "drained_generation": None,
        "pid": 4242,
        "pid_start": 99,
        "boot_id": "boot-test",
        "spool": str(run_dir / "stdout.bin"),
        "run_dir": str(run_dir),
        "read_offset": 0,
        "model": model,
    }


def _host(rows: list[dict[str, Any]]) -> Any:
    return SimpleNamespace(
        engine_store=_EngineStore(rows),
        store=None,
        start_operation=None,
        own_witness=None,
        warm={"adopted": [], "input_not_known": [], "ended": [], "uncertain": []},
        sessions={},
        adopted_starts=[],
    )


@pytest.fixture
def _alive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(restart_record, "adopted_drained_streams", lambda *a, **k: (False, frozenset()))
    monkeypatch.setattr(adoption, "read_process", lambda *a, **k: "alive")
    monkeypatch.setattr(channels, "attach", lambda *a, **k: SimpleNamespace(returncode=None))
    monkeypatch.setattr(host_mod, "NativeSession", _StubNativeSession)


def test_short_form_or_garbage_model_row_is_uncertain_and_good_rows_still_adopt(tmp_path: Path, _alive: None) -> None:
    rows = [
        _row("cc-aaaa", "claude-opus-5-5", tmp_path),  # short form: native_model_arg refuses it
        _row("cc-bbbb", "anthropic/claude-opus-5-5", tmp_path),
        _row("cc-cccc", "garbage model", tmp_path),
        _row("cc-dddd", None, tmp_path),
    ]
    host = _host(rows)
    warm = adoption.adopt_all(host)
    assert sorted(warm["uncertain"]) == ["cc-aaaa", "cc-cccc"]
    assert sorted(warm["input_not_known"]) == ["cc-bbbb", "cc-dddd"]
    assert warm["adopted"] == []
    assert host.sessions["bbbb"].kwargs["applied_model"] == "claude-opus-5-5"


def test_unexpected_error_in_one_row_never_stops_adoption(tmp_path: Path, _alive: None, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_row("cc-eeee", "anthropic/claude-opus-5-5", tmp_path), _row("cc-ffff", "anthropic/claude-opus-5-5", tmp_path)]
    real_takeover = adoption.takeover

    def takeover(host: Any, row: Any, **kwargs: Any) -> bool:
        if row["id"] == "cc-eeee":
            raise RuntimeError("boom")
        return real_takeover(host, row, **kwargs)

    monkeypatch.setattr(adoption, "takeover", takeover)
    host = _host(rows)
    warm = adoption.adopt_all(host)
    assert warm["uncertain"] == ["cc-eeee"]
    assert warm["input_not_known"] == ["cc-ffff"]
    assert warm["adopted"] == []
