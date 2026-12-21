"""Unit 3 3b (U3-P1, U3-P7) tests: host writes sessions in engine.sqlite3, R32-1 fence, Neon scope spawn."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import types
from typing import Any
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import _test_u3_host_fixture
from claude_headless import accounts, antigravity, close_task, host as host_mod
from engine.state import messages, process as proc_mod, sessions as session_writers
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


def _bind_f1_x1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str = "_test_u3_state_f1") -> None:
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


def _make_host(tmp_path: Path, eng: EngineStore, **kw) -> host_mod.Host:
    return host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        auth_reader=_fake_auth_reader,
        bound_usage_reader=_fake_bound_usage_reader,
        **kw,
    )


def _fake_claude_script(tmp_path: Path, *, applied_model: str = "claude-opus-4-6") -> Path:
    script = tmp_path / "fake_claude.py"
    script.write_text(
        "import json, sys\n"
        f"MODEL = {applied_model!r}\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('type') == 'control_request':\n"
        "        rid = msg['request_id']\n"
        "        sub = msg['request']['subtype']\n"
        "        if sub == 'initialize':\n"
        "            resp = {'type':'control_response','response':{'subtype':'success','request_id':rid,'response':{}}}\n"
        "            print(json.dumps(resp), flush=True)\n"
        "        elif sub == 'get_settings':\n"
        "            body = {'applied':{'model':MODEL,'effort':'high','apiProvider':'firstParty'},'errors':[],'withheld':False,'served_settings_state':'ok','sources':[{'source':'flagSettings'}]}\n"
        "            resp = {'type':'control_response','response':{'subtype':'success','request_id':rid,'response':body}}\n"
        "            print(json.dumps(resp), flush=True)\n"
        "    elif msg.get('type') == 'user':\n"
        "        ev = {'type':'assistant','message':{'model':MODEL,'usage':{'input_tokens':120,'cache_read_input_tokens':30}}}\n"
        "        print(json.dumps(ev), flush=True)\n",
        encoding="utf-8",
    )
    return script


def _claude_builder(script: Path):
    def _build(gen_dir, **kw):
        return {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ)}

    return _build


async def _wait_until(predicate, *, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("condition timed out")
        await asyncio.sleep(0.02)


def test_spawn_writes_session_row_with_model(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_spawn_model")
    eng = _open_engine(tmp_path)
    script = _fake_claude_script(tmp_path, applied_model="claude-opus-4-6")
    h = _make_host(
        tmp_path,
        eng,
        launch_builder=_claude_builder(script),
    )

    async def scenario():
        tail_task = asyncio.create_task(host_mod.channels.tail_tick(h))
        try:
            uid = str(uuid.uuid4())
            res = await h.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="",
                role="worker",
                auto_initialize=True,
            )
            exec_id = res["execution_id"]

            def _confirmed() -> bool:
                rows = eng.read("SELECT model, pid, pid_start, spool, read_offset FROM sessions WHERE id = ?", (exec_id,))
                return bool(rows and rows[0]["model"] == "anthropic/claude-opus-4-6")

            await _wait_until(_confirmed)
            row = eng.read("SELECT * FROM sessions WHERE id = ?", (exec_id,))[0]
            assert row["engine"] == "claude"
            assert row["generation"] == 1
            assert row["model"] == "anthropic/claude-opus-4-6"
            assert row["requested_model"] == "anthropic/claude-opus-4-6"
            assert row["cwd"] == str(tmp_path)
            assert row["effort"] == "high"
            assert row["pid"] == res["pid"]
            assert isinstance(row["pid_start"], int) and row["pid_start"] > 0
            assert row["spool"] == res["spool"]
            assert row["read_offset"] > 0
            assert row["run_dir"] == str(tmp_path / "host" / uid)
            # The App's conversation reader requires the native session UUID on the row (it was never written
            # for Claude until Manager-Session-438; every App conversation read answered 400).
            assert row["engine_session_id"] == uid

            # host.sqlite3 holds strictly restart tables — zero session/receipt/meta tables.
            host_tables = {
                r["name"]
                for r in h.store.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            assert host_tables == {"restart_operations", "restart_drained_streams"}

            await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
            sess = h.sessions.get(uid)
            if sess is not None:
                await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_generation_before_pid_with_carries(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_gen_carries")
    eng = _open_engine(tmp_path)
    script = _fake_claude_script(tmp_path, applied_model="claude-opus-4-6")
    observed_mid_spawn: dict[str, Any] = {}

    def inspecting_builder(gen_dir, **kw):
        if kw.get("generation") == 2:
            rows = eng.read("SELECT * FROM sessions WHERE id = ?", (f"cc-{kw['native_uuid']}",))
            carry_rows = eng.read("SELECT kind, carry_of, state FROM messages WHERE kind = 'carry'")
            observed_mid_spawn["row"] = dict(rows[0])
            observed_mid_spawn["carries"] = [dict(r) for r in carry_rows]
        return {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ)}

    h = _make_host(
        tmp_path,
        eng,
        launch_builder=inspecting_builder,
    )

    async def scenario():
        tail_task = asyncio.create_task(host_mod.channels.tail_tick(h))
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
            sess1 = h.sessions[uid]
            # Seed a sender and an uncovered passed message on generation 1.
            with eng.write("state") as tx:
                session_writers.start(
                    tx,
                    core_row={
                        "id": "ses_sender",
                        "engine": "opencode",
                        "program": None,
                        "socket": None,
                        "parent": None,
                        "role": "worker",
                        "model": None,
                        "requested_model": "gpt-6",
                        "generation": None,
                        "pid": None,
                        "pid_start": None,
                        "boot_id": None,
                        "binding_sha256": None,
                        "spool": None,
                        "read_offset": None,
                        "seat": None,
                        "holds_seat": 0,
                        "covered_seq": 0,
                        "program_kind": "freestanding",
                        "run_dir": None,
                        "close_on_done": 0,
                    },
                )
                msg, _ = messages.insert_message(
                    tx,
                    key="carry-src-1",
                    kind="steer",
                    sender="ses_sender",
                    to=exec_id,
                    body="carry me",
                    delivery="steer",
                )
                tx.execute(
                    "UPDATE messages SET state = 'passed', passed_to = ?, generation = 1, passed_seq = 1 WHERE id = ?",
                    (exec_id, msg["id"]),
                )
                session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-4-6")

            # Stop and drain generation 1 cleanly, then resume into generation 2.
            await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
            await asyncio.wait_for(sess1.drained_event.wait(), timeout=5.0)

            res2 = await h.resume(
                execution_id=exec_id,
                expect_generation=1,
                model="anthropic/claude-opus-4-6",
                auto_initialize=False,
            )
            assert res2["generation"] == 2
            assert len(res2["carries"]) == 1
            # Before g=2 spawned, sessions already had generation=2, pid=NULL, model=NULL AND the carry row existed!
            mid = observed_mid_spawn["row"]
            assert mid["generation"] == 2
            assert mid["pid"] is None
            assert mid["pid_start"] is None
            assert mid["model"] is None
            assert len(observed_mid_spawn["carries"]) == 1
            assert observed_mid_spawn["carries"][0]["kind"] == "carry"

            sess2 = h.sessions.get(uid)
            await h.stop_session(exec_id, 2, stop_grace_s=1.0, kill_grace_s=1.0)
            if sess2 is not None:
                await asyncio.wait_for(sess2.drained_event.wait(), timeout=5.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_r32_1_active_and_pre_spawn_drain_output_commit_fence(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_r32_fence")
    eng = _open_engine(tmp_path)
    try:
        g1_spool = str(tmp_path / "g1" / "stdout.bin")
        g2_spool = str(tmp_path / "g2" / "stdout.bin")
        with eng.write("state") as tx:
            session_writers.start(
                tx,
                core_row={
                    "id": "cc-r32-1",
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
                    "boot_id": "boot-a",
                    "binding_sha256": "b" * 64,
                    "spool": None,
                    "read_offset": None,
                    "seat": None,
                    "holds_seat": 0,
                    "covered_seq": 0,
                    "program_kind": "freestanding",
                    "run_dir": str(tmp_path),
                    "cwd": str(tmp_path),
                    "effort": "high",
                    "close_on_done": 0,
                },
            )
            session_writers.record_process(tx, session="cc-r32-1", generation=1, pid=4242, pid_start=100, spool=g1_spool)
            # Case (a): active spawned generation k=1 commits cleanly.
            r1 = session_writers.record_output(
                tx,
                session="cc-r32-1",
                spool_generation=1,
                spool_path=g1_spool,
                read_offset=128,
                context_tokens=500,
            )
            assert r1["updated"] is True
            # Wrong spool path matches 0 rows.
            r_bad_path = session_writers.record_output(
                tx,
                session="cc-r32-1",
                spool_generation=1,
                spool_path=g2_spool,
                read_offset=200,
            )
            assert r_bad_path["updated"] is False

            # Advance generation to g=2 with live_replacement=True (pid=NULL, g1's spool/read_offset kept).
            session_writers.next_generation(
                tx,
                session="cc-r32-1",
                expected_generation=1,
                boot_id="boot-a",
                binding_sha256="c" * 64,
                requested_model="anthropic/claude-opus-4-6",
                live_replacement=True,
                current_boot_id="boot-a",
            )
            # Case (b): pre-spawn drain of replaced k=1 while generation=2 AND pid IS NULL commits cleanly!
            r2 = session_writers.record_output(
                tx,
                session="cc-r32-1",
                spool_generation=1,
                spool_path=g1_spool,
                read_offset=256,
                context_tokens=900,
            )
            assert r2["updated"] is True
            row = tx.execute("SELECT generation, pid, spool, read_offset, context_tokens FROM sessions WHERE id = 'cc-r32-1'").fetchone()
            assert (row["generation"], row["pid"], row["spool"], row["read_offset"], row["context_tokens"]) == (
                2,
                None,
                g1_spool,
                256,
                900,
            )
            # Once drained_generation=1 commits, further writes for k=1 match 0 rows.
            session_writers.record_drained(tx, session="cc-r32-1", generation=1)
            r3 = session_writers.record_output(
                tx,
                session="cc-r32-1",
                spool_generation=1,
                spool_path=g1_spool,
                read_offset=512,
            )
            assert r3["updated"] is False
    finally:
        eng.close()


def test_spawn_writes_new_spool_and_atomic_read_offset_zero(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_atomic_offset")
    eng = _open_engine(tmp_path)
    script = _fake_claude_script(tmp_path)
    h = _make_host(
        tmp_path,
        eng,
        launch_builder=_claude_builder(script),
    )

    async def scenario():
        tail_task = asyncio.create_task(host_mod.channels.tail_tick(h))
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
            g1_spool = res1["spool"]
            with eng.write("state") as tx:
                session_writers.record_output(
                    tx,
                    session=exec_id,
                    spool_generation=1,
                    spool_path=g1_spool,
                    read_offset=777,
                )
            sess1 = h.sessions[uid]
            await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
            await asyncio.wait_for(sess1.drained_event.wait(), timeout=5.0)

            res2 = await h.resume(
                execution_id=exec_id,
                expect_generation=1,
                model="anthropic/claude-opus-4-6",
                auto_initialize=False,
            )
            row = eng.read("SELECT generation, spool, read_offset FROM sessions WHERE id = ?", (exec_id,))[0]
            assert row["generation"] == 2
            assert row["spool"] == res2["spool"]
            assert row["spool"] != g1_spool
            assert row["read_offset"] == 0

            sess2 = h.sessions.get(uid)
            await h.stop_session(exec_id, 2, stop_grace_s=1.0, kill_grace_s=1.0)
            if sess2 is not None:
                await asyncio.wait_for(sess2.drained_event.wait(), timeout=5.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_late_callback_for_old_generation_writes_nothing(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_late_cb")
    eng = _open_engine(tmp_path)
    try:
        g1_spool = str(tmp_path / "g1" / "stdout.bin")
        g2_spool = str(tmp_path / "g2" / "stdout.bin")
        with eng.write("state") as tx:
            session_writers.start(
                tx,
                core_row={
                    "id": "cc-late",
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
                    "boot_id": "boot-1",
                    "binding_sha256": "a" * 64,
                    "spool": None,
                    "read_offset": None,
                    "seat": None,
                    "holds_seat": 0,
                    "covered_seq": 0,
                    "program_kind": "freestanding",
                    "run_dir": str(tmp_path),
                    "cwd": str(tmp_path),
                    "effort": "high",
                    "close_on_done": 0,
                },
            )
            session_writers.record_process(tx, session="cc-late", generation=1, pid=111, pid_start=11, spool=g1_spool)
            session_writers.record_drained(tx, session="cc-late", generation=1)
            session_writers.next_generation(
                tx,
                session="cc-late",
                expected_generation=1,
                boot_id="boot-1",
                binding_sha256="b" * 64,
                requested_model="anthropic/claude-opus-4-6",
                current_boot_id="boot-1",
            )
            session_writers.record_process(tx, session="cc-late", generation=2, pid=222, pid_start=22, spool=g2_spool)
            session_writers.record_output(tx, session="cc-late", spool_generation=2, spool_path=g2_spool, read_offset=40, context_tokens=300)

            # Late callback from g=1 tries to overwrite read_offset, context_tokens, and clear_claude_model.
            late = session_writers.record_output(
                tx,
                session="cc-late",
                spool_generation=1,
                spool_path=g1_spool,
                read_offset=999,
                context_tokens=1,
                clear_claude_model=True,
            )
            assert late == {"updated": False, "neon_replies_updated": 0}
            row = tx.execute("SELECT generation, spool, read_offset, context_tokens FROM sessions WHERE id = 'cc-late'").fetchone()
            assert (row["generation"], row["spool"], row["read_offset"], row["context_tokens"]) == (2, g2_spool, 40, 300)
    finally:
        eng.close()


def test_neon_post_drain_scope_clear_keeps_the_real_drain_proof_after_a_stop(tmp_path):
    eng = _open_engine(tmp_path)
    try:
        scope_g1 = "/engine-room.slice/oc-neon-s1-g1.scope"
        g1_spool = str(tmp_path / "g1" / "stdout.bin")
        with eng.write(_test_u3_host_fixture.start_write_modules()) as tx:
            session_writers.start(
                tx,
                core_row={
                    "id": "agy-s1",
                    "engine": "antigravity",
                    "program": None,
                    "socket": None,
                    "parent": None,
                    "role": "worker",
                    "model": None,
                    "requested_model": "antigravity/gemini-4-neon",
                    "generation": 1,
                    "pid": None,
                    "pid_start": None,
                    "boot_id": "boot-1",
                    "binding_sha256": "a" * 64,
                    "spool": None,
                    "read_offset": None,
                    "seat": None,
                    "holds_seat": 0,
                    "covered_seq": 0,
                    "program_kind": "freestanding",
                    "run_dir": str(tmp_path),
                    "cwd": str(tmp_path),
                    "effort": "xhigh",
                    "close_on_done": 0,
                },
            )
            session_writers.record_process(
                tx,
                session="agy-s1",
                generation=1,
                pid=500,
                pid_start=50,
                spool=g1_spool,
                run_scope=scope_g1,
            )
            # Live replacement advances to g=2 while keeping g=1's run_scope intact.
            session_writers.next_generation(
                tx,
                session="agy-s1",
                expected_generation=1,
                boot_id="boot-1",
                binding_sha256="b" * 64,
                requested_model="antigravity/gemini-4-neon",
                live_replacement=True,
                current_boot_id="boot-1",
            )
            assert tx.execute("SELECT run_scope FROM sessions WHERE id = 'agy-s1'").fetchone()["run_scope"] == scope_g1
            session_writers.record_drained(tx, session="agy-s1", generation=1)
            # Our stop act lands before the old scope is cleared.
            tx.execute(
                "UPDATE sessions SET live_state = 'stopped', stop_act_generation = generation WHERE id = 'agy-s1'"
            )
            cleared = session_writers.clear_run_scope_after_drain(tx, session="agy-s1", generation=2)
            assert cleared is True
            # A stopped mark does not discard the already recorded drain of the prior generation.
            assert tx.execute("SELECT run_scope FROM sessions WHERE id = 'agy-s1'").fetchone()["run_scope"] is None

            # A running generation without our stop act can clear its drained predecessor's scope.
            tx.execute("UPDATE sessions SET live_state = 'running', stop_act_generation = NULL WHERE id = 'agy-s1'")
            cleared2 = session_writers.clear_run_scope_after_drain(tx, session="agy-s1", generation=2)
            assert cleared2 is True
            assert tx.execute("SELECT run_scope FROM sessions WHERE id = 'agy-s1'").fetchone()["run_scope"] is None
    finally:
        eng.close()


def test_neon_scoped_spawn_no_busctl_timeout_job_removed_and_static_slice(tmp_path):
    scope_unit = antigravity.neon_scope_unit_name("demo-session", 1)
    busctl_calls: list[list[str]] = []
    waited_jobs: list[str] = []
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()

    def fake_busctl(argv, **kwargs):
        busctl_calls.append(list(argv))
        # Write /proc/<pid>/cgroup showing the child landed directly under static engine-room.slice.
        pid = int(argv[argv.index("PIDs") + 3])
        pdir = fake_proc / str(pid)
        pdir.mkdir(exist_ok=True)
        (pdir / "cgroup").write_text(f"0::/engine-room.slice/{scope_unit}\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, stdout='o "/org/freedesktop/systemd1/job/4242"\n', stderr="")

    def fake_job_waiter(job_path: str) -> str:
        waited_jobs.append(job_path)
        return "done"

    r_in, w_in = os.pipe()
    stdout_path = tmp_path / "out.bin"
    stderr_path = tmp_path / "err.bin"
    out_fd = os.open(stdout_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    err_fd = os.open(stderr_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        child, attested_scope = antigravity.spawn_in_transient_scope(
            [sys.executable, "-c", "print('scoped-ok', flush=True)"],
            scope_unit=scope_unit,
            cwd=tmp_path,
            env=dict(os.environ),
            stdin=r_in,
            stdout=out_fd,
            stderr=err_fd,
            proc=fake_proc,
            busctl_runner=fake_busctl,
            job_waiter=fake_job_waiter,
        )
        assert child.wait(timeout=5) == 0
        assert attested_scope == f"/engine-room.slice/{scope_unit}"
        assert stdout_path.read_text(encoding="utf-8").strip() == "scoped-ok"

        assert len(busctl_calls) == 1
        argv = busctl_calls[0]
        assert argv[:4] == ["sudo", "-n", "/usr/bin/busctl", "--system"]
        assert "StartTransientUnit" in argv
        # Zero --timeout flag passed to busctl!
        assert not any(arg.startswith("--timeout") or arg == "--timeout" for arg in argv)
        # Static parent slice is engine-room.slice and CollectMode is inactive-or-failed.
        slice_idx = argv.index("Slice")
        assert argv[slice_idx + 1 : slice_idx + 3] == ["s", "engine-room.slice"]
        cm_idx = argv.index("CollectMode")
        assert argv[cm_idx + 1 : cm_idx + 3] == ["s", "inactive-or-failed"]
        assert waited_jobs == ["/org/freedesktop/systemd1/job/4242"]

        # Failed busctl MUST fail start cleanly with ZERO unscoped fallback.
        def failing_busctl(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="AccessDenied")

        with pytest.raises(RuntimeError, match="StartTransientUnit failed"):
            antigravity.spawn_in_transient_scope(
                [sys.executable, "-c", "print('should-not-run', flush=True)"],
                scope_unit=scope_unit,
                cwd=tmp_path,
                env=dict(os.environ),
                stdin=r_in,
                stdout=out_fd,
                stderr=err_fd,
                proc=fake_proc,
                busctl_runner=failing_busctl,
                job_waiter=fake_job_waiter,
            )
        assert "should-not-run" not in stdout_path.read_text(encoding="utf-8")
    finally:
        for fd in (r_in, w_in, out_fd, err_fd):
            os.close(fd)


@pytest.mark.parametrize("close_fails", [False, True], ids=["closed", "close-error"])
def test_job_removed_monitor_reap_has_no_deadline_or_error_swallow(close_fails):
    job_path = "/org/freedesktop/systemd1/job/4242"
    events: list[str] = []
    close_error = OSError("subscriber close failed")

    class _FakeSubscriber:
        def subscribe(self) -> None:
            events.append("subscribe")

        def wait_for_job(self, path: str) -> str:
            events.append(f"wait:{path}")
            return "done"

        def close(self) -> None:
            events.append("close")
            if close_fails:
                raise close_error

    if close_fails:
        with pytest.raises(OSError, match="subscriber close failed") as caught:
            antigravity.wait_job_removed(job_path, subscriber_factory=_FakeSubscriber)
        assert caught.value is close_error
    else:
        assert antigravity.wait_job_removed(job_path, subscriber_factory=_FakeSubscriber) == "done"
    assert events == ["subscribe", f"wait:{job_path}", "close"]


@pytest.mark.parametrize("wait_fails", [False, True], ids=["reaped", "wait-error"])
def test_failed_scoped_spawn_reap_has_no_deadline_or_error_swallow(tmp_path, wait_fails):
    events = []
    wait_error = OSError("child wait failed")

    def wait():
        events.append("wait")
        if wait_fails:
            raise wait_error
        return -9

    child = types.SimpleNamespace(
        pid=4242,
        poll=lambda: None,
        kill=lambda: events.append("kill"),
        wait=wait,
    )

    def popen(argv, **kwargs):
        events.append("spawn")
        assert kwargs["cwd"] == tmp_path
        return child

    def failed_busctl(argv, **kwargs):
        events.append("busctl")
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="AccessDenied")

    expected_error = OSError if wait_fails else RuntimeError
    expected_message = "child wait failed" if wait_fails else "StartTransientUnit failed"
    with pytest.raises(expected_error, match=expected_message) as caught:
        antigravity.spawn_in_transient_scope(
            ["agy", "acp"],
            scope_unit=antigravity.neon_scope_unit_name("test-session", 1),
            cwd=tmp_path,
            env={},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            proc=tmp_path / "proc",
            busctl_runner=failed_busctl,
            popen_factory=popen,
        )
    if wait_fails:
        assert caught.value is wait_error
        assert isinstance(caught.value.__context__, RuntimeError)
        assert "StartTransientUnit failed" in str(caught.value.__context__)
    assert events == ["spawn", "busctl", "kill", "wait"]


def test_pid_recorded_for_closed_session_ends_it(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_closed_spawn")
    eng = _open_engine(tmp_path)
    uid = str(uuid.uuid4())
    exec_id = f"cc-{uid}"

    def racing_builder(gen_dir, **kw):
        # Record the stop act between the start and the spawn witness.
        with eng.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET live_state = 'stopped', stop_act_generation = generation WHERE id = ?",
                (exec_id,),
            )
        return {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ)}

    h = _make_host(
        tmp_path,
        eng,
        launch_builder=racing_builder,
    )

    async def scenario():
        res = await h.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            auto_initialize=False,
        )
        assert res["stop_requested"] is True
        pid = res["pid"]
        assert isinstance(pid, int) and pid > 0
        # Reap and confirm the spawned child was immediately ended!
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
        row = eng.read("SELECT pid, pid_start, boot_id FROM sessions WHERE id = ?", (exec_id,))[0]
        assert proc_mod.read_process(row["pid"], row["pid_start"], row["boot_id"]) == "gone"
        assert uid not in h.sessions

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_unreadable_witness_records_none(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_unreadable_witness")
    eng = _open_engine(tmp_path)
    script = _fake_claude_script(tmp_path)

    # Simulate /proc/<pid>/stat being unreadable during capture_witness after spawn.
    monkeypatch.setattr(host_mod.channels, "capture_witness", lambda pid, **kw: None)

    h = _make_host(
        tmp_path,
        eng,
        launch_builder=_claude_builder(script),
    )

    async def scenario():
        uid = str(uuid.uuid4())
        res = await h.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            auto_initialize=False,
        )
        assert res["pid"] is None
        assert res["process_witness"] is None
        row = eng.read("SELECT pid, pid_start, boot_id, spool, read_offset FROM sessions WHERE id = ?", (res["execution_id"],))[0]
        # Never records a partial witness; I-9 read_process answers 'not known'.
        assert row["pid"] is None
        assert row["pid_start"] is None
        assert row["spool"] is None
        assert proc_mod.read_process(row["pid"], row["pid_start"], row["boot_id"]) == "not known"

        # Clean up the real spawned child process.
        sess = h.sessions[uid]
        if sess.process.popen is not None:
            sess.process.popen.terminate()
            sess.process.popen.wait(timeout=5)
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_stop_uses_pidfd_verified_against_start_ticks(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_pidfd_verify")
    eng = _open_engine(tmp_path)
    # Isolate census.by_binding from WSL's permanent EACCES uid=1000 (sd-pam)/gpg-agent entries
    # while keeping Linux kernel pidfd_open + /proc/<pid>/stat verification + pidfd_send_signal LIVE.
    monkeypatch.setattr(
        close_task.census,
        "by_binding",
        lambda sid, gen, **kw: {"processes": [], "unknown_proc_entries": []},
    )
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
    )
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    try:
        real_witness = proc_mod.capture_witness(child.pid)
        assert real_witness is not None

        async def scenario():
            # Wrong start_ticks MUST NOT signal the live process!
            wrong_witness = {
                "pid": real_witness["pid"],
                "pid_start": real_witness["pid_start"] + 999999,
                "boot_id": real_witness["boot_id"],
            }
            res_mismatch = await h.stop_session(
                "cc-pidfd-mismatch",
                1,
                witness=wrong_witness,
                recorded_boot_id=real_witness["boot_id"],
                stop_grace_s=0.2,
                kill_grace_s=0.2,
            )
            assert res_mismatch["status"] == "already_absent"
            assert child.poll() is None  # Still alive — recycled/wrong start_ticks was NOT signaled!

            # Matching witness stops the process cleanly via pidfd_send_signal.
            res_match = await h.stop_session(
                "cc-pidfd-match",
                1,
                witness=real_witness,
                recorded_boot_id=real_witness["boot_id"],
                stop_grace_s=1.0,
                kill_grace_s=1.0,
            )
            assert res_match["status"] == "orphans_ended"
            assert real_witness["pid"] in res_match["pids"]
            assert child.wait(timeout=5) is not None

        asyncio.run(scenario())
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        h.close_stores()
        eng.close()
