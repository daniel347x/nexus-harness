"""Focused W5-B.9b real Store/Mail/Seats contracts; only external input and Workflowy capture are inert."""
import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from engine.dk import Docket
from engine.door import Native
from engine.msg import Mail, MailWorker
from engine.room import Room
from engine.seats import queue
from engine.store import FILE_NAME, Store, StoreError, WriteRefused, SEATS_KINDS, SEATS_QUEUE_KINDS
from test_w2b_mail_gate_lock_order import mailbox, live, row, T0, INBOX, PROGRAM, MANAGER


def admit(w, key="inbox:probe", **overrides):
    queue.ensure(w.store)
    w.mail.seats_mirror = queue.on_mail_settled
    fields = dict(sender="A fixture worker", sender_kind="worker", text="The exact question", program=PROGRAM)
    kwargs = dict(key=key, kind="steer", sender="manager", recipient="role:inbox", program=PROGRAM,
                  body="Manager-Session-111 writes: 📥1 · The exact question",
                  authority="manager", sender_actor="manager", sender_class="standing_role",
                  author_kind="agent_steer", when="now")
    kwargs.update(overrides)
    n = queue.reserve_item_number(w.store)
    return queue.commit_inbox_enqueue(w.store, w.mail, n=n, item_fields=fields, mail_kwargs=kwargs, now=w.clock())


def item(w, n):
    stored = dict(w.store.read("SELECT * FROM seats_items WHERE role='inbox' AND n=?", (n,))[0])
    body = json.loads(stored["body"])
    assert (stored["state"], stored["at"], stored["mail_id"]) == (body["state"], body["at"], body["mail_id"])
    return body


def worker(w, runtime="claude"):
    w.seats.hand_over("inbox", to=INBOX if runtime == "claude" else "ses_w5b9_inbox",
                      now=T0 - 20, tell=False)
    return MailWorker(w.store, runtime, mail=w.mail, door=w.native, clock=w.clock)


