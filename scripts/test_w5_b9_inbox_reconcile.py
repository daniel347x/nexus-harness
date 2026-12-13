"""Private synthetic historical and rolling-upgrade cohorts, never a live reconciliation."""
import copy
import json

import pytest

from engine.dk import Docket
from engine.desk import Desk
from engine.room import Room
from engine.seats import queue
from engine.seats.inbox_reconcile import plan_reconcile, apply_reconcile_plan, _digest
from engine.store import Store
from test_w2b_mail_gate_lock_order import mailbox, live, T0, PROGRAM


def historical(w, *, state="delivered", sender="Conductor -184 of [ap:TE5SN4]", verb="writes", bound=True,
                text="A historical question", body=None):
    queue.ensure(w.store)
    fields = {"sender": sender, "text": text, "program": PROGRAM}
    n = (queue.reserve_item_number(w.store) if bound
         else queue.admit(w.store, "inbox", fields, now=T0))
    kwargs = dict(key=f"historical:{n}", kind="steer", sender="manager", recipient="role:inbox",
        program=PROGRAM, body=body if body is not None else f"{sender} {verb}: 📥{n} · {text}",
        authority="manager", sender_actor="manager", sender_class="standing_role", author_kind="agent_steer")
    if bound:
        _, msg, reused = queue.commit_inbox_enqueue(
            w.store, w.mail, n=n, item_fields=fields, mail_kwargs=kwargs, now=T0)
        assert not reused
    else:
        msg = w.mail.send(**kwargs)
    if state != "pending":
        w.mail.settle(msg["id"], attempt_id=None, state=state, why="Historical evidence")
    return n, msg


def current(w, n):
    r = w.store.read("SELECT state, at, mail_id, body FROM seats_items WHERE n=?", (n,))[0]
    body = json.loads(r["body"])
    assert (body["state"], body["at"], body["mail_id"]) == (r["state"], r["at"], r["mail_id"])
    return body


