"""P2 production-seam proofs for locked Claude-host recovery spec [ap:UM0IN6] rev 2.

All stores, FIFO channels, spool files and native children are private. Typed fault
injection leaves the real Store transaction and reader boundaries in place.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
import uuid

import pytest

import _test_u3_host_fixture
from claude_headless import accounts, agy_hooks, antigravity, channels, host as host_mod
from engine.room import Room
from engine.state import sessions
from engine import store as store_mod
from sqlite_errors import is_sqlite_locked


def _line(frame):
    return (json.dumps(frame) + "\n").encode("utf-8")


def _sqlite_error(code):
    error = sqlite3.OperationalError("database is locked")
    error.sqlite_errorcode = code
    return error


def _noise(neon):
    if neon:
        return {"method": "session/update", "params": {"update": {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "memory only"},
        }}}
    return {"type": "stream_event", "event": {
        "type": "content_block_delta", "delta": {"type": "text_delta", "text": "memory only"},
    }}


def _durable(neon):
    if neon:
        return {"method": "session/update", "params": {"update": {
            "sessionUpdate": "usage_update", "used": 17, "size": 200000,
        }}}
    return {"type": "result", "written_at": 1797854400.0}


@pytest.fixture
def world(tmp_path):
    store = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    _test_u3_host_fixture.seed_login_selection(
        store, config_dir=str(tmp_path / "login"),
        identity_value=accounts.email_identity("reader@example.invalid"),
    )
    host = host_mod.Host(
        root=tmp_path / "host", socket_path=tmp_path / "h.sock", engine_store=store,
        auth_reader=lambda _: {
            "loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
            "email": "reader@example.invalid", "subscriptionType": "max",
        },
        bound_usage_reader=lambda _, **kw: {
            "ok": True, "auth_refused": False, "profile_ok": True, "usage_ok": True,
            "scope": "acct/org", "usage": {
                "five_hour": {"utilization": 1.0}, "seven_day": {"utilization": 1.0},
            },
        },
    )
    try:
        yield store, host
    finally:
        host.antigravity._hook_executor.shutdown(wait=True)
        host.close_stores()
        store.close()


async def _wait(predicate, *, readers=(), seconds=10):
    async def observe():
        while not predicate():
            for reader in readers:
                if reader.done():
                    raise AssertionError(f"Reader stopped before progress: {reader.exception()!r}")
            await asyncio.sleep(0.005)
    await asyncio.wait_for(observe(), timeout=seconds)


async def _spawn(world, tmp_path, *, neon=False):
    store, host = world
    sid = str(uuid.uuid4())
    execution_id = ("agy-" if neon else "cc-") + sid
    run_dir = tmp_path / sid
    run_dir.mkdir()
    log = run_dir / "stdin.jsonl"
    child = (
        "import json, pathlib, sys\n"
        "log = pathlib.Path(sys.argv[1])\n"
        "for line in sys.stdin:\n"
        "    with log.open('a') as stream:\n"
        "        stream.write(line)\n"
        "    command = json.loads(line)\n"
        "    for frame in command.get('emit', []):\n"
        "        print(json.dumps(frame), flush=True)\n"
    )
    process = channels.spawn(
        [sys.executable, "-u", "-c", child, str(log)],
        run_dir=run_dir, cwd=str(tmp_path), env=dict(os.environ),
    )
    spool = str(run_dir / "stdout.bin")
    proof = process.proof
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, generation, spool, read_offset, model, "
            "role, holds_seat, covered_seq, close_on_done, pid, pid_start, boot_id, "
            "run_dir, engine_session_id, cwd, effort, app_act) "
            "VALUES (?, ?, 1, ?, 0, ?, 'worker', 0, 0, 0, ?, ?, ?, ?, ?, ?, 'high', NULL)",
            (execution_id, "antigravity" if neon else "claude", spool,
             "antigravity/gemini-4-neon" if neon else "anthropic/claude-opus-4-6",
             proof["pid"], proof["pid_start"], proof["boot_id"], str(run_dir),
             sid, str(tmp_path)),
        )
    common = dict(
        sid=sid, execution_id=execution_id, generation=1, process=process,
        spool_path=spool, run_dir=str(run_dir), binding="private-test-binding",
    )
    if neon:
        session = antigravity.Native(host.antigravity, engine_session_id=sid, **common)
        host.antigravity.sessions[sid] = session
        await session.start_io()
        session.setup_complete = True
        session.ready.set()
    else:
        session = host_mod.NativeSession(host, applied_model="claude-opus-4-6", **common)
        host.sessions[sid] = session
        session.ready = True
        session.start()
    return session, log


@asynccontextmanager
async def _running(world, tmp_path, *, engines=(False,)):
    host = world[1]
    running = []
    tail = asyncio.create_task(channels.tail_tick(host))
    try:
        for neon in engines:
            running.append(await _spawn(world, tmp_path, neon=neon))
        yield running
    finally:
        for session, _ in running:
            session.process.terminate()
        for session, _ in running:
            await asyncio.wait_for(session.process.wait(), timeout=5)
            await asyncio.wait_for(asyncio.gather(*session.tasks, return_exceptions=True), timeout=10)
            session.process.close_readers()
        tail.cancel()
        await asyncio.gather(tail, return_exceptions=True)


async def _emit(session, frames):
    session.writes.put_nowait({"kind": "driver", "data": _line({"emit": frames})})
    await session.writes.join()


def _row(store, session):
    return store.read("SELECT * FROM sessions WHERE id = ?", (session.execution_id,))[0]


def _input(log):
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


@pytest.mark.parametrize("neon", [False, True])
def test_p2a_memory_chunks_do_no_fsync_and_commit_uses_host_db(world, tmp_path, monkeypatch, neon):
    store, _ = world

    async def scenario():
        async with _running(world, tmp_path, engines=(neon,)) as [(session, _)]:
            loop_thread = threading.get_ident()
            fsyncs = []
            real_fsync = os.fsync
            stdout_fd = session.process.stdout.fd

            def observed(fd):
                if fd == stdout_fd:
                    fsyncs.append((threading.get_ident(), threading.current_thread().name))
                return real_fsync(fd)

            monkeypatch.setattr(os, "fsync", observed)
            await _emit(session, [_noise(neon)] * 3)
            memory_end = len(_line(_noise(neon))) * 3
            await _wait(lambda: session.process.stdout.checkpoint == memory_end, readers=[session.tasks[1]])
            assert fsyncs == [], "Memory-only live chunks must perform zero fsync calls."
            assert _row(store, session)["read_offset"] == 0
            await _emit(session, [_durable(neon)])
            end = memory_end + len(_line(_durable(neon)))
            await _wait(lambda: session.process.stdout.checkpoint == end, readers=[session.tasks[1]])
            assert _row(store, session)["read_offset"] == end
            assert len(fsyncs) == 1
            assert all(tid != loop_thread and name.startswith("host-db") for tid, name in fsyncs)
    asyncio.run(scenario())


def test_p2a_claude_typed_locks_reply_once_and_memoize_transcript(world, tmp_path, monkeypatch):
    store, _ = world
    transcript_calls = []
    output_calls = []
    real_transcript = sessions.record_transcript_path
    real_output = sessions.record_output

    def transcript(tx, **kwargs):
        transcript_calls.append(threading.current_thread().name)
        if len(transcript_calls) <= 2:
            raise _sqlite_error(sqlite3.SQLITE_BUSY)
        return real_transcript(tx, **kwargs)

    def output(tx, **kwargs):
        output_calls.append((threading.current_thread().name, kwargs["read_offset"]))
        if len(output_calls) <= 2:
            raise _sqlite_error(sqlite3.SQLITE_LOCKED)
        return real_output(tx, **kwargs)

    monkeypatch.setattr(sessions, "record_transcript_path", transcript)
    monkeypatch.setattr(sessions, "record_output", output)

    async def scenario():
        async with _running(world, tmp_path) as [(session, log)]:
            tpath = str(tmp_path / "transcript.jsonl")
            frames = [{
                "type": "control_request", "request_id": rid, "request": {
                    "subtype": "hook_callback", "callback_id": host_mod.ROOT_SEARCH_HOOK,
                    "input": {"hook_event_name": event, "session_id": session.sid,
                              "transcript_path": tpath, "cwd": str(tmp_path),
                              "tool_name": "Read", "tool_input": {}},
                },
            } for rid, event in (("ups", "UserPromptSubmit"), ("ptu", "PreToolUse"), ("same", "PreToolUse"))]
            frames += [_noise(False), _durable(False)]
            await _emit(session, frames)
            end = sum(len(_line(frame)) for frame in frames)
            await _wait(lambda: session.process.stdout.checkpoint == end, readers=[session.tasks[1]])
            await _wait(lambda: len([x for x in _input(log) if x.get("type") == "control_response"]) == 3)
            replies = [x["response"]["request_id"] for x in _input(log) if x.get("type") == "control_response"]
            assert sorted(replies) == ["ptu", "same", "ups"], "Phase B retry must never repeat a hook response."
            assert len(transcript_calls) == 3, "Only the first path records, after its two typed lock retries."
            assert all(name.startswith("host-db") for name in transcript_calls)
            assert all(name.startswith("host-db") for name, _ in output_calls)
            assert _row(store, session)["read_offset"] == end
            assert _row(store, session)["transcript_path"] == tpath
            assert not session.tasks[1].done()
    asyncio.run(scenario())


def test_p2a_neon_typed_lock_keeps_permission_once_and_records_reply(world, tmp_path, monkeypatch):
    store, _ = world
    calls = []
    actual = sessions.record_output

    def output(tx, **kwargs):
        calls.append(threading.current_thread().name)
        if len(calls) <= 2:
            raise _sqlite_error(sqlite3.SQLITE_BUSY)
        return actual(tx, **kwargs)

    monkeypatch.setattr(sessions, "record_output", output)

    async def scenario():
        async with _running(world, tmp_path, engines=(True,)) as [(session, log)]:
            with store.write("state") as tx:
                tx.execute(
                    'INSERT INTO messages (key, kind, "to", state, passed_to, native_id, generation, '
                    "wake, delivery, created_at, claims) "
                    "VALUES ('p2-neon-prompt', 'steer', ?, 'passed', ?, 'prompt-1', 1, 'now', 'steer', 1, 0)",
                    (session.execution_id, session.execution_id),
                )
            frames = [
                {"method": "session/request_permission", "id": "permission-1",
                 "params": {"options": [{"kind": "allow_once", "optionId": "yes"}]}},
                _noise(True),
                {"jsonrpc": "2.0", "id": "prompt-1", "result": {"stopReason": "end_turn"}},
            ]
            await _emit(session, frames)
            end = sum(len(_line(frame)) for frame in frames)
            await _wait(lambda: session.process.stdout.checkpoint == end, readers=[session.tasks[1]])
            await _wait(lambda: any(x.get("id") == "permission-1" for x in _input(log)))
            assert len([x for x in _input(log) if x.get("id") == "permission-1"]) == 1
            assert all(name.startswith("host-db") for name in calls)
            message = store.read("SELECT replied_at FROM messages WHERE key = 'p2-neon-prompt'")[0]
            assert message["replied_at"] is not None
            assert _row(store, session)["read_offset"] == end
            assert not session.tasks[1].done()
    asyncio.run(scenario())


def test_p2a_neon_hooks_separate_host_db_from_local_delivery(world, tmp_path, monkeypatch):
    store, host = world
    actual_transcript = sessions.record_transcript_path
    actual_delete = antigravity.check_delete
    actual_hook = agy_hooks.handle_hook
    transcript_threads, delete_threads, delivery_threads = [], [], []

    def transcript(tx, **kwargs):
        transcript_threads.append(threading.current_thread().name)
        if len(transcript_threads) == 1:
            raise _sqlite_error(sqlite3.SQLITE_BUSY)
        return actual_transcript(tx, **kwargs)

    def deleting(*args, **kwargs):
        delete_threads.append(threading.current_thread().name)
        return actual_delete(*args, **kwargs)

    def delivery(*args, **kwargs):
        delivery_threads.append(threading.current_thread().name)
        return actual_hook(*args, **kwargs)

    monkeypatch.setattr(sessions, "record_transcript_path", transcript)
    monkeypatch.setattr(antigravity, "check_delete", deleting)
    monkeypatch.setattr(agy_hooks, "handle_hook", delivery)

    async def scenario():
        async with _running(world, tmp_path, engines=(True,)) as [(session, _)]:
            artifact = tmp_path / session.engine_session_id
            artifact.mkdir(exist_ok=True)
            tpath = artifact / "transcript_full.jsonl"
            tpath.touch()
            common = {
                "conversationId": session.engine_session_id, "artifactDirectoryPath": str(artifact),
                "transcriptPath": str(tpath), "cwd": str(tmp_path), "stepIdx": 1,
            }
            for event in ("PreToolUse", "PreInvocation"):
                payload = {**common, "hookEventName": event}
                if event == "PreToolUse":
                    payload["toolCall"] = {
                        "id": "read-only-command", "name": "run_command",
                        "args": {"CommandLine": "echo allowed"},
                    }
                answer = await host.antigravity._handle_hook(
                    execution_id=session.execution_id, generation=1, binding=session.binding,
                    raw=json.dumps(payload),
                )
                assert isinstance(json.loads(answer["response_text"]), dict)
            assert len(transcript_threads) == 2
            assert all(name.startswith("host-db") for name in transcript_threads + delete_threads)
            assert len(delete_threads) == 1
            assert delivery_threads and all(name.startswith("neon-hook") for name in delivery_threads)
            assert _row(store, session)["transcript_path"] == str(tpath)
            assert not host.antigravity._active_hook_events
    asyncio.run(scenario())


@pytest.mark.parametrize("neon", [False, True])
@pytest.mark.parametrize("fault", ["typed_non_lock", "short_file"])
def test_p2b_fatal_reader_error_is_visible_and_fails_pending_calls(
    world, tmp_path, monkeypatch, neon, fault,
):
    store, host = world

    async def scenario():
        async with _running(world, tmp_path, engines=(neon,)) as [(session, _)]:
            if fault == "short_file":
                await _emit(session, [_durable(neon)])
                await _wait(lambda: session.process.stdout.checkpoint > 0, readers=[session.tasks[1]])
            pending = asyncio.create_task(
                session.rpc("interrupt", {}, rpc_id="pending")
                if neon else session.run_control("interrupt", {}, request_id="pending")
            )
            if not neon:
                session.one_shot_future = asyncio.get_running_loop().create_future()
            try:
                await _wait(lambda: bool(session.pending if neon else session.controls_pending))
                calls = []
                if fault == "typed_non_lock":
                    def fail(tx, **kwargs):
                        calls.append(kwargs["read_offset"])
                        raise _sqlite_error(sqlite3.SQLITE_ERROR)
                    monkeypatch.setattr(sessions, "record_output", fail)
                    await _emit(session, [_durable(neon)])
                else:
                    Path(session.spool_path).write_bytes(b"")
                await _wait(lambda: session.tasks[1].done())
                assert not is_sqlite_locked(session.tasks[1].exception())
                assert session.reader_error is not None
                errors = host.health()["reader_errors"]
                assert errors == [{
                    "execution_id": session.execution_id, "generation": 1,
                    "engine": "antigravity" if neon else "claude", "error": session.reader_error,
                }]
                with pytest.raises(host_mod.SendBusy) as failed:
                    await asyncio.wait_for(pending, timeout=0.5)
                assert failed.value.code == "reader_failed"
                if not neon:
                    with pytest.raises(host_mod.SendBusy) as writer_failed:
                        await asyncio.wait_for(session.one_shot_future, timeout=0.5)
                    assert writer_failed.value.code == "reader_failed"
                if fault == "typed_non_lock":
                    assert len(calls) == 1, "SQLITE_ERROR must not retry even when its message says locked."
                    assert _row(store, session)["read_offset"] == 0
                send = await session.send(
                    generation=1, message_id=1, native_id="later", witness={}, text="later", delivery="steer",
                )
                assert send["code"] == "reader_failed"
                with pytest.raises(host_mod.SendBusy) as fresh:
                    await (session.rpc("interrupt", {}) if neon else session.run_control("interrupt", {}))
                assert fresh.value.code == "reader_failed"
            finally:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
    asyncio.run(scenario())


@pytest.mark.parametrize("workers", [1, 4])
def test_p2c_real_store_lock_storm_needs_single_host_db_worker(
    world, tmp_path, monkeypatch, workers,
):
    """The four-worker control must produce StoreError; the production one must not."""
    store, host = world
    monkeypatch.setattr(store_mod, "BUSY_SECONDS", 0.15)
    monkeypatch.setattr(store_mod, "LOCK_SECONDS", 0.30)
    store._run("PRAGMA busy_timeout=150")
    errors = []
    touches = []
    actual_held = store._held

    from contextlib import contextmanager

    @contextmanager
    def observed_held():
        touches.append(threading.current_thread().name)
        try:
            with actual_held():
                yield
        except BaseException as exc:
            errors.append(exc)
            raise

    monkeypatch.setattr(store, "_held", observed_held)

    async def scenario():
        async with _running(world, tmp_path, engines=(False, False, True, True)) as running:
            assert hasattr(host, "_db_executor"), "The dedicated host-db executor is required."
            if workers == 4:
                host._db_executor.shutdown(wait=True)
                host._db_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="host-db-control")
            sessions_live = [session for session, _ in running]
            frames = [_durable(isinstance(session, antigravity.Native)) for session in sessions_live]
            for session, frame in zip(sessions_live, frames):
                # Load the real spool bytes before taking the external SQLite lock.
                await _emit(session, [frame])
            await _wait(lambda: all(Path(s.spool_path).stat().st_size for s in sessions_live))
            # Reset on disk and in the real Reader before the contention wave.
            await _wait(lambda: all(s.process.stdout.checkpoint > 0 for s in sessions_live))
            errors.clear()
            touches.clear()
            hook_session = sessions_live[2]
            artifact = Path(hook_session.run_dir)
            tpath = artifact / "transcript_full.jsonl"
            tpath.touch()
            hook_payload = {
                "hookEventName": "PreInvocation", "conversationId": hook_session.engine_session_id,
                "artifactDirectoryPath": str(artifact), "transcriptPath": str(tpath),
                "cwd": str(tmp_path), "stepIdx": 1,
            }
            ready = threading.Event()
            release = threading.Event()

            def hold_external_lock():
                with sqlite3.connect(store.path, isolation_level=None) as external:
                    external.execute("BEGIN IMMEDIATE")
                    ready.set()
                    release.wait(0.55)
                    external.execute("ROLLBACK")

            holder = threading.Thread(target=hold_external_lock, name="external-sqlite-lock")
            holder.start()
            await _wait(ready.is_set)
            try:
                # These four durable frames run through real Native stdout and Store.write.
                for session, frame in zip(sessions_live, frames):
                    await _emit(session, [frame])
                # Also exercise the real preflight route while writes are contended.
                preflight = asyncio.create_task(host._resolve_claude_preflight(
                    mode="launch", role="worker", canonical_model="anthropic/claude-opus-4-6",
                ))
                hook = asyncio.create_task(host.antigravity._handle_hook(
                    execution_id=hook_session.execution_id, generation=1,
                    binding=hook_session.binding, raw=json.dumps(hook_payload),
                ))
                await asyncio.sleep(0.65)
                background_results = await asyncio.gather(preflight, hook, return_exceptions=True)
                await _wait(lambda: all(
                    s.tasks[1].done() or s.process.stdout.checkpoint == Path(s.spool_path).stat().st_size
                    for s in sessions_live
                ))
            finally:
                release.set()
                await asyncio.to_thread(holder.join)
            if workers == 1:
                assert not any(isinstance(result, BaseException) for result in background_results)
                assert not any(isinstance(exc, store_mod.StoreError) for exc in errors)
                assert any(is_sqlite_locked(exc) for exc in errors)
                assert host.health()["reader_errors"] == []
                assert all(_row(store, s)["read_offset"] == Path(s.spool_path).stat().st_size for s in sessions_live)
                off_loop = {name for name in touches if name != threading.main_thread().name}
                assert off_loop == {"host-db_0"}, "No default-executor or Neon-hook Store access is allowed."
            else:
                assert any(isinstance(exc, store_mod.StoreError) for exc in errors)
                assert any(getattr(s, "reader_error", None) for s in sessions_live)
    asyncio.run(scenario())
