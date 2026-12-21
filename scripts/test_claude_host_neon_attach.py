"""Unit 3 3b (U3-P11) tests: Neon expected-generation I-9 attach blockers and live-generation replacement."""
from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import _test_u3_host_fixture
from claude_headless import adoption, antigravity, channels, host as host_mod
from engine.state import process as proc_mod, sessions as session_writers
from engine.store import Store as EngineStore


def _open_engine(tmp_path: Path) -> EngineStore:
    return _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")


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


def test_attach_and_adoption_by_i9_witness_no_owner_lock_probe(tmp_path):
    eng = _open_engine(tmp_path)
    # Create an owner.lock and hold an exclusive flock on it — MUST be ignored by agy_attach_blockers & adoption!
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    lock_path = run_dir / "owner.lock"
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    (run_dir / "stdin.fifo").touch()
    (run_dir / "stdout.bin").write_bytes(b"")
    (run_dir / "stderr.bin").write_bytes(b"")

    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-same\n", encoding="utf-8")
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()

    try:
        # Process PID 999999 is absent from fake_proc -> I-9 reads 'gone' even though owner.lock IS held!
        row_gone = {
            "id": "agy-nolock-1",
            "engine": "antigravity",
            "generation": 1,
            "pid": 999999,
            "pid_start": 42,
            "boot_id": "boot-same",
            "drained_generation": 1,
            "close_requested_at": None,
            "run_dir": str(run_dir),
            "spool": str(run_dir / "stdout.bin"),
            "read_offset": 0,
        }
        chk = antigravity.agy_attach_blockers(
            row_gone,
            expect_generation=1,
            live_replacement=False,
            current_boot_id="boot-same",
            proc=fake_proc,
            boot_id_path=boot_file,
        )
        assert chk["ok"] is True
        assert chk["g_state"] == "gone"

        # Adoption also judges strictly by I-9 read_process, never probing owner.lock.
        with eng.write(_test_u3_host_fixture.start_write_modules()) as tx:
            session_writers.start(
                tx,
                core_row={
                    "id": "agy-nolock-2",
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
                    "boot_id": "boot-same",
                    "binding_sha256": "a" * 64,
                    "spool": None,
                    "read_offset": None,
                    "seat": None,
                    "holds_seat": 0,
                    "covered_seq": 0,
                    "program_kind": "freestanding",
                    "run_dir": str(run_dir),
                    "cwd": str(tmp_path),
                    "effort": "xhigh",
                    "close_on_done": 0,
                },
            )
            session_writers.record_process(
                tx,
                session="agy-nolock-2",
                generation=1,
                pid=999999,
                pid_start=42,
                spool=str(run_dir / "stdout.bin"),
            )
        h = host_mod.Host(
            root=tmp_path / "host",
            socket_path=tmp_path / "host.sock",
            engine_store=eng,
            proc=fake_proc,
            boot_id_path=boot_file,
        )
        try:
            assert "agy-nolock-2" in h.warm["ended"]
        finally:
            h.close_stores()
    finally:
        os.close(lock_fd)
        eng.close()


