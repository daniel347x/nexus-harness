"""Native Manager routing fixtures; reuse Piece E's small host rather than another ACP process universe."""
from __future__ import annotations

import asyncio
import copy
import time
from types import SimpleNamespace

import pytest

import oc_agy
import oc_ask
import oc_doorbell
import oc_doorbells
import oc_inbox_agent
import oc_managers
import oc_steer
from test_oc_managers import conv, state
from test_oc_steer_ask_agy import EID, EID2, FakeAgyHost, make_record, make_seat_busy


def manager_record(**extra):
    return make_record(**{"role": "Manager", "program": None, "id": EID, "created": 100.0,
                          "recency": 200.0, "first_launched_at": 100.0, "busy": False, "occupied": False,
                          "labels": {"manager_session": "260", "result_required": "false"}, **extra})


class ManagerHost(FakeAgyHost):
    """Stored role selection and the already existing native resume interface."""

    def __init__(self, record=None):
        super().__init__(record or manager_record())
        self.health["antigravity_operations"] += ["select", "resume"]

    def call(self, method, **params):
        op = params.get("operation")
        if op == "select":
            self.calls.append((op, copy.deepcopy(params)))
            assert params["by"] in ("role", "parent")
            return {"store": "fixture store", "rows": [
                r for r in self.records.values() if r.get(params["by"]) == params["value"]]}
        if op == "resume":
            self.calls.append((op, copy.deepcopy(params)))
            rec = self.records[params["execution_id"]]
            rec.update(generation=rec["generation"] + 1, owner="owned", state="ready", ready=True)
            return rec
        return super().call(method, **params)


def args(**extra):
    return SimpleNamespace(**{
        "program": None, "file": "fixture.md", "rules": False, "asks": True, "session": None,
        "remember": False, "record": False, "socket": None, "force": False, "no_reminder": False,
        "queue": False, "max": 1.0, "dry_run": False, "deliver_wait": 0.0, **extra,
    })


def room_of(monkeypatch, *records):
    """The genuine in-memory Meta/Room the Manager readers open (Wave 1 D; test_oc_view_now.meta_of's shape): the
    fixture host's stored Manager records as the Antigravity feed, its index stepped and every feed's cursor read,
    with an owned reader for each open_room() the production code opens."""
    import oc_meta
    from engine.meta import Meta, feeds as meta_feeds, index as meta_index
    from engine.store import Store
    memory = meta_feeds.MemoryAntigravity()
    for record in records:
        memory.put(record["execution_id"], **{k: v for k, v in record.items()
                                             if k not in ("id", "execution_id")})
    feeds = {"claude": meta_feeds.MemoryClaude([]), "opencode": meta_feeds.MemoryOpenCode([]),
             "antigravity": meta_feeds.HostAntigravity(memory), "journal": meta_feeds.MemoryJournal(),
             "records": meta_feeds.MemoryRecords()}
    meta = Meta(Store.memory(), None, feeds=feeds, clock=time.time)
    assert meta.step(time.time())["errors"] == []
    with meta.store.write("meta") as tx:
        for backend in ("claude", "opencode", "workflowy", "antigravity", "opencode.history"):
            meta_index.set_cursor(tx, backend, "0", now=time.time())

    def open_meta(**kwargs):
        store = Store.memory()
        meta.store.db.backup(store.db)
        return Meta(store, meta.seats, feeds=meta.feeds, clock=meta.clock)

    monkeypatch.setattr(oc_meta, "open_meta", open_meta)
    # Manager and running-inventory readers now own separate Room openers; give both the same canonical fixture.
    import oc_view_now
    from engine.room import Room
    inventory = oc_view_now.room_inventory
    monkeypatch.setattr(oc_managers, "_opened_room", oc_meta.open_room)
    monkeypatch.setattr(oc_view_now, "room_inventory",
                        lambda cut_ms=None: inventory(cut_ms, room=Room.over(meta.store, meta=meta)))
    return meta


def test_native_manager_inventory_is_stored_role_selection_with_typed_numbers(monkeypatch):
    host = ManagerHost()
    host.records[EID2] = make_record(EID2, labels={"kind": "fork", "fork_source": "manager", "manager_session": "260"})
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_managers, "_pane_readers", lambda notes: ({}, lambda _: None, {}))
    room_of(monkeypatch, *host.records.values())
    import oc_client
    monkeypatch.setattr(oc_client, "oc_list", lambda *a, **k: [])
    monkeypatch.setattr(oc_client, "oc_get", lambda *a, **k: {})
    conversations, reads, notes = oc_managers.read_conversations(records=[])
    assert reads["antigravity"] and not notes
    assert set(conversations) == {EID}
    assert conversations[EID]["numbers"] == ["260"]
    assert all(op == "select" for op, _ in host.calls)
    directory = state(convs=conversations, ok=reads)
    assert oc_managers.resolve_target(directory, EID[:12])[:2] == ("260", conversations[EID])
    assert oc_managers.current_target(directory, primary=True)["conversation"]["id"] == EID
    assert "Antigravity (Neon)" in oc_managers.describe(conversations[EID])


