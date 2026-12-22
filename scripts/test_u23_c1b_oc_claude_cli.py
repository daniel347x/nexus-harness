"""Chunk B CLI integration: real oc_seat, Room, Mail, Store and installed extension fillers."""
from __future__ import annotations

import selectors
import threading
import uuid

import pytest

from _test_u3_host_fixture import open_union_engine_store
from engine import identity
from engine.msg.store import Mail
from engine.room import Room
from engine.state import park_write_modules
from engine.store import Store as EngineStore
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
        # [ap:40QKKD] rev 5 §2.1: live sessions carry live_state='running'.
        "live_state": "running",
        **extra,
    }
    with store.write("state") as tx:
        tx.execute(
            f"INSERT INTO sessions ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
            tuple(row.values()),
        )


@pytest.fixture
def world(tmp_path):
    store = open_union_engine_store(tmp_path / "engine.sqlite3")
    _seed(
        store, CALLER, engine="opencode", role="manager", generation=None,
        pid=None, pid_start=None, boot_id=None, seat="role:primary", holds_seat=1,
    )
    try:
        yield store, Room(store)
    finally:
        store.close()


def _stop_reply(
    status: str,
    *,
    code: str | None = None,
    pids: list[int] | None = None,
    detail: str | None = None,
    unknown_proc_entries: list[dict] | None = None,
) -> dict:
    """Real 7-key close_task.stop_generation reply shape."""
    return {
        "status": status,
        "code": code,
        "reason": "close",
        "pids": list(pids or []),
        "scope": "identity_carrying_only",
        "detail": detail if detail is not None else f"{status} (test)",
        "unknown_proc_entries": list(unknown_proc_entries or []),
    }


class _HostTransport:
    """Replace only external host I/O; the CLI, dispatch/resume owners and Mail stay real."""

    def __init__(self, store, *, close_reply: object = None):
        self.store = store
        self.calls = []
        self.close_reply = _stop_reply("already_absent") if close_reply is None else close_reply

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
            return self.close_reply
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
    assert sent["message"]["delivery"] == "steer"
    gone = oc_claude.wait(sid, store=store, env=ENV, out=lambda line: None)
    assert gone["ring"]["wake"] == f"gone:{sid}"
    assert gone["ring"]["to"] == CALLER
    assert gone["ring"]["delivery"] == "steer"
    for target in (first["id"], str(first["id"]), f"M-{first['id']}"):
        covered = oc_claude.wait(target, store=store, env=ENV, out=lambda line: None)
        assert covered["ring"]["wake"] == f"covered:{first['id']}"
        assert covered["message_id"] == first["id"]


def test_follow_up_cli_defaults_to_steer_and_preserves_explicit_queue():
    parser = oc_claude.build_parser()
    ordinary = parser.parse_args(["follow-up", "cc-target", "--prompt", "Continue."])
    queued = parser.parse_args(["follow-up", "cc-target", "--prompt", "Continue.", "--delivery", "queue"])
    assert ordinary.delivery == "steer"
    assert queued.delivery == "queue"


def test_cancel_composes_x6_waits_for_passing_and_stops_integer_generation(world, monkeypatch):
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
    # [ap:40QKKD] rev 5 §4.1/§5.5: X6 is deleted; stop_session composes F5 X22 under park_write_modules().
    exts = identity.load_extension_fillers()
    assert exts.hooks_for("X6") == ()
    assert exts.hooks_for("X22")
    assert set(park_write_modules()) != {"state"}
    waiting = threading.Event()
    failures = []
    result = []
    host = _HostTransport(store)

    orig_select = selectors.DefaultSelector.select

    def _signaling_select(self, timeout=None):
        waiting.set()
        return orig_select(self, timeout)

    monkeypatch.setattr(selectors.DefaultSelector, "select", _signaling_select)

    def close():
        thread_store = EngineStore.open(store.path)
        try:
            result.append(oc_claude.cancel(sid, store=thread_store, host=host, env=ENV, out=lambda line: None))
        except BaseException as exc:
            failures.append(exc)
            waiting.set()
        finally:
            thread_store.close()

    thread = threading.Thread(target=close)
    thread.start()
    try:
        waiting.wait()
        assert not failures
        # [ap:40QKKD] rev 5 §2.1/§4.1: stop act writes live_state='stopped' and stop_act_generation=3 before waiting on passing.
        row = room.session(sid, live=False)["data"]
        assert (row["live_state"], row["stop_act_generation"], row["ended_by_act"]) == ("stopped", 3, True)
        assert host.calls == []
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passed' WHERE id = ?", (msg["id"],))
    finally:
        # Always release the real I-8 state watch, even if an assertion above fails.
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passed' WHERE id = ?", (msg["id"],))
        thread.join()
    assert not failures
    assert (result[0]["status"], result[0]["changed"]) == ("stopped", True)
    assert host.calls == [("close_session", {
        "session_id": sid, "generation": 3, "stop_id": result[0]["stop_id"],
    })]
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
    # [ap:40QKKD] rev 5 §2.1/§2.2: refused cancel leaves live_state='running', stop_act_generation=None, ended_by_act=False.
    row = room.session(sid, live=False)["data"]
    assert (row["live_state"], row["stop_act_generation"], row["ended_by_act"]) == ("running", None, False)


@pytest.mark.parametrize(
    "reply",
    [
        _stop_reply("already_absent", detail="already_absent (boot_id changed)"),
        _stop_reply("orphans_ended", pids=[77], detail="orphans_ended (identity-carrying processes only)"),
    ],
)
def test_cancel_accepts_already_absent_and_orphans_ended(world, reply):
    store, _room = world
    sid = oc_claude.new_execution_id()
    _seed(store, sid)
    host = _HostTransport(store, close_reply=reply)
    lines = []
    res = oc_claude.cancel(sid, "done", store=store, host=host, env=ENV, out=lines.append)
    # [ap:40QKKD] rev 5 §4.1: stop_session answers status='stopped', changed=True with no route='park' and no Desk item.
    assert (res["status"], res["changed"]) == ("stopped", True)
    assert res["stop_result"] == reply
    assert "desk_item" not in res
    assert lines == [f"🛑 {sid} closed (done)"]