def test_expected_generation_live_replacement_stops_drains_without_close_request(tmp_path):
    eng = _open_engine(tmp_path)
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)

    # Child script that writes one final JSON frame on SIGTERM and clears its fake cgroup.events populated -> 0!
    ready_flag = tmp_path / "neon_graceful.ready"
    script = tmp_path / "neon_graceful.py"
    script.write_text(
        "import json, pathlib, signal, sys, time\n"
        "cg_events = pathlib.Path(sys.argv[1])\n"
        "def on_term(signum, frame):\n"
        "    print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'update':{'sessionUpdate':'usage_update','size':1048576,'used':888}}}), flush=True)\n"
        "    if cg_events.exists():\n"
        "        cg_events.write_text('populated 0\\nfrozen 0\\n', encoding='utf-8')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, on_term)\n"
        f"pathlib.Path({str(ready_flag)!r}).write_text('ready', encoding='utf-8')\n"
        "while True:\n"
        "    time.sleep(0.05)\n",
        encoding="utf-8",
    )

    def builder(*, execution_id, generation, run_dir, host_socket, binding):
        sid = execution_id[4:]
        unit = antigravity.neon_scope_unit_name(sid, generation)
        ev_file = cgroup_root / "engine-room.slice" / unit / "cgroup.events"
        return {
            "argv": [sys.executable, "-u", str(script), str(ev_file)],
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
            res1 = await h.antigravity.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                auto_setup=False,
            )
            exec_id = res1["execution_id"]
            g1_pid = res1["pid"]
            g1_scope = res1["run_scope"]
            g1_spool = res1["spool"]
            with eng.write("state") as tx:
                session_writers.confirm_model(tx, session=exec_id, generation=1, model="antigravity/gemini-4-neon")

            deadline = asyncio.get_running_loop().time() + 5.0
            while not ready_flag.exists():
                if asyncio.get_running_loop().time() >= deadline:
                    raise AssertionError("child never registered SIGTERM handler")
                await asyncio.sleep(0.02)

            # Live replacement of expect_generation=1 stops & drains g=1 WITHOUT writing close_requested_at!
            res2 = await h.antigravity.resume(
                execution_id=exec_id,
                expect_generation=1,
                live_replacement=True,
                model="antigravity/gemini-4-neon",
                auto_setup=False,
                stop_grace_s=2.0,
                kill_grace_s=1.0,
            )
            assert res2["generation"] == 2
            assert res2["pid"] != g1_pid
            assert res2["run_scope"] != g1_scope
            assert res2["spool"] != g1_spool

            row = eng.read("SELECT * FROM sessions WHERE id = ?", (exec_id,))[0]
            assert row["generation"] == 2
            assert row["close_requested_at"] is None
            assert row["drained_generation"] == 1
            assert row["context_tokens"] == 888  # Committed during pre-spawn drain of g=1 under R32-1!
            assert row["read_offset"] == 0  # Reset atomically on g=2 spawn!
            assert row["run_scope"] == res2["run_scope"]

            # Clean up g=2.
            await h.antigravity.close(execution_id=exec_id, generation=2, stop_grace_s=2.0, kill_grace_s=1.0)
            sess2 = h.antigravity.sessions.get(uid)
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


def test_expected_generation_never_judges_new_pidless_row(tmp_path):
    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-1\n", encoding="utf-8")
    # Row already moved to generation=2 with pid=NULL; judging expect_generation=1 MUST refuse stale_generation,
    # NEVER frontend_not_known!
    pidless_g2 = {
        "id": "agy-pidless",
        "engine": "antigravity",
        "generation": 2,
        "pid": None,
        "pid_start": None,
        "boot_id": "boot-1",
        "drained_generation": 1,
        "close_requested_at": None,
    }
    chk = antigravity.agy_attach_blockers(
        pidless_g2,
        expect_generation=1,
        live_replacement=True,
        current_boot_id="boot-1",
        proc=tmp_path / "proc",
        boot_id_path=boot_file,
    )
    assert chk["ok"] is False
    assert chk["code"] == "stale_generation"