def test_atomic_admission_reservation_idempotence_and_rollback(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        n, msg, reused = admit(w)
        assert not reused and item(w, n)["state"] == "sending"
        assert item(w, n)["mail_id"] == msg["id"] and not w.native.calls
        with queue.edit(w.store, "inbox") as doc:
            doc["items"][str(n)]["summary"] = "A later edit"
        assert item(w, n)["mail_id"] == msg["id"]
        reserved = queue.reserve_item_number(w.store)
        assert not w.store.read("SELECT n FROM seats_items WHERE n=?", (reserved,))
        old_count = w.store.read("SELECT COUNT(*) FROM msg_messages")[0][0]
        again = queue.commit_inbox_enqueue(w.store, w.mail, n=reserved, item_fields={},
                    mail_kwargs={"key": msg["key"], "recipient": "role:inbox"}, now=T0)
        assert again == (n, msg, True)
        assert w.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == old_count
        with monkeypatch.context() as scoped:
            scoped.setattr(queue, "_upsert_item_row", Mock(side_effect=RuntimeError("between domain writes")))
            with pytest.raises(RuntimeError):
                admit(w, "rollback")
        assert not w.store.read("SELECT id FROM msg_messages WHERE key='rollback'")
        assert w.store.read("SELECT COUNT(*) FROM seats_items")[0][0] == 1
        unrelated = w.mail.send(key="unrelated", kind="notice", sender="engine", recipient="manager",
             body="A different obligation", authority="system", sender_actor="engine", sender_class="system",
             author_kind="system_notice")
        with pytest.raises(StoreError):
            queue.commit_inbox_enqueue(w.store, w.mail, n=reserved, item_fields={},
                                       mail_kwargs={"key": unrelated["key"], "recipient": "role:inbox"})


@pytest.mark.parametrize("path", ["deliver", "look", "retake"])
def test_worker_real_outcomes_arrive_and_late_consumption_never_reopens(tmp_path, monkeypatch, path):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        n, msg, _ = admit(w)
        runtime = "opencode" if path == "retake" else "claude"
        runner = worker(w, runtime)
        attempt = runner.take()
        assert attempt is not None and item(w, n)["state"] == "sending"
        if path != "deliver":
            monkeypatch.setattr(w.native, "send_prepared", lambda *a, **k: Native("uncertain", "Lost reply"))
        runner.deliver(attempt)
        if path != "deliver":
            assert item(w, n)["state"] == "sending"
            if path == "look":
                w.native.receipts[attempt["native_message_id"]] = Native("delivered", "Exact evidence",
                                                                        consumed_state="unknown")
            else:
                monkeypatch.setattr(w.native, "send_prepared", lambda *a, **k: Native(
                    "delivered", "Once per id retake", consumed_state="consumed"))
            runner.look(attempt)
        arrived = item(w, n)
        assert arrived["state"] == "new" and arrived["mail_id"] == msg["id"]
        assert arrived["delivered_to"] == attempt["session"]
        assert arrived["native_message_id"] == attempt["native_message_id"]
        assert arrived["delivery_evidence"]["source"] == "mail_worker"
        with queue.edit(w.store, "inbox") as doc:
            doc["items"][str(n)].update(state="dismissed", at=T0 - 7, settled_at=T0)
        w.native.receipts[attempt["native_message_id"]] = Native("delivered", "Consumed", consumed_state="consumed")
        runner.look(attempt)
        assert (item(w, n)["state"], item(w, n)["at"]) == ("dismissed", T0 - 7)
        assert w.store.read("SELECT COUNT(*) FROM engine_events WHERE kind='seats.item_arrived'")[0][0] == 1


@pytest.mark.parametrize("path", ["resolve_admitted", "resolve_withdrawn", "withdraw", "settle", "step", "dispose",
                                 "take_invalid", "pre_take_invalid", "deliver_invalid", "answered"])
def test_explicit_and_worker_terminal_paths(tmp_path, monkeypatch, path):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        n, msg, _ = admit(w, about="D-1", kind="ask" if path == "answered" else "steer")
        runner = worker(w)
        if path.startswith("resolve"):
            w.mail.settle(msg["id"], attempt_id=None, state="held", extra_modules=("seats",))
            assert item(w, n)["state"] == "sending"
            w.mail.resolve(msg["id"], as_state="admitted" if path.endswith("admitted") else "withdrawn",
                           by="manager", why="Reviewed evidence")
        elif path == "withdraw":
            w.mail.withdraw(msg["id"], by="manager", why="Cancelled")
        elif path == "settle":
            w.mail.settle(msg["id"], attempt_id=None, state="returned", why="No destination",
                          extra_modules=("seats",))
        elif path in ("step", "dispose"):
            from engine.seats.address import Resolved, ResolveStatus
            gone = Resolved("role:inbox", "role", target="inbox", status=ResolveStatus.SEALED, reason="Gone")
            if path == "step":
                monkeypatch.setattr(w.mail, "_resolve_addr", lambda *a, **k: gone)
                w.mail.step()
            else:
                runner._dispose_unlive(msg, gone, T0)
        elif path in ("take_invalid", "pre_take_invalid"):
            # A transaction-taking validity predicate is skipped before custody and rejects inside take's transaction.
            if path == "take_invalid":
                w.mail.instruction_valid = lambda tx, message: False
            else:
                w.mail.instruction_valid = lambda message: False
            assert runner.take() is None
        else:
            attempt = runner.take()
            assert attempt
            if path == "answered":
                w.mail.answer(msg["id"], body="Already answered", sender="manager", authority="manager",
                              sender_actor="manager", sender_class="standing_role", author_kind="agent_steer")
            else:
                w.mail.instruction_valid = lambda tx, message: False
            runner.deliver(attempt)
        actual = item(w, n)
        if path == "resolve_admitted":
            assert actual["state"] == "new" and actual["delivered_to"] is None
            assert actual["delivery_evidence"]["source"] == "mail_resolve"
        else:
            assert actual["state"] == "undelivered"
            assert actual["at"] == T0 and actual["settled_at"] == T0
            assert not queue.open_items(queue.read(w.store, "inbox"))
            with queue.edit(w.store, "inbox") as doc:
                assert queue.prune(doc, T0 + 8 * 86400, store=w.store) == 1
        assert not w.native.calls


def test_mirror_order_rollback_and_seal_stay_separate(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        n, msg, _ = admit(w, key="desk:ingress")
        calls = []
        w.mail.desk_mirror = lambda tx, m, a: calls.append(("desk", set(tx.modules)))
        w.mail.return_mirror = lambda tx, m, a: calls.append(("return", set(tx.modules)))
        actual = queue.on_mail_settled
        w.mail.seats_mirror = lambda tx, m, a: (calls.append(("seats", set(tx.modules))), actual(tx, m, a))
        w.mail.settle(msg["id"], attempt_id=None, state="returned", extra_modules=("seats", "desk", "seats"))
        assert [name for name, _ in calls] == ["desk", "return", "seats"]
        assert all(mods == {"msg", "desk", "seats"} for _, mods in calls)
        n2, msg2, _ = admit(w, "rollback_mirror")
        def fail(tx, m, a):
            actual(tx, m, a)
            raise RuntimeError("after Seats write")
        w.mail.seats_mirror = fail
        with pytest.raises(RuntimeError):
            w.mail.withdraw(msg2["id"], by="manager", why="Rollback")
        assert row(w.store, msg2["id"])["state"] == item(w, n2)["state"].replace("sending", "pending")
        assert item(w, n2)["state"] == "sending"
        w.mail.seats_mirror = actual
        calls.clear()
        outgoing = w.mail.send(key="seal-outgoing", kind="steer", sender="manager",
            recipient=f"program:{PROGRAM}", program=PROGRAM, body="A seal reply", authority="manager",
            sender_actor="manager", sender_class="standing_role", author_kind="agent_steer")
        w.mail.return_for_seal(PROGRAM, by="manager")
        assert row(w.store, outgoing["id"])["state"] == "returned"
        assert item(w, n2)["state"] == "sending", "seal never selects role:inbox"
        assert [name for name, _ in calls] == ["desk", "return"]


def test_schema_presence_pre_step5_and_caller_owned_transaction(tmp_path, monkeypatch):
    with Store.open(tmp_path / FILE_NAME) as store:
        Mail.ensure(store)
        mail = Mail(store, seats_mirror=queue.on_mail_settled, clock=lambda: T0)
        msg = mail.send(key="isolated", kind="steer", sender="manager", recipient="role:inbox",
            body="A message", authority="manager", sender_actor="manager", sender_class="standing_role",
            author_kind="agent_steer")
        mail.withdraw(msg["id"], by="manager", why="Isolated store")
        store.schema("seats.queue", queue.SCHEMA[:4])
        with store.write("seats") as tx:
            assert queue.on_mail_settled(tx, {"id": msg["id"], "recipient": "manager", "state": "delivered"}) is None
            with pytest.raises(StoreError, match="Step 5"):
                queue.on_mail_settled(tx, {"id": msg["id"], "recipient": "role:inbox", "state": "delivered"})
    with mailbox(tmp_path / "bound", monkeypatch) as w:
        live(w)
        n, msg, _ = admit(w)
        with pytest.raises(WriteRefused), w.store.write(("msg", "desk")) as tx:
            w.mail.withdraw(msg["id"], by="manager", why="Missing Seats", tx=tx)
        assert item(w, n)["state"] == "sending"


def test_inbox_terminal_verbs_decision_identity_and_journal(tmp_path, monkeypatch):
    import oc_inbox_agent as inbox
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        monkeypatch.setattr(inbox, "seats", lambda: w.seats)
        n, msg, _ = admit(w)
        source = item(w, n)
        source["reply"] = "manager"
        did = inbox._ensure_decision_for_item(source, decider="desk", now=T0)
        assert inbox._ensure_decision_for_item(source, decider="desk", now=T0) == did
        decision = dict(w.store.read("SELECT * FROM dk_decisions WHERE id=?", (did,))[0])
        assert decision["message"] == msg["id"] and decision["key"] == f"inbox:{n}"
        w.mail.withdraw(msg["id"], by="manager", why="Not delivered")
        source = item(w, n)
        with pytest.raises(ValueError, match="undelivered"):
            inbox._item({"items": {str(n): source}}, n)
        assert inbox._item({"items": {str(n): source}}, n, allow_undelivered=True) == source
        assert w.store.read("SELECT state FROM dk_decisions WHERE id=?", (did,))[0][0] == "open"
        assert "undelivered" in inbox.render_journal(
            {"event": "seats.item_undelivered", "at": T0, "n": n, "mail_id": msg["id"], "reason": "No delivery"})
        assert inbox.render_journal({"event": "seats.item_admitted", "at": T0}) is None
        assert SEATS_KINDS == ("tenure.changed", "fork.reported")
        assert len(SEATS_QUEUE_KINDS) == 4


def test_steer_single_seam_record_lock_preflight_and_key_retry(tmp_path, monkeypatch):
    import oc_steer
    import oc_inbox_agent as inbox
    from test_w2b_steer_ask_dr015 import cli_world
    with cli_world(tmp_path, monkeypatch) as w:
        monkeypatch.setattr(inbox, "seats", lambda: w.seats)
        captured = []
        async def capture(*a, **k):
            assert not w.store.db.in_transaction
            captured.append(a[2])
            return ({"role": "steer_record", "parent_uuid": "parent", "node_uuid": "node"},)
        monkeypatch.setattr(oc_steer, "_capture_steer", capture)
        args = oc_steer.build_parser().parse_args(["--manager", "--asks", "--record", "--file", "-"])
        args.mail_key = "steady-key"
        dispatch = []
        args.on_dispatch = dispatch.append
        duty = {"inbox": {"session": INBOX, "title": "Inbox fixture", "status": "covering", "page": "[ap:HOME99]"},
                "how": "a local fixture"}
        async def run():
            return await oc_steer.run_inbox(args, "The exact question", {}, duty, who=w.identity,
                allocator=False, sender="110", note=None,
                delivery=(["question"], SimpleNamespace(cls="batch", why="A question")))
        assert asyncio.run(run()) == 0
        saved = w.store.read("SELECT n, mail_id FROM seats_items")[0]
        assert len(captured) == 1 and f"📥{saved['n']} · The exact question" in captured[0]
        assert json.loads(w.store.read("SELECT body FROM seats_items")[0][0])["state"] == "sending"
        assert dispatch[0]["mail_id"] == saved["mail_id"] and dispatch[0]["inbox_item"] == saved["n"]
        assert w.store.read("SELECT COUNT(*) FROM msg_records")[0][0] == 1
        counter = w.store.read("SELECT value FROM seats_counters WHERE name='item'")[0][0]
        assert asyncio.run(run()) == 0
        assert len(captured) == 1 and w.store.read("SELECT COUNT(*) FROM dk_decisions")[0][0] == 1
        assert w.store.read("SELECT value FROM seats_counters WHERE name='item'")[0][0] == counter
        with w.store.write("msg") as tx:
            tx.execute("UPDATE msg_counters SET value=0, text_value='pre_cutover' WHERE key='cutover_state'")
        args.mail_key = "unlive"
        assert asyncio.run(run()) == 75
        assert len(captured) == 1 and w.store.read("SELECT COUNT(*) FROM seats_items")[0][0] == 1


def test_six_composition_seams_and_guard2_are_present():
    import test_engine_guards as guards
    root = Path(__file__).parent
    targets = [("engine/keeper.py", "__init__"), ("oc_mail_worker.py", "_main"),
               ("engine/msg/worker.py", "__init__"), ("oc_room.py", "_mailbox"),
               ("oc_steer.py", "_mail_open"), ("oc_inbox_agent.py", "seats")]
    for file, name in targets:
        tree = ast.parse((root / file).read_text())
        owners = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name]
        assert any(any(isinstance(call, ast.Call) and any(k.arg == "seats_mirror" for k in call.keywords)
                       for call in ast.walk(owner)) for owner in owners), file
    assert guards.foreign_writes(guards.ENGINE) == []
    assert guards.seats_imports_meta_or_switchboard(guards.ENGINE) == []


def test_deliver_wait_cleared_mirrors_ingress_in_the_same_transaction(tmp_path, monkeypatch):
    from engine.prog import ProgRecords
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        ProgRecords.ensure(w.store)
        records = ProgRecords(w.store, mail=w.mail, clock=w.clock)
        records.mark_migrated(at=T0)
        wait, _ = records.set_scheduled_wait(PROGRAM, until=T0, reason="A real scheduled wait", by="manager",
                                             wait_id="inbox-wait", now=T0)
        n, msg, _ = admit(w, "inbox-wait-carrier", kind="wake", about=f"wait:{wait.id}")
        runner = worker(w)
        attempt = runner.take()
        assert attempt is not None and attempt["message"] == msg["id"]
        records.clear_scheduled_wait(PROGRAM, by="manager", now=T0)
        outcome = runner.deliver(attempt)
        assert outcome["reason"] == "wait_cleared"
        assert item(w, n)["state"] == "undelivered" and not w.native.calls


@pytest.mark.parametrize("owner", ["close", "close_for_seal", "record_fate"])
def test_ruling_about_reference_never_withdraws_a_users_inbox_steer(tmp_path, owner):
    from test_w5_b6_settlement import _World, PROGRAM as PROG
    world = _World(tmp_path)
    try:
        did = world.decision()
        rid = world.ruling("DR-INBOX-REFERENCE", decision=did)
        message = world.message(about=rid, sender="manager", kind="notice", key="user-inbox-reference",
                                recipient="role:inbox", program=PROG)
        if owner == "close":
            world.docket.close(did, closing="moot", by="dan")
        elif owner == "close_for_seal":
            world.docket.close_for_seal(PROG, by="engine")
        else:
            world.desk.record_fate(rid, "overrule", actor_kind="dan")
        assert row(world.store, message["id"])["state"] == "pending"
    finally:
        world.close()


def test_local_arrived_never_reopens_and_show_can_inspect_undelivered(tmp_path, monkeypatch):
    import oc_inbox_agent as inbox
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        monkeypatch.setattr(inbox, "seats", lambda: w.seats)
        n, msg, _ = admit(w)
        w.mail.withdraw(msg["id"], by="manager", why="Cancelled")
        before = item(w, n)
        inbox.arrived(n, now=T0 + 100)
        assert item(w, n) == before
        assert inbox.show(n)["state"] == "undelivered"


def test_room_key_read_is_read_only_and_mutually_exclusive(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        _, msg, _ = admit(w)
        with Store.reader(w.path) as reader:
            room = Room.over(reader, meta=w.facts, seats=w.seats, clock=w.clock)
            before = reader.db.total_changes
            assert room.mail_get(key=msg["key"])["data"]["id"] == msg["id"]
            assert room.mail_get(msg["id"], key=msg["key"])["error"]
            assert room.mail_get(key="missing")["error"]["code"] == "not_found"
            assert reader.db.total_changes == before


def test_additive_schema_and_watch_tuple_caller_remain_compatible(tmp_path):
    from engine.seats import watch
    with Store.open(tmp_path / FILE_NAME) as store:
        queue.ensure(store)
        schema = dict(store.read("SELECT * FROM engine_schema WHERE name='seats.queue'")[0])
        assert schema["version"] == 5 and schema["min_writer_version"] == schema["min_reader_version"] == 0
        indexes = {r["name"] for r in store.read("PRAGMA index_list(seats_items)")}
        assert "seats_items_mail" in indexes
        raised = {"key": ["ses_fixture", None, "a census reason"], "subject_kind": "session",
                  "subject_ref": "ses_fixture", "reason": "a census reason", "raised_at": T0}
        n = watch.raise_item(store, raised, source="census")
        assert watch.raise_item(store, raised, source="census") == n
        assert store.read("SELECT mail_id FROM seats_items WHERE n=?", (n,))[0][0] is None


@pytest.mark.parametrize("recipient", ["manager", "role:primary", f"session:{MANAGER}", f"program:{PROGRAM}", None, "missing"])
def test_chain1_direct_admission_rejects_missing_or_wrong_role_recipient_before_any_write(
        tmp_path, monkeypatch, recipient):
    with Store.open(tmp_path / FILE_NAME) as store:
        Mail.ensure(store)
        queue.ensure(store)
        mail = Mail(store)
        write = Mock(side_effect=AssertionError("invalid admission must not open a write transaction"))
        send = Mock(side_effect=AssertionError("invalid admission must not call Mail.send"))
        monkeypatch.setattr(store, "write", write)
        monkeypatch.setattr(mail, "send", send)
        kwargs = {"key": "wrong-recipient"}
        if recipient != "missing":
            kwargs["recipient"] = recipient
        with pytest.raises(StoreError, match="recipient"):
            queue.commit_inbox_enqueue(store, mail, n=1, item_fields={}, mail_kwargs=kwargs)
        write.assert_not_called()
        send.assert_not_called()
        for table in ("msg_messages", "seats_items", "engine_events"):
            assert store.read(f"SELECT COUNT(*) FROM {table}")[0][0] == 0


@pytest.mark.parametrize("settled", ["delivered", "withdrawn", "returned"])
def test_chain1_resend_manager_prior_via_inbox_refuses_before_reservation_capture_or_write(
        tmp_path, monkeypatch, capsys, settled):
    import oc_steer
    from test_w2b_steer_ask_dr015 import cli_world
    with cli_world(tmp_path, monkeypatch) as w:
        queue.ensure(w.store)
        prior = w.mail.send(key="manager-prior", kind="steer", sender="manager", recipient="manager",
            body="A prior Manager message", authority="manager", sender_actor="manager",
            sender_class="standing_role", author_kind="agent_steer")
        w.mail.settle(prior["id"], attempt_id=None, state=settled)
        before = {table: [tuple(r) for r in w.store.read(f"SELECT * FROM {table}")]
                  for table in ("seats_counters", "seats_items", "msg_messages", "engine_events")}
        captured = []
        async def capture(*args, **kwargs):
            captured.append(args)
            return ()
        monkeypatch.setattr(oc_steer, "_capture_steer", capture)
        writes = Mock(side_effect=AssertionError("cross-recipient resend must not open a write transaction"))
        monkeypatch.setattr(Store, "write", writes)
        args = oc_steer.build_parser().parse_args(
            ["--manager", "--asks", "--record", "--resend", f"M-{prior['id']}", "--file", "-"])
        duty = {"inbox": {"session": INBOX, "title": "Inbox fixture", "status": "covering", "page": "[ap:HOME99]"},
                "how": "a local fixture"}
        assert asyncio.run(oc_steer.run_inbox(args, "Retry through the covering inbox", {}, duty,
            who=w.identity, allocator=False, sender="110", note=None)) == 2
        error = capsys.readouterr().err
        assert "'manager'" in error and "'role:inbox'" in error
        assert captured == []
        writes.assert_not_called()
        for table, old in before.items():
            assert [tuple(r) for r in w.store.read(f"SELECT * FROM {table}")] == old


@pytest.mark.parametrize("settled", ["delivered", "withdrawn", "returned"])
def test_chain1_resend_inbox_prior_via_primary_refuses_without_untagged_mail_capture_or_write(
        tmp_path, monkeypatch, capsys, settled):
    import oc_steer
    from test_w2b_steer_ask_dr015 import cli_world
    with cli_world(tmp_path, monkeypatch) as w:
        n, prior, _ = admit(w)
        w.mail.settle(prior["id"], attempt_id=None, state=settled, extra_modules=("seats",))
        before = {table: [tuple(r) for r in w.store.read(f"SELECT * FROM {table}")]
                  for table in ("seats_counters", "seats_items", "msg_messages", "engine_events")}
        captured = []
        async def capture(*args, **kwargs):
            captured.append(args)
            return ()
        monkeypatch.setattr(oc_steer, "_capture_steer", capture)
        writes = Mock(side_effect=AssertionError("cross-recipient resend must not open a write transaction"))
        monkeypatch.setattr(Store, "write", writes)
        args = oc_steer.build_parser().parse_args(
            ["--manager", "primary", "--asks", "--record", "--resend", prior["key"], "--file", "-"])
        assert asyncio.run(oc_steer._enqueue_mail(
            args, recipient="role:primary", text="An untagged retry", who=w.identity)) == 2
        error = capsys.readouterr().err
        assert "'role:inbox'" in error and "'role:primary'" in error
        assert captured == []
        writes.assert_not_called()
        for table, old in before.items():
            assert [tuple(r) for r in w.store.read(f"SELECT * FROM {table}")] == old


@pytest.mark.parametrize("prior_state", ["delivered", "withdrawn", "returned", "pending", "delivering", "uncertain", "held"])
def test_chain1_same_inbox_recipient_resend_preserves_repeat_reuse_and_resolve(
        tmp_path, monkeypatch, prior_state):
    import oc_steer
    from test_w2b_steer_ask_dr015 import cli_world
    with cli_world(tmp_path, monkeypatch) as w:
        n, prior, _ = admit(w)
        if prior_state == "delivering":
            with w.store.write("msg") as tx:
                tx.execute("UPDATE msg_messages SET state='delivering' WHERE id=?", (prior["id"],))
        elif prior_state != "pending":
            w.mail.settle(prior["id"], attempt_id=None, state=prior_state, extra_modules=("seats",))
        captured = []
        async def capture(*args, **kwargs):
            assert not w.store.db.in_transaction
            captured.append(args[2])
            return ({"role": "steer_record", "parent_uuid": "parent", "node_uuid": "repeat-node"},)
        monkeypatch.setattr(oc_steer, "_capture_steer", capture)
        before_counter = w.store.read("SELECT value FROM seats_counters WHERE role='inbox' AND name='item'")[0][0]
        args = oc_steer.build_parser().parse_args(
            ["--manager", "--asks", "--record", "--resend", f"M-{prior['id']}", "--file", "-"])
        duty = {"inbox": {"session": INBOX, "title": "Inbox fixture", "status": "covering", "page": "[ap:HOME99]"},
                "how": "a local fixture"}
        assert asyncio.run(oc_steer.run_inbox(args, "A same-recipient retry", {}, duty,
            who=w.identity, allocator=False, sender="110", note=None)) == 0
        fresh = prior_state in ("delivered", "withdrawn", "returned")
        assert w.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == (2 if fresh else 1)
        assert w.store.read("SELECT COUNT(*) FROM seats_items")[0][0] == (2 if fresh else 1)
        assert w.store.read("SELECT value FROM seats_counters WHERE role='inbox' AND name='item'")[0][0] == \
            before_counter + int(fresh)
        assert len(captured) == int(fresh)
        if fresh:
            latest = dict(w.store.read("SELECT * FROM msg_messages ORDER BY id DESC LIMIT 1")[0])
            entry = item(w, n + 1)
            assert latest["recipient"] == "role:inbox" and latest["repeats"] == prior["id"]
            assert entry["mail_id"] == latest["id"] and entry["state"] == "sending"
            assert f"📥{n + 1} · A same-recipient retry" in latest["body"] == captured[0]
        else:
            expected = "delivering" if prior_state == "delivering" else "pending"
            assert row(w.store, prior["id"])["state"] == expected
            assert item(w, n)["mail_id"] == prior["id"]
