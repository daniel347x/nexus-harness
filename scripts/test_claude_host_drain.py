"""Unit 3 3b (U3-P11) tests: unbounded exiting host drain, restart_drained_streams, adoption, Neon hook threads."""
from __future__ import annotations

import asyncio
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import _test_u3_host_fixture
from claude_headless import accounts, adoption, channels, host as host_mod, restart_record
from engine.state import messages, process as proc_mod, schema as state_schema, sessions as session_writers
from engine.store import Store as EngineStore


def _bind_f1_x1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str = "_test_u3_drain_f1") -> None:
    _test_u3_host_fixture.bind_f1_and_f4_ownership(tmp_path, monkeypatch, name=name)


_LOGIN_EMAIL = "drain@example.invalid"
_LOGIN_ID = accounts.email_identity(_LOGIN_EMAIL)
_LOGIN_SCOPE = "acct-drain/org-drain"


def _auth_reader(_config_dir):
    return {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
            "email": _LOGIN_EMAIL, "accountId": "acct-drain", "subscriptionType": "max", "loginExpiresAt": None}


def _bound_usage_reader(_config_dir, *, login_expires_at):
    return {"ok": True, "auth_refused": False, "profile_ok": True, "usage_ok": True,
            "scope": _LOGIN_SCOPE, "profile_email": _LOGIN_EMAIL, "profile_identity": _LOGIN_ID,
            "usage": {"seven_day": {"utilization": 12.0}, "five_hour": {"utilization": 5.0}},
            "profile_error": None, "usage_error": None}


@pytest.fixture(autouse=True)
def _offline_claude_preflight(monkeypatch):
    monkeypatch.setattr(accounts, "auth_status", _auth_reader)
    monkeypatch.setattr(accounts, "read_bound_usage_and_profile", _bound_usage_reader)


def _open_engine(tmp_path: Path) -> EngineStore:
    store = EngineStore.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    from engine.login import schema as login_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    with store.write("login") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO login_selection (engine, label, config_dir, identity, scope, version, selected_at) "
            "VALUES ('claude', 'drain-login', 'default', ?, ?, 1, '2026-12-16T00:00:00Z')",
            (_LOGIN_ID, _LOGIN_SCOPE),
        )
    return store


def _seed_passing_message(
    eng: EngineStore,
    *,
    session_id: str,
    generation: int,
    native_id: str,
    witness: dict,
    key: str,
    body: str = "hello",
    delivery: str = "steer",
) -> int:
    with eng.write("state") as tx:
        if tx.execute("SELECT 1 FROM sessions WHERE id = 'ses_sender'").fetchone() is None:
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
            key=key,
            kind="steer",
            sender="ses_sender",
            to=session_id,
            body=body,
            delivery=delivery,
        )
        tx.execute(
            """UPDATE messages
               SET state = 'passing', passed_to = ?, native_id = ?, generation = ?,
                   marked_at = ?, claim_pid = ?, claim_start = ?, claim_boot = ?, claims = 1
               WHERE id = ?""",
            (
                session_id,
                native_id,
                generation,
                time.time(),
                witness["pid"],
                witness["pid_start"],
                witness["boot_id"],
                msg["id"],
            ),
        )
        return int(msg["id"])


