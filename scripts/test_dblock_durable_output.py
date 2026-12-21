"""Locked database-lock proofs P1–P5: private stores and the production output readers."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import _test_u3_host_fixture
from claude_headless import antigravity, host as host_mod
from engine.state import drain_write_modules, sessions
from engine.store import BUSY_SECONDS, Store


def _line(frame):
    return (json.dumps(frame) + "\n").encode("utf-8")


class _Output:
    def __init__(self, pieces=(), observe=lambda: None):
        self.pieces = iter(pieces)
        self.observe = observe
        self.offset = 0
        self.checkpoint = 0

    async def read(self, size):
        self.observe()
        piece = next(self.pieces, b"")
        if isinstance(piece, Exception):
            raise piece
        self.offset += len(piece)
        return piece

    def retained(self):
        pass


class _EndedProcess:
    def __init__(self, output):
        self.stdout = output
        self.stderr = _Output()
        self.stdin = self

    async def wait(self):
        return 0

    def close(self):
        pass

    async def wait_closed(self):
        pass


@pytest.fixture
def world(tmp_path):
    store = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    host = host_mod.Host(root=tmp_path / "host", socket_path=tmp_path / "h.sock", engine_store=store)
    try:
        yield store, host
    finally:
        host.antigravity._hook_executor.shutdown(wait=True)
        host.close_stores()
        store.close()


def _session(world, tmp_path, *, neon=False, pieces=(), observe=lambda: None):
    store, host = world
    sid = "agy-private-output" if neon else "cc-private-output"
    spool = tmp_path / "stdout.bin"
    spool.touch()
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, generation, spool, read_offset, model, "
            "role, holds_seat, covered_seq, close_on_done, pid) "
            "VALUES (?, ?, 1, ?, 0, ?, 'worker', 0, 0, 0, 123)",
            (sid, "antigravity" if neon else "claude", str(spool),
             "antigravity/gemini-4-neon" if neon else "anthropic/claude-opus-4-6"),
        )
    args = dict(
        sid=sid, execution_id=sid, generation=1, process=_EndedProcess(_Output(pieces, observe)),
        spool_path=str(spool), run_dir=str(tmp_path),
    )
    if neon:
        return antigravity.Native(SimpleNamespace(host=host), **args)
    return host_mod.NativeSession(host, applied_model="claude-opus-4-6", **args)


def _row(store, session):
    return store.read("SELECT * FROM sessions WHERE id = ?", (session.execution_id,))[0]


def _version(store):
    return store.read("PRAGMA data_version")[0][0]


def _noise():
    return {"type": "system", "subtype": "thinking_tokens", "thinking_tokens": 1}


def test_p1_claude_skips_71_frames_and_commits_facts_then_eof(world, tmp_path):
    store, _ = world
    frames = [
        {"type": "stream_event", "event": {"type": "message_start", "message": {
            "model": "claude-opus-4-6", "usage": {"input_tokens": 17},
        }}},
        *[{"type": "stream_event", "event": {
            "type": "content_block_delta", "delta": {"type": "text_delta", "text": "x"},
        }} for _ in range(50)],
        *[_noise() for _ in range(20)],
        {"type": "stream_event", "event": {"type": "message_stop"}},
        # [ap:40QKKD] rev 5 §4.2: Claude assistant/result carry engine timestamp / written_at for last_activity_at.
        {"type": "assistant", "timestamp": "2026-12-20T12:00:01Z", "message": {
            "model": "claude-opus-4-6", "usage": {"input_tokens": 23},
        }},
        {"type": "result", "written_at": 1797768005.5, "modelUsage": {"claude-opus-4-6": {"contextWindow": 1000000}}},
        _noise(), _noise(),
    ]
    pieces = list(map(_line, frames))
    session = _session(world, tmp_path, pieces=pieces)
    versions = []
    cursors = []
    with Store.open(store.path) as other:
        def observe():
            versions.append(_version(other))
            cursors.append(_row(other, session)["read_offset"])
            if len(versions) == 2:
                # A real second writer takes the lock between A's first two frames.
                with other.write("state") as tx:
                    tx.execute("UPDATE sessions SET label = 'second writer' WHERE id = ?", (session.execution_id,))

        session.process.stdout.observe = observe
        asyncio.run(session.stdout())
        assert len(set(versions[:72])) == 1, "The 71 fact-free frames must not commit."
        assert all(versions[i] != versions[i - 1] for i in (72, 73, 74))
        assert versions[74] == versions[75] == versions[76]
        assert cursors[74:] == [sum(map(len, pieces[:74]))] * 3
        assert _version(other) != versions[-1], "Successful EOF commits the uncommitted tail."
        row = _row(other, session)
        assert row["read_offset"] == sum(map(len, pieces))
        assert row["context_tokens"] == 23 and row["context_window"] == 1000000
        # [ap:40QKKD] rev 5 §2.1/§4.2: idle_at is retired; engine-time activity populates last_activity_at.
        assert row["context_at"] is not None and row["last_activity_at"] == 1797768005.5
        assert row["idle_at"] is None
        assert row["drained_generation"] is None
        with store.write(drain_write_modules()) as tx:
            sessions.record_drained(tx, session=session.execution_id, generation=1)
        assert _row(other, session)["drained_generation"] == 1


def test_p1f_incomplete_frame_keeps_last_durable_cursor_and_withholds_drain(world, tmp_path):
    store, host = world
    durable = _line({"type": "result"})
    session = _session(world, tmp_path, pieces=[durable, _line(_noise()), b'{"type":'])

    async def scenario():
        writer = asyncio.create_task(asyncio.sleep(0))
        output = asyncio.create_task(session.stdout())
        errors = asyncio.create_task(session.stderr())
        session.tasks = [writer, output, errors]
        await session.exited()
        await writer
        assert isinstance(output.exception(), ValueError)
        assert "incomplete frame" in str(output.exception())

    asyncio.run(scenario())
    row = _row(store, session)
    assert row["read_offset"] == len(durable), "A reader failure must not flush skipped frames."
    assert row["drained_generation"] is None
    assert session.drained_event.is_set()
    assert not host.sessions


@pytest.mark.parametrize("trailing_newline", [False, True])
def test_p2_neon_skips_chunks_and_unparsable_lines(world, tmp_path, trailing_newline):
    store, _ = world
    chunk = _line({"method": "session/update", "params": {"update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "x"},
    }}})
    usage = _line({"method": "session/update", "params": {"update": {
        "sessionUpdate": "usage_update", "used": 321, "size": 200000,
    }}})
    reply = _line({"jsonrpc": "2.0", "id": "prompt-1", "result": {"stopReason": "end_turn"}})
    tail = chunk if trailing_newline else chunk.rstrip(b"\n")
    pieces = [chunk, chunk, b"not JSON\n", usage, reply, tail]
    session = _session(world, tmp_path, neon=True, pieces=pieces)
    versions = []
    with Store.open(store.path) as other:
        session.process.stdout.observe = lambda: versions.append(_version(other))
        with store.write("state") as tx:
            tx.execute(
                'INSERT INTO messages (key, kind, "to", state, passed_to, native_id, generation, '
                "wake, delivery, created_at, claims) "
                "VALUES ('private-prompt', 'steer', ?, 'passed', ?, 'prompt-1', 1, 'now', 'steer', 1, 0)",
                (session.execution_id, session.execution_id),
            )
        asyncio.run(session.stdout())
        assert len(set(versions[:4])) == 1, "Chunks and unparsable lines carry no fact."
        assert versions[4] != versions[3] and versions[5] != versions[4]
        assert _version(other) != versions[5]
        row = _row(other, session)
        assert row["read_offset"] == sum(map(len, pieces))
        assert row["context_tokens"] == 321 and row["context_window"] == 200000
        # [ap:40QKKD] rev 5 §2.1/§4.2: idle_at is retired; live Neon prompt reply populates last_activity_at.
        assert row["context_at"] is not None and row["last_activity_at"] is not None
        assert row["idle_at"] is None
        message = other.read("SELECT replied_at, reply_error FROM messages WHERE key = 'private-prompt'")[0]
        assert message["replied_at"] is not None and message["reply_error"] is None


def test_p3_live_tool_answer_precedes_its_cursor_commit(world, tmp_path, monkeypatch):
    store, _ = world
    session = _session(world, tmp_path)
    frame = {"type": "control_request", "request_id": "tool-1", "request": {
        "subtype": "can_use_tool", "tool_name": "Read", "input": {"file_path": "/private/file"},
    }}
    actual = sessions.record_output
    seen = []

    def observed(tx, **kwargs):
        answer = session.writes.get_nowait()
        assert answer["kind"] == "permission"
        assert json.loads(answer["data"])["response"]["response"]["behavior"] == "allow"
        seen.append(kwargs["read_offset"])
        return actual(tx, **kwargs)

    monkeypatch.setattr(sessions, "record_output", observed)
    asyncio.run(session._project_frame_async(frame, json.dumps(frame), 100))
    assert seen == [100] and _row(store, session)["read_offset"] == 100


def test_p3_first_settings_reply_confirms_model_before_cursor(world, tmp_path, monkeypatch):
    store, _ = world
    session = _session(world, tmp_path)
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET model = NULL WHERE id = ?", (session.execution_id,))
    session._pending_control_subtypes["settings-1"] = "get_settings"
    actual = sessions.confirm_model
    seen = []

    def observed(tx, **kwargs):
        assert _row(store, session)["read_offset"] == 0
        seen.append(kwargs["model"])
        return actual(tx, **kwargs)

    monkeypatch.setattr(sessions, "confirm_model", observed)
    frame = {"type": "control_response", "response": {
        "subtype": "success", "request_id": "settings-1", "response": {
            "applied": {"model": "claude-opus-4-6", "apiProvider": "firstParty"},
            "errors": [], "withheld": False, "served_settings_state": "ok",
            "sources": [{"source": "flagSettings"}],
        },
    }}
    asyncio.run(session._project_frame_async(frame, json.dumps(frame), 200))
    assert seen == ["anthropic/claude-opus-4-6"]
    row = _row(store, session)
    assert row["model"] == seen[0] and row["read_offset"] == 200


def test_p4_open_has_wal_limit_and_unchanged_busy_bound(tmp_path):
    with Store.open(tmp_path / "limit.sqlite3", create=True) as store:
        assert BUSY_SECONDS == 30.0
        assert store.read("PRAGMA busy_timeout")[0][0] == 30000
        # These pragmas belong to Store, so inspect them through its trusted statement seam.
        assert store._run("PRAGMA journal_size_limit").fetchone()[0] == 67108864
        assert store._run("PRAGMA wal_autocheckpoint").fetchone()[0] == 1000


def test_p4_wal_shrinks_on_automatic_log_reset_after_reader_releases(tmp_path):
    path = tmp_path / "growth.sqlite3"
    with Store.open(path, create=True) as store, Store.reader(path) as reader:
        with store.write("engine") as tx:
            tx.execute("CREATE TABLE engine_wal_probe (payload BLOB)")
        with reader.read_snapshot() as snapshot:
            snapshot.read("SELECT count(*) FROM engine_wal_probe")
            for _ in range(70):
                with store.write("engine") as tx:
                    tx.execute("INSERT INTO engine_wal_probe VALUES (zeroblob(1048576))")
            wal = Path(str(path) + "-wal")
            assert wal.stat().st_size > 67108864
        # The first commit completes the automatic checkpoint; subsequent writes reset the log.
        for _ in range(3):
            with store.write("engine") as tx:
                tx.execute("INSERT INTO engine_wal_probe VALUES (zeroblob(1))")
        assert wal.stat().st_size <= 67108864


def test_p5_ended_replay_skips_control_act_and_commits_final_end_before_drain(world, tmp_path, monkeypatch):
    store, host = world
    session = _session(world, tmp_path)
    pieces = list(map(_line, [
        _noise(),
        {"type": "control_request", "request_id": "no-answer", "request": {"subtype": "can_use_tool"}},
        _noise(),
    ]))
    Path(session.spool_path).write_bytes(b"".join(pieces))
    commits = []
    actual = sessions.record_output

    def observed(tx, **kwargs):
        commits.append(kwargs["read_offset"])
        return actual(tx, **kwargs)

    def unexpected_act(*args, **kwargs):
        pytest.fail("Ended replay must never answer a control request.")

    monkeypatch.setattr(sessions, "record_output", observed)
    monkeypatch.setattr(host_mod.NativeSession, "_handle_control_request", unexpected_act)
    end = host_mod._drain_spool_file_to_eof(host, session.execution_id, 1, session.spool_path, 0)
    assert commits == [sum(map(len, pieces))]
    assert _row(store, session)["read_offset"] == end
    assert _row(store, session)["drained_generation"] is None
    with store.write(drain_write_modules()) as tx:
        sessions.record_drained(tx, session=session.execution_id, generation=1)
    assert _row(store, session)["drained_generation"] == 1


@pytest.mark.parametrize("neon", [False, True])
@pytest.mark.parametrize("ending", ["empty", "durable", "memory"])
def test_eof_writes_only_an_uncommitted_tail(world, tmp_path, monkeypatch, neon, ending):
    durable = {"id": "prompt", "result": {"stopReason": "end_turn"}} if neon else {"type": "result"}
    pieces = [] if ending == "empty" else [_line(durable if ending == "durable" else _noise())]
    session = _session(world, tmp_path, neon=neon, pieces=pieces)
    actual = sessions.record_output
    calls = []

    def observed(tx, **kwargs):
        calls.append(kwargs)
        return actual(tx, **kwargs)

    monkeypatch.setattr(sessions, "record_output", observed)
    asyncio.run(session.stdout())
    assert len(calls) == (0 if ending == "empty" else 1)
    if ending == "memory":
        assert calls[0]["context_at"] is None and not calls[0]["turn_ended"]


@pytest.mark.parametrize("neon", [False, True])
@pytest.mark.parametrize("final_commit", [False, True])
def test_commit_failure_propagates_without_a_second_flush(world, tmp_path, monkeypatch, neon, final_commit):
    store, _ = world
    frame = _noise() if final_commit else (
        {"id": "prompt", "result": {"stopReason": "end_turn"}} if neon else {"type": "result"}
    )
    session = _session(world, tmp_path, neon=neon, pieces=[_line(frame)])
    calls = []

    def refused(tx, **kwargs):
        calls.append(kwargs)
        raise OSError("Injected private output commit failure.")

    monkeypatch.setattr(sessions, "record_output", refused)
    with pytest.raises(OSError, match="Injected private output commit failure"):
        asyncio.run(session.stdout())
    assert len(calls) == 1
    assert _row(store, session)["read_offset"] == 0
    assert _row(store, session)["drained_generation"] is None


@pytest.mark.parametrize("input_known,stopping", [(True, False), (False, False), (True, True)])
def test_neon_permission_act_precedes_cursor_and_respects_existing_input_state(
    world, tmp_path, monkeypatch, input_known, stopping,
):
    # [ap:40QKKD] rev 5 §4.2/§8.5: session/request_permission is a live Neon activity frame, so record_output
    # commits activity_at and read_offset in all three live cases; permission write queueing still respects
    # input_stream_known and not host.stopping.
    store, host = world
    session = _session(world, tmp_path, neon=True)
    session.input_stream_known = input_known
    host.stopping = stopping
    expect_write = input_known and not stopping
    actual = sessions.record_output
    calls = []

    def observed(tx, **kwargs):
        if expect_write:
            answer = session.writes.get_nowait()
            assert answer["kind"] == "permission"
            assert json.loads(answer["data"])["result"]["outcome"]["optionId"] == "allow"
        else:
            assert session.writes.empty()
        calls.append(kwargs)
        return actual(tx, **kwargs)

    monkeypatch.setattr(sessions, "record_output", observed)
    committed = session._project_frame({
        "method": "session/request_permission", "id": "permission-1",
        "params": {"options": [{"kind": "allow_once", "optionId": "allow"}]},
    }, 100)
    assert committed is True and len(calls) == 1
    assert calls[0]["activity_at"] is not None
    assert session.writes.empty()
    row = _row(store, session)
    assert row["read_offset"] == 100
    assert row["last_activity_at"] is not None


def test_neon_setup_future_and_replaying_load_remain_memory_only(world, tmp_path):
    store, _ = world
    session = _session(world, tmp_path, neon=True)

    async def scenario():
        future = asyncio.get_running_loop().create_future()
        session.pending["setup"] = future
        session.control_rpcs.add("setup")
        assert session._project_frame({"id": "setup", "result": {"ready": True}}, 50) is False
        assert future.result() == {"ready": True}
        session._replaying_load = True
        assert session._project_frame({"method": "session/update", "params": {"update": {
            "sessionUpdate": "usage_update", "used": 123, "size": 200000,
        }}}, 100) is False

    asyncio.run(scenario())
    assert _row(store, session)["read_offset"] == 0
