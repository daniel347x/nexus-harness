"""The relay's found-start recovery through the native first-input entry (oc_seat.finish_first_input; program
FEJ9TL, DECISION [ap:E5HENF]): a start cut off after its session existed — the first send dead, lost, refused or
never finished — finishes its original first message on the same session, once, through the entry, or stops once
as `crashed` with the session retained; never a wait for ever, a second session on the socket, or a second input.
The relay drives the offline native fakes (OpenCodeWire for OpenCode's HTTP API, test_oc_claude's FakeHost for
the Claude host) through its real Runtime.start_leg, find_session, finish_first_input and first_input_witness;
only wait_leg stays fake, landing a session only when its recorded first message is really held. Nothing reaches
a live service, and no first-input record is read by production code: only this file and the listing helper read
them, to name each fake session's socket. Every leg test arms one leg (--legs 1), so a completed leg stops at
the leg cap: a recovered leg ends `cap_reached`, a retained one `crashed`."""
import copy
import time

import pytest

import oc_claude
import oc_client
import oc_relay as R
import oc_seat
from oc_backend import SeatError
from test_oc_claude import FakeHost
from test_oc_relay import (AuditRuntime, FakeRuntime, OwnerDied, TITLE, addendum, audit_args, fenced,
                           process_fixture, resume_args, start_args)
from test_oc_seat_first_input import OpenCodeWire, offline_starter, record_of

SOCKET, PROGRAM = "[ap:FIRSTL]", "[ap:PROG]"
OPENCODE_AGENT, CLAUDE_AGENT = "quick-ds41-flash", "quick-opus55-high"


class RefusingWire(OpenCodeWire):
    """OpenCodeWire that can refuse prompts with a non-200 after the session exists (the B boundary), or fail
    the receipt reads (an entry error): refuse_once refuses exactly the next prompt, keep_refusing every one."""

    def __init__(self):
        super().__init__()
        self.refuse_once, self.keep_refusing, self.refuse_create = False, False, False
        self.refusals, self.fail_reads = 0, False

    def __call__(self, method, path, body=None, timeout=60):
        route = path.partition("?")[0]
        if self.refuse_create and method == "POST" and route == "/api/session":
            self.refuse_create = False
            return 503, {"_tag": "CreateRefused", "message": "the create was refused"}
        if (self.refuse_once or self.keep_refusing) and method == "POST" and route.endswith("/prompt"):
            self.refuse_once = False
            self.refusals += 1
            return 503, {"_tag": "PromptRefused", "message": "the prompt was refused"}
        if self.fail_reads and method == "GET" and route.endswith("/inbox"):
            raise ConnectionError("the receipt read is down")
        return super().__call__(method, path, body, timeout)


class FirstInputListings:
    """What the relay's real find_session sees: every fake native session, under the socket its own first-input
    record names. A deleted record (a start from before the entry) falls back to `default_socket`. Only test code
    reads records here; the relay reads them never."""

    def __init__(self, wire=None, host=None, default_socket=SOCKET):
        self.wire, self.host, self.default_socket = wire, host, default_socket

    def patch(self, monkeypatch):
        table = self

        def oc_sessions():
            rows = []
            for n, sid in enumerate(table.wire.sessions if table.wire else {}):
                try:
                    socket = record_of(sid)["socket"]
                except (OSError, ValueError):
                    socket = table.default_socket
                rows.append({"id": sid, "metadata": {"socket": socket}, "time": {"created": 1000 * (n + 1)}})
            return rows

        def on_socket(socket, **kw):
            rows = []
            for n, eid in enumerate(table.host.records if table.host else {}):
                try:
                    named = record_of(eid)["socket"]
                except (OSError, ValueError):
                    named = table.default_socket
                if named == socket:
                    rows.append({"id": eid, "created": 1000 * (n + 1)})
            return rows

        monkeypatch.setattr(oc_seat, "oc_sessions", oc_sessions)
        monkeypatch.setattr(oc_claude, "sessions_on_socket", on_socket)
        import oc_meta
        from engine.meta import Meta, feeds as meta_feeds, index as meta_index
        from engine.store import Store

        def stored_meta(**kwargs):
            """The genuine in-memory Meta/Room ``find_session`` opens (Wave 1 D; test_oc_view_now.meta_of's shape):
            built from the fake tables now, so each native session this test creates appears on its socket; the index
            is stepped and every feed's cursor read."""
            sessions, cards, sockets = [], [], {}
            for n, sid in enumerate(table.wire.sessions if table.wire else {}):
                try:
                    socket = record_of(sid)["socket"]
                except (OSError, ValueError):
                    socket = table.default_socket
                body = table.wire.sessions[sid]
                metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
                sessions.append({"id": sid, "title": body.get("title") or sid,
                                 "time": {"created": 1000 * (n + 1), "updated": 1000 * (n + 1)},
                                 "metadata": {**metadata, "socket": socket, "program": PROGRAM, "kind": "seat"}})
                sockets[socket] = {"name": f"{socket} · fixture socket", "note": ""}
            for eid in (table.host.records if table.host else {}):
                record = table.host.records[eid]
                try:
                    socket = record_of(eid)["socket"]
                except (OSError, ValueError):
                    socket = table.default_socket
                sockets[socket] = {"name": f"{socket} · fixture socket", "note": ""}
                labels = record.get("labels") if isinstance(record.get("labels"), dict) else {}
                cards.append({"id": eid, "role": record.get("role"), "program": record.get("program") or PROGRAM,
                              "socket": socket, "parent": record.get("parent"), "labels": labels,
                              "created": record.get("first_launched_at"),
                              "recency": record.get("last_activity_at") or record.get("first_launched_at"),
                              "state": record.get("state"), "owner": record.get("owner"),
                              "agent": record.get("agent"), "model": record.get("requested_model"),
                              "effort": record.get("requested_effort")})
            feeds = {"claude": meta_feeds.MemoryClaude(cards),
                     "opencode": meta_feeds.MemoryOpenCode(sessions),
                     "journal": meta_feeds.MemoryJournal(), "records": meta_feeds.MemoryRecords()}
            feeds["records"].sockets.update(sockets)
            meta = Meta(Store.memory(), None, feeds=feeds, clock=time.time)
            assert meta.step(time.time())["errors"] == []
            with meta.store.write("meta") as tx:
                for backend in ("claude", "opencode", "workflowy", "antigravity", "opencode.history"):
                    meta_index.set_cursor(tx, backend, "0", now=time.time())
            return meta

        monkeypatch.setattr(oc_meta, "open_meta", stored_meta)


