"""P1–P7: per-input Neon replies and authoritative generation drain, without inferred ends."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import _test_u3_host_fixture as fixture
from claude_headless import channels, host as host_mod
from engine import room as room_mod
from engine.room import Room
from engine.state import messages, sessions
from test_claude_host_neon_one_prompt import (
    _open_engine,
    _plain_spawner,
    _seed_passing,
    _seed_sender,
    _wait_until,
)


_KEYS = {
    "message_id", "session_id", "native_id", "generation", "message_state",
    "state", "source", "outcome", "replied_at", "error", "reason",
}


def _data(answer):
    assert answer["ok"], answer
    data = answer["data"]
    assert set(data) == _KEYS
    assert (data["outcome"] is not None) == (data["state"] == "turn_ended")
    assert (data["replied_at"] is not None) == (data["source"] == "neon_reply")
    assert bool(data["reason"]) == (data["state"] == "not_known")
    return data


def _passed(eng, sid, *, generation=1, seq=1, native_id="rpc-reader"):
    mid = _seed_passing(
        eng, session_id=sid, generation=generation, native_id=native_id,
        witness={"pid": os.getpid(), "pid_start": 1, "boot_id": "reader-claim"},
        key=f"reader:{sid}:{seq}",
    )
    with eng.write("state") as tx:
        tx.execute("UPDATE messages SET state='passed', passed_seq=? WHERE id=?", (seq, mid))
    return mid


async def _self_close_scenario(tmp_path, *, silent=False, resume=False):
    eng = _open_engine(tmp_path)
    room = Room.over(eng)
    marker = tmp_path / "prompt-open"
    script = tmp_path / "neon-child.py"
    error_frame = (
        "        print(json.dumps({'jsonrpc':'2.0','id':open_id,'error':"
        "{'code':-32603,'message':'The Antigravity process exited unexpectedly'}}), flush=True)\n"
        if not silent else ""
    )
    script.write_text(
        "import json, pathlib, signal, sys, time\n"
        f"marker = pathlib.Path({str(marker)!r})\n"
        "open_id = None\n"
        "def on_term(signum, frame):\n"
        "    if open_id is not None:\n"
        "        pass\n"
        + error_frame
        + "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, on_term)\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('method') == 'session/prompt':\n"
        "        open_id = msg['id']\n"
        "        marker.write_text(str(open_id), encoding='utf-8')\n"
        "        while True:\n"
        "            time.sleep(0.05)\n",
        encoding="utf-8",
    )
    h = host_mod.Host(
        root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=eng,
        agy_launch_builder=lambda **kw: {
            "argv": [sys.executable, "-u", str(script)],
            "env": dict(os.environ), "mcp_servers": [],
        },
        agy_scope_spawner=_plain_spawner,
    )
    tail_task = asyncio.create_task(channels.tail_tick(h))

    async def send_prompt(native, sid, generation, seq):
        native.engine_session_id = "conv-input-reader"
        native.setup_complete = True
        native.ready.set()
        rpc = f"rpc-reader-{generation}"
        mid = _seed_passing(
            eng, session_id=sid, generation=generation, native_id=rpc,
            witness={"pid": os.getpid(), "pid_start": 1, "boot_id": "reader-claim"},
            key=f"host-reader:{generation}",
        )
        sent = await native.send(
            generation=generation, message_id=mid, native_id=rpc,
            witness={"pid": os.getpid(), "pid_start": 1, "boot_id": "reader-claim"},
            text="work", delivery="steer",
        )
        assert sent["status"] == "written"
        await _wait_until(lambda: marker.exists() and marker.read_text(encoding="utf-8") == rpc)
        with eng.write("state") as tx:
            tx.execute("UPDATE messages SET state='passed', passed_seq=? WHERE id=?", (seq, mid))
        return mid

    try:
        uid = str(uuid.uuid4())
        launched = await h.antigravity.launch(
            native_uuid=uid, cwd=str(tmp_path),
            model="antigravity/gemini-4-neon", effort="xhigh", auto_setup=False,
        )
        sid = launched["execution_id"]
        native = h.antigravity.sessions[uid]
        mid = await send_prompt(native, sid, 1, 1)

        stopped = sessions.stop(
            eng, caller=sid, covers=mid, kind="partial", close=True,
            env={"AGY_CONTEXT_GENERATION": "1", "AGY_CONTEXT_BINDING": native.binding},
        )
        assert stopped["closes"] == [(sid, 1)]
        stored = room.session(sid, live=False)["data"]
        assert (stored["live_state"], stored["stop_act_generation"]) == ("stopped", 1)

        # The act is committed, but the actual generation is still alive and undrained.
        before = _data(room.neon_input_turn(f"M-{mid}"))
        assert (before["state"], before["source"]) == ("turn_open", "neon_live")
        with room.open_state_watch() as watch:
            await h.antigravity.close(
                execution_id=sid, generation=1, stop_grace_s=2.0, kill_grace_s=1.0,
            )
            await asyncio.wait_for(native.drained_event.wait(), timeout=5.0)
            assert watch.wait(timeout=1.0)

        message = room.message(mid)["data"]
        assert message["replied_at"] is None and message["reply_error"] is None
        assert eng.read("SELECT key FROM messages WHERE key LIKE 'neon-reply-error:%'") == []
        stored = room.session(sid, live=True)["data"]
        assert stored["drained_generation"] == 1
        assert stored["turn"] == "not known" and stored["last_turn_outcome"] is None
        ended = _data(room.neon_input_turn(mid))
        assert ended == {
            "message_id": mid, "session_id": sid, "native_id": "rpc-reader-1",
            "generation": 1, "message_state": "passed",
            "state": "turn_ended", "source": "generation_drained",
            "outcome": "ended_without_reply", "replied_at": None,
            "error": None, "reason": None,
        }
        spool = Path(native.spool_path).read_bytes()
        assert (b"-32603" in spool) is not silent
        if silent:
            assert spool == b""

        if resume:
            # Runtime.resume executes the real next_generation and record_process writers.
            resumed = await h.antigravity.resume(
                execution_id=sid, expect_generation=1,
                model="antigravity/gemini-4-neon", auto_setup=False,
            )
            assert resumed["generation"] == 2
            newer = h.antigravity.sessions[uid]
            mid2 = await send_prompt(newer, sid, 2, 2)
            stored = room.session(sid, live=False)["data"]
            assert stored["generation"] == 2 and stored["stop_act_generation"] is None
            assert stored["drained_generation"] == 1
            assert _data(room.neon_input_turn(mid)) == ended
            current = _data(room.neon_input_turn(mid2))
            assert (current["state"], current["source"]) == ("turn_open", "neon_live")
            assert current["generation"] == 2
    finally:
        try:
            for native in list(h.antigravity.sessions.values()):
                if not native.drained_event.is_set():
                    await h.antigravity.close(
                        execution_id=native.execution_id, generation=native.generation,
                        stop_grace_s=1.0, kill_grace_s=1.0,
                    )
                    await asyncio.wait_for(native.drained_event.wait(), timeout=5.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)
            h.close_stores()
            eng.close()


def test_p1_act_stop_error_reply_ends_only_after_real_host_drain(tmp_path):
    asyncio.run(_self_close_scenario(tmp_path))


def test_p2_silent_act_stop_needs_no_reply_frame(tmp_path):
    asyncio.run(_self_close_scenario(tmp_path, silent=True))


def test_p3_drained_input_is_immutable_across_real_resume_and_new_prompt(tmp_path):
    asyncio.run(_self_close_scenario(tmp_path, resume=True))


@pytest.fixture
def reader_store(tmp_path):
    eng = _open_engine(tmp_path)
    with eng.write(fixture.start_write_modules()) as tx:
        _seed_sender(tx)
        sessions.start(
            tx,
            core_row={
                "id": "agy_reader", "engine": "antigravity", "role": "worker",
                "program": None, "program_kind": "freestanding",
                "generation": 1, "boot_id": "reader-boot",
                "binding_sha256": "reader-binding-hash",
                "run_dir": str(tmp_path / "run"), "cwd": str(tmp_path),
                "effort": "xhigh", "requested_model": "antigravity/gemini-4-neon",
                "model": None, "close_on_done": 0,
            },
        )
    with eng.write("state") as tx:
        assert sessions.record_process(
            tx, session="agy_reader", generation=1,
            pid=1234567, pid_start=23, spool=str(tmp_path / "stdout.bin"),
        )["updated"]
    try:
        yield eng, Room.over(eng)
    finally:
        eng.close()


def _no_process(*args, **kwargs):
    raise AssertionError("read_process must not run for this classification")


def test_p4_recorded_success_and_error_precede_later_drain(reader_store, monkeypatch):
    eng, room = reader_store
    ok = _passed(eng, "agy_reader", seq=1, native_id="rpc-ok")
    err = _passed(eng, "agy_reader", seq=2, native_id="rpc-err")
    error_text = "Genuine open-session error: " + ("x" * 600)
    spool = room.session("agy_reader", live=False)["data"]["spool"]
    with eng.write("state") as tx:
        result = sessions.record_output(
            tx, session="agy_reader", spool_generation=1, spool_path=spool,
            read_offset=100, neon_replies=(("rpc-ok", 120.0, None), ("rpc-err", 121.0, error_text)),
        )
        assert result["neon_replies_updated"] == 2
    monkeypatch.setattr(room_mod, "read_process", _no_process)
    before = [_data(room.neon_input_turn(mid)) for mid in (ok, err)]
    assert (before[0]["state"], before[0]["source"], before[0]["outcome"]) == (
        "turn_ended", "neon_reply", "succeeded",
    )
    assert before[0]["replied_at"] == 120.0 and before[0]["error"] is None
    assert (before[1]["state"], before[1]["source"], before[1]["outcome"]) == (
        "turn_ended", "neon_reply", "failed",
    )
    expected_error = {
        "type": "neon_reply_error", "message": error_text[:500],
        "status": None, "retry_after_ms": None,
    }
    assert before[1]["replied_at"] == 121.0 and before[1]["error"] == expected_error
    with eng.write(fixture.stop_write_modules(kind="partial", close=True)) as tx:
        sessions.mark_stopped(tx, session="agy_reader", cause="act", by="ses_sender", env={})
    with room.open_state_watch() as watch:
        with eng.write(fixture.drain_write_modules()) as tx:
            assert sessions.record_drained(tx, session="agy_reader", generation=1)
        assert watch.wait(timeout=1.0)
    assert [_data(room.neon_input_turn(mid)) for mid in (ok, err)] == before
    # P7: the session-level helper retains its dead-process turn and exact outcome shape.
    with eng.read_snapshot() as snap:
        row = snap.read("SELECT * FROM sessions WHERE id='agy_reader'")[0]
        turn, outcome = room._neon_turn(row, "gone", reader=snap, include_outcome_when_not_alive=True)
    assert turn == "not known"
    assert outcome == {
        "state": "observed", "source": "neon_reply", "outcome": "failed",
        "id": f"M-{err}", "at": 121.0, "error": expected_error, "reason": None,
    }


@pytest.mark.parametrize("proc_state", ["alive", "gone", "not known"])
def test_p5_undrained_liveness_is_off_snapshot_and_never_infers_an_end(reader_store, monkeypatch, proc_state):
    eng, room = reader_store
    mid = _passed(eng, "agy_reader")
    with eng.write(fixture.stop_write_modules(kind="partial", close=True)) as tx:
        sessions.mark_stopped(tx, session="agy_reader", cause="act", by="ses_sender", env={})
    calls = []

    def read_process(*witness):
        assert eng._tx is None and eng._read_tx is None
        calls.append(witness)
        return proc_state

    monkeypatch.setattr(room_mod, "read_process", read_process)
    result = _data(room.neon_input_turn(mid))
    assert calls == [(1234567, 23, "reader-boot")]
    assert result["source"] == "neon_live"
    if proc_state == "alive":
        assert result["state"] == "turn_open"
    else:
        assert result["state"] == "not_known"
        assert result["reason"] == f"generation 1 process is {proc_state} without a recorded drain"


def test_p5_superseded_without_drain_has_no_process_read(reader_store, monkeypatch):
    eng, room = reader_store
    mid = _passed(eng, "agy_reader")
    # Model the already-recorded reboot-superseded row, without fabricating a drain.
    with eng.write("state") as tx:
        tx.execute("UPDATE sessions SET generation=2, pid=NULL, pid_start=NULL WHERE id='agy_reader'")
    monkeypatch.setattr(room_mod, "read_process", _no_process)
    result = _data(room.neon_input_turn(mid))
    assert (result["state"], result["source"]) == ("not_known", "neon_live")
    assert result["reason"] == "generation 1 does not match current session generation 2 without a recorded drain"


@pytest.mark.parametrize("state", ["waiting", "passing", "not known", "returned"])
def test_p6_message_state_prechecks(reader_store, monkeypatch, state):
    eng, room = reader_store
    mid = _passed(eng, "agy_reader")
    with eng.write("state") as tx:
        tx.execute("UPDATE messages SET state=? WHERE id=?", (state, mid))
    monkeypatch.setattr(room_mod, "read_process", _no_process)
    result = _data(room.neon_input_turn(mid))
    assert (result["state"], result["source"]) == ("not_known", "message_state")
    assert result["message_state"] == state
    assert result["reason"] == f"message state is {state!r}, not 'passed'"


@pytest.mark.parametrize(
    ("column", "value", "reason"),
    [
        ("passed_to", None, "message has no passed_to session"),
        ("passed_to", "agy_missing", "passed_to session 'agy_missing' has no session row"),
        ("generation", None, "message has no generation"),
        ("generation", "invalid", "message has no generation"),
        ("native_id", None, "message has no native_id"),
        ("native_id", "", "message has no native_id"),
    ],
)
def test_p6_missing_prompt_identity_prechecks(reader_store, monkeypatch, column, value, reason):
    eng, room = reader_store
    mid = _passed(eng, "agy_reader")
    with eng.write("state") as tx:
        tx.execute(f"UPDATE messages SET {column}=? WHERE id=?", (value, mid))
    monkeypatch.setattr(room_mod, "read_process", _no_process)
    result = _data(room.neon_input_turn(mid))
    assert (result["state"], result["source"], result["reason"]) == ("not_known", "message_state", reason)


def test_p6_away_batch_settled_row_is_not_a_prompt(reader_store, monkeypatch):
    eng, room = reader_store
    mid = _passed(eng, "agy_reader")
    with eng.write("state") as tx:
        tx.execute("UPDATE messages SET generation=NULL, native_id=NULL WHERE id=?", (mid,))
    monkeypatch.setattr(room_mod, "read_process", _no_process)
    result = _data(room.neon_input_turn(mid))
    assert (result["state"], result["source"]) == ("not_known", "message_state")
    assert result["generation"] is None and result["native_id"] is None
    assert result["reason"] == "message has no generation"


@pytest.mark.parametrize("replied_at", ["nan", "not a timestamp", float("inf"), -float("inf")])
def test_p6_malformed_reply_never_falls_through_to_drain(reader_store, monkeypatch, replied_at):
    eng, room = reader_store
    mid = _passed(eng, "agy_reader")
    with eng.write("state") as tx:
        tx.execute("UPDATE messages SET replied_at=? WHERE id=?", (replied_at, mid))
    with eng.write(fixture.drain_write_modules()) as tx:
        sessions.record_drained(tx, session="agy_reader", generation=1)
    monkeypatch.setattr(room_mod, "read_process", _no_process)
    result = _data(room.neon_input_turn(mid))
    assert (result["state"], result["source"]) == ("not_known", "message_state")
    assert result["reason"] == f"message M-{mid} has malformed replied_at {replied_at!r}"


@pytest.mark.parametrize("engine", ["opencode", "claude"])
def test_p6_non_neon_engine_is_refused_before_message_prechecks(reader_store, monkeypatch, engine):
    eng, room = reader_store
    if engine == "opencode":
        target = "ses_sender"
    else:
        # Only the engine discriminator differs; there is still a real session row.
        with eng.write("state") as tx:
            tx.execute("UPDATE sessions SET engine='claude' WHERE id='agy_reader'")
        target = "agy_reader"
    with eng.write("state") as tx:
        msg, _ = messages.insert_message(
            tx, key=f"wrong-engine:{engine}", kind="steer",
            sender="ses_sender", to=target, body="work", delivery="steer",
        )
        tx.execute("UPDATE messages SET passed_to=? WHERE id=?", (target, msg["id"]))
    monkeypatch.setattr(room_mod, "read_process", _no_process)
    answer = room.neon_input_turn(msg["id"])
    assert not answer["ok"] and answer["code"] == "invalid_argument"
    assert answer["message"] == f"message M-{msg['id']} targets engine {engine!r}, not 'antigravity'"


@pytest.mark.parametrize(
    ("message_id", "code"),
    [(999999, "not_found"), ("M-999999", "not_found"), (True, "invalid_argument"),
     (0, "invalid_argument"), ("bad id", "invalid_argument")],
)
def test_p6_missing_or_invalid_message_id(reader_store, monkeypatch, message_id, code):
    _eng, room = reader_store
    monkeypatch.setattr(room_mod, "read_process", _no_process)
    answer = room.neon_input_turn(message_id)
    assert not answer["ok"] and answer["code"] == code