def test_native_manager_and_worker_fork_have_distinct_scoped_authority():
    caller = oc_managers.caller_of({EID: conv(EID, "260", backend="antigravity")}, {"antigravity": True},
                                  {"AGY_CONTEXT_EXECUTION_ID": EID}, "antigravity")
    assert caller["manager"] and caller["numbers"] == ["260"]
    direct = oc_managers.identity_of({**caller, "manager": False}, manager_record())
    assert direct["kind"] == "manager" and direct["manager"]
    fork = oc_managers.identity_of(
        {**caller, "conversation": EID2, "manager": False},
        make_record(EID2, labels={"kind": "fork", "fork_source": "manager", "manager_session": "260",
                                 "result": "[ap:FORK99]"}))
    assert fork["kind"] == "session" and fork["fork"] and not fork["manager"]
    assert fork["stamp"] == "260" and fork["result"] == "[ap:FORK99]"
    assert oc_managers.steer_rule(state(), None, "259", who=fork)["allowed"] is False
    assert oc_managers.steer_rule(state(), None, "260", who=fork)["allowed"] is True
    conductor_fork = oc_managers.identity_of(
        {**caller, "manager": False},
        make_record(labels={"kind": "fork", "fork_source": "conductor", "manager_session": "260"}))
    assert not conductor_fork["fork"] and not conductor_fork["manager"] and conductor_fork["stamp"] is None


def test_native_manager_gate_is_explicit_and_ask_still_never_asks_a_manager():
    host = ManagerHost()
    rec = host.records[EID]
    assert oc_steer.agy_gate(rec)[0] == "refuse"
    assert oc_steer.agy_gate(rec, manager=True)[0] == "open"
    assert oc_steer.agy_gate({**rec, "owner": "gone"}, manager=True)[0] == "resume"
    with pytest.raises(oc_ask.Refused, match="Manager conversation"):
        oc_ask.send_agy(host, EID, "A question", deadline=time.monotonic() + 1)
    assert not host.sent


def test_outbound_question_from_typed_native_manager_uses_the_existing_relay_identity(monkeypatch):
    who = oc_managers.identity_of({"conversation": EID, "backend": "antigravity", "manager": False}, manager_record())
    monkeypatch.setattr(oc_ask, "load_config", lambda: {"manager_session": "260"})
    message = oc_ask.compose("Report the current state.", who)
    assert "Dan's question (relayed by Manager-Session-260)" in message
    assert "Question from session" not in message


@pytest.mark.parametrize("handle", ["primary", EID, EID[:12]])
def test_manager_steer_commits_mail_and_keeps_pending_dispatch_identity(tmp_path, monkeypatch, handle):
    host = ManagerHost()
    directory = state(convs={EID: conv(EID, "260", backend="antigravity")}, ok={"antigravity": True})
    directory["caller"] = {"kind": "session", "conversation": "ses_worker", "manager": False,
                           "label": "session ses_worker", "reply": None, "program": None, "socket": None}
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_steer, "manager_record_home", lambda *a: asyncio.sleep(0, result=("[ap:HOME99]", "fixture")))
    from test_w2b_steer_ask_dr015 import cli_world
    with cli_world(tmp_path, monkeypatch) as w:
        dispatch = []
        a = args(on_dispatch=dispatch.append, automated_notice=True)
        code = asyncio.run(oc_steer.run_manager(a, "A fixture notice", handle, state=directory))
        assert code == 0 and not host.sent and not w.native.calls
        message = dict(w.store.read("SELECT * FROM msg_messages")[0])
        assert message["body"].startswith("session ses_worker writes:")
        assert message["state"] == "pending" and dispatch[0]["backend"] == "mail"
        assert dispatch[0]["mail_id"] == message["id"] and dispatch[0]["message_id"] == f"M-{message['id']}"


def test_native_manager_resume_uses_new_generation_but_old_receipt_is_query_only():
    rec = manager_record(owner="gone", state="closed", generation=2)
    host = ManagerHost(rec)
    text, old = "Exact old input", "11111111-1111-4111-8111-111111111111"
    host.receipts[(EID, old)] = {"execution_id": EID, "generation": 1, "message_uuid": old,
                               "original": text, "submitted": text, "status": "uncertain",
                               "consumption_unknown": True}
    found = oc_steer.agy_send(host, EID, rec, text, message_uuid=old)
    assert found["generation"] == 1 and found["consumption_unknown"]
    assert not host.sent and not any(op == "resume" for op, _ in host.calls)
    fresh = oc_steer.agy_send(host, EID, rec, "A new input")
    assert fresh["generation"] == 3 and len(host.sent) == 1
    assert [op for op, _ in host.calls].count("resume") == 1
    assert oc_agy.call(host, "receipt", execution_id=EID, message_uuid=old) == found