class RelayRuntime(FakeRuntime):
    """FakeRuntime's store-side fakes over the offline native fakes: the relay's real start, find and first-input
    adapters, with the entry's calls counted; the wait lands a session only when the native fake really holds its
    first input — its recorded one, or (with no record, a start from before the entry) any user input at all."""

    def __init__(self, native):
        super().__init__()
        self.native = native
        self.finish_calls = []

    def finish_first_input(self, sid):
        self.finish_calls.append(sid)
        return R.Runtime.finish_first_input(self, sid)

    def first_input_witness(self, sid):
        return R.Runtime.first_input_witness(self, sid)     # the real witness, not the fixture's

    def find_session(self, socket):
        return R.Runtime.find_session(self, socket)

    def start_leg(self, agent, socket, program, role):
        sid = R.Runtime.start_leg(self, agent, socket, program, role)
        self.started.append({"session": sid, "agent": agent, "socket": socket, "program": program, "role": role})
        self.running.add(sid)
        return sid

    def holds_first_input(self, sid):
        """The native fake holds SOME accepted user input on this session (its recorded one, or one sent by hand)."""
        if isinstance(self.native, FakeHost):
            return bool(self.native.records[sid].get("last_input_uuid"))
        return any(on == sid for on, _ in self.native.admitted)

    def wait_leg(self, sid):
        self.waited.append(sid)
        if not self.holds_first_input(sid):
            raise AssertionError(f"waited on a session whose first input the native fake does not hold: {sid}")
        if self.on_wait:
            self.on_wait()
        self.running.discard(sid)
        row = next((s for s in self.started if s["session"] == sid), None)
        try:
            socket = row["socket"] if row else record_of(sid)["socket"]
        except (OSError, ValueError):
            socket = SOCKET                                   # no record: this test's leg socket
        self.names[socket] = TITLE
        self.notes[socket] += "\n## Result\n" + fenced({"addendum": self.landings[len(self.waited) - 1]})
        return 0, "Done"


class AuditRelayRuntime(AuditRuntime):
    """AuditRuntime with the relay's real finder/adjudicator start, find and first-input adapters; an auditor's
    wait lands only when the native fake really holds its first input (as RelayRuntime decides)."""

    def __init__(self, native):
        super().__init__()
        self.native = native
        self.finish_calls = []

    def finish_first_input(self, sid):
        self.finish_calls.append(sid)
        return R.Runtime.finish_first_input(self, sid)

    def first_input_witness(self, sid):
        return R.Runtime.first_input_witness(self, sid)     # the real witness, not the fixture's

    def start_leg(self, agent, socket, program, role):
        if role not in ("finder", "adjudicator"):
            return super().start_leg(agent, socket, program, role)
        sid = R.Runtime.start_leg(self, agent, socket, program, role)
        self.audit_started.append({"session": sid, "agent": agent, "socket": socket, "role": role})
        self.running.add(sid)
        return sid

    def find_session(self, socket):
        if socket in ("[ap:FINDER]", "[ap:RULER]"):
            return R.Runtime.find_session(self, socket)
        return super().find_session(socket)

    holds_first_input = RelayRuntime.holds_first_input

    def wait_leg(self, sid):
        held = sid in (self.native.sessions if not isinstance(self.native, FakeHost) else self.native.records)
        if sid.startswith("audit_") or not held:
            return super().wait_leg(sid)                      # the fake leg and the inherited fake auditors
        try:
            socket = record_of(sid)["socket"]
        except (OSError, ValueError):
            socket = "[ap:FINDER]"                            # no record: this test's native finder
        role = "adjudicator" if socket == "[ap:RULER]" else "finder"
        self.audit_waited.append(role)
        if not self.holds_first_input(sid):
            raise AssertionError(f"waited on an auditor whose first input the native fake does not hold: {sid}")
        self.running.discard(sid)
        if role == "finder":
            self.notes["[ap:FINDER]"] += "\n" + self.finder_note
        else:
            name = f"⚖️ {self.verdict} · Unit @head · model · phase · ↑2 ↓0 · conf: med · halt: —"
            self.child_rows["[ap:AUDIT]"] = [r for r in self.child_rows["[ap:AUDIT]"] if r["uuid"] != "[ap:VERDICT]"]
            self.child_rows["[ap:AUDIT]"].append({"uuid": "[ap:VERDICT]", "name": name})
            self.child_rows["[ap:VERDICT]"] = ([{"uuid": "[ap:ORDER]", "name": "WorkOrder"}]
                                               if self.verdict == "AMEND" else [])
            self.notes["[ap:ORDER]"] = "1. First concrete repair\n2. Second concrete repair\n"
        return 0, "Audit done"


@pytest.fixture
def opencode_relay(process_fixture, monkeypatch):
    offline_starter(monkeypatch)
    wire = RefusingWire()
    monkeypatch.setattr(oc_client, "oc_raw", wire)
    FirstInputListings(wire=wire).patch(monkeypatch)
    return wire, RelayRuntime(wire)


@pytest.fixture
def claude_relay(process_fixture, monkeypatch):
    offline_starter(monkeypatch)
    host = FakeHost(process_fixture)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)
    FirstInputListings(host=host).patch(monkeypatch)
    return host, RelayRuntime(host)


def leg_state(runtime, agents):
    """Arm the series and leave its one leg starting on `agents` (a comma list), as a death mid-start leaves it."""
    state = R.validate_start(start_args("--agent", agents, "--legs", "1"), runtime)
    state["legs"][0].update(phase="starting", agent=agents.split(",")[0])
    store = R.SeriesStore("[ap:SERIES]")
    with store.locked() as lock:
        store._save(lock, state)
    return store


def resume_and_own(store, runtime, monkeypatch):
    monkeypatch.setattr(R, "spawn_owner", lambda store: (None, None))
    assert R.resume(resume_args(), runtime=runtime) == 0
    return R.owner(store, runtime=runtime)


def interrupt_first_send(monkeypatch, backend, error):
    """The start's first send raises `error`; the returned callable restores the real sender (a later process)."""
    if backend == "opencode":
        real = oc_seat.send
        monkeypatch.setattr(oc_seat, "send", lambda *a, **k: (_ for _ in ()).throw(error))
        return lambda: monkeypatch.setattr(oc_seat, "send", real)
    real = oc_claude.deliver
    monkeypatch.setattr(oc_claude, "deliver", lambda *a, **k: (_ for _ in ()).throw(error))
    return lambda: monkeypatch.setattr(oc_claude, "deliver", real)


def dead_owner(store):
    store.update(lambda state: state.update(ownerPid=None, ownerStart=None))


def hand_job(native, sid, backend):
    """A job sent by hand while the relay is down: the session's first input is no longer the recorded one."""
    if backend == "opencode":
        oc_client.oc_prompt(sid, "Your job, sent by hand")
    else:
        native.records[sid]["last_input_uuid"] = "a-follow-up-sent-by-hand"
        native.records[sid]["pending_message_uuids"] = ["a-follow-up-sent-by-hand"]
        native.records[sid]["first_launched_at"] = time.time() - 600
        native.receipts["a-follow-up-sent-by-hand"] = {"message_uuid": "a-follow-up-sent-by-hand",
                                                       "status": "acknowledged", "acknowledged": True,
                                                       "results": []}


