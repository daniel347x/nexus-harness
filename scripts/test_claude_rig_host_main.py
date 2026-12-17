"""Unit 3 U3-P18 offline isolation tests for scripts/claude_rig/host_main.py (WO-2 / [ap:LBTLN7]/F2).

Proves that `host_main.isolate()` sets `OC_ENGINE_DIR` strictly under `scratch`, that `host_main.main()` opens and
passes an explicit scratch `engine_store` inside `scratch / 'engine' / 'engine.sqlite3'` (never calling `Host(...)`
with both `engine_store=None` and `engine_path=None`), that live paths (`LIVE_ROOT`, `$XDG_STATE_HOME/opencode-companion`,
`~/.local/state/opencode-companion`, and `engine.store.default_path().parent`) are refused loudly before creating
directories or constructing `Host`, and that Dan's live production store is never opened, read, migrated, or created.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent
RIG_DIR = SCRIPTS / "claude_rig"
for _p in (str(SCRIPTS), str(RIG_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import claude_headless.host as host_mod  # noqa: E402
from claude_rig import host_main  # noqa: E402
import engine.store as engine_store_mod  # noqa: E402


def _save_globals_for_isolate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Restore module attributes mutated by host_main.isolate() after each test."""
    import oc_backend
    import oc_client
    import oc_inbox_agent
    import transport_routes
    import workflowy_endpoint

    monkeypatch.setattr(transport_routes, "opencode_base", transport_routes.opencode_base)
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", workflowy_endpoint.DEFAULT_OPENCODE_CONFIG)
    monkeypatch.setattr(oc_client, "oc_prompt", oc_client.oc_prompt)
    monkeypatch.setattr(oc_inbox_agent, "STATE_DIR", getattr(oc_inbox_agent, "STATE_DIR", None), raising=False)
    monkeypatch.setattr(oc_backend, "_quota_usage", getattr(oc_backend, "_quota_usage", None), raising=False)


def test_isolate_sets_and_creates_scratch_oc_engine_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """isolate() sets OC_ENGINE_DIR under scratch, creates scratch/engine, and never touches live state dirs."""
    _save_globals_for_isolate(monkeypatch)
    fake_xdg = tmp_path / "live-xdg-state"
    monkeypatch.setenv("XDG_STATE_HOME", str(fake_xdg))
    monkeypatch.delenv("OC_ENGINE_DIR", raising=False)
    monkeypatch.setenv("OC_DOORBELL_DIR", str(tmp_path / "other-doorbells"))

    scratch = tmp_path / "rig-scratch"
    scratch.mkdir()
    socket_path = scratch / "h.sock"

    host_main.isolate(scratch, socket_path, SCRIPTS)

    expected_engine_dir = (scratch / "engine").resolve()
    assert expected_engine_dir.is_dir()
    assert os.environ["OC_ENGINE_DIR"] == str(expected_engine_dir)
    assert not fake_xdg.exists()


def test_isolate_refuses_live_root_xdg_and_default_engine_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """isolate() refuses LIVE_ROOT, $XDG_STATE_HOME/opencode-companion, ~/.local/state/opencode-companion, and default_path()."""
    _save_globals_for_isolate(monkeypatch)
    monkeypatch.delenv("OC_ENGINE_DIR", raising=False)

    # 1. LIVE_ROOT collision
    fake_live_root = tmp_path / "fake-live-host"
    monkeypatch.setattr(host_main, "LIVE_ROOT", fake_live_root)
    with pytest.raises(RuntimeError, match="refused"):
        host_main.isolate(fake_live_root, tmp_path / "h.sock", SCRIPTS)
    assert not (fake_live_root / "engine").exists()
    assert "OC_ENGINE_DIR" not in os.environ

    # 2. $XDG_STATE_HOME/opencode-companion collision
    fake_xdg = tmp_path / "fake-xdg"
    monkeypatch.setenv("XDG_STATE_HOME", str(fake_xdg))
    xdg_companion = fake_xdg / "opencode-companion"
    with pytest.raises(RuntimeError, match="refused"):
        host_main.isolate(xdg_companion, tmp_path / "h.sock", SCRIPTS)
    assert not (xdg_companion / "engine").exists()
    assert "OC_ENGINE_DIR" not in os.environ

    # 3. engine.store.default_path().parent collision
    fake_default_parent = tmp_path / "fake-default-live" / "engine"
    monkeypatch.setattr(engine_store_mod, "default_path", lambda: fake_default_parent / "engine.sqlite3")
    with pytest.raises(RuntimeError, match="refused"):
        host_main.isolate(fake_default_parent.parent, tmp_path / "h.sock", SCRIPTS)
    assert not fake_default_parent.exists()
    assert "OC_ENGINE_DIR" not in os.environ

    # 4. Real account ~/.local/state/opencode-companion refused before mkdir/env mutation
    real_live_parent = Path.home() / ".local" / "state" / "opencode-companion"
    with pytest.raises(RuntimeError, match="refused"):
        host_main.isolate(real_live_parent, tmp_path / "h.sock", SCRIPTS)
    assert "OC_ENGINE_DIR" not in os.environ


