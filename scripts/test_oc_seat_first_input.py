"""The quick starter's first-input entry (oc_seat.record_first_input and finish_first_input; Desk ruling
DR-20261202-006), offline on both backends. A fresh quick start chooses its session id and its first message's id and
records both with that message and its stamp before anything is created, then creates and sends under exactly those
ids; a later call finishes that same message on that same session through the receipts that already exist (OpenCode:
oc_prompt's id= read back by prompt_evidence; Claude: deliver's message_uuid read back by the host's receipt), never a
second input and never a replacement session. The interruptions: the session created and nothing sent, and the message
sent with its reply lost. OpenCodeWire stands in for OpenCode's HTTP API at oc_client.oc_raw (so the real create,
prompt and receipt readers run) and test_oc_claude's FakeHost for the Claude host; nothing reaches a live service."""
import json
import os
import time
import urllib.error
import urllib.parse

import pytest

import oc_backend
import oc_claude
import oc_client
import oc_pack
import oc_seat
import oc_uncaptured
from oc_backend import SeatError
from test_oc_claude import FakeHost

SOCKET, PROGRAM = "[ap:JOB001]", "[ap:ROOT01]"
OPENCODE_AGENT, CLAUDE_AGENT = "quick-ds41-flash", "quick-opus55-high"


class OpenCodeWire:
    """OpenCode's public session routes in memory: create with a caller id (a known id returns that session), get,
    prompt with a caller id (a known id returns the original item, admitted once), the inbox and the paged message list.
    An idle session takes an admitted prompt into its history at once. `lose_reply` makes the next prompt's reply a
    transport error: 'after' admits it first (the reply alone is lost), 'before' never lets it arrive."""

    def __init__(self):
        self.sessions, self.history, self.calls, self.admitted = {}, {}, [], []
        self.lose_reply = None
        self.records_at_create = []

    def __call__(self, method, path, body=None, timeout=60):
        route, _, query = path.partition("?")
        self.calls.append((method, route, body))
        parts = route.strip("/").split("/")
        if method == "POST" and parts == ["api", "session"]:
            sid = body.get("id") or f"ses_server{len(self.sessions)}"
            self.records_at_create.append(oc_seat.first_input_path(sid).is_file())
            self.sessions.setdefault(sid, {"id": sid, **{k: v for k, v in body.items() if k != "id"}})
            self.history.setdefault(sid, [])
            return 200, {"data": self.sessions[sid]}
        sid = parts[2]
        if sid not in self.sessions:
            return 404, {"_tag": "SessionNotFound", "message": f"session {sid} not found"}
        tail = parts[3] if len(parts) > 3 else None
        if method == "GET" and tail is None:
            return 200, {"data": self.sessions[sid]}
        if method == "GET" and tail == "inbox":
            return 200, {"data": []}                       # an idle session has already taken every input
        if method == "GET" and tail == "message":
            limit = int(urllib.parse.parse_qs(query).get("limit", ["200"])[0])
            return 200, {"data": list(reversed(self.history[sid]))[:limit], "cursor": {}}
        if method == "POST" and tail == "prompt":
            mid = body.get("id") or f"msg_server{len(self.admitted)}"
            item = next((m for m in self.history[sid] if m["id"] == mid), None)
            if item is None:
                if self.lose_reply == "before":
                    self.lose_reply = None
                    raise urllib.error.URLError("timed out")
                item = {"id": mid, "type": "user", "text": body["text"], "metadata": body.get("metadata")}
                self.history[sid].append(item)
                self.admitted.append((sid, item))
            if self.lose_reply == "after":
                self.lose_reply = None
                raise urllib.error.URLError("timed out")
            return 200, {"data": item}
        raise AssertionError(f"unexpected OpenCode request: {method} {path}")