def _seed_restart_op(
    host_store,
    *,
    operation_id: str,
    old_witness: dict,
    kind: str = "warm",
    warm_after_compact: int = 0,
    phase: str = "stopping_old",
    old_host_drained: int = 0,
) -> None:
    now = time.time()
    with host_store.transaction() as db:
        db.execute(
            """INSERT INTO restart_operations (
                   operation_id, kind, target_commit, warm_after_compact,
                   old_host_pid, old_host_pid_start, old_host_boot_id,
                   old_host_drained, phase, created_at, updated_at
               ) VALUES (?, ?, 'abc123', ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                operation_id,
                kind,
                warm_after_compact,
                old_witness["pid"],
                old_witness["pid_start"],
                old_witness["boot_id"],
                old_host_drained,
                phase,
                now,
                now,
            ),
        )


def _slow_reader_script(tmp_path: Path) -> Path:
    """Child process that holds stdin open without reading until signaled by a trigger file, then echoes frames."""
    script = tmp_path / "slow_reader.py"
    script.write_text(
        "import json, os, pathlib, sys, time\n"
        "gate = pathlib.Path(sys.argv[1])\n"
        "out_log = pathlib.Path(sys.argv[2])\n"
        "while not gate.exists():\n"
        "    time.sleep(0.02)\n"
        "for raw in sys.stdin:\n"
        "    if not raw.strip():\n"
        "        continue\n"
        "    with out_log.open('a', encoding='utf-8') as f:\n"
        "        f.write(raw)\n"
        "        f.flush()\n",
        encoding="utf-8",
    )
    return script


class _BlockedInput:
    """Fake stdin whose drain() blocks on an asyncio.Event so tests control mid-frame backpressure deterministically."""

    def __init__(self, release_event: asyncio.Event, started_event: asyncio.Event) -> None:
        self.release_event = release_event
        self.started_event = started_event
        self.written: list[bytes] = []
        self.closed = False
        self.writer = None

    async def connect(self) -> None:
        return None

    def write(self, data: bytes) -> None:
        self.written.append(data)

    async def drain(self) -> None:
        self.started_event.set()
        await self.release_event.wait()

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


def test_exit_waits_for_started_frames_without_time_bound(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_drain_unbounded")
    eng = _open_engine(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        operation_id="op-unbounded",
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ)},
    )
    _seed_restart_op(h.store, operation_id="op-unbounded", old_witness=h.own_witness)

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
        exec_id = res["execution_id"]
        sess = h.sessions[uid]
        sess.ready = True

        release = asyncio.Event()
        started = asyncio.Event()
        blocked = _BlockedInput(release, started)
        sess.process.stdin = blocked  # type: ignore[assignment]

        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-w"}
        mid = _seed_passing_message(eng, session_id=exec_id, generation=1, native_id="nid-1", witness=w, key="k-unb")
        send_task = asyncio.create_task(
            sess.send(generation=1, message_id=mid, native_id="nid-1", witness=w, text="frame-1", delivery="steer")
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)

        h.begin_shutdown(exit_process=False)
        # Drain MUST wait while frame is in-flight — zero timeout abort!
        await asyncio.sleep(0.1)
        assert h.shutdown_task is not None and not h.shutdown_task.done()

        # Once the frame finishes entering the pipe, drain completes cleanly and marks old_host_drained=1.
        release.set()
        send_ans = await asyncio.wait_for(send_task, timeout=2.0)
        assert send_ans["status"] == "written"
        drain_res = await asyncio.wait_for(h.shutdown_task, timeout=2.0)
        assert drain_res["marked"] is True
        assert (exec_id, 1) in drain_res["streams"]

        await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
        sess.process.paused = False
        sess.process.stdout.wake.set()
        sess.process.stderr.wake.set()
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_reader_failure_does_not_record_drain_or_release_x12(tmp_path, monkeypatch, caplog):
    """A failing real stdout task finishes cleanup without manufacturing the X12 drain fact."""
    from engine.purge.fillers import on_purge_fence
    from test_u23_c1a_host_and_mcp import _offline_world, _seed_row

    eng, h = _offline_world(tmp_path, monkeypatch)

    async def scenario():
        directory = tmp_path / "failed-reader"
        directory.mkdir(mode=0o700)
        process = channels.spawn(
            [sys.executable, "-c", "pass"],
            run_dir=directory,
            cwd=str(tmp_path),
            env={"PATH": os.environ.get("PATH", "")},
        )
        proof = process.proof
        execution_id = _seed_row(
            eng, tmp_path, pid=proof["pid"], pid_start=proof["pid_start"],
            boot_id=proof["boot_id"], spool=str(directory / "stdout.bin"), read_offset=0,
        )
        with eng.write(("purge", "state")) as tx:
            on_purge_fence(
                tx, phase="start", session=execution_id, engine="claude",
                source="cc-private-source", generation=1,
            )

        async def failed_stdout(self):
            raise OSError("Injected private stdout failure.")

        monkeypatch.setattr(host_mod.NativeSession, "stdout", failed_stdout)
        session = host_mod.NativeSession(
            h, sid=execution_id[3:], execution_id=execution_id, generation=1,
            process=process, spool_path=str(directory / "stdout.bin"), run_dir=str(directory),
        )
        h.sessions[session.sid] = session
        session.start()
        await asyncio.gather(*session.tasks, return_exceptions=True)
        assert session.drained_event.is_set()
        assert session.sid not in h.sessions
        assert eng.read("SELECT drained_generation FROM sessions WHERE id = ?", (execution_id,))[0][0] is None
        hold = eng.read("SELECT state, ended_why FROM purge_uses WHERE started_session = ?", (execution_id,))[0]
        assert hold["state"] == "active" and hold["ended_why"] is None
        assert "stdout reader failed" in caplog.text
        process.close_readers()

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


@pytest.mark.parametrize("missing_spool", [False, True])
def test_nonresident_resume_projects_spool_before_recording_drain(tmp_path, monkeypatch, missing_spool):
    """Real resume and R32-1 writers replay private frames before X12 can release a generation."""
    from engine.purge.fillers import on_purge_fence
    from test_u23_c1a_host_and_mcp import _birth_snapshot, _offline_world, _seed_row

    eng, h = _offline_world(tmp_path, monkeypatch)
    spool = tmp_path / "old-stdout.bin"
    frames = [
        {"type": "assistant", "message": {"model": "claude-sonnet-4-6", "usage": {
            "input_tokens": 17, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 2,
        }}},
        {"type": "result", "modelUsage": {"claude-sonnet-4-6": {"contextWindow": 1000000}}},
        {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "rateLimitType": "seven_day"}},
        {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "rateLimitType": "five_hour"}},
    ]
    encoded = [(json.dumps(frame) + "\n").encode("utf-8") for frame in frames]
    if not missing_spool:
        spool.write_bytes(b"".join(encoded))
    execution_id = _seed_row(
        eng, tmp_path, pid=123, pid_start=1, boot_id=h.own_witness["boot_id"],
        spool=str(spool), read_offset=0, run_dir=str(_birth_snapshot(tmp_path)),
    )
    with eng.write(("purge", "state")) as tx:
        on_purge_fence(
            tx, phase="start", session=execution_id, engine="claude",
            source="cc-private-source", generation=1,
        )
    monkeypatch.setattr(host_mod, "read_process", lambda *args, **kwargs: "alive")

    async def stopped(*args, **kwargs):
        return {"status": "already_absent"}

    monkeypatch.setattr(host_mod.close_task, "stop_generation", stopped)
    output_calls = []
    real_output = session_writers.record_output

    def observed_output(tx, **kwargs):
        result = real_output(tx, **kwargs)
        output_calls.append((kwargs, result))
        return result

    monkeypatch.setattr(session_writers, "record_output", observed_output)
    drains = []
    real_drained = session_writers.record_drained

    def observed_drained(tx, **kwargs):
        row = tx.execute("SELECT * FROM sessions WHERE id = ?", (execution_id,)).fetchone()
        assert row["context_tokens"] == 22
        assert row["context_window"] == 1000000
        assert row["context_at"] is not None
        assert row["model"] is None
        assert row["read_offset"] == sum(map(len, encoded))
        drains.append(kwargs)
        return real_drained(tx, **kwargs)

    monkeypatch.setattr(session_writers, "record_drained", observed_drained)

    class AfterDrain(Exception):
        pass

    def stop_before_spawn(*args, **kwargs):
        raise AfterDrain

    h.launch_builder = stop_before_spawn

    async def scenario():
        expected = FileNotFoundError if missing_spool else AfterDrain
        with pytest.raises(expected):
            await h.resume(execution_id=execution_id, expect_generation=1, live_replacement=True)

    try:
        asyncio.run(scenario())
        row = eng.read("SELECT * FROM sessions WHERE id = ?", (execution_id,))[0]
        hold = eng.read("SELECT state FROM purge_uses WHERE started_session = ?", (execution_id,))[0]
        if missing_spool:
            assert not drains and not output_calls
            assert row["drained_generation"] is None and row["read_offset"] == 0
            assert hold["state"] == "active"
        else:
            assert len(drains) == 1
            assert row["drained_generation"] == 1 and hold["state"] == "ended"
            assert all(result["updated"] for _, result in output_calls)
            offsets = [sum(map(len, encoded[:index])) for index in range(1, len(encoded) + 1)]
            assert [kwargs["read_offset"] for kwargs, _ in output_calls] == offsets
            assert output_calls[0][0]["clear_claude_model"] is True
            assert [kwargs["wire_refusal"]["offset"] for kwargs, _ in output_calls[-2:]] == offsets[-2:]
            assert output_calls[-1][0]["wire_refusal"] == {
                "kind": "rate_limit_rejected", "offset": offsets[-1],
                "rate_limit_info": frames[-1]["rate_limit_info"],
            }
    finally:
        h.close_stores()
        eng.close()


def test_queued_writes_answered_not_written(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_drain_queued")
    eng = _open_engine(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        operation_id="op-queued",
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ)},
    )
    _seed_restart_op(h.store, operation_id="op-queued", old_witness=h.own_witness)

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
        exec_id = res["execution_id"]
        sess = h.sessions[uid]
        sess.ready = True

        release = asyncio.Event()
        started = asyncio.Event()
        sess.process.stdin = _BlockedInput(release, started)  # type: ignore[assignment]

        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-q"}
        m1 = _seed_passing_message(eng, session_id=exec_id, generation=1, native_id="nid-q1", witness=w, key="kq1")
        t1 = asyncio.create_task(
            sess.send(generation=1, message_id=m1, native_id="nid-q1", witness=w, text="first", delivery="steer")
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)

        # Queue a second write behind the started frame (put directly on writes as a queued user frame).
        fut2: asyncio.Future[dict] = asyncio.get_running_loop().create_future()
        sess.writes.put_nowait(
            {"kind": "user", "data": b'{"second":1}\n', "future": fut2, "message_id": 999, "native_id": "nid-q2"}
        )

        h.begin_shutdown(exit_process=False)
        ans2 = await asyncio.wait_for(fut2, timeout=2.0)
        assert ans2["status"] == "not_written"
        assert ans2["code"] == "host_exiting"

        release.set()
        ans1 = await asyncio.wait_for(t1, timeout=2.0)
        assert ans1["status"] == "written"
        assert h.shutdown_task is not None
        await asyncio.wait_for(h.shutdown_task, timeout=2.0)

        await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
        sess.process.paused = False
        sess.process.stdout.wake.set()
        sess.process.stderr.wake.set()
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_adopter_appends_at_frame_boundary(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_adopt_boundary")
    eng = _open_engine(tmp_path)
    gate = tmp_path / "go.flag"
    out_log = tmp_path / "received.jsonl"
    script = _slow_reader_script(tmp_path)
    host_root = tmp_path / "host"
    uid = str(uuid.uuid4())
    exec_id = f"cc-{uid}"

    async def phase1_old_host():
        h1 = host_mod.Host(
            root=host_root,
            socket_path=tmp_path / "h1.sock",
            engine_store=eng,
            operation_id="op-boundary",
            launch_builder=lambda gen_dir, **kw: {
                "argv": [sys.executable, "-u", str(script), str(gate), str(out_log)],
                "env": dict(os.environ),
            },
        )
        try:
            _seed_restart_op(h1.store, operation_id="op-boundary", old_witness=h1.own_witness)
            await h1.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="",
                auto_initialize=False,
            )
            sess1 = h1.sessions[uid]
            sess1.ready = True
            w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-b"}
            m1 = _seed_passing_message(eng, session_id=exec_id, generation=1, native_id="nid-b1", witness=w, key="kb1")
            ans1 = await sess1.send(generation=1, message_id=m1, native_id="nid-b1", witness=w, text="frame-before-restart", delivery="steer")
            assert ans1["status"] == "written"

            h1.begin_shutdown(exit_process=False)
            assert h1.shutdown_task is not None
            drain_res = await asyncio.wait_for(h1.shutdown_task, timeout=2.0)
            assert drain_res["marked"] is True
            # Pause/clean up old host tasks without killing the child (simulating warm restart exit).
            for t in sess1.tasks:
                t.cancel()
            await asyncio.gather(*sess1.tasks, return_exceptions=True)
            sess1.process.close_readers()
            if sess1.process.pidfd is not None:
                asyncio.get_running_loop().remove_reader(sess1.process.pidfd)
                os.close(sess1.process.pidfd)
                sess1.process.pidfd = None
        finally:
            h1.close_stores()

    async def phase2_new_host():
        # Record first successor witness on op-boundary before opening h2.
        h2 = host_mod.Host(
            root=host_root,
            socket_path=tmp_path / "h2.sock",
            engine_store=eng,
            operation_id="op-boundary",
        )
        try:
            await adoption.start(h2)
            assert exec_id in h2.warm["adopted"]
            sess2 = h2.sessions[uid]
            assert sess2.input_stream_known is True
            assert sess2.ready is True

            # Release child to read both frames cleanly at exact JSON line boundaries!
            with eng.write("state") as tx:
                tx.execute("UPDATE messages SET state = 'passed' WHERE key = 'kb1'")
            w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-b"}
            m2 = _seed_passing_message(eng, session_id=exec_id, generation=1, native_id="nid-b2", witness=w, key="kb2")
            ans2 = await sess2.send(generation=1, message_id=m2, native_id="nid-b2", witness=w, text="frame-after-restart", delivery="queue")
            assert ans2["status"] == "written"

            gate.write_text("go", encoding="utf-8")
            deadline = time.monotonic() + 5.0
            while not out_log.exists() or len(out_log.read_text(encoding="utf-8").splitlines()) < 2:
                if time.monotonic() >= deadline:
                    raise AssertionError("child did not receive both complete frames")
                await asyncio.sleep(0.02)
            lines = [json.loads(ln) for ln in out_log.read_text(encoding="utf-8").splitlines()]
            assert [ln["message"]["content"] for ln in lines] == ["frame-before-restart", "frame-after-restart"]
            assert "priority" not in lines[0]
            assert lines[1]["priority"] == "later"

            await h2.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
            await asyncio.wait_for(sess2.drained_event.wait(), timeout=5.0)
        finally:
            h2.close_stores()

    try:
        asyncio.run(phase1_old_host())
        asyncio.run(phase2_new_host())
    finally:
        eng.close()


def test_close_session_served_during_exit_ends_holder(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_close_during_exit")
    monkeypatch.setattr(
        host_mod.close_task.census,
        "by_binding",
        lambda sid, gen, **kw: {"processes": [], "unknown_proc_entries": []},
    )
    eng = _open_engine(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        operation_id="op-close-exit",
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ)},
    )
    _seed_restart_op(h.store, operation_id="op-close-exit", old_witness=h.own_witness)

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
        exec_id = res["execution_id"]
        sess = h.sessions[uid]
        sess.ready = True

        release = asyncio.Event()
        started = asyncio.Event()
        sess.process.stdin = _BlockedInput(release, started)  # type: ignore[assignment]
        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-c"}
        mid = _seed_passing_message(eng, session_id=exec_id, generation=1, native_id="nid-c1", witness=w, key="kc1")
        send_task = asyncio.create_task(
            sess.send(generation=1, message_id=mid, native_id="nid-c1", witness=w, text="stuck", delivery="steer")
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)

        h.begin_shutdown(exit_process=False)
        # During exit, close_session MUST STILL BE SERVED and end the holding process!
        stop_res = await h.dispatch({"method": "close_session", "params": {"session_id": exec_id, "generation": 1, "stop_grace_s": 1.0, "kill_grace_s": 1.0}})
        assert stop_res["status"] == "orphans_ended"
        release.set()
        await asyncio.wait_for(send_task, timeout=2.0)
        assert h.shutdown_task is not None
        await asyncio.wait_for(h.shutdown_task, timeout=2.0)
        sess.process.paused = False
        sess.process.stdout.wake.set()
        sess.process.stderr.wake.set()
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_other_verbs_refused_host_exiting(tmp_path):
    eng = _open_engine(tmp_path)
    h = host_mod.Host(root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=eng)

    async def scenario():
        h.stopping = True
        # health is allowed
        health = await h.dispatch({"method": "health", "params": {}})
        assert health["stopping"] is True
        # non-health/non-close verbs are refused with host_exiting
        for method, params in (
            ("launch", {"native_uuid": str(uuid.uuid4()), "cwd": str(tmp_path), "model": "anthropic/claude-opus-4-6", "effort": "high", "system_prompt": ""}),
            ("send", {"execution_id": "cc-1", "generation": 1}),
            ("resume", {"execution_id": "cc-1", "expect_generation": 1}),
            ("antigravity", {"operation": "send", "execution_id": "agy-1", "generation": 1}),
        ):
            with pytest.raises(host_mod.SendBusy) as exc_info:
                await h.dispatch({"method": method, "params": params})
            assert exc_info.value.code == "host_exiting"

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_health_names_drain_holders_with_message(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_health_holders")
    eng = _open_engine(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ)},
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
        exec_id = res["execution_id"]
        sess = h.sessions[uid]
        sess.ready = True
        release = asyncio.Event()
        started = asyncio.Event()
        sess.process.stdin = _BlockedInput(release, started)  # type: ignore[assignment]
        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-h"}
        mid = _seed_passing_message(eng, session_id=exec_id, generation=1, native_id="nid-h1", witness=w, key="kh1")
        send_task = asyncio.create_task(
            sess.send(generation=1, message_id=mid, native_id="nid-h1", witness=w, text="holding", delivery="steer")
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)
        h.begin_shutdown(exit_process=False)

        health = await h.dispatch({"method": "health", "params": {}})
        assert health["stopping"] is True
        assert len(health["drain_holders"]) == 1
        holder = health["drain_holders"][0]
        assert holder["execution_id"] == exec_id
        assert holder["generation"] == 1
        assert holder["message"]["message_id"] == mid
        assert holder["message"]["native_id"] == "nid-h1"

        release.set()
        await asyncio.wait_for(send_task, timeout=2.0)
        assert h.shutdown_task is not None
        await asyncio.wait_for(h.shutdown_task, timeout=2.0)
        await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
        sess.process.paused = False
        sess.process.stdout.wake.set()
        sess.process.stderr.wake.set()
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_drained_marked_on_own_operation_row_only(tmp_path):
    eng = _open_engine(tmp_path)
    h = host_mod.Host(root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=eng)
    try:
        own_w = h.own_witness
        other_w = {"pid": own_w["pid"] + 1, "pid_start": own_w["pid_start"] + 1, "boot_id": own_w["boot_id"]}
        _seed_restart_op(h.store, operation_id="op-own", old_witness=own_w)
        _seed_restart_op(h.store, operation_id="op-other", old_witness=other_w)

        # Wrong witness on op-other marks 0 rows.
        assert restart_record.mark_drained(h.store, "op-other", old_host_witness=own_w, streams=[("cc-x", 1)]) is False
        assert h.store.db.execute("SELECT old_host_drained FROM restart_operations WHERE operation_id = 'op-other'").fetchone()[0] == 0
        assert h.store.db.execute("SELECT COUNT(*) FROM restart_drained_streams WHERE operation_id = 'op-other'").fetchone()[0] == 0

        # Own witness on op-own marks strictly op-own and inserts its streams.
        assert restart_record.mark_drained(h.store, "op-own", old_host_witness=own_w, streams=[("cc-x", 1)]) is True
        assert h.store.db.execute("SELECT old_host_drained FROM restart_operations WHERE operation_id = 'op-own'").fetchone()[0] == 1
        assert h.store.db.execute("SELECT old_host_drained FROM restart_operations WHERE operation_id = 'op-other'").fetchone()[0] == 0
    finally:
        h.close_stores()
        eng.close()


def test_adopter_refuses_input_stream_not_known_without_recorded_drain(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_no_drain_rec")
    eng = _open_engine(tmp_path)
    host_root = tmp_path / "host"
    uid = str(uuid.uuid4())
    exec_id = f"cc-{uid}"

    async def scenario():
        h1 = host_mod.Host(
            root=host_root,
            socket_path=tmp_path / "h1.sock",
            engine_store=eng,
            launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ)},
        )
        await h1.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            auto_initialize=False,
        )
        sess1 = h1.sessions[uid]
        for t in sess1.tasks:
            t.cancel()
        await asyncio.gather(*sess1.tasks, return_exceptions=True)
        sess1.process.close_readers()
        if sess1.process.pidfd is not None:
            asyncio.get_running_loop().remove_reader(sess1.process.pidfd)
            os.close(sess1.process.pidfd)
            sess1.process.pidfd = None
        h1.close_stores()

        # Plain start (no operation_id / no old_host_drained=1) adopts with input_stream_known=False.
        h2 = host_mod.Host(root=host_root, socket_path=tmp_path / "h2.sock", engine_store=eng, operation_id=None)
        try:
            await adoption.start(h2)
            sess2 = h2.sessions[uid]
            assert sess2.input_stream_known is False
            assert sess2.ready is False
            w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-n"}
            mid = _seed_passing_message(eng, session_id=exec_id, generation=1, native_id="nid-nk", witness=w, key="knk")
            ans = await sess2.send(generation=1, message_id=mid, native_id="nid-nk", witness=w, text="no", delivery="steer")
            assert ans["status"] == "refused"
            assert ans["code"] == "input_stream_not_known"
            await h2.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
            await asyncio.wait_for(sess2.drained_event.wait(), timeout=5.0)
        finally:
            h2.close_stores()

    try:
        asyncio.run(scenario())
    finally:
        eng.close()


def test_second_successor_witness_returns_drained_to_zero(tmp_path):
    eng = _open_engine(tmp_path)
    h = host_mod.Host(root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=eng)
    try:
        _seed_restart_op(h.store, operation_id="op-2nd", old_witness=h.own_witness, old_host_drained=1)
        with h.store.transaction() as db:
            db.execute("INSERT INTO restart_drained_streams VALUES ('op-2nd', 'cc-a', 1)")

        # First successor keeps old_host_drained = 1.
        w1 = {"pid": 10001, "pid_start": 111, "boot_id": "boot-1"}
        r1 = restart_record.record_successor_witness(h.store, "op-2nd", w1)
        assert r1["second_successor"] is False
        assert r1["old_host_drained"] == 1
        valid1, streams1 = restart_record.adopted_drained_streams(h.store, "op-2nd", host_witness=w1)
        assert valid1 is True and streams1 == frozenset({("cc-a", 1)})

        # Second successor returns old_host_drained to 0 in the same transaction.
        w2 = {"pid": 10002, "pid_start": 222, "boot_id": "boot-1"}
        r2 = restart_record.record_successor_witness(h.store, "op-2nd", w2)
        assert r2["second_successor"] is True
        assert r2["old_host_drained"] == 0
        valid2, streams2 = restart_record.adopted_drained_streams(h.store, "op-2nd", host_witness=w2)
        assert valid2 is False and streams2 == frozenset()
    finally:
        h.close_stores()
        eng.close()


def test_unrecorded_child_keeps_the_drain_record(tmp_path):
    eng = _open_engine(tmp_path)
    h = host_mod.Host(root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=eng)
    try:
        _seed_restart_op(h.store, operation_id="op-unrec", old_witness=h.own_witness, old_host_drained=1)
        with h.store.transaction() as db:
            db.execute("INSERT INTO restart_drained_streams VALUES ('op-unrec', 'cc-u', 1)")

        # Before any successor witness is recorded (an unrecorded child died before go),
        # recording the first recorded successor keeps old_host_drained == 1.
        w1 = {"pid": 20001, "pid_start": 333, "boot_id": "boot-1"}
        r1 = restart_record.record_successor_witness(h.store, "op-unrec", w1)
        assert r1["second_successor"] is False
        assert r1["old_host_drained"] == 1
        valid, streams = restart_record.adopted_drained_streams(h.store, "op-unrec", host_witness=w1)
        assert valid is True and streams == frozenset({("cc-u", 1)})
    finally:
        h.close_stores()
        eng.close()


def test_stop_successor_returns_drained_to_zero(tmp_path):
    eng = _open_engine(tmp_path)
    h = host_mod.Host(root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=eng)
    try:
        _seed_restart_op(h.store, operation_id="op-stop-succ", old_witness=h.own_witness, old_host_drained=1)
        w1 = {"pid": 30001, "pid_start": 444, "boot_id": "boot-1"}
        restart_record.record_successor_witness(h.store, "op-stop-succ", w1)
        res = restart_record.stop_successor_reset(h.store, "op-stop-succ")
        assert res["phase"] == "old_stopped"
        assert res["old_host_drained"] == 0
        row = h.store.db.execute(
            "SELECT phase, old_host_drained, new_host_pid FROM restart_operations WHERE operation_id = 'op-stop-succ'"
        ).fetchone()
        assert (row["phase"], row["old_host_drained"], row["new_host_pid"]) == ("old_stopped", 0, None)
    finally:
        h.close_stores()
        eng.close()


def test_inherited_not_known_stream_never_named_by_a_clean_exit(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_no_launder")
    eng = _open_engine(tmp_path)
    host_root = tmp_path / "host"
    uid = str(uuid.uuid4())
    exec_id = f"cc-{uid}"

    async def scenario():
        # Launch child under h1 and exit WITHOUT marking drained (simulating crash).
        h1 = host_mod.Host(
            root=host_root,
            socket_path=tmp_path / "h1.sock",
            engine_store=eng,
            launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ)},
        )
        await h1.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            auto_initialize=False,
        )
        s1 = h1.sessions[uid]
        for t in s1.tasks:
            t.cancel()
        await asyncio.gather(*s1.tasks, return_exceptions=True)
        s1.process.close_readers()
        if s1.process.pidfd is not None:
            asyncio.get_running_loop().remove_reader(s1.process.pidfd)
            os.close(s1.process.pidfd)
            s1.process.pidfd = None
        h1.close_stores()

        # h2 adopts as input_stream_known=False, then performs a CLEAN warm drain_and_exit!
        h2 = host_mod.Host(root=host_root, socket_path=tmp_path / "h2.sock", engine_store=eng, operation_id="op-clean-exit")
        try:
            _seed_restart_op(h2.store, operation_id="op-clean-exit", old_witness=h2.own_witness)
            await adoption.start(h2)
            assert h2.sessions[uid].input_stream_known is False

            h2.begin_shutdown(exit_process=False)
            assert h2.shutdown_task is not None
            drain_res = await asyncio.wait_for(h2.shutdown_task, timeout=2.0)
            assert drain_res["marked"] is True
            # Inherited unknown stream MUST NEVER be laundered into restart_drained_streams!
            assert (exec_id, 1) not in drain_res["streams"]
            rows = h2.store.db.execute(
                "SELECT session_id, generation FROM restart_drained_streams WHERE operation_id = 'op-clean-exit'"
            ).fetchall()
            assert rows == []

            sess2 = h2.sessions[uid]
            await h2.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
            sess2.process.paused = False
            sess2.process.stdout.wake.set()
            sess2.process.stderr.wake.set()
            await asyncio.wait_for(sess2.drained_event.wait(), timeout=5.0)
        finally:
            h2.close_stores()

    try:
        asyncio.run(scenario())
    finally:
        eng.close()


def test_successor_writes_only_to_named_streams(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_named_only")
    eng = _open_engine(tmp_path)
    host_root = tmp_path / "host"
    uid_a = str(uuid.uuid4())
    uid_b = str(uuid.uuid4())
    exec_a = f"cc-{uid_a}"
    exec_b = f"cc-{uid_b}"

    async def scenario():
        h1 = host_mod.Host(
            root=host_root,
            socket_path=tmp_path / "h1.sock",
            engine_store=eng,
            launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ)},
        )
        await h1.launch(
            native_uuid=uid_a,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            auto_initialize=False,
        )
        await h1.launch(
            native_uuid=uid_b,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            auto_initialize=False,
        )
        # Mark ONLY exec_a in restart_drained_streams (omitting exec_b).
        _seed_restart_op(h1.store, operation_id="op-named", old_witness=h1.own_witness, old_host_drained=0)
        assert restart_record.mark_drained(h1.store, "op-named", old_host_witness=h1.own_witness, streams=[(exec_a, 1)]) is True
        for s in list(h1.sessions.values()):
            for t in s.tasks:
                t.cancel()
            await asyncio.gather(*s.tasks, return_exceptions=True)
            s.process.close_readers()
            if s.process.pidfd is not None:
                asyncio.get_running_loop().remove_reader(s.process.pidfd)
                os.close(s.process.pidfd)
                s.process.pidfd = None
        h1.close_stores()

        h2 = host_mod.Host(root=host_root, socket_path=tmp_path / "h2.sock", engine_store=eng, operation_id="op-named")
        try:
            await adoption.start(h2)
            assert h2.sessions[uid_a].input_stream_known is True
            assert h2.sessions[uid_b].input_stream_known is False

            w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-s"}
            ma = _seed_passing_message(eng, session_id=exec_a, generation=1, native_id="nid-a", witness=w, key="ka")
            mb = _seed_passing_message(eng, session_id=exec_b, generation=1, native_id="nid-b", witness=w, key="kb")

            ans_a = await h2.sessions[uid_a].send(generation=1, message_id=ma, native_id="nid-a", witness=w, text="ok", delivery="steer")
            ans_b = await h2.sessions[uid_b].send(generation=1, message_id=mb, native_id="nid-b", witness=w, text="no", delivery="steer")
            assert ans_a["status"] == "written"
            assert ans_b["status"] == "refused" and ans_b["code"] == "input_stream_not_known"

            sa = h2.sessions[uid_a]
            sb = h2.sessions[uid_b]
            await h2.stop_session(exec_a, 1, stop_grace_s=1.0, kill_grace_s=1.0)
            await h2.stop_session(exec_b, 1, stop_grace_s=1.0, kill_grace_s=1.0)
            await asyncio.wait_for(sa.drained_event.wait(), timeout=5.0)
            await asyncio.wait_for(sb.drained_event.wait(), timeout=5.0)
        finally:
            h2.close_stores()

    try:
        asyncio.run(scenario())
    finally:
        eng.close()


def test_mark_drained_takes_no_restart_lock_and_error_leaves_zero(tmp_path):
    eng = _open_engine(tmp_path)
    h = host_mod.Host(root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=eng)
    # Hold exclusive restart.lock outside mark_drained to prove mark_drained NEVER acquires restart.lock!
    rlock_fd = os.open(tmp_path / "host" / "restart.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(rlock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        _seed_restart_op(h.store, operation_id="op-nolock", old_witness=h.own_witness)
        assert restart_record.mark_drained(h.store, "op-nolock", old_host_witness=h.own_witness, streams=[("cc-1", 1)]) is True
        assert h.store.db.execute("SELECT old_host_drained FROM restart_operations WHERE operation_id = 'op-nolock'").fetchone()[0] == 1

        # A SQLite write error (e.g., locked database / failing transaction) logs and leaves old_host_drained = 0.
        _seed_restart_op(h.store, operation_id="op-err", old_witness=h.own_witness)

        class _BrokenStore:
            def transaction(self):
                raise sqlite3.OperationalError("database is locked")

        assert restart_record.mark_drained(_BrokenStore(), "op-err", old_host_witness=h.own_witness, streams=[("cc-1", 1)]) is False  # type: ignore[arg-type]
        assert h.store.db.execute("SELECT old_host_drained FROM restart_operations WHERE operation_id = 'op-err'").fetchone()[0] == 0
    finally:
        os.close(rlock_fd)
        h.close_stores()
        eng.close()


def test_exit_awaits_running_neon_hook_threads(tmp_path):
    eng = _open_engine(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        operation_id="op-hook-thread",
    )
    _seed_restart_op(h.store, operation_id="op-hook-thread", old_witness=h.own_witness)

    async def scenario():
        entered = threading.Event()
        release = threading.Event()
        finished = threading.Event()

        def slow_hook():
            entered.set()
            release.wait(timeout=5.0)
            finished.set()
            return "hook-done"

        hook_task = asyncio.create_task(h.antigravity.run_hook_thread("neon-sess-1", slow_hook))
        await asyncio.to_thread(entered.wait, 2.0)
        assert entered.is_set()

        h.begin_shutdown(exit_process=False)
        await asyncio.sleep(0.08)
        assert h.shutdown_task is not None and not h.shutdown_task.done()
        assert not finished.is_set()

        release.set()
        assert await asyncio.wait_for(hook_task, timeout=2.0) == "hook-done"
        drain_res = await asyncio.wait_for(h.shutdown_task, timeout=2.0)
        assert finished.is_set()
        assert drain_res["marked"] is True

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_drain_marks_the_operation_stopping_this_host_not_its_start_operation(tmp_path):
    """Two warm restarts in a row, as they really run: the row that STARTED this host names the previous
    host as old_host; the row stopping it is another operation whose id it never receives (SIGTERM only)."""
    eng = _open_engine(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        operation_id="op-started-me",
    )
    own_w = h.own_witness
    previous_w = {"pid": own_w["pid"] + 1, "pid_start": own_w["pid_start"] + 1, "boot_id": own_w["boot_id"]}
    _seed_restart_op(h.store, operation_id="op-started-me", old_witness=previous_w, phase="completed")
    _seed_restart_op(h.store, operation_id="op-stopping-me", old_witness=own_w)

    async def scenario():
        h.begin_shutdown(exit_process=False)
        assert h.shutdown_task is not None
        return await asyncio.wait_for(h.shutdown_task, timeout=2.0)

    try:
        drain_res = asyncio.run(scenario())
        assert drain_res["marked"] is True
        assert drain_res["operation_id"] == "op-stopping-me"
        rows = dict(h.store.db.execute("SELECT operation_id, old_host_drained FROM restart_operations").fetchall())
        assert rows == {"op-started-me": 0, "op-stopping-me": 1}
    finally:
        h.close_stores()
        eng.close()


def test_stopping_operation_for_refuses_missing_and_ambiguous_rows(tmp_path):
    eng = _open_engine(tmp_path)
    h = host_mod.Host(root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=eng)
    try:
        own_w = h.own_witness
        assert restart_record.stopping_operation_for(h.store, own_w) is None
        assert restart_record.stopping_operation_for(h.store, None) is None
        _seed_restart_op(h.store, operation_id="op-done", old_witness=own_w, phase="old_stopped")
        assert restart_record.stopping_operation_for(h.store, own_w) is None
        _seed_restart_op(h.store, operation_id="op-a", old_witness=own_w)
        assert restart_record.stopping_operation_for(h.store, own_w) == "op-a"
        _seed_restart_op(h.store, operation_id="op-b", old_witness=own_w)
        assert restart_record.stopping_operation_for(h.store, own_w) is None
    finally:
        h.close_stores()
        eng.close()


def test_await_hook_threads_drains_active_events_conflict_stops_and_filters_done_items(tmp_path):
    """R2 / Tower Q2: await_hook_threads drains active hook handoff events and keyed conflict-stop
    tasks, filters already-done/set items so pending discard callbacks never spin, and never awaits
    drained_event against shutdown-paused stdout."""
    import concurrent.futures

    eng = _open_engine(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        operation_id="op-r2-drain",
    )
    _seed_restart_op(h.store, operation_id="op-r2-drain", old_witness=h.own_witness)

    async def scenario():
        assert hasattr(h.antigravity, "_active_hook_events")
        assert hasattr(h.antigravity, "_conflict_stop_tasks")

        # 1. Already-done futures/tasks and already-set events still sitting in the sets (before discard callbacks run)
        #    MUST be filtered out so await_hook_threads exits immediately without spinning.
        done_cfut: concurrent.futures.Future[str] = concurrent.futures.Future()
        done_cfut.set_result("ok")
        done_afut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        done_afut.set_result("ok")
        done_event = asyncio.Event()
        done_event.set()
        done_stop = asyncio.create_task(asyncio.sleep(0))
        await done_stop

        h.antigravity._hook_thread_futures.add(done_cfut)
        h.antigravity._hook_tasks.add(done_afut)
        h.antigravity._active_hook_events.add(done_event)
        h.antigravity._conflict_stop_tasks[("agy-done", 1)] = done_stop

        await asyncio.wait_for(h.antigravity.await_hook_threads(), timeout=1.0)

        h.antigravity._hook_thread_futures.discard(done_cfut)
        h.antigravity._hook_tasks.discard(done_afut)
        h.antigravity._active_hook_events.discard(done_event)
        h.antigravity._conflict_stop_tasks.pop(("agy-done", 1), None)

        # 2. Pending active hook event AND subsequent keyed conflict-stop task MUST both block drain_and_exit.
        hook_done = asyncio.Event()
        stop_release = asyncio.Event()
        stop_finished = False
        h.antigravity._active_hook_events.add(hook_done)

        async def _conflict_stop():
            nonlocal stop_finished
            await stop_release.wait()
            stop_finished = True

        h.begin_shutdown(exit_process=False)
        await asyncio.sleep(0.05)
        assert h.shutdown_task is not None and not h.shutdown_task.done()

        # Register conflict-stop task BEFORE releasing hook_done (exact _handle_hook handoff ordering).
        stop_task = asyncio.create_task(_conflict_stop())
        h.antigravity._conflict_stop_tasks[("agy-live", 1)] = stop_task
        stop_task.add_done_callback(lambda _t: h.antigravity._conflict_stop_tasks.pop(("agy-live", 1), None))
        hook_done.set()
        h.antigravity._active_hook_events.discard(hook_done)

        await asyncio.sleep(0.05)
        assert not h.shutdown_task.done()
        assert stop_finished is False

        stop_release.set()
        drain_res = await asyncio.wait_for(h.shutdown_task, timeout=2.0)
        assert stop_finished is True
        assert drain_res["marked"] is True

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_drain_and_exit_excludes_closing_streams_while_returncode_is_none(tmp_path, monkeypatch):
    """R2: Host.drain_and_exit excludes any closing stream from known_streams / restart_drained_streams
    even when input_stream_known is True and process.returncode is still None; successor adopts it read-only."""
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_closing_excl")
    eng = _open_engine(tmp_path)
    host_root = tmp_path / "host"
    uid_live = str(uuid.uuid4())
    uid_closing = str(uuid.uuid4())
    exec_live = f"cc-{uid_live}"
    exec_closing = f"cc-{uid_closing}"

    async def scenario():
        h1 = host_mod.Host(
            root=host_root,
            socket_path=tmp_path / "h1.sock",
            engine_store=eng,
            operation_id="op-closing-excl",
            launch_builder=lambda gen_dir, **kw: {
                "argv": [sys.executable, "-c", "import time; time.sleep(60)"],
                "env": dict(os.environ),
            },
        )
        h1_closed = False
        try:
            _seed_restart_op(h1.store, operation_id="op-closing-excl", old_witness=h1.own_witness)
            await h1.launch(
                native_uuid=uid_live,
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="",
                auto_initialize=False,
            )
            await h1.launch(
                native_uuid=uid_closing,
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="",
                auto_initialize=False,
            )
            s_live = h1.sessions[uid_live]
            s_closing = h1.sessions[uid_closing]
            s_closing.closing = True
            assert s_live.input_stream_known is True and s_live.process.returncode is None
            assert s_closing.input_stream_known is True and s_closing.process.returncode is None

            h1.begin_shutdown(exit_process=False)
            assert h1.shutdown_task is not None
            drain_res = await asyncio.wait_for(h1.shutdown_task, timeout=2.0)
            assert drain_res["marked"] is True
            assert (exec_live, 1) in drain_res["streams"]
            assert (exec_closing, 1) not in drain_res["streams"]
            recorded = {
                (r["session_id"], r["generation"])
                for r in h1.store.db.execute(
                    "SELECT session_id, generation FROM restart_drained_streams WHERE operation_id = 'op-closing-excl'"
                ).fetchall()
            }
            assert recorded == {(exec_live, 1)}

            # Detach h1 without killing children so h2 adopts both and proves read-only adoption of excluded closing stream.
            for s in list(h1.sessions.values()):
                for t in s.tasks:
                    t.cancel()
                await asyncio.gather(*s.tasks, return_exceptions=True)
                s.process.close_readers()
                if s.process.pidfd is not None:
                    asyncio.get_running_loop().remove_reader(s.process.pidfd)
                    os.close(s.process.pidfd)
                    s.process.pidfd = None
            h1.close_stores()
            h1_closed = True
        finally:
            if not h1_closed:
                for s in list(h1.sessions.values()):
                    try:
                        s.process.terminate()
                    except Exception:
                        pass
                    try:
                        s.process.close_readers()
                    except Exception:
                        pass
                h1.close_stores()

        h2 = host_mod.Host(
            root=host_root,
            socket_path=tmp_path / "h2.sock",
            engine_store=eng,
            operation_id="op-closing-excl",
        )
        try:
            await adoption.start(h2)
            assert h2.sessions[uid_live].input_stream_known is True
            assert h2.sessions[uid_closing].input_stream_known is False
            for eid, uid in ((exec_live, uid_live), (exec_closing, uid_closing)):
                sess = h2.sessions[uid]
                await h2.stop_session(eid, 1, stop_grace_s=1.0, kill_grace_s=1.0)
                await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)
        finally:
            h2.close_stores()

    try:
        asyncio.run(scenario())
    finally:
        eng.close()