# ------------------------------------------------------------------ the classifier's table

class ScriptedFirstInput:
    def __init__(self, answer=None, error=None, witness=None):
        self.answer, self.error, self.witness = answer, error, witness

    def finish_first_input(self, sid):
        if self.error is not None:
            raise self.error
        return self.answer

    def first_input_witness(self, sid):
        return self.witness


@pytest.mark.parametrize("answer,adopt", [
    ({"session": "s", "backend": "opencode", "message_id": "msg_1", "state": "delivered", "sent": False}, True),
    ({"session": "s", "backend": "opencode", "message_id": "msg_1", "state": "pending", "sent": False}, True),
    ({"session": "s", "backend": "claude", "message_id": "u1", "state": "acknowledged", "sent": False}, True),
    ({"session": "s", "backend": "claude", "message_id": "u1", "state": "accepted", "sent": True}, True),
    ({"session": "s", "backend": "claude", "message_id": "u1", "state": "uncertain", "sent": False}, False),
    ({"session": "s", "backend": "claude", "message_id": "u1", "state": "withheld", "sent": False}, False),
    ({"session": "s", "backend": "opencode", "message_id": "msg_1", "state": "missing", "sent": False}, False),
])
def test_the_classifier_adopts_only_the_owner_s_own_confirmation(answer, adopt):
    verdict = R.classify_found_start(ScriptedFirstInput(answer=answer), "s")
    assert verdict["adopt"] is adopt and verdict["answer"] is answer and verdict["witness"] is None


def test_the_classifier_systemexit_asks_the_witness_and_never_reads_an_error_as_nothing():
    owner_died = ScriptedFirstInput(error=SystemExit("❌ s: no first-input record: nothing sent"),
                                    witness={"present": True, "id": "msg_9", "read": "fixture"})
    verdict = R.classify_found_start(owner_died, "s")
    assert verdict["adopt"] is True and verdict["witness"]["present"] is True
    assert verdict["answer"] == {"error": "SystemExit", "text": "❌ s: no first-input record: nothing sent"}
    empty = ScriptedFirstInput(error=SystemExit("❌ s: no first-input record: nothing sent"),
                               witness={"present": False, "id": None, "read": "no accepted input"})
    verdict = R.classify_found_start(empty, "s")
    assert verdict["adopt"] is False and verdict["witness"]["present"] is False


@pytest.mark.parametrize("error,name", [
    (SeatError("❌ receipt unreadable", 5), "SeatError"),
    (OSError("timed out"), "OSError"),
    (ValueError("bad read"), "ValueError"),
])
def test_the_classifier_retains_on_any_owner_error_and_never_calls_the_witness(error, name):
    scripted = ScriptedFirstInput(error=error, witness={"present": True, "id": "msg_9", "read": "fixture"})
    verdict = R.classify_found_start(scripted, "s")
    assert verdict["adopt"] is False and verdict["witness"] is None
    assert verdict["answer"]["error"] == name


# ------------------------------------------------------------------ the witness alone

def test_the_opencode_witness_reports_only_accepted_inputs(monkeypatch):
    runtime = R.Runtime()
    monkeypatch.setattr(oc_seat, "oc_inbox", lambda sid: [{"id": "msg_pending01"}])
    monkeypatch.setattr(oc_seat, "oc_messages", lambda sid: [])
    seen = runtime.first_input_witness("ses_witness01")
    assert seen["present"] is True and seen["id"] == "msg_pending01"
    monkeypatch.setattr(oc_seat, "oc_inbox", lambda sid: [{"id": "job_not_a_prompt"}])
    assert runtime.first_input_witness("ses_witness01")["present"] is False
    monkeypatch.setattr(oc_seat, "oc_inbox", lambda sid: [])
    monkeypatch.setattr(oc_seat, "oc_messages", lambda sid: [{"id": "msg_hist0001", "type": "user"}])
    seen = runtime.first_input_witness("ses_witness01")
    assert seen["present"] is True and seen["id"] == "msg_hist0001"
    monkeypatch.setattr(oc_seat, "oc_messages", lambda sid: [{"id": "msg_hist0001", "type": "assistant"}])
    assert runtime.first_input_witness("ses_witness01")["present"] is False

    def broken(sid):
        raise OSError("the server is unreachable")
    monkeypatch.setattr(oc_seat, "oc_inbox", broken)
    seen = runtime.first_input_witness("ses_witness01")
    assert seen == {"present": False, "id": None, "read": "OSError: the server is unreachable"}


@pytest.mark.parametrize("status,present", [
    ({"phase": "running", "last_input_uuid": "uuid-1", "record": {"pending_message_uuids": ["uuid-1"]}}, True),
    ({"phase": "waiting", "last_input_uuid": "uuid-1", "record": {"pending_message_uuids": []}}, True),
    ({"phase": "attention", "last_input_uuid": "uuid-1", "record": {"pending_message_uuids": ["uuid-1"]}}, False),
    ({"phase": "starting", "last_input_uuid": "uuid-1", "record": {"pending_message_uuids": ["uuid-1"]}}, False),
    ({"phase": "unknown", "last_input_uuid": None, "record": {}}, False),
    ({"phase": "running", "last_input_uuid": None, "record": {"pending_message_uuids": []}}, False),
])
def test_the_claude_witness_needs_an_accepted_input_and_a_live_phase(monkeypatch, status, present):
    monkeypatch.setattr(oc_claude, "status", lambda sid, **kw: status)
    seen = R.Runtime().first_input_witness("cc-witness0")
    assert seen["present"] is present
    if present:
        assert seen["id"] == "uuid-1"


def test_the_claude_witness_reads_the_real_host_and_a_failed_read_is_not_present(process_fixture, monkeypatch):
    from test_oc_claude import eid_of
    eid = eid_of(7)
    host = FakeHost(process_fixture)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)
    host.records[eid] = {"execution_id": eid, "native_uuid": str(eid)[3:], "generation": 1,
                         "state": "ready", "owner": "host", "socket": SOCKET,
                         "first_launched_at": time.time() - 600,
                         "last_input_uuid": "uuid-real", "pending_message_uuids": ["uuid-real"]}
    seen = R.Runtime().first_input_witness(eid)
    assert seen["present"] is True and seen["id"] == "uuid-real", seen

    def broken(eid, **kw):
        raise SeatError("❌ Claude host state: down", 5)
    monkeypatch.setattr(oc_claude, "status", broken)
    seen = R.Runtime().first_input_witness(eid)
    assert seen["present"] is False and "SeatError" in seen["read"]


# ------------------------------------------------------------------ A: found on resume