@pytest.mark.parametrize(
    "reply,expected_code,expected_tokens",
    [
        (
            {"closed": True},
            "malformed_close_reply",
            ("status=None", "code=None", "pids=None", "detail=None"),
        ),
        (
            {"status": "unexpected", "code": None, "pids": [9], "detail": "bogus"},
            "malformed_close_reply",
            ("unexpected", "[9]", "bogus"),
        ),
        (
            "not-a-mapping",
            "malformed_close_reply",
            ("malformed_close_reply", "not-a-mapping"),
        ),
    ],
)
def test_cancel_raises_seat_error_without_printing_closed_on_unestablished_stop(
    world, reply, expected_code, expected_tokens
):
    # [ap:40QKKD] rev 5 §4.1: malformed host close replies still raise SeatError after committing the act stop.
    store, room = world
    sid = oc_claude.new_execution_id()
    _seed(store, sid)
    host = _HostTransport(store, close_reply=reply)
    lines = []
    with pytest.raises(oc_claude.SeatError) as exc_info:
        oc_claude.cancel(sid, store=store, host=host, env=ENV, out=lines.append)
    assert exc_info.value.exit_code == oc_claude.EXIT_ERROR
    assert exc_info.value.code == expected_code
    msg = str(exc_info.value)
    for token in expected_tokens:
        assert token in msg
    assert lines == []
    row = room.session(sid, live=False)["data"]
    assert (row["live_state"], row["stop_act_generation"], row["ended_by_act"]) == ("stopped", 3, True)


@pytest.mark.parametrize(
    "reply,expected_tokens",
    [
        (
            _stop_reply(
                "not_known",
                code="process_not_known",
                pids=[],
                detail="not known (frontend witness invalid or unreadable)",
            ),
            ("not_known", "process_not_known", "[]", "frontend witness invalid or unreadable"),
        ),
        (
            _stop_reply(
                "close_stuck",
                code="close_stuck",
                pids=[42],
                detail="close_stuck (1 pid(s) remaining)",
            ),
            ("close_stuck", "[42]", "1 pid(s) remaining"),
        ),
    ],
)
def test_cancel_files_desk_item_on_unsettled_stop(world, reply, expected_tokens):
    # [ap:40QKKD] rev 5 §4.1 step 4 / §5.6: not_known and close_stuck commit the stop act, file one keyed
    # Desk ask lifecycle-unsettled:<sid>:<gen>:stop_<status> under the caller's attestation, and return without raising.
    store, room = world
    sid = oc_claude.new_execution_id()
    _seed(store, sid)
    host = _HostTransport(store, close_reply=reply)
    lines = []
    res = oc_claude.cancel(sid, store=store, host=host, env=ENV, out=lines.append)
    code = reply.get("code")
    suffix = f":{code}" if code and code != reply["status"] else ""
    expected_key = f"lifecycle-unsettled:{sid}:3:stop_{reply['status']}{suffix}"
    assert (res["status"], res["changed"]) == ("stopped", True)
    assert res["stop_result"] == reply
    assert res["desk_item"] == expected_key
    row = room.session(sid, live=False)["data"]
    assert (row["live_state"], row["stop_act_generation"], row["ended_by_act"]) == ("stopped", 3, True)
    desk = store.read(
        'SELECT key, kind, sender, "to", body FROM messages WHERE key = ?',
        (expected_key,),
    )
    assert len(desk) == 1
    assert (desk[0]["kind"], desk[0]["sender"], desk[0]["to"]) == ("ask", CALLER, "role:desk")
    for token in expected_tokens:
        assert token in desk[0]["body"]


def test_cancel_cli_exits_nonzero_on_close_stuck(world, monkeypatch, capsys):
    # [ap:40QKKD] rev 5 §4.1 step 4 / §5.6: on close_stuck, stop_session commits the stop, files the keyed Desk ask,
    # and exits 0 rather than EXIT_ERROR.
    store, room = world
    sid = oc_claude.new_execution_id()
    _seed(store, sid)
    stuck = _stop_reply(
        "close_stuck",
        code="close_stuck",
        pids=[42],
        detail="close_stuck (1 pid(s) remaining)",
    )
    host = _HostTransport(store, close_reply=stuck)
    orig_cancel = oc_claude.cancel
    monkeypatch.setattr(
        oc_claude,
        "cancel",
        lambda eid, note="": orig_cancel(eid, note, store=store, host=host, env=ENV),
    )
    rc = oc_claude.main(["cancel", sid])
    captured = capsys.readouterr()
    assert rc == oc_claude.EXIT_DONE
    assert captured.err == ""
    row = room.session(sid, live=False)["data"]
    assert (row["live_state"], row["stop_act_generation"], row["ended_by_act"]) == ("stopped", 3, True)
    expected_key = f"lifecycle-unsettled:{sid}:3:stop_close_stuck"
    desk = store.read('SELECT key, kind, sender, "to", body FROM messages WHERE key = ?', (expected_key,))
    assert len(desk) == 1
    assert (desk[0]["kind"], desk[0]["sender"], desk[0]["to"]) == ("ask", CALLER, "role:desk")
    assert "close_stuck" in desk[0]["body"]
    assert "[42]" in desk[0]["body"]
    assert "1 pid(s) remaining" in desk[0]["body"]
