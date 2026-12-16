"""Chunk B CLI integration: real oc_seat, Room, Mail, Store and installed extension fillers."""
from __future__ import annotations

import threading
import uuid

import pytest

from _test_u3_host_fixture import open_union_engine_store
from engine import identity
from engine.msg.store import Mail
from engine.room import Room
from engine.state import close_write_modules
import oc_claude


MODEL = "anthropic/claude-opus-5-5"
REQUESTED_MODEL = "anthropic/claude-opus-4-6"
CALLER = "ses_cli_manager"
ENV = {"OPENCODE_SESSION_ID": CALLER}


def _seed(store, sid, *, role="worker", model=MODEL, **extra):
    row = {
        "id": sid, "engine": "claude", "role": role, "model": model,
        "requested_model": REQUESTED_MODEL, "generation": 3, "pid": 99999999,
        "pid_start": 1, "boot_id": "private-test-boot", "holds_seat": 0,
        "covered_seq": 0, "close_on_done": 0, "program_kind": "freestanding",
        **extra,
    }
    with store.write("state") as tx:
        tx.execute(
            f"INSERT INTO sessions ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
            tuple(row.values()),
        )


@pytest.fixture
def world():
    store = open_union_engine_store()
    _seed(
        store, CALLER, engine="opencode", role="manager", generation=None,
        pid=None, pid_start=None, boot_id=None, seat="role:primary", holds_seat=1,
    )
    try:
        yield store, Room(store)
    finally:
        store.close()


class _HostTransport:
    """Replace only external host I/O; the CLI, dispatch/resume owners and Mail stay real."""

    def __init__(self, store):
        self.store = store
        self.calls = []

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == "launch":
            sid = "cc-" + str(uuid.uuid4())
            _seed(
                self.store, sid, role=params["role"], generation=1,
                model=None, requested_model=params["model"], parent=params["parent"],
                socket=params["socket_handle"], context_target=params["start_args"]["context_target"],
                cwd=params["cwd"], effort=params["effort"],
            )
            return {"execution_id": sid, "generation": 1}
        if method == "resume":
            sid = params["execution_id"]
            with self.store.write("state") as tx:
                tx.execute("UPDATE sessions SET generation = generation + 1 WHERE id = ?", (sid,))
            return {"execution_id": sid, "generation": params["expect_generation"] + 1}
        if method == "close_session":
            return {"closed": True}
        raise AssertionError(f"Unexpected host method: {method}")


@pytest.mark.parametrize("model", [None, ""])
def test_unconfirmed_model_is_not_known_and_info_labels_request(world, model):
    store, room = world
    sid = oc_claude.new_execution_id()
    _seed(
        store, sid, model=model, context_tokens=900000, context_window=1000000,
        context_target=0.1,
    )
    row = room.session(sid)["data"]
    assert oc_claude.evaluate_context_guard(row)["state"] == "not_known"
    assert oc_claude.enforce_context_guard(sid, row, out=lambda line: None)["state"] == "not_known"
    lines = []
    oc_claude.info(sid, room=room, out=lines.append)
    assert f"requested_model={REQUESTED_MODEL}" in lines[0]
    assert f" · model={REQUESTED_MODEL}" not in lines[0]


def test_start_follow_up_and_wait_use_real_integrated_owners(world, tmp_path):
    store, room = world
    host = _HostTransport(store)
    started = oc_claude.start(
        model=MODEL, effort="high", cwd=str(tmp_path), prompt="Do the task.",
        system_prompt="Private test prompt.", context_target=0.7,
        store=store, room=room, host=host, env=ENV, no_wait=True, m1_key="cli-start",
    )
    sid = started["session"]
    first = room.message(started["message_id"])["data"]
    assert first["body"] == "Do the task."
    assert first["sender"] == CALLER and first["to"] == sid
    assert room.session(sid)["data"]["context_target"] == 0.7
    launch = host.calls[0]
    assert launch[0] == "launch"
    assert launch[1]["effort"] == "high"
    assert launch[1]["start_args"]["context_target"] == 0.7
    # A request is still not a confirmed model; simulate the engine's later confirmation.
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET model = ? WHERE id = ?", (MODEL, sid))
    assert room.session(sid)["data"]["process"] == "gone"
    sent = oc_claude.follow_up(
        sid, "Continue the task.", store=store, room=room, host=host, env=ENV,
        out=lambda line: None,
    )
    assert sent["resumed"] is True
    assert host.calls[-1] == ("resume", {"execution_id": sid, "expect_generation": 1})
    assert room.message(sent["message"]["id"])["data"]["body"] == "Continue the task."
    gone = oc_claude.wait(sid, store=store, env=ENV, out=lambda line: None)
    assert gone["ring"]["wake"] == f"gone:{sid}"
    assert gone["ring"]["to"] == CALLER
    for target in (first["id"], str(first["id"]), f"M-{first['id']}"):
        covered = oc_claude.wait(target, store=store, env=ENV, out=lambda line: None)
        assert covered["ring"]["wake"] == f"covered:{first['id']}"
        assert covered["message_id"] == first["id"]


def test_cancel_composes_x6_waits_for_passing_and_stops_integer_generation(world):
    store, room = world
    sid = oc_claude.new_execution_id()
    _seed(store, sid)
    mail = Mail(store)
    msg, _ = mail.send(
        kind="steer", to=sid, body="Work in flight.", key="cli-passing",
        delivery="queue", wake="now", env=ENV,
    )
    with store.write("state") as tx:
        tx.execute(
            "UPDATE messages SET state = 'passing', passed_to = ?, generation = 3, claims = 1 WHERE id = ?",
            (sid, msg["id"]),
        )
    exts = identity.load_extension_fillers()
    assert exts.hooks_for("X6")
    assert set(close_write_modules()) != {"state"}
    waiting = threading.Event()
    failures = []
    result = []
    host = _HostTransport(store)

    def trace(sql):
        if sql == f"SELECT 1 FROM messages WHERE passed_to = '{sid}' AND state = 'passing' LIMIT 1":
            waiting.set()

    def close():
        try:
            result.append(oc_claude.cancel(sid, store=store, host=host, env=ENV, out=lambda line: None))
        except BaseException as exc:
            failures.append(exc)
            waiting.set()

    store.db.set_trace_callback(trace)
    thread = threading.Thread(target=close)
    thread.start()
    try:
        waiting.wait()
        assert not failures
        assert room.session(sid, live=False)["data"]["close_requested_at"] is not None
        assert host.calls == []
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passed' WHERE id = ?", (msg["id"],))
    finally:
        # Always release the real I-8 wait, even if an assertion above fails.
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passed' WHERE id = ?", (msg["id"],))
        thread.join()
        store.db.set_trace_callback(None)
    assert not failures
    assert result[0]["close"]["changed"] is True
    assert host.calls == [("close_session", {"session_id": sid, "generation": 3, "reason": "close"})]
    assert type(host.calls[0][1]["generation"]) is int


def test_cancel_refuses_manager_before_close_or_host_call(world):
    store, room = world
    sid = oc_claude.new_execution_id()
    _seed(store, sid, role="manager")
    host = _HostTransport(store)
    with pytest.raises(oc_claude.SeatError) as error:
        oc_claude.cancel(sid, store=store, host=host, env=ENV)
    assert error.value.code == "manager_refused"
    assert host.calls == []
    assert room.session(sid, live=False)["data"]["close_requested_at"] is None