@pytest.mark.parametrize("backend,agent,fixture", [
    ("opencode", OPENCODE_AGENT, "opencode_relay"),
    ("claude", CLAUDE_AGENT, "claude_relay"),
])
def test_a_leg_cut_off_after_the_create_finishes_its_recorded_message_on_the_same_session(
        request, backend, agent, fixture, monkeypatch):
    native, runtime = request.getfixturevalue(fixture)
    store = leg_state(runtime, agent)
    restore = interrupt_first_send(monkeypatch, backend, OwnerDied())
    with pytest.raises(OwnerDied):
        R.owner(store, runtime=runtime)
    (sid,) = (native.sessions if backend == "opencode" else native.records)
    record = record_of(sid)
    assert (native.admitted if backend == "opencode" else native.sent) == []      # created, nothing sent
    dead_owner(store)
    restore()
    assert resume_and_own(store, runtime, monkeypatch) == 3                       # the leg lands, then the cap
    assert store.read()["outcome"]["reason"] == "cap_reached"
    leg = store.read()["legs"][0]
    assert leg["first_input"]["retained"] is False                                # the adopted receipt is recorded
    assert leg["first_input"]["answer"]["message_id"] == record["message_id"]
    assert runtime.finish_calls == [sid]                                          # the entry, once
    if backend == "opencode":
        assert list(native.sessions) == [sid] and len(native.admitted) == 1       # one session, one input
        assert native.admitted[0][1]["id"] == record["message_id"]                # under its recorded id
    else:
        assert len(native.records) == 1 and native.sent == [record["text"]]
        assert native.methods().count("launch") == 1                              # no replacement session


@pytest.mark.parametrize("backend,agent", [
    ("opencode", OPENCODE_AGENT),
    ("claude", CLAUDE_AGENT),
])
def test_a_finder_cut_off_after_the_create_finishes_its_message_and_starts_no_second_finder(
        backend, agent, process_fixture, monkeypatch):
    offline_starter(monkeypatch)
    if backend == "opencode":
        wire = RefusingWire()
        monkeypatch.setattr(oc_client, "oc_raw", wire)
        FirstInputListings(wire=wire, default_socket="[ap:FINDER]").patch(monkeypatch)
        native = wire
    else:
        wire = None
        native = FakeHost(process_fixture)
        monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: native)
        FirstInputListings(host=native, default_socket="[ap:FINDER]").patch(monkeypatch)
    runtime = AuditRelayRuntime(native)
    restore = interrupt_first_send(monkeypatch, backend, OwnerDied())
    with pytest.raises(OwnerDied):
        R.start(audit_args("--finder-agent", agent, "--adjudicator-agent", agent), runtime=runtime)
    store = R.SeriesStore("[ap:SERIES]")
    assert store.read()["audit_progress"]["finder"]["phase"] == "starting"
    dead_owner(store)
    restore()
    assert resume_and_own(store, runtime, monkeypatch) == 0
    run = store.read()["audit_progress"]["finder"]
    assert run["first_input"]["retained"] is False and runtime.finish_calls.count(run["session"]) == 1
    held = native.sessions if backend == "opencode" else native.records
    assert run["session"] in held                                            # the found session itself, adopted
    assert len([s for s in runtime.audit_started if s["role"] == "finder"]) == 0  # no second finder start
    assert len([s for s in runtime.audit_started if s["role"] == "adjudicator"]) == 1


@pytest.mark.parametrize("backend,agent,fixture", [
    ("opencode", OPENCODE_AGENT, "opencode_relay"),
    ("claude", CLAUDE_AGENT, "claude_relay"),
])
def test_a_reply_lost_after_admission_is_never_sent_twice(request, backend, agent, fixture, monkeypatch):
    native, runtime = request.getfixturevalue(fixture)
    restore = lambda: None
    if backend == "opencode":
        native.lose_reply = "after"
    else:
        real_send = native.m_send

        def reply_lost(**p):
            real_send(**p)
            raise SeatError("❌ Claude host send: IPC reply lost", 5, lost=True)
        native.m_send = reply_lost
        restore = lambda: setattr(native, "m_send", real_send)
    store = leg_state(runtime, agent)
    code = R.owner(store, runtime=runtime)
    if backend == "opencode":
        assert code == 1                                   # the lost reply leaves an unowned stop to resume from
        dead_owner(store)
        assert resume_and_own(store, runtime, monkeypatch) == 3
    else:
        # deliver's own receipt query recovers a lost reply inline: the start simply succeeds.
        assert code == 3 and store.read()["outcome"]["reason"] == "cap_reached"
        restore()
    (sid,) = (native.sessions if backend == "opencode" else native.records)
    record = record_of(sid)
    leg = store.read()["legs"][0]
    if backend == "opencode":
        assert leg["first_input"]["retained"] is False     # the adopted receipt is recorded
        assert leg["first_input"]["answer"] == {"session": sid, "backend": backend,
                                                "message_id": record["message_id"],
                                                "state": "delivered", "sent": False}
        assert runtime.finish_calls == [sid]               # the entry confirms by id; nothing was re-sent
        assert list(native.sessions) == [sid] and len(native.admitted) == 1
    else:
        assert leg["attempts"][0]["session"] == sid and leg["attempts"][0]["status"] == "running"
        assert runtime.finish_calls == []                  # the entry was never needed: the receipt answered
        assert len(native.records) == 1 and native.methods().count("send") == 1


@pytest.mark.parametrize("backend,agent,fixture", [
    ("opencode", OPENCODE_AGENT, "opencode_relay"),
    ("claude", CLAUDE_AGENT, "claude_relay"),
])
def test_a_reply_lost_before_arrival_is_sent_once_under_its_recorded_id(request, backend, agent, fixture,
                                                                        monkeypatch):
    native, runtime = request.getfixturevalue(fixture)
    if backend == "opencode":
        native.lose_reply = "before"
        restore = lambda: None
    else:
        def never_arrived(**p):
            raise SeatError("❌ Claude host send: IPC reply lost", 5, lost=True)
        native.m_send = never_arrived
        restore = lambda: delattr(native, "m_send")
    store = leg_state(runtime, agent)
    assert R.owner(store, runtime=runtime) == (1 if backend == "opencode" else 3)
    (sid,) = (native.sessions if backend == "opencode" else native.records)
    record = record_of(sid)
    assert (native.admitted if backend == "opencode" else native.sent) == []
    if backend == "opencode":
        dead_owner(store)
    restore()
    assert resume_and_own(store, runtime, monkeypatch) == 3
    if backend == "opencode":
        assert [(on, item["id"], item["text"]) for on, item in native.admitted] == [
            (sid, record["message_id"], record["text"])]
    else:
        assert native.sent == [record["text"]] and list(native.receipts) == [record["message_id"]]
    expected_calls = [sid, sid] if backend == "claude" else [sid]   # claude retained first, then confirmed
    assert runtime.finish_calls == expected_calls