def offline_starter(monkeypatch):
    """The start's cosmetic and admission reads, offline (as test_oc_seat_claude's fixtures do)."""
    for name, value in {"SocketRunNumber": lambda socket: None, "guard_socket": lambda *a, **k: None,
                        "validate_quick_runtime": lambda *a, **k: None, "wait_quick_mcp": lambda: None,
                        "manager_session": lambda: "352", "conductor_of": lambda program: None,
                        "oc_status": lambda: (True, {}), "oc_sessions": lambda: [],
                        "program_title_source": lambda socket: ("Implementer · fixture task",
                                                                "session_role: IMPLEMENTER\n", ""),
                        "socket_name": lambda socket: "Implementer · fixture task"}.items():
        monkeypatch.setattr(oc_seat, name, value, raising=False)


@pytest.fixture
def wire(monkeypatch):
    offline_starter(monkeypatch)
    fake = OpenCodeWire()
    monkeypatch.setattr(oc_client, "oc_raw", fake)
    return fake


@pytest.fixture
def host(tmp_path, monkeypatch):
    offline_starter(monkeypatch)
    fake = FakeHost(tmp_path)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: fake)
    return fake


def record_of(sid):
    return json.loads(oc_seat.first_input_path(sid).read_text(encoding="utf-8"))


def start(agent):
    return oc_seat.start_quick(agent=agent, socket=SOCKET, program=PROGRAM)


def test_opencode_allocation_callback_is_structured_and_precedes_delivery(wire):
    events = []

    def allocated(**identity):
        events.append(identity)
        assert identity["session"] in wire.sessions
        assert wire.admitted == []
        assert record_of(identity["session"])["socket"] == identity["socket"]

    sid = oc_seat.start_quick(agent=OPENCODE_AGENT, socket=SOCKET, program=PROGRAM, allocated=allocated)
    assert events == [{"session": sid, "socket": SOCKET, "agent": OPENCODE_AGENT}]
    assert len(wire.admitted) == 1


def test_claude_allocation_callback_is_structured_and_precedes_delivery(host):
    events = []

    def allocated(**identity):
        events.append(identity)
        assert identity["session"] in host.records
        assert host.sent == []

    sid = oc_seat.start_quick(agent=CLAUDE_AGENT, socket=SOCKET, program=PROGRAM, allocated=allocated)
    assert events == [{"session": sid, "socket": SOCKET, "agent": CLAUDE_AGENT}]
    assert len(host.sent) == 1


def started_sid(wire):
    (sid,) = wire.sessions
    return sid


def died(monkeypatch, owner, name):
    """The start's process dies at `owner.name` (the relay owner's crash): nothing of it runs."""
    def crash(*a, **k):
        raise RuntimeError("the start's owner died here")
    monkeypatch.setattr(owner, name, crash)


# ------------------------------------------------------------------------------------ OpenCode

def test_an_opencode_start_records_both_ids_first_then_creates_and_sends_under_them_as_before(wire):
    sid = start(OPENCODE_AGENT)
    rec = record_of(sid)
    assert wire.records_at_create == [True]                       # recorded before the session existed
    assert (rec["backend"], rec["session"], rec["socket"]) == ("opencode", sid, SOCKET)
    # the input carries its own result boundary's attribution request (P3 [ap:Y1I5DT] E1.3)
    assert rec["text"] == oc_seat.quick_prompt(sid=sid, socket=SOCKET, program=PROGRAM, helper=False,
                                               attachment=oc_seat.oc_agy.result_instructions(rec["result_boundary"]))
    # Today's two requests and nothing else (no receipt read): each body is today's plus the starter's own id.
    (create_method, create_route, create), (prompt_method, prompt_route, prompt) = wire.calls
    assert (create_method, create_route, prompt_method, prompt_route) == (
        "POST", "/api/session", "POST", f"/api/session/{sid}/prompt")
    assert create["id"] == sid and set(create) == {"id", "title", "agent", "model", "metadata", "location"}
    assert prompt == {"text": rec["text"], "metadata": {"stamp": rec["stamp"]}, "id": rec["message_id"]}
    assert rec["stamp"]["kind"] == "launch" and rec["stamp"]["socket"] == SOCKET
    # The starter's ids are OpenCode's own forms: a descending ses_ id of this moment, an ascending msg_ id.
    assert abs(oc_uncaptured.opencode_id_time(sid) - time.time()) < 60
    assert rec["message_id"].startswith("msg_") and len(rec["message_id"]) == len(sid)


