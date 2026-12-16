"""Unit 3 3c (U3-P11, U3-P14) tests: FIFO-only launch refusing SetupError by name, channels.attach not known != gone."""
from __future__ import annotations

import asyncio
import errno
import os
from pathlib import Path
import sys
import types
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from claude_headless import channels, host as host_mod
from engine import identity
from engine.state import schema as state_schema
from engine.store import Store as EngineStore


def _bind_f1_x1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str = "_test_u3_chan_f1") -> None:
    mod = types.ModuleType(name)
    mod.make_f1 = lambda ctx: {"X1": lambda tx, **kw: None}
    monkeypatch.setitem(sys.modules, name, mod)
    cfg = tmp_path / f"{name}.toml"
    cfg.write_text(
        'message_key_families = []\n\n'
        f'[[extension_fillers]]\npiece = "F1"\nfactory = "{name}:make_f1"\ninterfaces = ["X1"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)


def _open_engine(tmp_path: Path) -> EngineStore:
    store = EngineStore.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    return store


def test_fifo_only_setup_error_refuses_by_name_no_pipe_lane(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_fifo_only")
    assert not hasattr(channels, "spawn_pipes")
    assert not hasattr(channels, "stream_end")

    eng = _open_engine(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ)},
    )

    def fail_mkfifo(path, mode=0o600):
        raise OSError(errno.EACCES, "mkfifo denied")

    monkeypatch.setattr(channels.os, "mkfifo", fail_mkfifo)

    async def scenario():
        uid = str(uuid.uuid4())
        with pytest.raises(channels.SetupError):
            await h.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="",
                auto_initialize=False,
            )
        # No fallback process started; failed start closed its sessions row cleanly.
        assert uid not in h.sessions
        row = eng.read("SELECT pid, close_requested_at FROM sessions WHERE id = ?", (f"cc-{uid}",))[0]
        assert row["pid"] is None
        assert row["close_requested_at"] is not None

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_channels_attach_not_known_never_gone(tmp_path):
    run_dir = tmp_path / "gen"
    run_dir.mkdir()
    os.mkfifo(run_dir / "stdin.fifo", 0o600)
    (run_dir / "stdout.bin").write_bytes(b"")
    (run_dir / "stderr.bin").write_bytes(b"")

    # Unreadable boot_id makes I-9 read_process answer 'not known'.
    missing_boot = tmp_path / "missing_boot_id"
    proof = {"pid": 12345, "pid_start": 6789, "boot_id": "boot-1"}

    # channels.attach MUST raise ProcessNotKnownError and NEVER collapse 'not known' into 'gone'!
    with pytest.raises(channels.ProcessNotKnownError):
        channels.attach(
            12345,
            run_dir=run_dir,
            proof=proof,
            stdout_offset=0,
            stderr_offset=0,
            proc=tmp_path / "proc",
            boot_id_path=missing_boot,
        )