@pytest.mark.parametrize("backend,agent,fixture,mode", [
    ("opencode", OPENCODE_AGENT, "opencode_relay", "once"),
    ("claude", CLAUDE_AGENT, "claude_relay", "once"),
    ("opencode", OPENCODE_AGENT, "opencode_relay", "keeps"),
    ("claude", CLAUDE_AGENT, "claude_relay", "keeps"),
])
def test_a_start_refused_after_the_create_never_starts_a_next_agent(request, backend, agent, fixture, mode,
                                                                    monkeypatch):
    native, runtime = request.getfixturevalue(fixture)
    if backend == "opencode":
        native.refuse_once, native.keep_refusing = mode == "once", mode == "keeps"
    else:
        calls = {"n": 0}
        real_send = native.m_send

        def refused(**p):
            calls["n"] += 1
            if mode == "keeps" or calls["n"] == 1:
                raise SeatError("❌ Claude host send: the Send's outcome is unknown", 5, lost=True)
            return real_send(**p)
        native.m_send = refused
    store = leg_state(runtime, f"{agent},{agent}")         # two agents: the base would start the second one
    code = R.owner(store, runtime=runtime)
    sid = (list(native.sessions) if backend == "opencode" else list(native.records))[0]
    leg = store.read()["legs"][0]
    if mode == "once":
        assert code == 3 and store.read()["outcome"]["reason"] == "cap_reached"
        assert len(leg["attempts"]) == 1                            # no second attempt, no switch
        assert leg["attempts"][0]["session"] == sid and leg["attempts"][0]["status"] == "running"
        assert leg["first_input"]["retained"] is False and runtime.finish_calls == [sid]
    else:
        assert code == 3                                   # retained: one honest stop, nothing more is sent
        state = store.read()
        assert state["outcome"]["reason"] == "crashed" and sid in state["outcome"]["detail"]
        assert "the relay sent nothing itself and started no session" in state["outcome"]["detail"]
        assert "resume calls the entry again on this same session" in state["outcome"]["detail"]
        assert leg["phase"] == "starting" and leg["session"] is None
        assert leg.get("agent_index", 0) == 0              # the same agent stays next; the start is not skipped
        assert leg["attempts"][-1]["status"] == "starting" and leg["attempts"][-1]["session"] is None
        assert leg["first_input"]["retained"] is True and runtime.finish_calls == [sid]
        expected_error = "SeatError" if backend == "claude" else "SystemExit"
        assert leg["first_input"]["answer"]["error"] == expected_error
        if backend == "claude":
            assert leg["first_input"]["witness"] is None      # an owner error: the witness is never read
        else:
            assert leg["first_input"]["witness"]["present"] is False  # nothing arrived: not read as present
        state = store.read()
        assert state["outcome"]["reason"] == "crashed" and sid in state["outcome"]["detail"]
        assert "the relay sent nothing itself and started no session" in state["outcome"]["detail"]
        assert "resume calls the entry again on this same session" in state["outcome"]["detail"]
        assert leg["phase"] == "starting" and leg["session"] is None
        assert leg["agent_index"] == 0                     # the same agent stays next; the start is not skipped
        assert leg["attempts"][-1]["status"] == "starting" and leg["attempts"][-1]["session"] is None
        assert leg["first_input"]["retained"] is True and runtime.finish_calls == [sid]
    if backend == "opencode":
        assert list(native.sessions) == [sid]              # exactly one session was ever created
    else:
        assert len(native.records) == 1 and native.methods().count("launch") == 1


@pytest.mark.parametrize("backend,agent,fixture", [
    ("opencode", OPENCODE_AGENT, "opencode_relay"),
    ("claude", CLAUDE_AGENT, "claude_relay"),
])
def test_a_job_sent_by_hand_after_the_crash_is_adopted_and_nothing_is_resent(request, backend, agent, fixture,
                                                                             monkeypatch):
    native, runtime = request.getfixturevalue(fixture)
    store = leg_state(runtime, agent)
    restore = interrupt_first_send(monkeypatch, backend, OwnerDied())
    with pytest.raises(OwnerDied):
        R.owner(store, runtime=runtime)
    (sid,) = (native.sessions if backend == "opencode" else native.records)
    dead_owner(store)
    restore()
    hand_job(native, sid, backend)
    assert resume_and_own(store, runtime, monkeypatch) == 3
    leg = store.read()["legs"][0]
    assert leg["first_input"]["retained"] is False and runtime.finish_calls == [sid]
    if backend == "opencode":
        assert [item["text"] for _, item in native.admitted] == ["Your job, sent by hand"]
    else:
        assert native.sent == []                           # the relay sent nothing itself


@pytest.mark.parametrize("backend,agent,fixture", [
    ("opencode", OPENCODE_AGENT, "opencode_relay"),
    ("claude", CLAUDE_AGENT, "claude_relay"),
])
def test_a_start_from_before_the_entry_is_retained_then_adopted_once_an_input_lands(
        request, backend, agent, fixture, monkeypatch):
    native, runtime = request.getfixturevalue(fixture)
    store = leg_state(runtime, agent)
    restore = interrupt_first_send(monkeypatch, backend, OwnerDied())
    with pytest.raises(OwnerDied):
        R.owner(store, runtime=runtime)
    (sid,) = (native.sessions if backend == "opencode" else native.records)
    dead_owner(store)
    restore()
    oc_seat.first_input_path(sid).unlink()                 # a start from before the entry: no record exists
    assert R.owner(store, runtime=runtime) == 3
    state = store.read()
    leg = state["legs"][0]
    assert state["outcome"]["reason"] == "crashed" and sid in state["outcome"]["detail"]
    assert leg["phase"] == "starting" and leg["session"] is None and leg["first_input"]["retained"] is True
    assert leg["first_input"]["answer"]["error"] == "SystemExit"
    if backend == "opencode":
        assert native.admitted == [] and list(native.sessions) == [sid]
    else:
        assert native.sent == [] and native.methods().count("launch") == 1
    # A job lands by hand; the next resume adopts the same session through the witness.
    hand_job(native, sid, backend)
    assert resume_and_own(store, runtime, monkeypatch) == 3
    leg = store.read()["legs"][0]
    assert leg["first_input"]["retained"] is False and leg["session"] == sid
    assert runtime.finish_calls == [sid, sid]