def test_opencode_created_and_nothing_sent_is_finished_with_the_same_input_on_the_same_session(wire, monkeypatch):
    died(monkeypatch, oc_seat, "send")
    with pytest.raises(RuntimeError, match="owner died"):
        start(OPENCODE_AGENT)
    sid = started_sid(wire)
    rec = record_of(sid)
    assert wire.admitted == [] and wire.history[sid] == []          # created, nothing sent
    monkeypatch.setattr(oc_seat, "send", oc_pack.send)                # a later process: the real sender
    calls = len(wire.calls)
    got = oc_seat.finish_first_input(sid)
    assert got == {"session": sid, "backend": "opencode", "message_id": rec["message_id"], "state": "delivered",
                   "sent": True}
    ((on, item),) = wire.admitted
    assert (on, item["id"], item["text"], item["metadata"]) == (sid, rec["message_id"], rec["text"],
                                                                {"stamp": rec["stamp"]})
    assert not [c for c in wire.calls[calls:] if c[:2] == ("POST", "/api/session")]   # no replacement session
    assert list(wire.sessions) == [sid]
    again = oc_seat.finish_first_input(sid)
    assert (again["sent"], again["state"]) == (False, "delivered") and len(wire.admitted) == 1


def test_opencode_sent_with_its_reply_lost_is_found_by_its_id_and_never_sent_twice(wire):
    wire.lose_reply = "after"
    with pytest.raises(urllib.error.URLError):                       # the start fails as it always did
        start(OPENCODE_AGENT)
    sid = started_sid(wire)
    rec = record_of(sid)
    assert [item["id"] for _, item in wire.admitted] == [rec["message_id"]]
    got = oc_seat.finish_first_input(sid)
    assert (got["sent"], got["state"], got["message_id"]) == (False, "delivered", rec["message_id"])
    assert len(wire.admitted) == 1
    assert [c for c in wire.calls if c[1].endswith("/prompt")] == [("POST", f"/api/session/{sid}/prompt",
                                                                    {"text": rec["text"], "id": rec["message_id"],
                                                                     "metadata": {"stamp": rec["stamp"]}})]


def test_opencode_a_lost_send_that_never_arrived_is_sent_once_under_its_recorded_id(wire):
    wire.lose_reply = "before"
    with pytest.raises(urllib.error.URLError):
        start(OPENCODE_AGENT)
    sid = started_sid(wire)
    rec = record_of(sid)
    assert wire.admitted == []
    got = oc_seat.finish_first_input(sid)
    assert (got["sent"], got["state"]) == (True, "delivered")
    assert [(on, item["id"], item["text"]) for on, item in wire.admitted] == [(sid, rec["message_id"], rec["text"])]


def test_opencode_a_resend_of_an_admitted_id_is_the_same_input(wire, monkeypatch):
    """Two finishers racing (or a finisher racing a slow original send): the recorded id is admitted once."""
    died(monkeypatch, oc_seat, "send")
    with pytest.raises(RuntimeError):
        start(OPENCODE_AGENT)
    sid = started_sid(wire)
    rec = record_of(sid)
    assert oc_pack.send(sid, rec["text"], stamp=rec["stamp"], id=rec["message_id"]) == rec["message_id"]
    assert oc_pack.send(sid, rec["text"], stamp=rec["stamp"], id=rec["message_id"]) == rec["message_id"]
    assert len(wire.admitted) == 1


