"""Unit 3 3b (U3-P11) test: Claude live-generation replacement stops & drains g without close_requested_at."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import types
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import _test_u3_host_fixture
from claude_headless import accounts, channels, host as host_mod
from engine.state import process as proc_mod, sessions as session_writers
from engine.store import Store as EngineStore


def _fake_auth_reader(_config_dir: str | None) -> dict:
    return {
        "loggedIn": True,
        "authMethod": "claude.ai",
        "apiProvider": "firstParty",
        "email": "test@example.test",
        "subscriptionType": "max",
    }


def _fake_bound_usage_reader(_config_dir: str | None, *, login_expires_at) -> dict:
    return {
        "ok": True,
        "auth_refused": False,
        "profile_ok": True,
        "usage_ok": True,
        "scope": "acct/org",
        "usage": {"five_hour": {"utilization": 10.0}, "seven_day": {"utilization": 20.0}},
    }


def _bind_f1_x1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str = "_test_u3_live_resume_f1") -> None:
    _test_u3_host_fixture.bind_f1_and_f4_ownership(tmp_path, monkeypatch, name=name)


def _open_engine(tmp_path: Path) -> EngineStore:
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    cfg_dir = tmp_path / "claude-login"
    cfg_dir.mkdir(exist_ok=True)
    _test_u3_host_fixture.seed_login_selection(
        eng,
        config_dir=str(cfg_dir),
        identity_value=accounts.email_identity("test@example.test"),
    )
    return eng


def test_claude_live_generation_replacement_stops_drains_without_close_request(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_claude_live_replace")
    monkeypatch.setattr(
        host_mod.close_task.census,
        "by_binding",
        lambda sid, gen, **kw: {"processes": [], "unknown_proc_entries": []},
    )
    eng = _open_engine(tmp_path)

    # Child script that emits one final assistant usage frame on SIGTERM and exits 0.
    ready_flag = tmp_path / "claude_graceful.ready"
    script = tmp_path / "claude_graceful.py"
    script.write_text(
        "import json, pathlib, signal, sys, time\n"
        "def on_term(signum, frame):\n"
        "    print(json.dumps({'type':'assistant','message':{'model':'claude-opus-4-6','usage':{'input_tokens':512}}}), flush=True)\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, on_term)\n"
        f"pathlib.Path({str(ready_flag)!r}).write_text('ready', encoding='utf-8')\n"
        "while True:\n"
        "    time.sleep(0.05)\n",
        encoding="utf-8",
    )
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        auth_reader=_fake_auth_reader,
        bound_usage_reader=_fake_bound_usage_reader,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ)},
    )

    async def scenario():
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            uid = str(uuid.uuid4())
            res1 = await h.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="",
                auto_initialize=False,
            )
            exec_id = res1["execution_id"]
            g1_pid = res1["pid"]
            g1_witness = res1["process_witness"]
            g1_spool = res1["spool"]
            with eng.write("state") as tx:
                session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-4-6")

            deadline = asyncio.get_running_loop().time() + 5.0
            while not ready_flag.exists():
                if asyncio.get_running_loop().time() >= deadline:
                    raise AssertionError("child never registered SIGTERM handler")
                await asyncio.sleep(0.02)

            # Non-replacement resume on live g=1 MUST refuse frontend_alive.
            with pytest.raises(host_mod.SendBusy) as alive_exc:
                await h.resume(
                    execution_id=exec_id,
                    expect_generation=1,
                    live_replacement=False,
                    model="anthropic/claude-opus-4-6",
                    auto_initialize=False,
                )
            assert alive_exc.value.code == "frontend_alive"

            # Admitted live-generation replacement stops & drains g=1 (NO close_requested_at!),
            # commits g=1's final assistant usage under R32-1's pre-spawn-drain fence, and spawns g=2!
            res2 = await h.resume(
                execution_id=exec_id,
                expect_generation=1,
                live_replacement=True,
                model="anthropic/claude-opus-4-6",
                auto_initialize=False,
                stop_grace_s=2.0,
                kill_grace_s=1.0,
            )
            assert res2["generation"] == 2
            assert res2["pid"] != g1_pid
            assert res2["spool"] != g1_spool
            assert proc_mod.read_process(g1_witness["pid"], g1_witness["pid_start"], g1_witness["boot_id"]) == "gone"

            row = eng.read("SELECT * FROM sessions WHERE id = ?", (exec_id,))[0]
            assert row["generation"] == 2
            assert row["close_requested_at"] is None
            assert row["close_requested_by"] is None
            assert row["drained_generation"] == 1
            assert row["context_tokens"] == 512  # Final frame from g=1 committed under R32-1 pre-spawn-drain fence!
            assert row["read_offset"] == 0  # Reset atomically on g=2 spawn!
            assert row["spool"] == res2["spool"]

            sess2 = h.sessions[uid]
            await h.stop_session(exec_id, 2, stop_grace_s=2.0, kill_grace_s=1.0)
            await asyncio.wait_for(sess2.drained_event.wait(), timeout=5.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()