@pytest.mark.parametrize("backend,agent,fixture", [
    ("opencode", OPENCODE_AGENT, "opencode_relay"),
    ("claude", CLAUDE_AGENT, "claude_relay"),
])
def test_an_entry_error_retains_the_session_and_is_not_read_as_nothing_arrived(request, backend, agent, fixture,
                                                                               monkeypatch):
    native, runtime = request.getfixturevalue(fixture)
    store = leg_state(runtime, agent)
    restore = interrupt_first_send(monkeypatch, backend, OwnerDied())
    with pytest.raises(OwnerDied):
        R.owner(store, runtime=runtime)
    (sid,) = (native.sessions if backend == "opencode" else native.records)
    dead_owner(store)
    restore()
    if backend == "opencode":
        native.fail_reads = True                           # the receipt read is down
        recover = lambda: setattr(native, "fail_reads", False)
    else:
        native.fail["receipt"] = SeatError("❌ Claude host receipt: IPC reply lost", 5, lost=True)
        recover = lambda: None
    assert R.owner(store, runtime=runtime) == 3
    state = store.read()
    leg = state["legs"][0]
    assert state["outcome"]["reason"] == "crashed" and sid in state["outcome"]["detail"]
    assert "whether an earlier input reached the session is not known" in state["outcome"]["detail"]
    assert leg["phase"] == "starting" and leg["session"] is None and leg["first_input"]["retained"] is True
    assert runtime.finish_calls == [sid]                   # exactly once, never a loop
    if backend == "opencode":
        assert native.admitted == []                       # nothing was sent on the error
    else:
        assert native.sent == []
    recover()
    assert resume_and_own(store, runtime, monkeypatch) == 3
    leg = store.read()["legs"][0]
    assert leg["first_input"]["retained"] is False and runtime.finish_calls == [sid, sid]


@pytest.mark.parametrize("mode", ["uncertain", "withheld"])
def test_an_uncertain_or_withheld_receipt_is_attention_never_adopted(mode, process_fixture, monkeypatch):
    offline_starter(monkeypatch)
    host = FakeHost(process_fixture)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)
    FirstInputListings(host=host).patch(monkeypatch)
    runtime = RelayRuntime(host)
    store = leg_state(runtime, CLAUDE_AGENT)
    restore = interrupt_first_send(monkeypatch, "claude", OwnerDied())
    with pytest.raises(OwnerDied):
        R.owner(store, runtime=runtime)
    (eid,) = host.records
    record = record_of(eid)
    dead_owner(store)
    restore()
    host.auto_ack = False
    host.receipts[record["message_id"]] = {"message_uuid": record["message_id"], "status": mode,
                                           "acknowledged": False, "completed": False}
    assert R.owner(store, runtime=runtime) == 3
    state = store.read()
    leg = state["legs"][0]
    assert state["outcome"]["reason"] == "crashed"
    assert leg["session"] is None and leg["phase"] == "starting"
    assert leg["first_input"]["retained"] is True and leg["first_input"]["answer"]["state"] == mode
    assert runtime.waited == [] and host.sent == []        # not adopted, never waited on, nothing sent


# ------------------------------------------------------------------ rule 2b: the retained start survives resume

def test_a_retained_leg_survives_resume_on_the_same_session_and_socket(process_fixture, monkeypatch):
    offline_starter(monkeypatch)
    wire = RefusingWire()
    monkeypatch.setattr(oc_client, "oc_raw", wire)
    FirstInputListings(wire=wire).patch(monkeypatch)
    runtime = RelayRuntime(wire)
    store = leg_state(runtime, OPENCODE_AGENT)
    restore = interrupt_first_send(monkeypatch, "opencode", OwnerDied())
    with pytest.raises(OwnerDied):
        R.owner(store, runtime=runtime)
    (sid,) = wire.sessions
    dead_owner(store)
    restore()
    oc_seat.first_input_path(sid).unlink()                 # no record: the start is retained, not replaced
    assert R.owner(store, runtime=runtime) == 3
    before = store.read()
    old_hash = before["legs"][0]["header"]["standing_prompt"]["sha256"]
    assert before.get("unstarted_legs") in (None, [])
    # Amend the standing prompt so the header's digest no longer matches, then make the first message present.
    runtime.notes["[ap:SPROMP]"] = runtime.prompt.replace("Keep the API", "Keep the revised API")
    hand_job(wire, sid, "opencode")
    assert resume_and_own(store, runtime, monkeypatch) == 3
    after = store.read()
    leg = after["legs"][0]
    assert leg["session"] == sid                           # the same leg, same socket, same session continues
    assert leg["socket"] == before["legs"][0]["socket"] == SOCKET
    assert leg["header"]["standing_prompt"]["sha256"] == old_hash
    assert after.get("unstarted_legs") in (None, [])       # the retained start was never discarded
    assert list(wire.sessions) == [sid] and len(wire.admitted) == 1
    # The contrast: a start_refused outcome would hand the same state to unstarted_legs.
    state = copy.deepcopy(before)
    state["outcome"] = {"code": 3, "reason": "start_refused", "detail": "the contrast"}
    admitted = {"digest": R.prompt_sha256(runtime.notes["[ap:SPROMP]"]), "plan": state["plan"],
                "planned": [p["id"] for p in state["plan"]["pieces"]],
                "git": R.Evidence("unknown", detail="fixture"), "recording": None, "baseline": None, "orders": []}
    R.resume_legs(state, resume_args(), admitted)
    assert state["legs"] == [] and len(state["unstarted_legs"]) == 1   # why the stop is `crashed`, not that


def test_a_retained_finder_survives_resume_on_the_same_session(process_fixture, monkeypatch):
    offline_starter(monkeypatch)
    wire = RefusingWire()
    monkeypatch.setattr(oc_client, "oc_raw", wire)
    FirstInputListings(wire=wire, default_socket="[ap:FINDER]").patch(monkeypatch)
    runtime = AuditRelayRuntime(wire)
    restore = interrupt_first_send(monkeypatch, "opencode", OwnerDied())
    with pytest.raises(OwnerDied):
        R.start(audit_args("--finder-agent", OPENCODE_AGENT, "--adjudicator-agent", OPENCODE_AGENT),
                runtime=runtime)
    store = R.SeriesStore("[ap:SERIES]")
    dead_owner(store)
    restore()
    (sid,) = wire.sessions                                 # the finder start died before its bookkeeping
    oc_seat.first_input_path(sid).unlink()
    assert R.owner(store, runtime=runtime) == 3            # the finder's start is retained
    run = store.read()["audit_progress"]["finder"]
    assert run["phase"] == "starting" and run["session"] is None and run["first_input"]["retained"] is True
    runtime.notes["[ap:SPROMP]"] = runtime.prompt.replace("Keep the API", "Keep the revised API")
    hand_job(wire, sid, "opencode")
    assert resume_and_own(store, runtime, monkeypatch) == 0
    after = store.read()["audit_progress"]["finder"]
    assert after["session"] == sid and after["first_input"]["retained"] is False
    assert list(wire.sessions) == [sid, *(s["session"] for s in runtime.audit_started)]  # the one finder, ever
    assert all(s["role"] != "finder" for s in runtime.audit_started)                # no second finder start
    assert wire.admitted[0][1]["text"] == "Your job, sent by hand"