def test_opencode_a_session_given_another_input_meanwhile_is_not_sent_its_first_message(wire, monkeypatch):
    died(monkeypatch, oc_seat, "send")
    with pytest.raises(RuntimeError):
        start(OPENCODE_AGENT)
    sid = started_sid(wire)
    oc_client.oc_prompt(sid, "Your job, sent by hand (oc_seat resume)")
    monkeypatch.setattr(oc_seat, "send", oc_pack.send)
    with pytest.raises(SystemExit, match="has had another input"):
        oc_seat.finish_first_input(sid)
    assert [item["text"] for _, item in wire.admitted] == ["Your job, sent by hand (oc_seat resume)"]


def test_a_crash_while_composing_the_first_message_now_comes_before_anything_is_created(wire, monkeypatch):
    """The incident's own crash point (a send stamp TypeError after the create, ap:BTSRBO) now precedes the create."""
    def broken(*a, **k):
        raise TypeError("send_stamp() got an unexpected keyword argument 'line'")
    monkeypatch.setattr(oc_seat, "send_stamp_for", broken)
    with pytest.raises(TypeError):
        start(OPENCODE_AGENT)
    assert wire.sessions == {} and wire.calls == []


def test_finish_refuses_without_a_record_or_a_session_and_sends_nothing(wire):
    with pytest.raises(SystemExit, match="no first-input record"):
        oc_seat.finish_first_input("ses_neverstartedhere00000000")
    oc_seat.record_first_input("ses_nevercreated000000000000", "opencode", "the message", None, socket=SOCKET)
    with pytest.raises(SystemExit, match="no such session"):
        oc_seat.finish_first_input("ses_nevercreated000000000000")
    assert wire.admitted == [] and not [c for c in wire.calls if c[0] == "POST"]


def test_a_record_that_cannot_be_written_never_refuses_the_start(wire, monkeypatch, tmp_path, capsys):
    blocker = tmp_path / "a-file"
    blocker.write_text("not a folder")
    monkeypatch.setenv("OC_FIRST_INPUT_DIR", str(blocker / "first-inputs"))
    sid = start(OPENCODE_AGENT)
    assert "its first message was not recorded" in capsys.readouterr().out
    assert [on for on, _ in wire.admitted] == [sid]                   # started and sent exactly as before


def test_records_older_than_the_keep_window_go_when_the_next_is_written(wire, monkeypatch):
    old = oc_seat.first_input_path("ses_old000000000000000000000")
    old.parent.mkdir(parents=True)
    old.write_text("{}")
    stale = time.time() - (oc_seat.FIRST_INPUT_DAYS + 1) * 86400
    os.utime(old, (stale, stale))
    sid = start(OPENCODE_AGENT)
    assert not old.exists() and oc_seat.first_input_path(sid).is_file()


# ------------------------------------------------------------------------------------ Claude

def test_a_claude_start_records_both_ids_first_and_delivers_under_the_recorded_uuid(host):
    launched_with_record = []
    launch = host.m_launch

    def recorded_launch(native_uuid, **p):
        launched_with_record.append(oc_seat.first_input_path("cc-" + native_uuid).is_file())
        return launch(native_uuid, **p)
    host.m_launch = recorded_launch
    eid = start(CLAUDE_AGENT)
    rec = record_of(eid)
    assert launched_with_record == [True]                             # recorded before the session existed
    assert (rec["backend"], rec["session"]) == ("claude", eid)
    # the input carries its own result boundary's attribution request (P3 [ap:Y1I5DT] E1.3)
    assert rec["text"] == oc_seat.quick_prompt(sid=eid, socket=SOCKET, program=PROGRAM, helper=False,
                                               as_said="as your instructions say",
                                               attachment=oc_seat.oc_agy.result_instructions(rec["result_boundary"]))
    assert host.sent == [rec["text"]] and list(host.receipts) == [rec["message_id"]]