def test_native_manager_queue_retries_typed_busy_with_same_composed_message(monkeypatch):
    host = ManagerHost()
    host.send_errors.append(make_seat_busy("own_turn"))
    rec = host.records[EID]
    waits = []
    monkeypatch.setattr(oc_steer, "agy_queue", lambda *a, **k: waits.append(k) or ("open", "idle", rec))
    context = {"message": "A retained Manager notice", "header": [], "kind": "notice"}
    result = asyncio.run(oc_steer.run_agy(
        args(queue=True), {"host": host, "id": EID, "title": "Native Manager", "record": rec},
        "Manager-Session-260", None, "body", None, manager=context,
        who={"kind": "session", "label": "session ses_fixture"}))
    assert result == 0 and len(host.sent) == 1
    assert waits[0]["manager"] is True
    assert host.sent[0]["submitted"] == context["message"] and host.sent[0]["only_if_idle"]


def test_inbox_reads_exact_native_reply_after_resume_without_current_generation_gate(monkeypatch):
    host = ManagerHost(manager_record(generation=3))
    mid = "22222222-2222-4222-8222-222222222222"
    host.receipts[(EID, mid)] = {"execution_id": EID, "generation": 1, "message_uuid": mid, "completed": True}
    host.replies[(EID, mid)] = {"completed": True, "texts": ["B0001.1 (noted)"], "message_uuid": mid}
    monkeypatch.setattr(oc_agy, "connect", lambda **k: host)
    assert oc_inbox_agent.wait_reply(EID, mid, deadline=time.monotonic()) == ("answered", "B0001.1 (noted)")
    assert [op for op, _ in host.calls] == ["receipt", "turn_reply"]
    assert all(params["message_uuid"] == mid for _, params in host.calls)
    assert not host.sent


def test_native_manager_doorbell_identity_and_selection_do_not_promote_its_worker_fork():
    rec = manager_record(first_launched_at=123.0)
    env = {"AGY_CONTEXT_EXECUTION_ID": EID, "CC_CONTEXT_EXECUTION_ID": "cc-inherited",
           "OPENCODE_SESSION_ID": "ses_inherited"}
    caller, note = oc_doorbell.identify_caller(
        "Manager-Session-260", env, runtime="antigravity", agy_state=lambda eid: rec)
    assert caller == oc_doorbell.Caller(EID, "antigravity", 123.0, "Manager-Session-260") and note is None
    worker = make_record(EID2, labels={"kind": "fork", "fork_source": "manager", "manager_session": "260"})
    assert oc_doorbell.identify_caller("fork", {"AGY_CONTEXT_EXECUTION_ID": EID2}, runtime="antigravity",
                                     agy_state=lambda eid: worker) == (None, None)
    scopes = oc_doorbells.manager_scopes([rec, worker], {rec["host_uuid"]: "Renamed native Manager"})
    assert set(scopes) == {EID} and scopes[EID]["numbers"] == {"260"}
    selection = SimpleNamespace(all=False, manager=EID[:12], session=None)
    assert oc_doorbells.select_managers(selection, None, [], scopes, env) == ([EID], {"260"})
    selection.manager = None
    assert oc_doorbells.select_managers(selection, None, [], scopes, env, runtime="antigravity") == ([EID], {"260"})
    assert oc_doorbells.command_calls(f"bash oc.sh seat wait --fork {EID2} --max 3000")[0]["target"] == EID2


def test_doorbell_main_selects_native_manager_without_claiming_unexposed_task_targets(tmp_path, monkeypatch, capsys):
    from test_oc_doorbells import Host
    import oc_backend
    from engine.mark import MarkStore
    from engine.store import default_path
    assert default_path().resolve().is_relative_to(tmp_path.resolve())
    marks = MarkStore.open()
    try:
        marks.mark_migrated_for_test(100.0)
    finally:
        marks.close()
    host = ManagerHost()
    host.records[EID]["tasks"] = {"coverage": "complete", "items": [{"id": "task-1", "state": "running"}]}
    room_of(monkeypatch, *host.records.values())
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: Host())
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_doorbells, "oc_list", lambda *a, **k: [])
    monkeypatch.setattr(oc_doorbells, "oc_get", lambda *a, **k: {})
    monkeypatch.setattr(oc_inbox_agent, "watch_report", lambda: {})
    code = oc_doorbells.main(["--manager", EID[:12]], environ={"AGY_CONTEXT_EXECUTION_ID": EID})
    output = capsys.readouterr().out
    assert code == 0 and EID in output
    assert "task-1" in output and "native task command is not exposed" in output
    assert not host.sent