def test_a_session_this_leg_already_had_is_not_adopted_and_the_entry_is_not_called_on_it(
        process_fixture, monkeypatch):
    offline_starter(monkeypatch)
    wire = RefusingWire()
    monkeypatch.setattr(oc_client, "oc_raw", wire)
    FirstInputListings(wire=wire).patch(monkeypatch)
    runtime = RelayRuntime(wire)
    # A failed session this leg recorded before this start, still the newest on its socket.
    oc_seat.record_first_input("ses_oldfailed000000000", "opencode", "the failed job", None, socket=SOCKET)
    oc_client.oc_raw("POST", "/api/session", {"id": "ses_oldfailed000000000"})
    state = R.validate_start(start_args("--agent", OPENCODE_AGENT, "--legs", "1"), runtime)
    state["legs"][0].update(phase="starting", agent=OPENCODE_AGENT,
                            attempts=[{"agent": OPENCODE_AGENT, "session": "ses_oldfailed000000000",
                                       "start": "fixture", "status": "provider_error",
                                       "detail": "provider.quota"}],
                            own_sessions=["ses_oldfailed000000000"])
    store = R.SeriesStore("[ap:SERIES]")
    with store.locked() as lock:
        store._save(lock, state)
    assert R.owner(store, runtime=runtime) == 3            # the new start runs; the cap ends the one-leg series
    leg = store.read()["legs"][0]
    assert runtime.finish_calls == []                      # the entry was never called on the failed session
    assert "ses_oldfailed000000000" in leg["own_sessions"] and leg["session"] != "ses_oldfailed000000000"
    assert leg["attempts"][-1]["session"] == leg["session"] and leg["attempts"][-1]["status"] == "running"
    assert list(wire.sessions) == ["ses_oldfailed000000000", leg["session"]]
    # And one adopted on an earlier resume (own_sessions, no attempt booked) that then met a provider_error:
    # both sessions the leg had before are found on the socket, and neither is this start's.
    runtime.landings = [addendum(pieces_done=["P1"])] * 2   # this run's wait is the runtime's second
    state = R.validate_start(start_args("--agent", OPENCODE_AGENT, "--legs", "1"), runtime)
    state["legs"][0].update(phase="starting", agent=OPENCODE_AGENT,
                            own_sessions=["ses_oldfailed000000000", leg["session"]],
                            attempts=[{"agent": OPENCODE_AGENT, "session": None, "start": "fixture",
                                       "status": "provider_error", "detail": "provider.quota"}])
    with store.locked() as lock:
        store._save(lock, state)
    runtime.finish_calls.clear()
    assert R.owner(store, runtime=runtime) == 3
    leg = store.read()["legs"][0]
    assert runtime.finish_calls == [] and leg["session"] not in ("ses_oldfailed000000000", "ses_new1")
    assert len(wire.sessions) == 3                           # one new session started; no prior one re-adopted


# ------------------------------------------------------------------ unknown with a prior session (revision 1)

def seed_prior_claude(host):
    prior = "cc-00000000-0000-0000-0000-00000000feed"
    oc_seat.record_first_input(prior, "claude", "the earlier job", None, socket=SOCKET)
    host.records[prior] = {"execution_id": prior, "native_uuid": prior[3:], "generation": 1,
                           "state": "ready", "owner": "host", "socket": SOCKET,
                           "first_launched_at": time.time() - 600}
    return prior


def seed_prior_opencode(wire, sid="ses_oldestjob000000000000"):
    oc_seat.record_first_input(sid, "opencode", "the earlier job", None, socket=SOCKET)
    oc_client.oc_raw("POST", "/api/session", {"id": sid})
    return sid


@pytest.mark.parametrize("representation", ["attempts", "own_sessions"])
def test_an_unknown_start_with_a_prior_session_observes_then_adopts_its_own_session(
        representation, process_fixture, monkeypatch):
    """EXIT_UNKNOWN while the socket answers with a session this leg already had (an attempt's session, or one
    only in own_sessions): the old session is effective absence for this attempt, so the branch observes under
    the existing bound and adopts the new session when it appears — never the next agent, never an entry call
    on the old session."""
    offline_starter(monkeypatch)
    host = FakeHost(process_fixture)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)
    FirstInputListings(host=host).patch(monkeypatch)
    runtime = RelayRuntime(host)
    prior = seed_prior_claude(host)
    state = R.validate_start(start_args("--agent", f"{CLAUDE_AGENT},{CLAUDE_AGENT}", "--legs", "1"), runtime)
    extra = ({"attempts": [{"agent": CLAUDE_AGENT, "session": prior, "start": "fixture",
                            "status": "provider_error", "detail": "provider.quota"}]}
             if representation == "attempts" else {"own_sessions": [prior]})
    state["legs"][0].update(phase="prepared", agent=CLAUDE_AGENT, **extra)
    store = R.SeriesStore("[ap:SERIES]")
    with store.locked() as lock:
        store._save(lock, state)
    calls = {"n": 0}
    real_send = host.m_send

    def unknown_once(**p):
        calls["n"] += 1
        if calls["n"] == 1:
            raise SeatError("❌ Claude host send: the Send's outcome is unknown (IPC reply lost). It was NOT "
                            "repeated.", 5, lost=True)
        return real_send(**p)
    host.m_send = unknown_once
    monkeypatch.setattr(R.time, "sleep", lambda s: None)
    laps = [prior]                                             # the socket still answers with the old session first

    def scripted(socket):
        if laps:
            return R.known(laps.pop(0))
        return R.known([eid for eid in host.records if eid != prior][-1])
    runtime.find_session = scripted
    code = R.owner(store, runtime=runtime)
    assert code == 3 and store.read()["outcome"]["reason"] == "cap_reached"
    fresh = [eid for eid in host.records if eid != prior]
    assert host.methods().count("launch") == 1 and len(fresh) == 1      # no next agent on the uncertain start
    new_sid = fresh[0]
    leg = store.read()["legs"][0]
    assert leg.get("agent_index", 0) == 0
    assert runtime.finish_calls == [new_sid]                   # the entry ran on the new session only
    assert leg["attempts"][-1]["session"] == new_sid and leg["attempts"][-1]["status"] == "running"
    assert leg["first_input"]["retained"] is False
    if representation == "attempts":
        assert leg["attempts"][0]["session"] == prior          # the old attempt is untouched history
    else:
        assert prior in leg["own_sessions"]