def test_claude_created_and_nothing_sent_is_finished_with_the_same_input_on_the_same_session(host, monkeypatch):
    deliver = oc_claude.deliver
    died(monkeypatch, oc_claude, "deliver")
    with pytest.raises(RuntimeError, match="owner died"):
        start(CLAUDE_AGENT)
    (eid,) = host.records
    rec = record_of(eid)
    assert host.sent == [] and not host.records[eid].get("last_input_uuid")   # launched, nothing sent
    monkeypatch.setattr(oc_claude, "deliver", deliver)                # a later process: the real deliver
    got = oc_seat.finish_first_input(eid)
    assert got == {"session": eid, "backend": "claude", "message_id": rec["message_id"], "state": "acknowledged",
                   "sent": True}
    assert host.sent == [rec["text"]] and list(host.receipts) == [rec["message_id"]]
    assert host.methods().count("launch") == 1                        # no replacement session
    again = oc_seat.finish_first_input(eid)
    assert (again["sent"], again["state"]) == (False, "acknowledged") and host.sent == [rec["text"]]


def test_claude_sent_with_its_reply_lost_is_found_by_its_receipt_and_never_sent_twice(host):
    send = host.m_send

    def reply_lost(**p):
        send(**p)
        raise SeatError("❌ Claude host send: IPC reply lost", oc_backend.EXIT_UNKNOWN, lost=True)
    host.m_send = reply_lost
    host.fail["receipt"] = SeatError("❌ Claude host receipt: IPC reply lost", oc_backend.EXIT_UNKNOWN, lost=True)
    with pytest.raises(SeatError, match="NOT repeated") as refused:   # the start fails as it always did
        start(CLAUDE_AGENT)
    assert refused.value.exit_code == oc_backend.EXIT_UNKNOWN
    del host.m_send
    (eid,) = host.records
    rec = record_of(eid)
    assert host.sent == [rec["text"]]
    got = oc_seat.finish_first_input(eid)
    assert (got["sent"], got["state"], got["message_id"]) == (False, "acknowledged", rec["message_id"])
    assert host.sent == [rec["text"]] and host.methods().count("send") == 1


def test_claude_a_lost_send_that_never_arrived_is_sent_once_under_its_recorded_uuid(host):
    def never_arrived(**p):
        raise SeatError("❌ Claude host send: IPC reply lost", oc_backend.EXIT_UNKNOWN, lost=True)
    host.m_send = never_arrived
    with pytest.raises(SeatError, match="NOT repeated"):
        start(CLAUDE_AGENT)
    del host.m_send
    (eid,) = host.records
    rec = record_of(eid)
    assert host.sent == []
    got = oc_seat.finish_first_input(eid)
    assert (got["sent"], got["state"]) == (True, "acknowledged")
    assert host.sent == [rec["text"]] and list(host.receipts) == [rec["message_id"]]


def test_claude_a_session_given_another_input_meanwhile_is_not_sent_its_first_message(host, monkeypatch):
    deliver = oc_claude.deliver
    died(monkeypatch, oc_claude, "deliver")
    with pytest.raises(RuntimeError):
        start(CLAUDE_AGENT)
    (eid,) = host.records
    host.records[eid]["last_input_uuid"] = "a-follow-up-sent-by-hand"
    monkeypatch.setattr(oc_claude, "deliver", deliver)
    with pytest.raises(SystemExit, match="has had another input"):
        oc_seat.finish_first_input(eid)
    assert host.sent == []


def test_claude_a_withheld_first_message_is_reported_never_resent(host, monkeypatch):
    deliver = oc_claude.deliver
    died(monkeypatch, oc_claude, "deliver")
    with pytest.raises(RuntimeError):
        start(CLAUDE_AGENT)
    (eid,) = host.records
    rec = record_of(eid)
    host.auto_ack = False
    host.receipts[rec["message_id"]] = {"message_uuid": rec["message_id"], "status": "withheld",
                                        "acknowledged": False, "completed": False}
    monkeypatch.setattr(oc_claude, "deliver", deliver)
    got = oc_seat.finish_first_input(eid)
    assert (got["sent"], got["state"]) == (False, "withheld") and host.sent == []