def test_desk_notice_commits_mail_with_fixed_sender_and_no_delivery_hook(tmp_path, monkeypatch):
    host = ManagerHost()
    directory = state(convs={EID: conv(EID, "260", backend="antigravity")}, ok={"antigravity": True})
    directory["caller"] = {"kind": "session", "conversation": "ses_desk_worker", "manager": False,
                           "label": "session ses_desk_worker", "reply": None}
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_steer, "manager_record_home", lambda *a: asyncio.sleep(0, result=("[ap:HOME99]", "fixture")))
    from test_w2b_steer_ask_dr015 import cli_world
    with cli_world(tmp_path, monkeypatch) as w:
        dispatch = []
        result = asyncio.run(oc_steer.run_manager(args(desk=241, on_dispatch=dispatch.append),
                                                 "A Desk finding.", "primary", state=directory))
        assert result == 0 and not host.sent
        message = dict(w.store.read("SELECT * FROM msg_messages")[0])
        assert message["body"].startswith("Desk-241 writes:")
        assert message["state"] == "pending" and dispatch[0]["mail_id"] == message["id"]


@pytest.mark.parametrize("sender,at_once", [({}, False), ({"desk": 241}, False),
                                            ({"tripwire": True}, True), ({"archive_notice": True}, False)])
@pytest.mark.parametrize("busy_at_send", [False, True])
def test_native_manager_direct_notices_wait_without_explicit_queue(monkeypatch, sender, at_once, busy_at_send):
    """Direct primary and table-at-once routes reuse the one queue for initial busy and admission races."""
    host = ManagerHost(manager_record(own_turn="running" if not busy_at_send else "idle"))
    if busy_at_send:
        host.send_errors.append(make_seat_busy("own_turn"))
    directory = state(convs={EID: conv(EID, "260", backend="antigravity")}, ok={"antigravity": True})
    directory["caller"] = {"kind": "session", "conversation": "ses_notice", "manager": False,
                           "label": "session ses_notice", "reply": None}
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_steer, "manager_record_home",
                        lambda *a: asyncio.sleep(0, result=("[ap:HOME99]", "fixture")))
    monkeypatch.setattr(oc_steer, "record_delivered", lambda *a, **k: asyncio.sleep(0, result=0))
    if at_once:
        monkeypatch.setattr(oc_steer, "delivery_class",
                            lambda *a: (("tripwire",), SimpleNamespace(cls="at once", why="urgent notice")))
    waited = []

    def queue(host_arg, eid, **kwargs):
        assert not host.sent and host_arg is host and eid == EID
        waited.append(kwargs)
        host.records[EID]["own_turn"] = "idle"
        return "open", "idle", host.records[EID]

    monkeypatch.setattr(oc_steer, "agy_queue", queue)
    a = args(**sender)
    result = asyncio.run(oc_steer.run_manager(a, "A retained automated notice.", "" if at_once else "primary",
                                             state=directory))
    assert result == 0 and a.queue is True and len(waited) == len(host.sent) == 1
    assert waited[0]["manager"] is True and host.sent[0]["only_if_idle"] is True
    assert "A retained automated notice." in host.sent[0]["submitted"]


def test_native_manager_queue_deadline_is_explicitly_unsent(monkeypatch, capsys):
    host = ManagerHost(manager_record(own_turn="running"))
    directory = state(convs={EID: conv(EID, "260", backend="antigravity")}, ok={"antigravity": True})
    directory["caller"] = {"kind": "session", "conversation": "ses_notice", "manager": False,
                           "label": "session ses_notice", "reply": None}
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_steer, "manager_record_home",
                        lambda *a: asyncio.sleep(0, result=("[ap:HOME99]", "fixture")))
    monkeypatch.setattr(oc_steer, "agy_queue", lambda *a, **k: None)
    result = asyncio.run(oc_steer.run_manager(args(desk=241), "A retained notice.", "primary", state=directory))
    assert result == 2 and not host.sent
    assert "Nothing sent" in capsys.readouterr().out


def test_tripwire_manager_notice_allows_the_native_queue_wait(monkeypatch):
    import oc_tripwire
    seen = []

    def run(_cfg, argv, **kwargs):
        seen.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout="delivered", stderr="")

    monkeypatch.setattr(oc_tripwire, "run_as_user", run)
    result = oc_tripwire.steer_manager(SimpleNamespace(repo="/proof/companion"), "/proof/message.txt")
    assert result["exit"] == 0
    assert seen[0][1]["timeout"] > oc_steer.CLAUDE_QUEUE_MAX