def test_an_unknown_start_with_a_prior_session_past_the_bound_stops_crashed_not_refused(
        process_fixture, monkeypatch):
    """The same combination past the existing bound: one crashed stop, the attempt still `starting` — never a
    start_refused record, no agent_index advance, no second launch, and no entry call on the old session."""
    offline_starter(monkeypatch)
    host = FakeHost(process_fixture)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)
    FirstInputListings(host=host).patch(monkeypatch)
    runtime = RelayRuntime(host)
    prior = seed_prior_claude(host)
    state = R.validate_start(start_args("--agent", f"{CLAUDE_AGENT},{CLAUDE_AGENT}", "--unknown-minutes", "0"),
                             runtime)
    state["legs"][0].update(phase="prepared", agent=CLAUDE_AGENT, own_sessions=[prior])
    store = R.SeriesStore("[ap:SERIES]")
    with store.locked() as lock:
        store._save(lock, state)

    def never_arrives(**p):
        raise SeatError("❌ Claude host send: the Send's outcome is unknown (IPC reply lost). It was NOT "
                        "repeated.", 5, lost=True)
    host.m_send = never_arrives
    monkeypatch.setattr(R.time, "sleep", lambda s: None)
    runtime.find_session = lambda socket: R.known(prior)       # the socket keeps answering with the old session
    assert R.owner(store, runtime=runtime) == 3
    state = store.read()
    assert state["outcome"]["reason"] == "crashed"             # the base read this as start_refused
    leg = state["legs"][0]
    assert leg["phase"] == "starting" and leg["session"] is None
    assert leg["attempts"][-1]["status"] == "starting" and leg["attempts"][-1]["session"] is None
    assert leg.get("agent_index", 0) == 0 and leg["checks"][0]["id"] == "W"
    assert host.methods().count("launch") == 1 and runtime.finish_calls == []


def test_a_definite_refusal_with_a_prior_session_keeps_todays_refused_path(process_fixture, monkeypatch):
    """A definitively refused start (the create itself refused) where the socket's answer is a session this leg
    already recorded (an earlier provider_error attempt): today's fallback is preserved — start_refused, the
    switch to the next agent. Absence decides only a definite refusal."""
    offline_starter(monkeypatch)
    wire = RefusingWire()
    monkeypatch.setattr(oc_client, "oc_raw", wire)
    FirstInputListings(wire=wire).patch(monkeypatch)
    runtime = RelayRuntime(wire)
    prior = seed_prior_opencode(wire)
    state = R.validate_start(start_args("--agent", f"{OPENCODE_AGENT},{OPENCODE_AGENT}", "--legs", "1"), runtime)
    state["legs"][0].update(phase="prepared", agent=OPENCODE_AGENT,
                            attempts=[{"agent": OPENCODE_AGENT, "session": prior, "start": "fixture",
                                       "status": "provider_error", "detail": "provider.quota"}])
    store = R.SeriesStore("[ap:SERIES]")
    with store.locked() as lock:
        store._save(lock, state)
    wire.refuse_create = True
    assert R.owner(store, runtime=runtime) == 3
    leg = store.read()["legs"][0]
    assert runtime.finish_calls == []                          # the entry was never called on the old session
    assert leg["attempts"][0]["session"] == prior and leg["attempts"][0]["status"] == "provider_error"
    assert leg["attempts"][1]["status"] == "start_refused" and leg["attempts"][1]["session"] is None
    assert leg["attempts"][-1]["session"] not in (None, prior) and leg["attempts"][-1]["status"] == "running"
    assert leg["agent_index"] == 1 and leg["switches"][-1]["reason"] == "start_refused"
    assert store.read()["outcome"]["reason"] == "cap_reached"
    assert list(wire.sessions) == [prior, leg["attempts"][-1]["session"]]


# ------------------------------------------------------------------ B: the outcome is unknown

def test_an_unknown_start_outcome_observes_in_place_and_starts_no_next_agent(process_fixture, monkeypatch):
    offline_starter(monkeypatch)
    host = FakeHost(process_fixture)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)
    FirstInputListings(host=host).patch(monkeypatch)
    runtime = RelayRuntime(host)
    calls = {"n": 0}
    real_send = host.m_send

    def unknown_once(**p):
        calls["n"] += 1
        if calls["n"] == 1:
            raise SeatError("❌ Claude host send: the Send's outcome is unknown (IPC reply lost). It was NOT "
                            "repeated.", 5, lost=True)
        return real_send(**p)
    host.m_send = unknown_once
    state = R.validate_start(start_args("--agent", CLAUDE_AGENT, "--legs", "1"), runtime)
    store = R.SeriesStore("[ap:SERIES]")
    with store.locked() as lock:
        store._save(lock, state)                   # phase prepared: the start (and its unknown outcome) is this pass's
    monkeypatch.setattr(R.time, "sleep", lambda s: None)
    laps = ["unknown"]

    def scripted(socket):
        if laps:
            step = laps.pop(0)
            if step == "unknown":
                return R.Evidence("unknown", detail="the Claude host could not be listed")
        (sid,) = host.records
        return R.known(sid)
    runtime.find_session = scripted
    assert R.owner(store, runtime=runtime) == 3            # the session appears; the entry finishes it
    assert store.read()["outcome"]["reason"] == "cap_reached"
    (sid,) = host.records
    leg = store.read()["legs"][0]
    assert leg["first_input"]["retained"] is False and runtime.finish_calls == [sid]
    assert len(host.records) == 1 and host.methods().count("launch") == 1


def test_an_unknown_start_outcome_past_the_bound_stops_crashed_with_no_second_start(process_fixture, monkeypatch):
    offline_starter(monkeypatch)
    host = FakeHost(process_fixture)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)
    FirstInputListings(host=host).patch(monkeypatch)
    runtime = RelayRuntime(host)

    def never_arrives(**p):
        raise SeatError("❌ Claude host send: the Send's outcome is unknown (IPC reply lost). It was NOT "
                        "repeated.", 5, lost=True)
    host.m_send = never_arrives
    state = R.validate_start(start_args("--agent", f"{CLAUDE_AGENT},{CLAUDE_AGENT}", "--legs", "1",
                                        "--unknown-minutes", "0"), runtime)
    store = R.SeriesStore("[ap:SERIES]")
    with store.locked() as lock:
        store._save(lock, state)                   # phase prepared: the start fails inside this pass's own try
    monkeypatch.setattr(R.time, "sleep", lambda s: None)
    runtime.find_session = lambda socket: R.Evidence("unknown", detail="the Claude host could not be listed")
    assert R.owner(store, runtime=runtime) == 3            # the existing unknown bound, at the first lap
    state = store.read()
    leg = state["legs"][0]
    assert state["outcome"]["reason"] == "crashed" and leg["phase"] == "starting" and leg["session"] is None
    assert leg.get("agent_index", 0) == 0                  # no next agent while the outcome is unknown
    assert leg["attempts"][-1]["status"] == "starting" and leg["checks"][0]["id"] == "W"
    assert len(host.records) == 1 and host.sent == [] and host.methods().count("launch") == 1