def test_main_opens_scratch_engine_store_for_real_host_and_never_touches_live_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """main() passes an explicit scratch engine_store into real Host(...) and never calls Store.open() on live default."""
    _save_globals_for_isolate(monkeypatch)
    fake_xdg = tmp_path / "sentinel-live-xdg"
    monkeypatch.setenv("XDG_STATE_HOME", str(fake_xdg))
    monkeypatch.delenv("OC_ENGINE_DIR", raising=False)

    scratch = tmp_path / "rig-run"
    root = scratch / "state"
    reports = scratch / "reports"
    reports.mkdir(parents=True)
    socket_path = scratch / "h.sock"
    expected_engine_path = (scratch / "engine" / "engine.sqlite3").resolve()

    open_calls: list[tuple[Any, bool]] = []
    real_open = engine_store_mod.Store.open

    def spy_open(cls, path=None, *, create=False):
        open_calls.append((path, create))
        assert path is not None, "host_main must never open EngineStore with default live path=None"
        return real_open(path, create=create)

    monkeypatch.setattr(engine_store_mod.Store, "open", classmethod(spy_open))

    host_invocations: list[dict[str, Any]] = []
    real_host_cls = host_mod.Host

    class SpyHost(real_host_cls):
        def __init__(self, *args, **kwargs):
            host_invocations.append({"args": args, "kwargs": dict(kwargs)})
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(host_mod, "Host", SpyHost)

    def stop_before_serving(coro):
        coro.close()

    monkeypatch.setattr(asyncio, "run", stop_before_serving)

    host_main.main(
        [
            "--state-root", str(root),
            "--socket-path", str(socket_path),
            "--reports", str(reports),
            "--host-scripts", str(SCRIPTS),
        ]
    )

    assert len(host_invocations) == 1
    kwargs = host_invocations[0]["kwargs"]
    passed_store = kwargs.get("engine_store")
    passed_path = kwargs.get("engine_path")
    assert passed_store is not None or passed_path is not None
    assert passed_store is not None
    assert passed_store.path == expected_engine_path
    assert expected_engine_path.is_file()
    assert os.environ["OC_ENGINE_DIR"] == str(expected_engine_path.parent)
    assert open_calls == [(expected_engine_path, True)]
    assert not fake_xdg.exists()

    # Verify the scratch store was initialized with Destination 2 tables (e.g., sessions) and closed cleanly.
    verify_store = engine_store_mod.Store.open(expected_engine_path, create=False)
    try:
        rows = verify_store.read("SELECT id FROM sessions")
        assert rows == []
    finally:
        verify_store.close()


def test_main_refuses_live_engine_paths_before_opening_store_or_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """main() refuses live state/engine paths before calling EngineStore.open() or Host(...)."""
    _save_globals_for_isolate(monkeypatch)
    monkeypatch.delenv("OC_ENGINE_DIR", raising=False)

    def forbidden_open(*args, **kwargs):
        raise AssertionError(f"EngineStore.open must not be called on refused live path: {args} {kwargs}")

    def forbidden_host(*args, **kwargs):
        raise AssertionError(f"Host must not be constructed on refused live path: {args} {kwargs}")

    monkeypatch.setattr(engine_store_mod.Store, "open", classmethod(forbidden_open))
    monkeypatch.setattr(host_mod, "Host", forbidden_host)

    reports = tmp_path / "reports"
    reports.mkdir()
    sock = tmp_path / "h.sock"

    # 1. State root directly under $XDG_STATE_HOME/opencode-companion -> engine_path touches live XDG engine dir
    fake_xdg = tmp_path / "xdg-live"
    monkeypatch.setenv("XDG_STATE_HOME", str(fake_xdg))
    xdg_state_root = fake_xdg / "opencode-companion" / "other-state"
    with pytest.raises(SystemExit, match="refused"):
        host_main.main(
            [
                "--state-root", str(xdg_state_root),
                "--socket-path", str(sock),
                "--reports", str(reports),
                "--host-scripts", str(SCRIPTS),
            ]
        )
    assert not fake_xdg.exists()

    # 2. root.parent/engine matches engine.store.default_path().parent
    fake_default_root = tmp_path / "default-live"
    monkeypatch.setattr(
        engine_store_mod,
        "default_path",
        lambda: fake_default_root / "engine" / "engine.sqlite3",
    )
    with pytest.raises(SystemExit, match="refused"):
        host_main.main(
            [
                "--state-root", str(fake_default_root / "state"),
                "--socket-path", str(sock),
                "--reports", str(reports),
                "--host-scripts", str(SCRIPTS),
            ]
        )
    assert not fake_default_root.exists()

    # 3. State root under ~/.local/state/opencode-companion/other-state -> touches live account engine dir
    account_live_sibling = Path.home() / ".local" / "state" / "opencode-companion" / "other-rig-state"
    with pytest.raises(SystemExit, match="refused"):
        host_main.main(
            [
                "--state-root", str(account_live_sibling),
                "--socket-path", str(sock),
                "--reports", str(reports),
                "--host-scripts", str(SCRIPTS),
            ]
        )