def test_keyed_dispositions_fresh_arrival_preserved_work_and_repeat_no_writes(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        arrived_n, arrived_m = historical(w)
        returned_n, _ = historical(w, state="returned")
        flight_n, _ = historical(w, state="uncertain")
        preserved_n, preserved_m = historical(w, sender="Manager-Session-402", verb="rules, under [ap:9YT8P2]")
        unmatched_n, _ = historical(w, bound=False)
        with queue.edit(w.store, "inbox") as doc:
            doc["items"][str(preserved_n)].update(state="dismissed", at=T0 - 100, decision_id="D-154")
        before_messages = [dict(r) for r in w.store.read("SELECT * FROM msg_messages")]
        with Store.reader(w.path) as reader:
            before = reader.db.total_changes
            plan = plan_reconcile(reader, inspect_range=(1, 5), now=T0 + 10)
            assert reader.db.total_changes == before
        dispositions = {r["n"]: r["disposition"] for r in plan["items"]}
        assert dispositions == {arrived_n: "arrive", returned_n: "undelivered",
                                flight_n: "wait_in_flight", preserved_n: "preserve_already_handled",
                                unmatched_n: "unresolved"}
        applied = apply_reconcile_plan(w.store, plan, actor="manager", now=T0 + 7200)
        assert applied["applied"] == 2, "in-flight, handled and unbound rows are zero-write no-ops"
        assert current(w, arrived_n)["state"] == "new"
        assert current(w, arrived_n)["at"] == T0 + 7200
        assert current(w, arrived_n)["delivered_at"] == T0
        assert not queue.unseen(queue.read(w.store, "inbox"), older_than=1200, now=T0 + 7201)
        assert current(w, returned_n)["state"] == "undelivered"
        assert current(w, flight_n)["state"] == "sending"
        assert current(w, preserved_n)["at"] == T0 - 100
        assert current(w, preserved_n)["decision_id"] == "D-154"
        assert current(w, preserved_n)["mail_id"] == preserved_m["id"]
        assert current(w, unmatched_n)["state"] == "sending"
        assert current(w, unmatched_n)["mail_id"] is None
        assert [dict(r) for r in w.store.read("SELECT * FROM msg_messages")] == before_messages
        before = w.store.db.total_changes
        repeat = apply_reconcile_plan(w.store, plan, actor="manager", now=T0 + 8000)
        assert repeat["applied"] == 0 and w.store.db.total_changes == before
        assert not w.native.calls


def test_existing_durable_key_ignores_text_timestamp_and_program_similarity(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        n, msg = historical(w, body="No inbox label or matching item text.")
        with w.store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET created_at=?,program=? WHERE id=?",
                       (T0 + 100000, "[ap:OTHER1]", msg["id"]))
        plan = plan_reconcile(w.store, now=T0)
        assert plan["items"][0]["disposition"] == "arrive"
        assert plan["items"][0]["expected_mail_id"] == msg["id"]


@pytest.mark.parametrize("fault", ["missing_row", "wrong_recipient"])
def test_unreadable_durable_mail_identity_is_unresolved(tmp_path, monkeypatch, fault):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        n, msg = historical(w)
        if fault == "missing_row":
            with queue.edit(w.store, "inbox") as doc:
                doc["items"][str(n)]["mail_id"] = 9999
        else:
            with w.store.write("msg") as tx:
                tx.execute("UPDATE msg_messages SET recipient='manager' WHERE id=?", (msg["id"],))
        before = current(w, n)
        plan = plan_reconcile(w.store, now=T0)
        assert plan["items"][0]["disposition"] == "unresolved"
        assert apply_reconcile_plan(w.store, plan, actor="manager")["applied"] == 0
        assert current(w, n)["state"] == "sending"
        assert current(w, n) == before


@pytest.mark.parametrize("link_moved", [False, True])
def test_stale_mail_state_item_cas_and_existing_binding_cas(tmp_path, monkeypatch, link_moved):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        flight_n, flight_m = historical(w, state="pending")
        moved_n, _ = historical(w)
        conflict_n, conflict_m = historical(w)
        plan = plan_reconcile(w.store, now=T0)
        w.mail.settle(flight_m["id"], attempt_id=None, state="delivered")
        with queue.edit(w.store, "inbox") as doc:
            doc["items"][str(moved_n)].update(state="held", at=T0 - 5)
            doc["items"][str(conflict_n)]["mail_id"] = None
            if link_moved:
                doc["items"]["999"] = {"n": 999, "state": "done", "at": T0, "mail_id": conflict_m["id"]}
        result = apply_reconcile_plan(w.store, plan, actor="manager", now=T0 + 100)
        rows = {r["n"]: r["result"] for r in result["items"]}
        assert rows[flight_n] == "cas_skipped_stale_mail_state"
        assert rows[moved_n] == "cas_skipped"
        assert rows[conflict_n] == "cas_skipped_mail_id_conflict"
        assert current(w, flight_n)["mail_id"] == flight_m["id"]
        assert current(w, conflict_n)["mail_id"] is None, "apply cannot rebuild a binding removed after planning"
        fresh = plan_reconcile(w.store, now=T0 + 101)
        assert next(r for r in fresh["items"] if r["n"] == flight_n)["disposition"] == "arrive"


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("source", ["finding", "open_dossier", "closed_dossier", "desk_card", "batch", "batch_reply"])
def test_matching_old_window_and_handling_records_never_bind_or_infer_dismissal(
        tmp_path, monkeypatch, source, bound):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        n, msg = historical(w, bound=bound)
        assert msg["created_at"] == T0
        assert msg["body"] == f"Conductor -184 of [ap:TE5SN4] writes: 📥{n} · A historical question"
        Docket.ensure(w.store)
        docket = Docket(w.store, mail=w.mail)
        decision = docket.open(asker="manager", decider="desk", program=PROGRAM, message=msg["id"],
                               key=f"inbox:{n}", refs=[{"kind": "inbox", "ref": f"📥{n}"}], now=T0)
        with queue.edit(w.store, "inbox") as doc:
            doc["items"][str(n)]["decision_id"] = decision["id"]
        if source == "finding":
            with queue.edit(w.store, "inbox") as doc:
                doc["findings"][f"salvage (in-{n})"] = {"n": 9999, "state": "done", "at": T0}
        elif source == "closed_dossier":
            docket.close(decision["id"], closing="moot", by="manager", now=T0 + 1)
        elif source == "desk_card":
            desk = Desk(w.store, mail=w.mail)
            desk.create_run("DK-HISTORY", items=[{"ref": f"📥{n}"}], state="running", now_ms=1000)
            desk.commit_ruling("DK-HISTORY", f"📥{n}",
                {"outcome": "to-dan", "title": "Dan's choice", "question": "Which option?", "ruling": "A card."},
                now_ms=1100)
        elif source == "batch":
            with queue.edit(w.store, "inbox") as doc:
                doc["batches"]["B0001"] = {"state": "sent", "created_at": T0, "items": [n]}
        elif source == "batch_reply":
            with w.store.write("seats") as tx:
                tx.execute("INSERT INTO seats_batch_replies(batch_id,item_id,reply_state,settled_at) "
                           "VALUES ('B0001',?,'noted',?)", (n, T0))
        before = [dict(r) for r in w.store.read("SELECT * FROM dk_decisions")]
        item_before = current(w, n)
        sql = []
        w.store.db.set_trace_callback(sql.append)
        try:
            plan = plan_reconcile(w.store, now=T0)
        finally:
            w.store.db.set_trace_callback(None)
        for table in ("seats_findings", "seats_batches", "seats_batch_replies", "dk_decisions", "desk_rulings"):
            assert not any(table in statement.lower() for statement in sql), sql
        assert plan["items"][0]["disposition"] == ("arrive" if bound else "unresolved")
        assert plan["items"][0]["expected_mail_id"] == (msg["id"] if bound else None)
        assert "salvage_evidence" not in plan["items"][0]
        changes = w.store.db.total_changes
        apply_reconcile_plan(w.store, plan, actor="manager")
        assert [dict(r) for r in w.store.read("SELECT * FROM dk_decisions")] == before
        assert current(w, n)["decision_id"] == decision["id"]
        if bound:
            assert current(w, n)["state"] == "new"
        else:
            assert current(w, n) == item_before
            assert current(w, n)["mail_id"] is None
            assert plan["items"][0]["unresolved_reason"] == "Mail identity not known"
            assert w.store.db.total_changes == changes


def test_pre_step5_plan_is_read_only_and_digest_and_cli_attestation(tmp_path, monkeypatch):
    import oc_room
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        w.store.schema("seats.queue", queue.SCHEMA[:4])
        with w.store.write("seats") as tx:
            tx.execute("INSERT INTO seats_items(role,n,state,at,body) VALUES ('inbox',1,'sending',?,?)",
                       (T0, json.dumps({"n": 1, "state": "sending", "at": T0, "text": "A question"})))
        with Store.reader(w.path) as reader:
            plan = plan_reconcile(reader, now=T0)
            assert plan["schema_step_5_present"] is False
            assert "mail_id" not in {r["name"] for r in reader.read("PRAGMA table_info(seats_items)")}
        altered = copy.deepcopy(plan)
        altered["items"][0]["disposition"] = "arrive"
        with pytest.raises(ValueError, match="plan_sha256"):
            apply_reconcile_plan(w.store, altered, actor="manager")
        args = oc_room.parser().parse_args(["inbox", "reconcile", "--dry-run"])
        assert not oc_room._command_verb(args)
        args = oc_room.parser().parse_args(["inbox", "reconcile", "--apply", "--plan-file", "plan.json"])
        assert oc_room._command_verb(args)
        path = tmp_path / "plan.json"
        path.write_text(json.dumps(plan))
        monkeypatch.setattr(oc_room, "_caller_identity", lambda room: ("ses_worker", "session:ses_worker"))
        room = Room.over(w.store, meta=w.facts)
        with pytest.raises(Exception, match="attested"):
            oc_room._inbox_reconcile(room, {"apply": True, "plan_file": str(path), "by": "dan"})
        assert "mail_id" not in {r["name"] for r in w.store.read("PRAGMA table_info(seats_items)")}