def test_non_replacement_or_stale_generation_still_refuses_alive_or_stale(tmp_path):
    eng = _open_engine(tmp_path)
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        agy_launch_builder=lambda **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ), "mcp_servers": []},
        agy_scope_spawner=_fake_scope_spawner(cgroup_root),
        cgroup_root=cgroup_root,
    )

    async def scenario():
        uid = str(uuid.uuid4())
        res = await h.antigravity.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="antigravity/gemini-4-neon",
            effort="xhigh",
            auto_setup=False,
        )
        exec_id = res["execution_id"]

        # Non-replacement resume on live g=1 MUST refuse frontend_alive.
        with pytest.raises(host_mod.SendBusy) as alive_exc:
            await h.antigravity.resume(
                execution_id=exec_id,
                expect_generation=1,
                live_replacement=False,
                model="antigravity/gemini-4-neon",
                auto_setup=False,
            )
        assert alive_exc.value.code == "frontend_alive"

        # Stale expect_generation=99 MUST refuse stale_generation.
        with pytest.raises(host_mod.SendBusy) as stale_exc:
            await h.antigravity.resume(
                execution_id=exec_id,
                expect_generation=99,
                live_replacement=True,
                model="antigravity/gemini-4-neon",
                auto_setup=False,
            )
        assert stale_exc.value.code == "stale_generation"

        # Clean up live g=1.
        ev_file = cgroup_root / res["run_scope"].lstrip("/") / "cgroup.events"
        ev_file.write_text("populated 0\nfrozen 0\n", encoding="utf-8")
        await h.antigravity.close(execution_id=exec_id, generation=1, stop_grace_s=1.0, kill_grace_s=1.0)
        sess = h.antigravity.sessions.get(uid)
        if sess is not None:
            await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_unobserved_end_resumes_on_new_boot_id_refuses_same_boot(tmp_path):
    eng = _open_engine(tmp_path)
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)
    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-old\n", encoding="utf-8")
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()

    uid = str(uuid.uuid4())
    exec_id = f"agy-{uid}"
    session_dir = tmp_path / "host" / "antigravity" / uid
    session_dir.mkdir(parents=True)
    (session_dir / "system-prompt.txt").write_text("", encoding="utf-8")
    with eng.write(_test_u3_host_fixture.start_write_modules()) as tx:
        session_writers.start(
            tx,
            core_row={
                "id": exec_id,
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
                "boot_id": "boot-old",
                "binding_sha256": "a" * 64,
                "spool": None,
                "read_offset": None,
                "seat": None,
                "holds_seat": 0,
                "covered_seq": 0,
                "program_kind": "freestanding",
                "run_dir": str(session_dir),
                "cwd": str(tmp_path),
                "effort": "xhigh",
                "close_on_done": 0,
            },
        )
        # Unobserved end: pid recorded, drained_generation stays NULL, run_scope populated on old boot.
        session_writers.record_process(
            tx,
            session=exec_id,
            generation=1,
            pid=888888,
            pid_start=1234,
            spool=str(session_dir / "g000001" / "stdout.bin"),
            run_scope="/engine-room.slice/oc-neon-old-g1.scope",
        )
        session_writers.confirm_model(tx, session=exec_id, generation=1, model="antigravity/gemini-4-neon")

    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        agy_launch_builder=lambda **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ), "mcp_servers": []},
        agy_scope_spawner=_fake_scope_spawner(cgroup_root),
        proc=fake_proc,
        boot_id_path=boot_file,
        cgroup_root=cgroup_root,
    )

    async def scenario():
        # Same boot_id with drained_generation NULL MUST refuse generation_end_not_known!
        with pytest.raises(host_mod.SendBusy) as same_exc:
            await h.antigravity.resume(
                execution_id=exec_id,
                expect_generation=1,
                live_replacement=False,
                model="antigravity/gemini-4-neon",
                auto_setup=False,
            )
        assert same_exc.value.code == "generation_end_not_known"

        # New boot_id proves g=1 ended without calling stop_generation and resumes cleanly into g=2!
        boot_file.write_text("boot-new\n", encoding="utf-8")
        # Use real /proc for capturing witness of the newly spawned child while boot_file stays boot-new.
        h.proc = proc_mod.PROC
        h.antigravity.proc = proc_mod.PROC
        res2 = await h.antigravity.resume(
            execution_id=exec_id,
            expect_generation=1,
            live_replacement=False,
            model="antigravity/gemini-4-neon",
            auto_setup=False,
        )
        assert res2["generation"] == 2
        row = eng.read("SELECT generation, boot_id, run_scope, read_offset FROM sessions WHERE id = ?", (exec_id,))[0]
        assert row["generation"] == 2
        assert row["boot_id"] == "boot-new"
        assert row["run_scope"] == res2["run_scope"]
        assert row["read_offset"] == 0

        # Clean up g=2.
        ev_file = cgroup_root / res2["run_scope"].lstrip("/") / "cgroup.events"
        ev_file.write_text("populated 0\nfrozen 0\n", encoding="utf-8")
        await h.antigravity.close(execution_id=exec_id, generation=2, stop_grace_s=1.0, kill_grace_s=1.0)
        sess = h.antigravity.sessions.get(uid)
        if sess is not None:
            await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_neon_stdout_operational_error_withholds_drain_preserves_offset_and_cleans_up(
    tmp_path, monkeypatch, caplog
):
    """A non-lock SQLite error fails pending RPCs immediately and withholds drain and X12 release."""
    from engine.purge.fillers import on_purge_fence

    caplog.set_level(logging.ERROR, logger=antigravity.logger.name)
    eng = _open_engine(tmp_path)
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)

    gate_file = tmp_path / "go.flag"
    frame1 = {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"update": {"sessionUpdate": "usage_update", "size": 1048576, "used": 111}},
    }
    frame2 = {"jsonrpc": "2.0", "id": "rpc-1", "result": {"stopReason": "end_turn"}}
    frame1_line = json.dumps(frame1) + "\n"
    frame2_line = json.dumps(frame2) + "\n"
    frame1_bytes = frame1_line.encode("utf-8")

    script = tmp_path / "neon_two_frames.py"
    script.write_text(
        "import pathlib, sys, time\n"
        f"gate = pathlib.Path({str(gate_file)!r})\n"
        "cg_events = pathlib.Path(sys.argv[1])\n"
        "while not gate.exists():\n"
        "    time.sleep(0.02)\n"
        f"sys.stdout.write({frame1_line!r})\n"
        f"sys.stdout.write({frame2_line!r})\n"
        "sys.stdout.flush()\n"
        "if cg_events.exists():\n"
        "    cg_events.write_text('populated 0\\nfrozen 0\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )

    def builder(*, execution_id, generation, run_dir, host_socket, binding):
        sid = execution_id[4:]
        unit = antigravity.neon_scope_unit_name(sid, generation)
        ev_file = cgroup_root / "engine-room.slice" / unit / "cgroup.events"
        return {
            "argv": [sys.executable, "-u", str(script), str(ev_file)],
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
            res = await h.antigravity.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                auto_setup=False,
            )
            exec_id = res["execution_id"]
            sess = h.antigravity.sessions[uid]

            with eng.write(("purge", "state")) as tx:
                on_purge_fence(
                    tx,
                    phase="start",
                    session=exec_id,
                    engine="antigravity",
                    source="neon-private-source",
                    generation=1,
                )

            pending_fut: asyncio.Future[object] = asyncio.get_running_loop().create_future()
            sess.pending["ctrl-1"] = pending_fut
            sess.control_rpcs.add("ctrl-1")

            real_record_output = session_writers.record_output
            calls = {"n": 0}

            def fail_second_output(tx, **kwargs):
                calls["n"] += 1
                if calls["n"] == 2:
                    error = sqlite3.OperationalError("database is locked")
                    error.sqlite_errorcode = sqlite3.SQLITE_ERROR
                    raise error
                return real_record_output(tx, **kwargs)

            monkeypatch.setattr(session_writers, "record_output", fail_second_output)

            gate_file.write_text("go", encoding="utf-8")
            await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)
            await asyncio.gather(*sess.tasks, return_exceptions=True)

            assert calls["n"] == 2
            # Frame 1 committed cleanly; Frame 2 failed without advancing offset or checkpoint.
            row = eng.read("SELECT read_offset, context_tokens, drained_generation FROM sessions WHERE id = ?", (exec_id,))[0]
            assert row["read_offset"] == len(frame1_bytes)
            assert row["context_tokens"] == 111
            assert sess.process.stdout.checkpoint == len(frame1_bytes)
            assert not hasattr(sess, "active_prompt_rpc")

            # Drain MUST NOT be recorded and bound X12 purge_uses hold MUST stay active.
            assert row["drained_generation"] is None
            hold = eng.read("SELECT state, ended_why FROM purge_uses WHERE started_session = ?", (exec_id,))[0]
            assert hold["state"] == "active" and hold["ended_why"] is None

            # Both stdout() and exited() logged the reader failure clearly.
            assert f"Neon stdout reader failed for {exec_id} generation 1 at offset {len(frame1_bytes)}: OperationalError: database is locked" in caplog.text
            assert f"Neon stdout reader failed for {exec_id} generation 1; drain not recorded: OperationalError: database is locked" in caplog.text

            # In-memory cleanup still completed cleanly.
            assert pending_fut.done()
            with pytest.raises(host_mod.SendBusy, match="OperationalError: database is locked") as failed:
                pending_fut.result()
            assert failed.value.code == "reader_failed"
            assert sess.pending == {}
            assert sess.control_rpcs == set()
            assert sess.drained_event.is_set()
            assert sess.tasks[0].done()
            assert uid not in h.antigravity.sessions
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_neon_reader_failure_cleanup_does_not_clobber_replacement_generation(tmp_path, monkeypatch, caplog):
    """When a replacement generation already owns self.sid, exited() cleanup on reader failure leaves it intact."""
    from engine.purge.fillers import on_purge_fence

    caplog.set_level(logging.ERROR, logger=antigravity.logger.name)
    eng = _open_engine(tmp_path)
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)

    emit_gate = tmp_path / "emit.flag"
    exit_gate = tmp_path / "exit.flag"
    frame_line = json.dumps({"jsonrpc": "2.0", "id": "rpc-fail", "result": {"stopReason": "end_turn"}}) + "\n"

    script = tmp_path / "neon_gated_exit.py"
    script.write_text(
        "import pathlib, sys, time\n"
        f"emit_gate = pathlib.Path({str(emit_gate)!r})\n"
        f"exit_gate = pathlib.Path({str(exit_gate)!r})\n"
        "cg_events = pathlib.Path(sys.argv[1])\n"
        "while not emit_gate.exists():\n"
        "    time.sleep(0.02)\n"
        f"sys.stdout.write({frame_line!r})\n"
        "sys.stdout.flush()\n"
        "while not exit_gate.exists():\n"
        "    time.sleep(0.02)\n"
        "if cg_events.exists():\n"
        "    cg_events.write_text('populated 0\\nfrozen 0\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )

    def builder(*, execution_id, generation, run_dir, host_socket, binding):
        sid = execution_id[4:]
        unit = antigravity.neon_scope_unit_name(sid, generation)
        ev_file = cgroup_root / "engine-room.slice" / unit / "cgroup.events"
        return {
            "argv": [sys.executable, "-u", str(script), str(ev_file)],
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
            res = await h.antigravity.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                auto_setup=False,
            )
            exec_id = res["execution_id"]
            sess = h.antigravity.sessions[uid]

            with eng.write(("purge", "state")) as tx:
                on_purge_fence(
                    tx,
                    phase="start",
                    session=exec_id,
                    engine="antigravity",
                    source="neon-replace-source",
                    generation=1,
                )

            def fail_output(tx, **kwargs):
                raise sqlite3.OperationalError("database is locked")

            monkeypatch.setattr(session_writers, "record_output", fail_output)

            emit_gate.write_text("go", encoding="utf-8")
            deadline = asyncio.get_running_loop().time() + 5.0
            while not sess.tasks[1].done():
                if asyncio.get_running_loop().time() >= deadline:
                    raise AssertionError("stdout reader did not fail as expected")
                await asyncio.sleep(0.02)

            replacement = object()
            h.antigravity.sessions[uid] = replacement  # type: ignore[assignment]
            exit_gate.write_text("go", encoding="utf-8")

            await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)
            await asyncio.gather(*sess.tasks, return_exceptions=True)

            assert h.antigravity.sessions.get(uid) is replacement
            row = eng.read("SELECT read_offset, drained_generation FROM sessions WHERE id = ?", (exec_id,))[0]
            assert row["read_offset"] == 0
            assert sess.process.stdout.checkpoint == 0
            assert row["drained_generation"] is None
            hold = eng.read("SELECT state, ended_why FROM purge_uses WHERE started_session = ?", (exec_id,))[0]
            assert hold["state"] == "active" and hold["ended_why"] is None
            assert f"Neon stdout reader failed for {exec_id} generation 1; drain not recorded" in caplog.text
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_neon_stderr_failure_and_missing_readers_withhold_drain(tmp_path, monkeypatch, caplog):
    """A failing stderr reader or missing reader tasks log clearly, withhold record_drained, and still clean up."""
    from engine.purge.fillers import on_purge_fence

    caplog.set_level(logging.ERROR, logger=antigravity.logger.name)
    eng = _open_engine(tmp_path)
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)

    gate_file = tmp_path / "stderr_go.flag"
    script = tmp_path / "neon_exit_clean.py"
    script.write_text(
        "import pathlib, sys, time\n"
        f"gate = pathlib.Path({str(gate_file)!r})\n"
        "cg_events = pathlib.Path(sys.argv[1])\n"
        "while not gate.exists():\n"
        "    time.sleep(0.02)\n"
        "if cg_events.exists():\n"
        "    cg_events.write_text('populated 0\\nfrozen 0\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )

    def builder(*, execution_id, generation, run_dir, host_socket, binding):
        sid = execution_id[4:]
        unit = antigravity.neon_scope_unit_name(sid, generation)
        ev_file = cgroup_root / "engine-room.slice" / unit / "cgroup.events"
        return {
            "argv": [sys.executable, "-u", str(script), str(ev_file)],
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
            async def failed_stderr(self):
                raise OSError("Injected Neon stderr failure.")

            monkeypatch.setattr(antigravity.Native, "stderr", failed_stderr)
            uid1 = str(uuid.uuid4())
            res1 = await h.antigravity.launch(
                native_uuid=uid1,
                cwd=str(tmp_path),
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                auto_setup=False,
            )
            exec1 = res1["execution_id"]
            sess1 = h.antigravity.sessions[uid1]
            with eng.write(("purge", "state")) as tx:
                on_purge_fence(
                    tx,
                    phase="start",
                    session=exec1,
                    engine="antigravity",
                    source="neon-stderr-source",
                    generation=1,
                )
            gate_file.write_text("go", encoding="utf-8")
            await asyncio.wait_for(sess1.drained_event.wait(), timeout=5.0)
            await asyncio.gather(*sess1.tasks, return_exceptions=True)

            assert eng.read("SELECT drained_generation FROM sessions WHERE id = ?", (exec1,))[0][0] is None
            hold1 = eng.read("SELECT state, ended_why FROM purge_uses WHERE started_session = ?", (exec1,))[0]
            assert hold1["state"] == "active" and hold1["ended_why"] is None
            assert f"Neon stderr reader failed for {exec1} generation 1; drain not recorded: OSError: Injected Neon stderr failure." in caplog.text
            assert uid1 not in h.antigravity.sessions

            # Missing reader tasks (len(self.tasks) < 3) also withholds drain and completes cleanup.
            uid2 = str(uuid.uuid4())
            exec2 = f"agy-{uid2}"
            gen_dir = tmp_path / "missing-readers"
            gen_dir.mkdir(mode=0o700)
            proc = channels.spawn(
                [sys.executable, "-c", "pass"],
                run_dir=gen_dir,
                cwd=str(tmp_path),
                env={"PATH": os.environ.get("PATH", "")},
            )
            with eng.write(_test_u3_host_fixture.start_write_modules()) as tx:
                session_writers.start(
                    tx,
                    core_row={
                        "id": exec2,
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
                        "boot_id": proc.proof["boot_id"],
                        "binding_sha256": "b" * 64,
                        "spool": None,
                        "read_offset": None,
                        "seat": None,
                        "holds_seat": 0,
                        "covered_seq": 0,
                        "program_kind": "freestanding",
                        "run_dir": str(gen_dir),
                        "cwd": str(tmp_path),
                        "effort": "xhigh",
                        "close_on_done": 0,
                    },
                )
                session_writers.record_process(
                    tx,
                    session=exec2,
                    generation=1,
                    pid=proc.proof["pid"],
                    pid_start=proc.proof["pid_start"],
                    spool=str(gen_dir / "stdout.bin"),
                )
            with eng.write(("purge", "state")) as tx:
                on_purge_fence(
                    tx,
                    phase="start",
                    session=exec2,
                    engine="antigravity",
                    source="neon-missing-readers-source",
                    generation=1,
                )
            sess2 = antigravity.Native(
                h.antigravity,
                sid=uid2,
                execution_id=exec2,
                generation=1,
                process=proc,
                spool_path=str(gen_dir / "stdout.bin"),
                run_dir=str(gen_dir),
                boot_id=proc.proof["boot_id"],
            )
            h.antigravity.sessions[uid2] = sess2
            pending_fut: asyncio.Future[object] = asyncio.get_running_loop().create_future()
            sess2.pending["ctrl-missing"] = pending_fut
            sess2.control_rpcs.add("ctrl-missing")
            proc.start()
            await asyncio.wait_for(sess2.exited(), timeout=5.0)
            proc.close_readers()

            assert eng.read("SELECT drained_generation FROM sessions WHERE id = ?", (exec2,))[0][0] is None
            hold2 = eng.read("SELECT state, ended_why FROM purge_uses WHERE started_session = ?", (exec2,))[0]
            assert hold2["state"] == "active" and hold2["ended_why"] is None
            assert f"Neon output readers missing for {exec2} generation 1; drain not recorded" in caplog.text
            assert pending_fut.done()
            assert sess2.pending == {} and sess2.control_rpcs == set()
            assert sess2.drained_event.is_set()
            assert uid2 not in h.antigravity.sessions
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_neon_clean_eof_commits_record_drained_and_releases_x12(tmp_path):
    """Normal EOF with clean readers commits all output offsets, record_drained, and releases X12 holds."""
    from engine.purge.fillers import on_purge_fence

    eng = _open_engine(tmp_path)
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)

    gate_file = tmp_path / "clean_go.flag"
    frame1 = {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"update": {"sessionUpdate": "usage_update", "size": 1048576, "used": 222}},
    }
    frame2 = {"jsonrpc": "2.0", "id": "rpc-clean", "result": {"stopReason": "end_turn"}}
    frame1_line = json.dumps(frame1) + "\n"
    frame2_line = json.dumps(frame2) + "\n"
    total_bytes = len((frame1_line + frame2_line).encode("utf-8"))

    script = tmp_path / "neon_clean_eof.py"
    script.write_text(
        "import pathlib, sys, time\n"
        f"gate = pathlib.Path({str(gate_file)!r})\n"
        "cg_events = pathlib.Path(sys.argv[1])\n"
        "while not gate.exists():\n"
        "    time.sleep(0.02)\n"
        f"sys.stdout.write({frame1_line!r})\n"
        f"sys.stdout.write({frame2_line!r})\n"
        "sys.stdout.flush()\n"
        "if cg_events.exists():\n"
        "    cg_events.write_text('populated 0\\nfrozen 0\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )

    def builder(*, execution_id, generation, run_dir, host_socket, binding):
        sid = execution_id[4:]
        unit = antigravity.neon_scope_unit_name(sid, generation)
        ev_file = cgroup_root / "engine-room.slice" / unit / "cgroup.events"
        return {
            "argv": [sys.executable, "-u", str(script), str(ev_file)],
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
            res = await h.antigravity.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                auto_setup=False,
            )
            exec_id = res["execution_id"]
            sess = h.antigravity.sessions[uid]
            with eng.write(("purge", "state")) as tx:
                on_purge_fence(
                    tx,
                    phase="start",
                    session=exec_id,
                    engine="antigravity",
                    source="neon-clean-source",
                    generation=1,
                )

            gate_file.write_text("go", encoding="utf-8")
            await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)
            await asyncio.gather(*sess.tasks)

            row = eng.read("SELECT read_offset, context_tokens, drained_generation FROM sessions WHERE id = ?", (exec_id,))[0]
            assert row["read_offset"] == total_bytes
            assert sess.process.stdout.checkpoint == total_bytes
            assert row["context_tokens"] == 222
            assert row["drained_generation"] == 1

            hold = eng.read("SELECT state, ended_why FROM purge_uses WHERE started_session = ?", (exec_id,))[0]
            assert hold["state"] == "ended" and hold["ended_why"] == "drained"
            assert uid not in h.antigravity.sessions
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()
