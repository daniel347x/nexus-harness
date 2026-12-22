"""Targeted host open-phase stdout retention regressions (C8-C12; P2, P3, P4, P5, P7).

Uses real private EngineStore, Room, Host, AntigravityRuntime, channels.spawn with
credential-free local Python test children, real subprocess process-exit crashes,
and real two-connection SQLite concurrency. Zero live stores, sockets, or provider calls.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import _test_u3_host_fixture
import agy_records
from claude_headless import (
    accounts,
    adoption,
    agy_result_codec,
    antigravity,
    channels,
    host as host_mod,
)
from engine.room import Room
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


def _fake_bound_usage_reader(_config_dir: str | None, **_kwargs) -> dict:
    return {
        "ok": True,
        "auth_refused": False,
        "profile_ok": True,
        "usage_ok": True,
        "scope": "acct/org",
        "usage": {"five_hour": {"utilization": 10.0}, "seven_day": {"utilization": 20.0}},
    }


def _open_engine(tmp_path: Path, *, with_login: bool = True) -> EngineStore:
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    if with_login:
        cfg_dir = tmp_path / "claude-login"
        cfg_dir.mkdir(exist_ok=True)
        _test_u3_host_fixture.seed_login_selection(
            eng,
            config_dir=str(cfg_dir),
            identity_value=accounts.email_identity("test@example.test"),
        )
    return eng


def _fake_scope_spawner(cgroup_root: Path):
    def _spawn(argv, *, scope_unit, cwd, env, stdin, stdout, stderr, pass_fds=()):
        scope_path = f"/engine-room.slice/{scope_unit}"
        scope_dir = cgroup_root / scope_path.lstrip("/")
        scope_dir.mkdir(parents=True, exist_ok=True)
        (scope_dir / "cgroup.events").write_text("populated 1\nfrozen 0\n", encoding="utf-8")
        child = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
            close_fds=True,
            pass_fds=pass_fds,
        )
        return (child, scope_path)

    return _spawn


def _write_claude_child_script(tmp_path: Path, name: str, *, exit_after_emit: bool) -> tuple[Path, Path]:
    ready_flag = tmp_path / f"{name}.ready"
    script = tmp_path / f"{name}.py"
    if exit_after_emit:
        body = (
            "import json, pathlib, sys\n"
            "gen = int(sys.argv[1])\n"
            "print(json.dumps({'type':'assistant','message':{'model':'claude-opus-4-6','usage':{'input_tokens':100 * gen}}}), flush=True)\n"
            "sys.stderr.write(f'claude-stderr-gen-{gen}\\n')\n"
            "sys.stderr.flush()\n"
            f"pathlib.Path({str(ready_flag)!r}).write_text(str(gen), encoding='utf-8')\n"
            "sys.exit(0)\n"
        )
    else:
        body = (
            "import json, pathlib, signal, sys, time\n"
            "gen = int(sys.argv[1])\n"
            "def on_term(signum, frame):\n"
            "    print(json.dumps({'type':'assistant','message':{'model':'claude-opus-4-6','usage':{'input_tokens':200 * gen + 17}}}), flush=True)\n"
            "    sys.exit(0)\n"
            "signal.signal(signal.SIGTERM, on_term)\n"
            "print(json.dumps({'type':'assistant','message':{'model':'claude-opus-4-6','usage':{'input_tokens':200 * gen}}}), flush=True)\n"
            "sys.stderr.write(f'claude-live-stderr-gen-{gen}\\n')\n"
            "sys.stderr.flush()\n"
            f"pathlib.Path({str(ready_flag)!r}).write_text(str(gen), encoding='utf-8')\n"
            "while True:\n"
            "    time.sleep(0.05)\n"
        )
    script.write_text(body, encoding="utf-8")
    return script, ready_flag


def _write_neon_child_script(
    tmp_path: Path,
    name: str,
    *,
    exit_after_emit: bool,
    exit_gate: Path | None = None,
) -> tuple[Path, Path]:
    ready_flag = tmp_path / f"{name}.ready"
    script = tmp_path / f"{name}.py"
    if exit_after_emit:
        wait_block = (
            f"gate = pathlib.Path({str(exit_gate)!r})\n"
            "while not gate.exists():\n"
            "    time.sleep(0.02)\n"
            if exit_gate is not None
            else ""
        )
        body = (
            "import json, pathlib, sys, time\n"
            "gen = int(sys.argv[1])\n"
            "cg_events = pathlib.Path(sys.argv[2])\n"
            "print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'update':{'sessionUpdate':'usage_update','size':1048576,'used':150 * gen}}}), flush=True)\n"
            "sys.stderr.write(f'neon-stderr-gen-{gen}\\n')\n"
            "sys.stderr.flush()\n"
            f"pathlib.Path({str(ready_flag)!r}).write_text(str(gen), encoding='utf-8')\n"
            + wait_block
            + "if cg_events.exists():\n"
            "    cg_events.write_text('populated 0\\nfrozen 0\\n', encoding='utf-8')\n"
            "sys.exit(0)\n"
        )
    else:
        body = (
            "import json, pathlib, signal, sys, time\n"
            "gen = int(sys.argv[1])\n"
            "cg_events = pathlib.Path(sys.argv[2])\n"
            "def on_term(signum, frame):\n"
            "    print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'update':{'sessionUpdate':'usage_update','size':1048576,'used':300 * gen + 33}}}), flush=True)\n"
            "    if cg_events.exists():\n"
            "        cg_events.write_text('populated 0\\nfrozen 0\\n', encoding='utf-8')\n"
            "    sys.exit(0)\n"
            "signal.signal(signal.SIGTERM, on_term)\n"
            "print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'update':{'sessionUpdate':'usage_update','size':1048576,'used':300 * gen}}}), flush=True)\n"
            "sys.stderr.write(f'neon-live-stderr-gen-{gen}\\n')\n"
            "sys.stderr.flush()\n"
            f"pathlib.Path({str(ready_flag)!r}).write_text(str(gen), encoding='utf-8')\n"
            "while True:\n"
            "    time.sleep(0.05)\n"
        )
    script.write_text(body, encoding="utf-8")
    return script, ready_flag


async def _wait_for(predicate, *, timeout: float = 5.0, label: str = "condition") -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"timed out waiting for {label}")
        await asyncio.sleep(0.02)


def test_p2_claude_rollover_both_orders_and_preservation(tmp_path, monkeypatch):
    """P2 semantic red on old code: Claude Host.resume retires superseded drained stdout in both orders."""
    _test_u3_host_fixture.bind_f1_and_f4_ownership(tmp_path, monkeypatch, name="_f1_p2_claude_rollover")
    monkeypatch.setattr(
        host_mod.close_task.census,
        "by_binding",
        lambda sid, gen, **kw: {"processes": [], "unknown_proc_entries": []},
    )
    eng = _open_engine(tmp_path, with_login=True)
    exit_script, _ = _write_claude_child_script(tmp_path, "claude_exit", exit_after_emit=True)
    live_script, live_ready = _write_claude_child_script(tmp_path, "claude_live", exit_after_emit=False)

    def builder(gen_dir, *, generation, **kw):
        script = exit_script if generation == 1 else live_script
        return {"argv": [sys.executable, "-u", str(script), str(generation)], "env": dict(os.environ)}

    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        auth_reader=_fake_auth_reader,
        bound_usage_reader=_fake_bound_usage_reader,
        launch_builder=builder,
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
                system_prompt="Birth prompt text for P2",
                auto_initialize=False,
            )
            exec_id = res1["execution_id"]
            run_dir = Path(res1["run_dir"])
            g1_dir = run_dir / "g000001"
            g1_stdout = g1_dir / "stdout.bin"
            g1_stderr = g1_dir / "stderr.bin"
            g1_fifo = g1_dir / "stdin.fifo"

            # Seed real birth snapshot files and a transcript path to verify full preservation.
            (run_dir / "settings.json").write_text('{"p2":true}', encoding="utf-8")
            (run_dir / "mcp.json").write_text('{"mcpServers":{}}', encoding="utf-8")
            (run_dir / "launch.json").write_text('{"argv":[]}', encoding="utf-8")
            transcript = tmp_path / f"{uid}.jsonl"
            transcript.write_text('{"type":"user","uuid":"u1"}\n', encoding="utf-8")
            with eng.write("state") as tx:
                session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-4-6")
                tx.execute("UPDATE sessions SET transcript_path = ? WHERE id = ?", (str(transcript), exec_id))

            # Order A (drain-before-advance): wait for gen 1 to exit and drain naturally.
            sess1 = h.sessions.get(uid)
            if sess1 is not None:
                await asyncio.wait_for(sess1.drained_event.wait(), timeout=5.0)
            row1 = Room.over(eng).session(exec_id, live=False)["data"]
            assert row1["generation"] == 1
            assert row1["drained_generation"] == 1
            assert row1["context_tokens"] == 100
            # Current generation stdout MUST remain intact even when drained!
            g1_st_before = os.lstat(g1_stdout)
            assert g1_st_before.st_size > 0
            g1_stderr_before = g1_stderr.read_bytes()
            assert b"claude-stderr-gen-1" in g1_stderr_before
            assert stat.S_ISFIFO(os.lstat(g1_fifo).st_mode)

            # Resume gen 1 -> gen 2 (drain-before-advance order).
            res2 = await h.resume(
                execution_id=exec_id,
                expect_generation=1,
                live_replacement=False,
                model="anthropic/claude-opus-4-6",
                auto_initialize=False,
            )
            assert res2["generation"] == 2
            await _wait_for(lambda: live_ready.exists() and live_ready.read_text(encoding="utf-8") == "2", label="gen 2 ready")
            await _wait_for(
                lambda: (Room.over(eng).session(exec_id, live=False)["data"]["read_offset"] or 0) > 0,
                label="gen 2 stdout projected",
            )

            # Semantic assertion (RED on old production): g1 stdout is now zero-length, same inode!
            g1_st_after = os.lstat(g1_stdout)
            assert g1_st_after.st_ino == g1_st_before.st_ino
            assert g1_st_after.st_size == 0
            # Everything else preserved intact!
            assert g1_stderr.read_bytes() == g1_stderr_before
            assert stat.S_ISFIFO(os.lstat(g1_fifo).st_mode)
            assert (run_dir / "prompt.md").read_text(encoding="utf-8") == "Birth prompt text for P2"
            assert transcript.read_text(encoding="utf-8") == '{"type":"user","uuid":"u1"}\n'

            g2_dir = run_dir / "g000002"
            g2_stdout = g2_dir / "stdout.bin"
            g2_st_before = os.lstat(g2_stdout)
            assert g2_st_before.st_size > 0

            # Order B (advance-before-drain / live replacement): gen 2 -> gen 3 while gen 2 is alive!
            res3 = await h.resume(
                execution_id=exec_id,
                expect_generation=2,
                live_replacement=True,
                model="anthropic/claude-opus-4-6",
                auto_initialize=False,
                stop_grace_s=2.0,
                kill_grace_s=1.0,
            )
            assert res3["generation"] == 3
            await _wait_for(lambda: live_ready.read_text(encoding="utf-8") == "3", label="gen 3 ready")
            await _wait_for(
                lambda: (Room.over(eng).session(exec_id, live=False)["data"]["read_offset"] or 0) > 0,
                label="gen 3 stdout projected",
            )

            # Gen 2 stdout became 0 bytes (same inode) after its drain and gen 3 publication; gen 3 stdout stays intact!
            g2_st_after = os.lstat(g2_stdout)
            assert g2_st_after.st_ino == g2_st_before.st_ino
            assert g2_st_after.st_size == 0
            g3_stdout = run_dir / "g000003" / "stdout.bin"
            row3 = Room.over(eng).session(exec_id, live=False)["data"]
            assert row3["generation"] == 3
            assert row3["drained_generation"] == 2
            assert row3["spool"] == str(g3_stdout)
            assert row3["read_offset"] > 0
            assert g3_stdout.stat().st_size >= row3["read_offset"]
            assert stat.S_ISFIFO(os.lstat(g2_dir / "stdin.fifo").st_mode)
            assert b"claude-live-stderr-gen-2" in (g2_dir / "stderr.bin").read_bytes()

            sess3 = h.sessions[uid]
            await h.stop_session(exec_id, 3, stop_grace_s=2.0, kill_grace_s=1.0)
            await asyncio.wait_for(sess3.drained_event.wait(), timeout=5.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_p2_p5_neon_rollover_both_orders_and_preserves_queue_retained(tmp_path):
    """P2/P5 semantic red on old code: Neon Runtime._attach retires superseded stdout while preserving queue/retained."""
    eng = _open_engine(tmp_path, with_login=False)
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)

    g1_exit_gate = tmp_path / "neon_g1_exit.gate"
    exit_script, exit_ready = _write_neon_child_script(
        tmp_path, "neon_exit", exit_after_emit=True, exit_gate=g1_exit_gate
    )
    live_script, live_ready = _write_neon_child_script(tmp_path, "neon_live", exit_after_emit=False)

    def builder(*, execution_id, generation, run_dir, host_socket, binding, add_dirs=()):
        sid = execution_id[4:]
        unit = antigravity.neon_scope_unit_name(sid, generation)
        ev_file = cgroup_root / "engine-room.slice" / unit / "cgroup.events"
        script = exit_script if generation == 1 else live_script
        return {
            "argv": [sys.executable, "-u", str(script), str(generation), str(ev_file)],
            "env": dict(os.environ),
            "mcp_servers": [],
        }

    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        agy_launch_builder=builder,
        agy_scope_spawner=_fake_scope_spawner(cgroup_root),
        cgroup_root=cgroup_root,
    )

    async def scenario():
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            uid = str(uuid.uuid4())
            cid = str(uuid.uuid4())
            res1 = await h.antigravity.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                system_prompt="Neon birth system prompt",
                auto_setup=False,
            )
            exec_id = res1["execution_id"]
            run_dir = Path(res1["run_dir"])
            g1_dir = run_dir / "g000001"
            g1_stdout = g1_dir / "stdout.bin"
            g1_stderr = g1_dir / "stderr.bin"
            g1_fifo = g1_dir / "stdin.fifo"

            # Wait for gen 1 ready, exercise real Runtime._handle_hook (PostToolUse), then let gen 1 exit & drain (Order A).
            await _wait_for(lambda: exit_ready.exists(), label="neon g1 ready")
            sess1 = h.antigravity.sessions[uid]
            sess1.engine_session_id = cid
            artifact_dir = tmp_path / "brains" / cid
            step_file = artifact_dir / ".system_generated" / "steps" / "1" / "output.txt"
            step_file.parent.mkdir(parents=True, exist_ok=True)
            retained_payload = b"RETAINED-WORKFLOWY-BODY-FOR-P2-P5\n"
            step_file.write_bytes(retained_payload)
            hook_reply = await h.antigravity._handle_hook(
                execution_id=exec_id,
                generation=1,
                binding=sess1.binding,
                raw=json.dumps({
                    "hookEventName": "PostToolUse",
                    "conversationId": cid,
                    "artifactDirectoryPath": str(artifact_dir),
                    "stepIdx": 1,
                    "toolCall": {"id": "tc-retain-1", "name": "mcp_workflowy_node", "args": {}},
                    "result": "[truncated preview]",
                }),
            )
            assert isinstance(hook_reply, dict)
            g1_exit_gate.write_text("exit", encoding="utf-8")
            await asyncio.wait_for(sess1.drained_event.wait(), timeout=5.0)

            with eng.write("state") as tx:
                session_writers.confirm_model(tx, session=exec_id, generation=1, model="antigravity/gemini-4-neon")
                tx.execute("UPDATE sessions SET engine_session_id = ? WHERE id = ?", (cid, exec_id))

            row1 = Room.over(eng).session(exec_id, live=False)["data"]
            assert row1["generation"] == 1
            assert row1["drained_generation"] == 1
            assert row1["context_tokens"] == 150
            g1_st_before = os.lstat(g1_stdout)
            assert g1_st_before.st_size > 0
            assert (g1_dir / "queue.json").is_file()
            assert (g1_dir / "retained" / "tc-retain-1").is_file()

            # Order A resume: gen 1 -> gen 2.
            res2 = await h.antigravity.resume(
                execution_id=exec_id,
                expect_generation=1,
                live_replacement=False,
                model="antigravity/gemini-4-neon",
                auto_setup=False,
            )
            assert res2["generation"] == 2
            await _wait_for(lambda: live_ready.exists() and live_ready.read_text(encoding="utf-8") == "2", label="neon g2 ready")
            await _wait_for(
                lambda: (Room.over(eng).session(exec_id, live=False)["data"]["read_offset"] or 0) > 0,
                label="neon g2 stdout projected",
            )

            # Semantic assertion (RED on old production): g1 stdout is now zero-length, same inode!
            g1_st_after = os.lstat(g1_stdout)
            assert g1_st_after.st_ino == g1_st_before.st_ino
            assert g1_st_after.st_size == 0

            # P5 preservation: queue.json & retained/tc-retain-1 remain readable through the real codec & agy_records!
            assert (g1_dir / "queue.json").is_file()
            body = agy_result_codec.retained_body(g1_dir, "tc-retain-1")
            assert body == retained_payload
            rec_loaded = agy_records._read_retained_original(g1_dir, "tc-retain-1")
            assert rec_loaded == ("RETAINED-WORKFLOWY-BODY-FOR-P2-P5\n", len(retained_payload))
            # Separate generation-root vs session-root discrepancy is NOT faked away:
            assert agy_records._read_retained_original(run_dir, "tc-retain-1") is None
            assert stat.S_ISFIFO(os.lstat(g1_fifo).st_mode)
            assert b"neon-stderr-gen-1" in g1_stderr.read_bytes()
            assert (run_dir / "system-prompt.txt").read_text(encoding="utf-8") == "Neon birth system prompt"

            # Order B (advance-before-drain / live replacement): gen 2 -> gen 3 while gen 2 is alive!
            g2_stdout = run_dir / "g000002" / "stdout.bin"
            g2_st_before = os.lstat(g2_stdout)
            assert g2_st_before.st_size > 0

            res3 = await h.antigravity.resume(
                execution_id=exec_id,
                expect_generation=2,
                live_replacement=True,
                model="antigravity/gemini-4-neon",
                auto_setup=False,
                stop_grace_s=2.0,
                kill_grace_s=1.0,
            )
            assert res3["generation"] == 3
            await _wait_for(lambda: live_ready.read_text(encoding="utf-8") == "3", label="neon g3 ready")
            await _wait_for(
                lambda: (Room.over(eng).session(exec_id, live=False)["data"]["read_offset"] or 0) > 0,
                label="neon g3 stdout projected",
            )
            g2_st_after = os.lstat(g2_stdout)
            assert g2_st_after.st_ino == g2_st_before.st_ino
            assert g2_st_after.st_size == 0
            g3_stdout = run_dir / "g000003" / "stdout.bin"
            row3 = Room.over(eng).session(exec_id, live=False)["data"]
            assert row3["generation"] == 3
            assert row3["drained_generation"] == 2
            assert row3["spool"] == str(g3_stdout)
            assert g3_stdout.stat().st_size >= row3["read_offset"] > 0

            await h.antigravity.close(execution_id=exec_id, generation=3, stop_grace_s=2.0, kill_grace_s=1.0)
            sess3 = h.antigravity.sessions.get(uid)
            if sess3 is not None:
                await asyncio.wait_for(sess3.drained_event.wait(), timeout=5.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_p2_claude_nonresident_replacement_drain_and_rollover(tmp_path, monkeypatch):
    """P2: Host.resume nonresident replacement-drain branch replays g1 before retiring g1 after g2 publication."""
    _test_u3_host_fixture.bind_f1_and_f4_ownership(tmp_path, monkeypatch, name="_f1_p2_nonres")
    monkeypatch.setattr(
        host_mod.close_task.census,
        "by_binding",
        lambda sid, gen, **kw: {"processes": [], "unknown_proc_entries": []},
    )
    eng = _open_engine(tmp_path, with_login=True)
    live_script, live_ready = _write_claude_child_script(tmp_path, "claude_nonres_live", exit_after_emit=False)

    def builder(gen_dir, *, generation, **kw):
        return {"argv": [sys.executable, "-u", str(live_script), str(generation)], "env": dict(os.environ)}

    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        auth_reader=_fake_auth_reader,
        bound_usage_reader=_fake_bound_usage_reader,
        launch_builder=builder,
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
                system_prompt="Nonresident prompt",
                auto_initialize=False,
            )
            exec_id = res1["execution_id"]
            run_dir = Path(res1["run_dir"])
            (run_dir / "settings.json").write_text("{}", encoding="utf-8")
            (run_dir / "mcp.json").write_text('{"mcpServers":{}}', encoding="utf-8")
            (run_dir / "launch.json").write_text('{"argv":[]}', encoding="utf-8")
            await _wait_for(lambda: live_ready.exists() and live_ready.read_text(encoding="utf-8") == "1", label="g1 ready")
            with eng.write("state") as tx:
                session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-4-6")

            # Detach g1 from in-memory host.sessions so Host.resume executes the nonresident replay/drain path!
            sess1 = h.sessions.pop(uid)
            for t in sess1.tasks:
                t.cancel()
            await asyncio.gather(*sess1.tasks, return_exceptions=True)
            sess1.process.close_readers()
            g1_stdout = run_dir / "g000001" / "stdout.bin"
            assert g1_stdout.stat().st_size > 0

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
            # g1's final SIGTERM frame (217) was replayed by _drain_spool_file_to_eof before g1 stdout was retired!
            row2 = Room.over(eng).session(exec_id, live=False)["data"]
            assert row2["drained_generation"] == 1
            assert g1_stdout.stat().st_size == 0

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


def test_p2_replay_spool_preservation_and_no_invented_drain_on_eof_failure_or_finally(tmp_path, monkeypatch):
    """P2 preservation: replay spool intact across next_generation, EOF/failure/finally/losing-CAS never retire stdout."""
    from engine import state as engine_state

    _test_u3_host_fixture.bind_f1_and_f4_ownership(tmp_path, monkeypatch, name="_f1_p2_replay_pres")
    eng = _open_engine(tmp_path, with_login=True)
    boot_id = proc_mod._read_boot_id(proc_mod.BOOT_ID_PATH) or "boot-test"
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
    )
    try:
        # 1. Pre-publication window: next_generation advanced G=2 while D=1 and spool STILL names g1/stdout.bin!
        uid1 = str(uuid.uuid4())
        exec1 = f"cc-{uid1}"
        rd1 = tmp_path / "run-replay"
        g1_dir = rd1 / "g000001"
        g1_dir.mkdir(parents=True)
        g1_stdout = g1_dir / "stdout.bin"
        g1_bytes = b'{"type":"assistant","message":{"model":"claude-opus-4-6","usage":{"input_tokens":10}}}\n'
        g1_stdout.write_bytes(g1_bytes)
        (g1_dir / "stderr.bin").write_bytes(b"")
        os.mkfifo(g1_dir / "stdin.fifo", 0o600)

        with eng.write(_test_u3_host_fixture.start_write_modules()) as tx:
            session_writers.start(
                tx,
                core_row={
                    "id": exec1,
                    "engine": "claude",
                    "program": None,
                    "socket": None,
                    "parent": None,
                    "role": "worker",
                    "model": None,
                    "requested_model": "anthropic/claude-opus-4-6",
                    "generation": 1,
                    "pid": None,
                    "pid_start": None,
                    "boot_id": boot_id,
                    "binding_sha256": "a" * 64,
                    "spool": None,
                    "read_offset": None,
                    "seat": None,
                    "holds_seat": 0,
                    "covered_seq": 0,
                    "program_kind": "freestanding",
                    "run_dir": str(rd1),
                    "cwd": str(tmp_path),
                    "effort": "high",
                    "close_on_done": 0,
                },
            )
            session_writers.record_process(
                tx, session=exec1, generation=1, pid=999101, pid_start=11, spool=str(g1_stdout), engine_session_id=uid1,
            )
            tx.execute("UPDATE sessions SET read_offset = ? WHERE id = ?", (len(g1_bytes) // 2, exec1))
        with eng.write(engine_state.drain_write_modules()) as tx:
            session_writers.record_drained(tx, session=exec1, generation=1)
        with eng.write(engine_state.resume_write_modules()) as tx:
            session_writers.next_generation(
                tx,
                session=exec1,
                expected_generation=1,
                boot_id=boot_id,
                binding_sha256="b" * 64,
                requested_model="anthropic/claude-opus-4-6",
                current_boot_id=boot_id,
            )

        # Even though G=2 and D=1, sessions.spool still names g1_stdout -> MUST remain byte-for-byte intact!
        h.truncate_superseded_stdout(exec1)
        assert g1_stdout.read_bytes() == g1_bytes
        # Attaching real channels.attach at committed offset succeeds with zero ShortFile!
        attached = channels.attach(
            None,
            run_dir=g1_dir,
            proof={"pid": 999101, "pid_start": 11, "boot_id": boot_id},
            stdout_offset=len(g1_bytes) // 2,
            stderr_offset=0,
        )
        try:
            assert attached.stdout.size() == len(g1_bytes)
        finally:
            attached.close_readers()

        # 2. Losing record_process CAS (wrong generation) does NOT replace spool -> g1_stdout stays intact!
        g2_dir = rd1 / "g000002"
        g2_dir.mkdir(parents=True)
        g2_stdout = g2_dir / "stdout.bin"
        g2_stdout.write_bytes(b"g2")
        with eng.write("state") as tx:
            rp_lose = session_writers.record_process(
                tx, session=exec1, generation=99, pid=999102, pid_start=22, spool=str(g2_stdout), engine_session_id=uid1,
            )
        assert rp_lose["updated"] is False
        h.truncate_superseded_stdout(exec1)
        assert g1_stdout.read_bytes() == g1_bytes

        # 3. EOF-offset-only on live current generation (G=1, D=None, read_offset == EOF): MUST NOT truncate!
        uid2 = str(uuid.uuid4())
        exec2 = f"cc-{uid2}"
        rd2 = tmp_path / "run-eof"
        (rd2 / "g000001").mkdir(parents=True)
        eof_stdout = rd2 / "g000001" / "stdout.bin"
        eof_stdout.write_bytes(b"current-eof-bytes\n")
        with eng.write(_test_u3_host_fixture.start_write_modules()) as tx:
            session_writers.start(
                tx,
                core_row={
                    "id": exec2,
                    "engine": "claude",
                    "program": None,
                    "socket": None,
                    "parent": None,
                    "role": "worker",
                    "model": None,
                    "requested_model": "anthropic/claude-opus-4-6",
                    "generation": 1,
                    "pid": None,
                    "pid_start": None,
                    "boot_id": boot_id,
                    "binding_sha256": "c" * 64,
                    "spool": None,
                    "read_offset": None,
                    "seat": None,
                    "holds_seat": 0,
                    "covered_seq": 0,
                    "program_kind": "freestanding",
                    "run_dir": str(rd2),
                    "cwd": str(tmp_path),
                    "effort": "high",
                    "close_on_done": 0,
                },
            )
            session_writers.record_process(
                tx, session=exec2, generation=1, pid=999201, pid_start=12, spool=str(eof_stdout), engine_session_id=uid2,
            )
            tx.execute("UPDATE sessions SET read_offset = ? WHERE id = ?", (eof_stdout.stat().st_size, exec2))
        h.truncate_superseded_stdout(exec2)
        assert eof_stdout.read_bytes() == b"current-eof-bytes\n"

        # 4. Reader failure + finally-event-only on both Claude NativeSession.exited and Neon Native.exited:
        # drained_event fires in finally, drained_generation does NOT advance, and superseded stdout stays intact!
        async def _check_reader_failure_both_engines():
            for engine_name, prefix in (("claude", "cc-"), ("antigravity", "agy-")):
                u = str(uuid.uuid4())
                ex = prefix + u
                rd = tmp_path / f"run-fail-{engine_name}"
                g1 = rd / "g000001"
                g2 = rd / "g000002"
                g1.mkdir(parents=True)
                g2.mkdir(parents=True)
                g1_out = g1 / "stdout.bin"
                g2_out = g2 / "stdout.bin"
                g1_out.write_bytes(b"undrained-g1-must-stay\n")
                g2_out.write_bytes(b"current-g2\n")
                (g1 / "stderr.bin").write_bytes(b"")
                os.mkfifo(g1 / "stdin.fifo", 0o600)
                with eng.write(_test_u3_host_fixture.start_write_modules()) as tx:
                    session_writers.start(
                        tx,
                        core_row={
                            "id": ex,
                            "engine": engine_name,
                            "program": None,
                            "socket": None,
                            "parent": None,
                            "role": "worker",
                            "model": None,
                            "requested_model": "anthropic/claude-opus-4-6" if engine_name == "claude" else "antigravity/gemini-4-neon",
                            "generation": 1,
                            "pid": None,
                            "pid_start": None,
                            "boot_id": boot_id,
                            "binding_sha256": "d" * 64,
                            "spool": None,
                            "read_offset": None,
                            "seat": None,
                            "holds_seat": 0,
                            "covered_seq": 0,
                            "program_kind": "freestanding",
                            "run_dir": str(rd),
                            "cwd": str(tmp_path),
                            "effort": "high" if engine_name == "claude" else "xhigh",
                            "close_on_done": 0,
                        },
                    )
                    # Advance to generation 2 with detached spool g2_out, while drained_generation is still NULL!
                    tx.execute(
                        "UPDATE sessions SET generation = 2, spool = ?, drained_generation = NULL WHERE id = ?",
                        (str(g2_out), ex),
                    )

                class _EndedStdin:
                    def close(self):
                        pass

                    async def wait_closed(self):
                        pass

                class _EndedProc:
                    pid = 999999
                    stdin = _EndedStdin()

                    async def wait(self):
                        return 0

                async def _fail_stdout():
                    raise RuntimeError("simulated stdout reader failure")

                async def _ok_stderr():
                    return None

                async def _noop_writer():
                    return None

                if engine_name == "claude":
                    sess = host_mod.NativeSession(
                        h, sid=u, execution_id=ex, generation=1, process=_EndedProc(),
                        spool_path=str(g1_out), run_dir=str(g1), input_stream_known=False, boot_id=boot_id,
                    )
                else:
                    sess = antigravity.Native(
                        h.antigravity, sid=u, execution_id=ex, generation=1, process=_EndedProc(),
                        spool_path=str(g1_out), run_dir=str(g1), run_scope=None, engine_session_id=None,
                        boot_id=boot_id, input_stream_known=False,
                    )
                sess.tasks = [
                    asyncio.create_task(_noop_writer()),
                    asyncio.create_task(_fail_stdout()),
                    asyncio.create_task(_ok_stderr()),
                ]
                await sess.exited()
                assert sess.drained_event.is_set()  # finally event fired
                row = Room.over(eng).session(ex, live=False)["data"]
                assert row["drained_generation"] is None  # drain was NOT invented!
                assert g1_out.read_bytes() == b"undrained-g1-must-stay\n"

        asyncio.run(_check_reader_failure_both_engines())
    finally:
        h.close_stores()
        eng.close()


def test_p3_real_process_crash_and_startup_adoption_catchup(tmp_path):
    """P3: real OS subprocess os._exit(0) crash between publication/drain and retirement, recovered by adoption.start."""
    eng_path = tmp_path / "engine.sqlite3"
    host_root = tmp_path / "host-state"
    state_file = tmp_path / "crash_setup.json"
    live_child_script = tmp_path / "live_gen2_child.py"
    live_child_ready = tmp_path / "live_gen2.ready"
    live_child_script.write_text(
        "import json, pathlib, signal, sys, time\n"
        "signal.signal(signal.SIGTERM, lambda s, f: sys.exit(0))\n"
        "print(json.dumps({'type':'assistant','message':{'model':'claude-opus-4-6','usage':{'input_tokens':77}}}), flush=True)\n"
        f"pathlib.Path({str(live_child_ready)!r}).write_text('alive', encoding='utf-8')\n"
        "while True:\n"
        "    time.sleep(0.05)\n",
        encoding="utf-8",
    )

    crash_driver = tmp_path / "crash_driver.py"
    crash_driver.write_text(
        "import json, os, pathlib, sys, time, uuid\n"
        f"sys.path.insert(0, {str(_SCRIPTS)!r})\n"
        "import _test_u3_host_fixture\n"
        "from claude_headless import channels, agy_delivery\n"
        "from engine import state as engine_state\n"
        "from engine.state import process as proc_mod, sessions as sw\n"
        f"tmp = pathlib.Path({str(tmp_path)!r})\n"
        "class _MP:\n"
        "    def setattr(self, obj, name, val): setattr(obj, name, val)\n"
        "    def setitem(self, mapping, key, val): mapping[key] = val\n"
        "_test_u3_host_fixture.bind_f1_and_f4_ownership(tmp, _MP(), name='_f1_p3_subproc')\n"
        f"eng = _test_u3_host_fixture.open_union_engine_store(pathlib.Path({str(eng_path)!r}))\n"
        "boot_id = proc_mod._read_boot_id(proc_mod.BOOT_ID_PATH) or 'boot-crash'\n"
        "def _spawn_done(gen_dir, text):\n"
        "    gen_dir.mkdir(parents=True, exist_ok=True)\n"
        "    p = channels.spawn([sys.executable, '-c', 'import sys; sys.stdout.write(sys.argv[1]); sys.stdout.flush()', text], run_dir=gen_dir, cwd=str(gen_dir), env=dict(os.environ))\n"
        "    p.popen.wait(timeout=10)\n"
        "    proof = dict(p.proof)\n"
        "    p.close_readers()\n"
        "    return proof\n"
        "def _mk_session(sid, eng_name, rd, gen, drained, spool, read_offset, proof):\n"
        "    with eng.write(_test_u3_host_fixture.start_write_modules()) as tx:\n"
        "        sw.start(tx, core_row={'id': sid, 'engine': eng_name, 'program': None, 'socket': None, 'parent': None, 'role': 'worker', 'model': None, 'requested_model': 'anthropic/claude-opus-4-6' if eng_name == 'claude' else 'antigravity/gemini-4-neon', 'generation': 1, 'pid': None, 'pid_start': None, 'boot_id': boot_id, 'binding_sha256': 'a'*64, 'spool': None, 'read_offset': None, 'seat': None, 'holds_seat': 0, 'covered_seq': 0, 'program_kind': 'freestanding', 'run_dir': str(rd), 'cwd': str(tmp), 'effort': 'high' if eng_name == 'claude' else 'xhigh', 'close_on_done': 0})\n"
        "        tx.execute('UPDATE sessions SET generation=?, drained_generation=?, spool=?, read_offset=?, pid=?, pid_start=? WHERE id=?', (gen, drained, spool, read_offset, proof['pid'] if proof else None, proof['pid_start'] if proof else None, sid))\n"
        "info = {}\n"
        "# A. Claude fully drained open (omitted by adopt_all!): G=2, D=2, spool=g2, g1 nonzero!\n"
        "uid_a = str(uuid.uuid4()); sid_a = 'cc-' + uid_a; rd_a = tmp / 'rd_a'\n"
        "_spawn_done(rd_a / 'g000001', 'claude-a-g1-missed-retire\\n')\n"
        "pa2 = _spawn_done(rd_a / 'g000002', 'claude-a-g2-current\\n')\n"
        "_mk_session(sid_a, 'claude', rd_a, 2, 2, str(rd_a / 'g000002' / 'stdout.bin'), 0, pa2)\n"
        "info['a'] = {'id': sid_a, 'rd': str(rd_a), 'g1_ino': os.lstat(rd_a / 'g000001' / 'stdout.bin').st_ino}\n"
        "# B. Neon fully drained open (omitted by adopt_all!) with generation queue.json & retained/!\n"
        "uid_b = str(uuid.uuid4()); sid_b = 'agy-' + uid_b; rd_b = tmp / 'rd_b'; cid_b = str(uuid.uuid4())\n"
        "_spawn_done(rd_b / 'g000001', 'neon-b-g1-missed-retire\\n')\n"
        "pb2 = _spawn_done(rd_b / 'g000002', 'neon-b-g2-current\\n')\n"
        "art = tmp / 'brains' / cid_b; sf = art / '.system_generated' / 'steps' / '0' / 'output.txt'; sf.parent.mkdir(parents=True, exist_ok=True); sf.write_bytes(b'CRASH-RETAINED-BODY')\n"
        "agy_delivery.DeliveryQueue(rd_b / 'g000001', cid_b).post_tool_use_sync({'conversationId': cid_b, 'artifactDirectoryPath': str(art), 'stepIdx': 0, 'toolCall': {'id': 'tc-crash', 'name': 'mcp_workflowy_node', 'args': {}}, 'result': '[preview]'})\n"
        "_mk_session(sid_b, 'antigravity', rd_b, 2, 2, str(rd_b / 'g000002' / 'stdout.bin'), 0, pb2)\n"
        "info['b'] = {'id': sid_b, 'rd': str(rd_b), 'g1_ino': os.lstat(rd_b / 'g000001' / 'stdout.bin').st_ino}\n"
        "# C. Claude crashed between next_generation and record_process: G=2, D=1, pid IS NULL, spool STILL g1!\n"
        "uid_c = str(uuid.uuid4()); sid_c = 'cc-' + uid_c; rd_c = tmp / 'rd_c'\n"
        "_spawn_done(rd_c / 'g000001', 'claude-c-pending-replay-payload\\n')\n"
        "_mk_session(sid_c, 'claude', rd_c, 2, 1, str(rd_c / 'g000001' / 'stdout.bin'), 12, None)\n"
        "info['c'] = {'id': sid_c, 'rd': str(rd_c)}\n"
        "# D. Claude crashed AFTER g1 was already truncated to 0 bytes (idempotent re-startup).\n"
        "uid_d = str(uuid.uuid4()); sid_d = 'cc-' + uid_d; rd_d = tmp / 'rd_d'\n"
        "_spawn_done(rd_d / 'g000001', '')\n"
        "pd2 = _spawn_done(rd_d / 'g000002', 'claude-d-g2\\n')\n"
        "_mk_session(sid_d, 'claude', rd_d, 2, 2, str(rd_d / 'g000002' / 'stdout.bin'), 0, pd2)\n"
        "info['d'] = {'id': sid_d, 'rd': str(rd_d)}\n"
        "# E. Claude with LIVE gen 2 child still running across host crash (adopted by adopt_all, g1 missed retire!).\n"
        "uid_e = str(uuid.uuid4()); sid_e = 'cc-' + uid_e; rd_e = tmp / 'rd_e'\n"
        "_spawn_done(rd_e / 'g000001', 'claude-e-g1-missed-retire\\n')\n"
        "(rd_e / 'g000002').mkdir(parents=True, exist_ok=True)\n"
        f"pe = channels.spawn([sys.executable, '-u', {str(live_child_script)!r}], run_dir=rd_e / 'g000002', cwd=str(rd_e / 'g000002'), env=dict(os.environ))\n"
        f"deadline = time.time() + 5.0\n"
        f"while not pathlib.Path({str(live_child_ready)!r}).exists() and time.time() < deadline:\n"
        "    time.sleep(0.02)\n"
        "pe_proof = dict(pe.proof)\n"
        "pe_size = (rd_e / 'g000002' / 'stdout.bin').stat().st_size\n"
        "_mk_session(sid_e, 'claude', rd_e, 2, 1, str(rd_e / 'g000002' / 'stdout.bin'), pe_size, pe_proof)\n"
        "info['e'] = {'id': sid_e, 'uid': uid_e, 'rd': str(rd_e), 'pid': pe_proof['pid'], 'offset': pe_size}\n"
        f"pathlib.Path({str(state_file)!r}).write_text(json.dumps(info), encoding='utf-8')\n"
        "eng.close()\n"
        "# Actual OS process crash exit (no Python shutdown, no finally blocks):\n"
        "os._exit(0)\n",
        encoding="utf-8",
    )

    proc = subprocess.run([sys.executable, str(crash_driver)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"crash driver failed: {proc.stderr}"
    info = json.loads(state_file.read_text(encoding="utf-8"))

    # Separate OS process (after crash_driver actually exited!) opens fresh EngineStore & Host!
    eng = EngineStore.open(eng_path)
    h = host_mod.Host(root=host_root, socket_path=tmp_path / "host.sock", engine_store=eng)

    async def verify_startup():
        try:
            # adopt_all omits fully drained running rows A, B, D and adopts live undrained row E
            # (deaf after ungraceful crash -> warm['input_not_known'] under 06cd8906f).
            for key in ("a", "b", "d"):
                assert info[key]["id"] not in h.warm["adopted"]
                assert info[key]["id"] not in h.warm["input_not_known"]
                assert info[key]["id"] not in h.warm["ended"]
            assert info["e"]["id"] in h.warm["input_not_known"]

            # Before adoption.start, missed g1 stdout files are still nonzero.
            assert (Path(info["a"]["rd"]) / "g000001" / "stdout.bin").stat().st_size > 0
            assert (Path(info["b"]["rd"]) / "g000001" / "stdout.bin").stat().st_size > 0

            # Existing startup seam adoption.start reconciles all eligible open sessions!
            await adoption.start(h)

            # A & B (fully drained open Claude & Neon): g1 stdout now 0 bytes (same inode), g2 & queue/retained intact!
            st_a1 = os.lstat(Path(info["a"]["rd"]) / "g000001" / "stdout.bin")
            assert st_a1.st_size == 0 and st_a1.st_ino == info["a"]["g1_ino"]
            assert (Path(info["a"]["rd"]) / "g000002" / "stdout.bin").read_bytes() == b"claude-a-g2-current\n"

            st_b1 = os.lstat(Path(info["b"]["rd"]) / "g000001" / "stdout.bin")
            assert st_b1.st_size == 0 and st_b1.st_ino == info["b"]["g1_ino"]
            assert (Path(info["b"]["rd"]) / "g000002" / "stdout.bin").read_bytes() == b"neon-b-g2-current\n"
            assert agy_result_codec.retained_body(Path(info["b"]["rd"]) / "g000001", "tc-crash") == b"CRASH-RETAINED-BODY"

            # C (pending replay between next_generation and record_process): g1 stdout intact & attachable at offset!
            c_g1 = Path(info["c"]["rd"]) / "g000001" / "stdout.bin"
            assert c_g1.read_bytes() == b"claude-c-pending-replay-payload\n"
            c_att = channels.attach(
                None,
                run_dir=c_g1.parent,
                proof={"pid": 1, "pid_start": 1, "boot_id": "x"},
                stdout_offset=12,
                stderr_offset=0,
            )
            try:
                assert c_att.stdout.size() == len(b"claude-c-pending-replay-payload\n")
            finally:
                c_att.close_readers()

            # D (already 0 bytes): stays 0 bytes idempotently.
            assert (Path(info["d"]["rd"]) / "g000001" / "stdout.bin").stat().st_size == 0

            # E (live adopted gen 2): g1 retired to 0, live gen 2 stdout untouched at its committed offset!
            assert (Path(info["e"]["rd"]) / "g000001" / "stdout.bin").stat().st_size == 0
            assert (Path(info["e"]["rd"]) / "g000002" / "stdout.bin").stat().st_size >= info["e"]["offset"] > 0

            # Repeated startup catch-up is completely idempotent and writes zero DB changes.
            before_rows = [dict(r) for r in eng.read("SELECT * FROM sessions ORDER BY id")]
            await adoption.start(h)
            after_rows = [dict(r) for r in eng.read("SELECT * FROM sessions ORDER BY id")]
            assert after_rows == before_rows
        finally:
            sess_e = h.sessions.get(info["e"]["uid"])
            if sess_e is not None:
                await h.stop_session(info["e"]["id"], 2, stop_grace_s=2.0, kill_grace_s=1.0)
                for t in list(sess_e.tasks):
                    t.cancel()
                await asyncio.gather(*sess_e.tasks, return_exceptions=True)
                sess_e.process.close_readers()

    try:
        asyncio.run(verify_startup())
    finally:
        h.close_stores()
        eng.close()


def test_p4_close_race_ordering_io_error_and_late_drain_callback(tmp_path, monkeypatch, caplog):
    """P4: real two-connection close race ordering, retirement I/O error isolation, and late/idempotent drain callback."""
    import errno
    import logging
    import threading
    from engine import state as engine_state

    _test_u3_host_fixture.bind_f1_and_f4_ownership(tmp_path, monkeypatch, name="_f1_p4_order")
    monkeypatch.setattr(
        host_mod.close_task.census,
        "by_binding",
        lambda sid, gen, **kw: {"processes": [], "unknown_proc_entries": []},
    )
    eng_path = tmp_path / "engine.sqlite3"
    eng1 = _open_engine(tmp_path, with_login=True)
    with eng1.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, generation, seat, holds_seat, covered_seq, started_at, close_on_done, live_state) "
            "VALUES ('ses_closer', 'opencode', 'manager', 1, 'role:primary', 1, 0, 100.0, 0, 'running')"
        )
    eng2 = EngineStore.open(eng_path)
    boot_id = proc_mod._read_boot_id(proc_mod.BOOT_ID_PATH) or "boot-p4"
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng1,
        auth_reader=_fake_auth_reader,
        bound_usage_reader=_fake_bound_usage_reader,
    )

    def _seed_open_g2(label: str, g1_payload: bytes) -> tuple[str, Path]:
        uid = str(uuid.uuid4())
        ex = f"cc-{uid}"
        rd = tmp_path / f"rd-{label}"
        (rd / "g000001").mkdir(parents=True)
        (rd / "g000002").mkdir(parents=True)
        (rd / "g000001" / "stdout.bin").write_bytes(g1_payload)
        (rd / "g000002" / "stdout.bin").write_bytes(b"g2-live\n")
        with eng1.write(_test_u3_host_fixture.start_write_modules()) as tx:
            session_writers.start(
                tx,
                core_row={
                    "id": ex, "engine": "claude", "program": None, "socket": None, "parent": None,
                    "role": "worker", "model": None,
                    "requested_model": "anthropic/claude-opus-4-6", "generation": 1,
                    "pid": None, "pid_start": None, "boot_id": boot_id, "binding_sha256": "e" * 64,
                    "spool": None, "read_offset": None, "seat": None, "holds_seat": 0,
                    "covered_seq": 0, "program_kind": "freestanding", "run_dir": str(rd),
                    "cwd": str(tmp_path), "effort": "high", "close_on_done": 0,
                },
            )
            tx.execute(
                "UPDATE sessions SET generation = 2, drained_generation = 1, spool = ? WHERE id = ?",
                (str(rd / "g000002" / "stdout.bin"), ex),
            )
        return ex, rd

    try:
        # 1A. Two real Store connections: close commits BEFORE host's immediate state tx -> NO truncate!
        ex_before, rd_before = _seed_open_g2("close-before", b"must-survive-after-close\n")
        close_tx_held = threading.Event()
        host_entered_write = threading.Event()
        real_write = eng1.write

        def _signal_then_write(module):
            host_entered_write.set()
            return real_write(module)

        def _close_first_worker():
            with eng2.write(engine_state.park_write_modules()) as tx2:
                close_tx_held.set()
                # Wait until host has completed outer Room read + opened fd and is attempting BEGIN IMMEDIATE.
                assert host_entered_write.wait(timeout=5.0)
                session_writers.mark_stopped(
                    tx2, session=ex_before, cause="act", by="ses_closer",
                    env={"OPENCODE_SESSION_ID": "ses_closer"}, now=500.0,
                )

        t_close = threading.Thread(target=_close_first_worker)
        t_close.start()
        assert close_tx_held.wait(timeout=5.0)
        monkeypatch.setattr(eng1, "write", _signal_then_write)
        try:
            h.truncate_superseded_stdout(ex_before)
        finally:
            monkeypatch.setattr(eng1, "write", real_write)
        t_close.join(timeout=5.0)
        assert not t_close.is_alive()
        assert Room.over(eng1).session(ex_before, live=False)["data"]["live_state"] == "stopped"
        assert (rd_before / "g000001" / "stdout.bin").read_bytes() == b"must-survive-after-close\n"

        # 1B. Two real Store connections: host immediate state tx commits BEFORE stop -> legitimate truncate!
        ex_after, rd_after = _seed_open_g2("close-after", b"legitimate-truncate-before-close\n")
        inside_truncate = threading.Event()
        close_attempted = threading.Event()
        real_ftruncate = os.ftruncate

        def _observed_ftruncate(fd, length):
            inside_truncate.set()
            # Give the concurrent stop thread a moment to block on SQLite's BEGIN IMMEDIATE lock!
            close_attempted.wait(timeout=2.0)
            return real_ftruncate(fd, length)

        close_result: dict[str, object] = {}

        def _close_second_worker():
            assert inside_truncate.wait(timeout=5.0)
            close_attempted.set()
            with eng2.write(engine_state.park_write_modules()) as tx2:
                session_writers.mark_stopped(
                    tx2, session=ex_after, cause="act", by="ses_closer",
                    env={"OPENCODE_SESSION_ID": "ses_closer"}, now=501.0,
                )
            close_result["done"] = True

        t_close2 = threading.Thread(target=_close_second_worker)
        t_close2.start()
        monkeypatch.setattr(os, "ftruncate", _observed_ftruncate)
        try:
            h.truncate_superseded_stdout(ex_after)
        finally:
            monkeypatch.setattr(os, "ftruncate", real_ftruncate)
        t_close2.join(timeout=5.0)
        assert close_result.get("done") is True
        assert (rd_after / "g000001" / "stdout.bin").stat().st_size == 0
        assert Room.over(eng1).session(ex_after, live=False)["data"]["live_state"] == "stopped"

        # 2. Retirement I/O error after successful publication: launch/resume stays operational & concrete error logged!
        exit_script, _ = _write_claude_child_script(tmp_path, "p4_exit", exit_after_emit=True)
        live_script, live_ready = _write_claude_child_script(tmp_path, "p4_live", exit_after_emit=False)

        def _p4_builder(gen_dir, *, generation, **kw):
            return {"argv": [sys.executable, "-u", str(exit_script if generation == 1 else live_script), str(generation)], "env": dict(os.environ)}

        h.launch_builder = _p4_builder

        async def _check_io_error_and_late_drain():
            tail_task = asyncio.create_task(channels.tail_tick(h))
            try:
                uid = str(uuid.uuid4())
                res1 = await h.launch(
                    native_uuid=uid, cwd=str(tmp_path), model="anthropic/claude-opus-4-6",
                    effort="high", system_prompt="P4 prompt", auto_initialize=False,
                )
                exec_id = res1["execution_id"]
                rd = Path(res1["run_dir"])
                (rd / "settings.json").write_text("{}", encoding="utf-8")
                (rd / "mcp.json").write_text('{"mcpServers":{}}', encoding="utf-8")
                (rd / "launch.json").write_text('{"argv":[]}', encoding="utf-8")
                with eng1.write("state") as tx:
                    session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-4-6")
                sess1 = h.sessions.get(uid)
                if sess1 is not None:
                    await asyncio.wait_for(sess1.drained_event.wait(), timeout=5.0)

                g1_out = rd / "g000001" / "stdout.bin"
                g1_orig = g1_out.read_bytes()
                assert len(g1_orig) > 0

                # Inject an EIO error specifically on os.ftruncate during resume!
                def _eio_ftruncate(_fd, _len):
                    raise OSError(errno.EIO, "simulated retirement I/O error")

                caplog.clear()
                with caplog.at_level(logging.WARNING, logger="claude_headless.host"):
                    monkeypatch.setattr(os, "ftruncate", _eio_ftruncate)
                    try:
                        res2 = await h.resume(
                            execution_id=exec_id, expect_generation=1, live_replacement=False,
                            model="anthropic/claude-opus-4-6", auto_initialize=False,
                        )
                    finally:
                        monkeypatch.setattr(os, "ftruncate", real_ftruncate)

                # Native gen 2 succeeded and remained operational despite retirement I/O error!
                assert res2["generation"] == 2
                assert g1_out.read_bytes() == g1_orig  # Unclaimed on failure
                assert any(
                    exec_id in rec.getMessage() and "g000001/stdout.bin" in rec.getMessage() and "simulated retirement I/O error" in rec.getMessage()
                    for rec in caplog.records
                )
                await _wait_for(lambda: live_ready.exists() and live_ready.read_text(encoding="utf-8") == "2", label="p4 g2 ready")
                await _wait_for(
                    lambda: (Room.over(eng1).session(exec_id, live=False)["data"]["read_offset"] or 0) > 0,
                    label="p4 g2 projected",
                )
                sess2 = h.sessions[uid]
                g2_out = rd / "g000002" / "stdout.bin"
                g2_bytes_before = g2_out.read_bytes()
                g2_offset_before = Room.over(eng1).session(exec_id, live=False)["data"]["read_offset"]

                # 3. Late/idempotent drain callback for g=1 while newer resident g=2 is active in h.sessions[uid]:
                # MUST retire g=1, MUST NOT truncate g=2, MUST NOT reset g=2 offset, MUST NOT pop h.sessions[uid]!
                class _LateStdin:
                    def close(self):
                        pass

                    async def wait_closed(self):
                        pass

                class _LateProc:
                    pid = 999888
                    stdin = _LateStdin()

                    async def wait(self):
                        return 0

                async def _ok():
                    return None

                late_g1 = host_mod.NativeSession(
                    h, sid=uid, execution_id=exec_id, generation=1, process=_LateProc(),
                    spool_path=str(g1_out), run_dir=str(rd / "g000001"), input_stream_known=False, boot_id=boot_id,
                )
                late_g1.tasks = [asyncio.create_task(_ok()), asyncio.create_task(_ok()), asyncio.create_task(_ok())]
                await late_g1.exited()
                assert late_g1.drained_event.is_set()
                assert g1_out.stat().st_size == 0  # Late callback idempotently retired g1!
                assert h.sessions.get(uid) is sess2  # Newer resident NOT popped!
                assert g2_out.read_bytes() == g2_bytes_before  # Current g2 stdout untouched!
                assert Room.over(eng1).session(exec_id, live=False)["data"]["read_offset"] >= g2_offset_before

                await h.stop_session(exec_id, 2, stop_grace_s=2.0, kill_grace_s=1.0)
                await asyncio.wait_for(sess2.drained_event.wait(), timeout=5.0)
            finally:
                tail_task.cancel()
                await asyncio.gather(tail_task, return_exceptions=True)

        asyncio.run(_check_io_error_and_late_drain())
    finally:
        h.close_stores()
        eng2.close()
        eng1.close()


def test_p7_locality_unknowns_symlinks_and_idempotent_repetition(tmp_path, monkeypatch, caplog):
    """P7: open helper touches only positively eligible existing regular stdout, creates nothing, writes zero state."""
    import logging

    _test_u3_host_fixture.bind_f1_and_f4_ownership(tmp_path, monkeypatch, name="_f1_p7_local")
    eng = _open_engine(tmp_path, with_login=True)
    boot_id = proc_mod._read_boot_id(proc_mod.BOOT_ID_PATH) or "boot-p7"
    h = host_mod.Host(root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=eng)

    def _insert(sid: str, *, engine: str = "claude", gen=2, drained=1, run_dir=None, spool=None, live_state="running"):
        with eng.write(_test_u3_host_fixture.start_write_modules()) as tx:
            session_writers.start(
                tx,
                core_row={
                    "id": sid, "engine": engine, "program": None, "socket": None, "parent": None,
                    "role": "worker", "model": None,
                    "requested_model": "anthropic/claude-opus-4-6" if engine == "claude" else "antigravity/gemini-4-neon",
                    "generation": 1, "pid": None, "pid_start": None, "boot_id": boot_id,
                    "binding_sha256": "f" * 64, "spool": None, "read_offset": None, "seat": None,
                    "holds_seat": 0, "covered_seq": 0, "program_kind": "freestanding",
                    "run_dir": run_dir or str(tmp_path / "placeholder-rundir"), "cwd": str(tmp_path),
                    "effort": "high", "close_on_done": 0,
                },
            )
            tx.execute(
                "UPDATE sessions SET generation=?, drained_generation=?, run_dir=?, spool=?, live_state=? WHERE id=?",
                (gen, drained, run_dir, spool, live_state, sid),
            )

    try:
        # Unrelated protected root on disk
        unrelated_rd = tmp_path / "unrelated-root"
        (unrelated_rd / "g000001").mkdir(parents=True)
        unrelated_out = unrelated_rd / "g000001" / "stdout.bin"
        unrelated_out.write_bytes(b"unrelated-protected")
        unrelated_ino = os.lstat(unrelated_out).st_ino

        # 1. Missing/null facts: null spool, null drained, null run_dir, closed session, unknown session id.
        rd_null_spool = tmp_path / "rd-null-spool"
        (rd_null_spool / "g000001").mkdir(parents=True)
        (rd_null_spool / "g000001" / "stdout.bin").write_bytes(b"null-spool-keep")
        _insert("cc-null-spool", gen=2, drained=1, run_dir=str(rd_null_spool), spool=None)

        rd_null_drain = tmp_path / "rd-null-drain"
        (rd_null_drain / "g000001").mkdir(parents=True)
        (rd_null_drain / "g000001" / "stdout.bin").write_bytes(b"null-drain-keep")
        _insert("cc-null-drain", gen=2, drained=None, run_dir=str(rd_null_drain), spool=str(rd_null_drain / "g000002" / "stdout.bin"))

        _insert("cc-null-rundir", gen=2, drained=1, run_dir=None, spool="/nonexistent/g000002/stdout.bin")

        rd_closed = tmp_path / "rd-closed"
        (rd_closed / "g000001").mkdir(parents=True)
        (rd_closed / "g000001" / "stdout.bin").write_bytes(b"closed-keep-for-f2")
        _insert("cc-closed", gen=2, drained=1, run_dir=str(rd_closed), spool=str(rd_closed / "g000002" / "stdout.bin"), live_state="stopped")

        # 2. Missing candidate file (must NOT be created!) and already-empty candidate file (idempotent!).
        rd_missing = tmp_path / "rd-missing"
        (rd_missing / "g000001").mkdir(parents=True)
        (rd_missing / "g000002").mkdir(parents=True)
        (rd_missing / "g000002" / "stdout.bin").write_bytes(b"")
        (rd_missing / "g000003").mkdir(parents=True)
        (rd_missing / "g000003" / "stdout.bin").write_bytes(b"current-g3")
        _insert("cc-missing-empty", gen=3, drained=2, run_dir=str(rd_missing), spool=str(rd_missing / "g000003" / "stdout.bin"))

        # 3. Symlink candidate pointing outside & FIFO candidate (must NOT follow symlink or block on FIFO!).
        outside_secret = tmp_path / "outside-secret.bin"
        outside_secret.write_bytes(b"DO-NOT-TRUNCATE-SYMLINK-TARGET")
        rd_special = tmp_path / "rd-special"
        (rd_special / "g000001").mkdir(parents=True)
        os.symlink(str(outside_secret), rd_special / "g000001" / "stdout.bin")
        (rd_special / "g000002").mkdir(parents=True)
        os.mkfifo(rd_special / "g000002" / "stdout.bin", 0o600)
        (rd_special / "g000003").mkdir(parents=True)
        (rd_special / "g000003" / "stdout.bin").write_bytes(b"current-g3")
        _insert("cc-special", gen=3, drained=2, run_dir=str(rd_special), spool=str(rd_special / "g000003" / "stdout.bin"))

        rows_before = [dict(r) for r in eng.read("SELECT * FROM sessions ORDER BY id")]
        with caplog.at_level(logging.WARNING, logger="claude_headless.host"):
            for target_id in (
                "cc-null-spool",
                "cc-null-drain",
                "cc-null-rundir",
                "cc-closed",
                "cc-missing-empty",
                "cc-special",
                "cc-does-not-exist",
            ):
                h.truncate_superseded_stdout(target_id)
                # Repeated call is equally idempotent.
                h.truncate_superseded_stdout(target_id)

        rows_after = [dict(r) for r in eng.read("SELECT * FROM sessions ORDER BY id")]
        assert rows_after == rows_before  # Zero managed-state writes!

        assert (rd_null_spool / "g000001" / "stdout.bin").read_bytes() == b"null-spool-keep"
        assert (rd_null_drain / "g000001" / "stdout.bin").read_bytes() == b"null-drain-keep"
        assert (rd_closed / "g000001" / "stdout.bin").read_bytes() == b"closed-keep-for-f2"
        assert not (rd_missing / "g000001" / "stdout.bin").exists()  # Never created!
        assert (rd_missing / "g000002" / "stdout.bin").stat().st_size == 0
        assert (rd_missing / "g000003" / "stdout.bin").read_bytes() == b"current-g3"
        assert outside_secret.read_bytes() == b"DO-NOT-TRUNCATE-SYMLINK-TARGET"
        assert stat.S_ISFIFO(os.lstat(rd_special / "g000002" / "stdout.bin").st_mode)
        assert (rd_special / "g000003" / "stdout.bin").read_bytes() == b"current-g3"
        assert unrelated_out.read_bytes() == b"unrelated-protected" and os.lstat(unrelated_out).st_ino == unrelated_ino
    finally:
        h.close_stores()
        eng.close()


def test_r01_busy_store_does_not_stall_event_loop(tmp_path, monkeypatch):
    """R-01: busy state write lock in truncate_superseded_stdout must not stall the event loop at Host.resume, Runtime._attach, or adoption.start."""
    import threading
    import time

    _test_u3_host_fixture.bind_f1_and_f4_ownership(tmp_path, monkeypatch, name="_f1_r01_offloop")
    monkeypatch.setattr(
        host_mod.close_task.census,
        "by_binding",
        lambda sid, gen, **kw: {"processes": [], "unknown_proc_entries": []},
    )
    eng_path = tmp_path / "engine.sqlite3"
    eng = _open_engine(tmp_path, with_login=True)
    eng2 = EngineStore.open(eng_path)
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)

    claude_exit, _ = _write_claude_child_script(tmp_path, "r01_claude_exit", exit_after_emit=True)
    claude_live, claude_ready = _write_claude_child_script(tmp_path, "r01_claude_live", exit_after_emit=False)

    def claude_builder(gen_dir, *, generation, **kw):
        script = claude_exit if generation == 1 else claude_live
        return {"argv": [sys.executable, "-u", str(script), str(generation)], "env": dict(os.environ)}

    neon_exit, neon_exit_ready = _write_neon_child_script(tmp_path, "r01_neon_exit", exit_after_emit=True)
    neon_live, neon_live_ready = _write_neon_child_script(tmp_path, "r01_neon_live", exit_after_emit=False)

    def neon_builder(*, execution_id, generation, run_dir, host_socket, binding, add_dirs=()):
        sid = execution_id[4:]
        unit = antigravity.neon_scope_unit_name(sid, generation)
        ev_file = cgroup_root / "engine-room.slice" / unit / "cgroup.events"
        script = neon_exit if generation == 1 else neon_live
        return {
            "argv": [sys.executable, "-u", str(script), str(generation), str(ev_file)],
            "env": dict(os.environ),
            "mcp_servers": [],
        }

    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        auth_reader=_fake_auth_reader,
        bound_usage_reader=_fake_bound_usage_reader,
        launch_builder=claude_builder,
        agy_launch_builder=neon_builder,
        agy_scope_spawner=_fake_scope_spawner(cgroup_root),
        cgroup_root=cgroup_root,
    )
    h_adopt = host_mod.Host(
        root=tmp_path / "host-adopt",
        socket_path=tmp_path / "host-adopt.sock",
        engine_store=eng,
        auth_reader=_fake_auth_reader,
        bound_usage_reader=_fake_bound_usage_reader,
    )

    hold_s = 0.45

    def _install_busy_probe(target_host: host_mod.Host, active: dict[str, str | None], records: list[dict[str, object]]):
        orig = target_host.truncate_superseded_stdout

        def _wrapped(execution_id: str) -> None:
            label = active.get("label")
            target_exec = active.get("exec_id")
            if label is None or execution_id != target_exec:
                orig(execution_id)
                return
            lock_held = threading.Event()
            timings: dict[str, float] = {}

            def _hold_write_lock() -> None:
                with eng2.write("state"):
                    timings["hold_start"] = time.monotonic()
                    lock_held.set()
                    time.sleep(hold_s)
                    timings["hold_end"] = time.monotonic()

            holder = threading.Thread(target=_hold_write_lock)
            holder.start()
            assert lock_held.wait(timeout=5.0), f"failed to acquire busy-store write lock for {label}"
            call_start = time.monotonic()
            try:
                orig(execution_id)
            finally:
                call_end = time.monotonic()
                holder.join(timeout=5.0)
                assert not holder.is_alive()
            call_idx = sum(1 for r in records if r["label"] == label) + 1
            records.append(
                {
                    "label": label,
                    "call_index": call_idx,
                    "exec_id": execution_id,
                    "hold_start": timings["hold_start"],
                    "hold_end": timings["hold_end"],
                    "call_start": call_start,
                    "call_end": call_end,
                }
            )

        monkeypatch.setattr(target_host, "truncate_superseded_stdout", _wrapped)

    async def _run_with_heartbeat(coro):
        stop_ev = asyncio.Event()
        ticks: list[float] = []

        async def _beat() -> None:
            while not stop_ev.is_set():
                ticks.append(time.monotonic())
                await asyncio.sleep(0.01)

        beat_task = asyncio.create_task(_beat())
        await asyncio.sleep(0.02)
        try:
            result = await coro
        finally:
            stop_ev.set()
            await beat_task
        return result, ticks

    def _evaluate_stalls(
        records: list[dict[str, object]], ticks: list[float], stalls: list[str]
    ) -> None:
        for rec in records:
            hold_start = float(rec["hold_start"])
            hold_end = float(rec["hold_end"])
            call_end = float(rec["call_end"])
            assert call_end >= hold_end - 0.02, (
                f"{rec['label']}#{rec['call_index']} returned before busy lock released "
                f"(call_end={call_end:.3f}, hold_end={hold_end:.3f})"
            )
            window_ticks = [t for t in ticks if hold_start + 0.02 <= t <= hold_end - 0.02]
            pts = [hold_start, *window_ticks, hold_end]
            max_gap = max(b - a for a, b in zip(pts, pts[1:]))
            if len(window_ticks) < 5 or max_gap >= 0.25:
                stalls.append(
                    f"{rec['label']}#{rec['call_index']}: ticks={len(window_ticks)}, "
                    f"max_gap={max_gap:.3f}s, hold={hold_end - hold_start:.3f}s"
                )

    async def scenario():
        tail_task = asyncio.create_task(channels.tail_tick(h))
        active: dict[str, str | None] = {"label": None, "exec_id": None}
        all_records: list[dict[str, object]] = []
        stalls: list[str] = []
        _install_busy_probe(h, active, all_records)
        _install_busy_probe(h_adopt, active, all_records)

        reap_targets: dict[tuple[str, int], object] = {}
        real_stop = host_mod.close_task.stop_generation

        async def _stop_and_reap(owner, session_id, generation, **kwargs):
            result = await real_stop(owner, session_id, generation, **kwargs)
            proc_obj = reap_targets.pop((session_id, generation), None)
            if proc_obj is not None:
                await proc_obj.wait()
            return result

        monkeypatch.setattr(host_mod.close_task, "stop_generation", _stop_and_reap)

        try:
            # 1. Host.resume (both calls: nonresident replacement drain + post-publication)
            uid_c = str(uuid.uuid4())
            res_c1 = await h.launch(
                native_uuid=uid_c,
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="R01 Claude prompt",
                auto_initialize=False,
            )
            exec_id_c = res_c1["execution_id"]
            rd_c = Path(res_c1["run_dir"])
            (rd_c / "settings.json").write_text("{}", encoding="utf-8")
            (rd_c / "mcp.json").write_text('{"mcpServers":{}}', encoding="utf-8")
            (rd_c / "launch.json").write_text('{"argv":[]}', encoding="utf-8")
            sess_c1 = h.sessions.get(uid_c)
            if sess_c1 is not None:
                await asyncio.wait_for(sess_c1.drained_event.wait(), timeout=5.0)
            with eng.write("state") as tx:
                session_writers.confirm_model(tx, session=exec_id_c, generation=1, model="anthropic/claude-opus-4-6")

            res_c2 = await h.resume(
                execution_id=exec_id_c,
                expect_generation=1,
                live_replacement=False,
                model="anthropic/claude-opus-4-6",
                auto_initialize=False,
            )
            assert res_c2["generation"] == 2
            await _wait_for(lambda: claude_ready.exists() and claude_ready.read_text(encoding="utf-8") == "2", label="claude g2 ready")
            await _wait_for(
                lambda: (Room.over(eng).session(exec_id_c, live=False)["data"]["read_offset"] or 0) > 0,
                label="claude g2 stdout projected",
            )
            # Re-populate g1 stdout (missed retirement) and detach g2 so Host.resume exercises BOTH call sites!
            c_g1_out = rd_c / "g000001" / "stdout.bin"
            c_g2_out = rd_c / "g000002" / "stdout.bin"
            c_g1_out.write_bytes(b"claude-g1-missed-before-g3\n")
            assert c_g2_out.stat().st_size > 0
            sess_c2 = h.sessions.pop(uid_c)
            for t in sess_c2.tasks:
                t.cancel()
            await asyncio.gather(*sess_c2.tasks, return_exceptions=True)
            sess_c2.process.close_readers()
            reap_targets[(exec_id_c, 2)] = sess_c2.process

            before_c = len(all_records)
            active["label"] = "Host.resume"
            active["exec_id"] = exec_id_c
            try:
                res_c3, ticks_c = await _run_with_heartbeat(
                    h.resume(
                        execution_id=exec_id_c,
                        expect_generation=2,
                        live_replacement=True,
                        model="anthropic/claude-opus-4-6",
                        auto_initialize=False,
                        stop_grace_s=2.0,
                        kill_grace_s=1.0,
                    )
                )
            finally:
                active["label"] = None
                active["exec_id"] = None
            assert res_c3["generation"] == 3
            c_recs = all_records[before_c:]
            assert len(c_recs) == 2, f"expected 2 Host.resume calls, got {c_recs!r}"
            assert c_g1_out.stat().st_size == 0
            assert c_g2_out.stat().st_size == 0
            _evaluate_stalls(c_recs, ticks_c, stalls)

            sess_c3 = h.sessions.get(uid_c)
            if sess_c3 is not None:
                await h.stop_session(exec_id_c, 3, stop_grace_s=2.0, kill_grace_s=1.0)
                await asyncio.wait_for(sess_c3.drained_event.wait(), timeout=5.0)

            # 2. Runtime._attach (both calls: nonresident replacement drain + post-publication)
            uid_n = str(uuid.uuid4())
            res_n1 = await h.antigravity.launch(
                native_uuid=uid_n,
                cwd=str(tmp_path),
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                system_prompt="R01 Neon prompt",
                auto_setup=False,
            )
            exec_id_n = res_n1["execution_id"]
            rd_n = Path(res_n1["run_dir"])
            await _wait_for(lambda: neon_exit_ready.exists(), label="neon g1 ready")
            sess_n1 = h.antigravity.sessions.get(uid_n)
            if sess_n1 is not None:
                await asyncio.wait_for(sess_n1.drained_event.wait(), timeout=5.0)
            with eng.write("state") as tx:
                session_writers.confirm_model(tx, session=exec_id_n, generation=1, model="antigravity/gemini-4-neon")

            res_n2 = await h.antigravity.resume(
                execution_id=exec_id_n,
                expect_generation=1,
                live_replacement=False,
                model="antigravity/gemini-4-neon",
                auto_setup=False,
            )
            assert res_n2["generation"] == 2
            await _wait_for(lambda: neon_live_ready.exists() and neon_live_ready.read_text(encoding="utf-8") == "2", label="neon g2 ready")
            await _wait_for(
                lambda: (Room.over(eng).session(exec_id_n, live=False)["data"]["read_offset"] or 0) > 0,
                label="neon g2 stdout projected",
            )
            # Re-populate g1 stdout and detach g2 so Runtime._attach exercises BOTH call sites!
            n_g1_out = rd_n / "g000001" / "stdout.bin"
            n_g2_out = rd_n / "g000002" / "stdout.bin"
            n_g1_out.write_bytes(b"neon-g1-missed-before-g3\n")
            assert n_g2_out.stat().st_size > 0
            sess_n2 = h.antigravity.sessions.pop(uid_n)
            for t in sess_n2.tasks:
                t.cancel()
            await asyncio.gather(*sess_n2.tasks, return_exceptions=True)
            sess_n2.process.close_readers()
            reap_targets[(exec_id_n, 2)] = sess_n2.process

            before_n = len(all_records)
            active["label"] = "Runtime._attach"
            active["exec_id"] = exec_id_n
            try:
                res_n3, ticks_n = await _run_with_heartbeat(
                    h.antigravity.resume(
                        execution_id=exec_id_n,
                        expect_generation=2,
                        live_replacement=True,
                        model="antigravity/gemini-4-neon",
                        auto_setup=False,
                        stop_grace_s=2.0,
                        kill_grace_s=1.0,
                    )
                )
            finally:
                active["label"] = None
                active["exec_id"] = None
            assert res_n3["generation"] == 3
            n_recs = all_records[before_n:]
            assert len(n_recs) == 2, f"expected 2 Runtime._attach calls, got {n_recs!r}"
            assert n_g1_out.stat().st_size == 0
            assert n_g2_out.stat().st_size == 0
            _evaluate_stalls(n_recs, ticks_n, stalls)

            await h.antigravity.close(execution_id=exec_id_n, generation=3, stop_grace_s=2.0, kill_grace_s=1.0)
            sess_n3 = h.antigravity.sessions.get(uid_n)
            if sess_n3 is not None:
                await asyncio.wait_for(sess_n3.drained_event.wait(), timeout=5.0)

            # 3. adoption.start (1 call per eligible running session)
            boot_id = proc_mod._read_boot_id(proc_mod.BOOT_ID_PATH) or "boot-r01"
            uid_a = str(uuid.uuid4())
            exec_id_a = f"cc-{uid_a}"
            rd_a = tmp_path / "rd-r01-adopt"
            (rd_a / "g000001").mkdir(parents=True)
            (rd_a / "g000002").mkdir(parents=True)
            a_g1_out = rd_a / "g000001" / "stdout.bin"
            a_g2_out = rd_a / "g000002" / "stdout.bin"
            a_g1_out.write_bytes(b"adopt-g1-missed-before-start\n")
            a_g2_out.write_bytes(b"adopt-g2-current\n")
            with eng.write(_test_u3_host_fixture.start_write_modules()) as tx:
                session_writers.start(
                    tx,
                    core_row={
                        "id": exec_id_a, "engine": "claude", "program": None, "socket": None, "parent": None,
                        "role": "worker", "model": None,
                        "requested_model": "anthropic/claude-opus-4-6", "generation": 1,
                        "pid": None, "pid_start": None, "boot_id": boot_id, "binding_sha256": "a" * 64,
                        "spool": None, "read_offset": None, "seat": None, "holds_seat": 0,
                        "covered_seq": 0, "program_kind": "freestanding", "run_dir": str(rd_a),
                        "cwd": str(tmp_path), "effort": "high", "close_on_done": 0,
                    },
                )
                tx.execute(
                    "UPDATE sessions SET generation = 2, drained_generation = 2, spool = ? WHERE id = ?",
                    (str(a_g2_out), exec_id_a),
                )

            before_a = len(all_records)
            active["label"] = "adoption.start"
            active["exec_id"] = exec_id_a
            try:
                _, ticks_a = await _run_with_heartbeat(adoption.start(h_adopt))
            finally:
                active["label"] = None
                active["exec_id"] = None
            a_recs = all_records[before_a:]
            assert len(a_recs) == 1, f"expected 1 adoption.start call, got {a_recs!r}"
            assert a_g1_out.stat().st_size == 0
            assert a_g2_out.read_bytes() == b"adopt-g2-current\n"
            _evaluate_stalls(a_recs, ticks_a, stalls)

            assert len(all_records) == 5, f"expected 5 total probed calls across all 3 functions, got {len(all_records)}"
            assert not stalls, "busy store stalled the host event loop:\n  " + "\n  ".join(stalls)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h_adopt.close_stores()
        h.close_stores()
        eng2.close()
        eng.close()


def test_r01_neon_silent_exit_during_busy_post_pub_wait_raises_and_frees_spawn_lock(tmp_path, monkeypatch):
    """R-01 amend ([ap:RB85L9]): Neon resume with setup_acp on, busy store at second call, and silent child exit during hold must raise process_gone promptly and free spawn_lock."""
    import threading
    import time

    eng_path = tmp_path / "engine.sqlite3"
    eng = _open_engine(tmp_path, with_login=False)
    eng2 = EngineStore.open(eng_path)
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)

    g1_script, g1_ready = _write_neon_child_script(tmp_path, "r01_amend_neon_g1", exit_after_emit=True)
    g2_die_gate = tmp_path / "r01_amend_g2_die.gate"
    g2_silent_script = tmp_path / "r01_amend_neon_g2_silent.py"
    # Critically prints NOTHING on stdout so stdout reader commits no frame behind host-db before exited runs.
    g2_silent_script.write_text(
        "import pathlib, sys, time\n"
        "cg_events = pathlib.Path(sys.argv[1])\n"
        "die_gate = pathlib.Path(sys.argv[2])\n"
        "while not die_gate.exists():\n"
        "    time.sleep(0.01)\n"
        "if cg_events.exists():\n"
        "    cg_events.write_text('populated 0\\nfrozen 0\\n', encoding='utf-8')\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )

    def builder(*, execution_id, generation, run_dir, host_socket, binding, add_dirs=()):
        sid = execution_id[4:]
        unit = antigravity.neon_scope_unit_name(sid, generation)
        ev_file = cgroup_root / "engine-room.slice" / unit / "cgroup.events"
        if generation == 1:
            return {
                "argv": [sys.executable, "-u", str(g1_script), str(generation), str(ev_file)],
                "env": dict(os.environ),
                "mcp_servers": [],
            }
        return {
            "argv": [sys.executable, "-u", str(g2_silent_script), str(ev_file), str(g2_die_gate)],
            "env": dict(os.environ),
            "mcp_servers": [],
        }

    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        agy_launch_builder=builder,
        agy_scope_spawner=_fake_scope_spawner(cgroup_root),
        cgroup_root=cgroup_root,
    )

    hold_s = 0.6

    async def scenario():
        tail_task = asyncio.create_task(channels.tail_tick(h))
        unrelated_uid: str | None = None
        unrelated_exec_id: str | None = None
        try:
            uid = str(uuid.uuid4())
            cid = str(uuid.uuid4())
            res1 = await h.antigravity.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                system_prompt="R01 amend Neon prompt",
                auto_setup=False,
            )
            exec_id = res1["execution_id"]
            rd = Path(res1["run_dir"])
            await _wait_for(lambda: g1_ready.exists(), label="neon g1 ready")
            sess1 = h.antigravity.sessions.get(uid)
            if sess1 is not None:
                await asyncio.wait_for(sess1.drained_event.wait(), timeout=5.0)
            with eng.write("state") as tx:
                session_writers.confirm_model(tx, session=exec_id, generation=1, model="antigravity/gemini-4-neon")
                tx.execute("UPDATE sessions SET engine_session_id = ? WHERE id = ?", (cid, exec_id))

            g1_out = rd / "g000001" / "stdout.bin"
            assert g1_out.stat().st_size > 0

            # Hold engine.sqlite3 state write lock during the second call in Runtime._attach and let gen 2 exit silently.
            orig_truncate = h.truncate_superseded_stdout
            probe_calls: list[dict[str, float]] = []
            hold_used = False

            def _wrapped_truncate(target_id: str) -> None:
                nonlocal hold_used
                if target_id != exec_id or hold_used:
                    orig_truncate(target_id)
                    return
                hold_used = True
                lock_held = threading.Event()
                timings: dict[str, float] = {}

                def _hold() -> None:
                    with eng2.write("state"):
                        timings["hold_start"] = time.monotonic()
                        lock_held.set()
                        g2_die_gate.write_text("exit", encoding="utf-8")
                        time.sleep(hold_s)
                        timings["hold_end"] = time.monotonic()

                holder = threading.Thread(target=_hold)
                holder.start()
                assert lock_held.wait(timeout=5.0)
                try:
                    orig_truncate(target_id)
                finally:
                    timings["call_end"] = time.monotonic()
                    holder.join(timeout=5.0)
                    assert not holder.is_alive()
                probe_calls.append(timings)

            monkeypatch.setattr(h, "truncate_superseded_stdout", _wrapped_truncate)

            resume_task = asyncio.create_task(
                h.antigravity.resume(
                    execution_id=exec_id,
                    expect_generation=1,
                    live_replacement=False,
                    model="antigravity/gemini-4-neon",
                    auto_setup=True,
                    stop_grace_s=2.0,
                    kill_grace_s=1.0,
                )
            )
            done, _ = await asyncio.wait({resume_task}, timeout=2.5)
            if not done:
                lock_held_while_hung = h.antigravity.spawn_lock.locked()
                resume_task.cancel()
                await asyncio.gather(resume_task, return_exceptions=True)
                pytest.fail(
                    "Neon Runtime._attach hung in setup_acp after silent child exit during busy post-pub wait "
                    f"(spawn_lock.locked()={lock_held_while_hung})"
                )

            with pytest.raises(host_mod.SendBusy) as exc_info:
                resume_task.result()
            assert exc_info.value.code == "process_gone"
            assert not h.antigravity.spawn_lock.locked()
            assert len(probe_calls) == 1
            assert probe_calls[0]["call_end"] >= probe_calls[0]["hold_end"] - 0.02
            assert g1_out.stat().st_size == 0
            assert (rd / "g000002" / "stdout.bin").stat().st_size == 0

            # Verify another unrelated Neon start can acquire spawn_lock promptly without hanging.
            unrelated_uid = str(uuid.uuid4())
            unrelated_res = await asyncio.wait_for(
                h.antigravity.launch(
                    native_uuid=unrelated_uid,
                    cwd=str(tmp_path),
                    model="antigravity/gemini-4-neon",
                    effort="xhigh",
                    system_prompt="Unrelated Neon start",
                    auto_setup=False,
                ),
                timeout=3.0,
            )
            unrelated_exec_id = unrelated_res["execution_id"]
            assert unrelated_res["generation"] == 1
            sess_u = h.antigravity.sessions.get(unrelated_uid)
            if sess_u is not None:
                await asyncio.wait_for(sess_u.drained_event.wait(), timeout=5.0)
        finally:
            if unrelated_uid is not None and unrelated_exec_id is not None:
                sess_u = h.antigravity.sessions.get(unrelated_uid)
                if sess_u is not None:
                    await h.antigravity.close(execution_id=unrelated_exec_id, generation=1, stop_grace_s=2.0, kill_grace_s=1.0)
                    await asyncio.wait_for(sess_u.drained_event.wait(), timeout=5.0)
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng2.close()
        eng.close()



