"""Private synthetic historical and rolling-upgrade cohorts, never a live reconciliation."""
import copy
import json

import pytest

from engine.dk import Docket
from engine.desk import Desk
from engine.room import Room
from engine.seats import queue
from engine.seats.inbox_reconcile import plan_reconcile, apply_reconcile_plan, _digest
from engine.store import FILE_NAME, Store
from test_w2b_mail_gate_lock_order import mailbox, live, T0, PROGRAM


def historical(w, *, state="delivered", sender="Conductor -184 of [ap:TE5SN4]", verb="writes", bound=False,
               text="A historical question", body=None):
    queue.ensure(w.store)
    n = queue.admit(w.store, "inbox", {"sender": sender, "text": text, "program": PROGRAM}, now=T0)
    msg = w.mail.send(key=f"historical:{n}", kind="steer", sender="manager", recipient="role:inbox",
        program=PROGRAM, body=body if body is not None else f"{sender} {verb}: 📥{n} · {text}",
        authority="manager", sender_actor="manager", sender_class="standing_role", author_kind="agent_steer")
    if state != "pending":
        w.mail.settle(msg["id"], attempt_id=None, state=state, why="Historical evidence")
    if bound:
        with queue.edit(w.store, "inbox") as doc:
            doc["items"][str(n)]["mail_id"] = msg["id"]
    return n, msg


def current(w, n):
    r = w.store.read("SELECT state, at, mail_id, body FROM seats_items WHERE n=?", (n,))[0]
    body = json.loads(r["body"])
    assert (body["state"], body["at"], body["mail_id"]) == (r["state"], r["at"], r["mail_id"])
    return body


def test_all_six_dispositions_direct_salvage_fresh_arrival_and_repeat_no_writes(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        arrived_n, arrived_m = historical(w)
        salvage_n, _ = historical(w, sender="worker on [ap:ABC123]")
        returned_n, _ = historical(w, state="returned")
        flight_n, _ = historical(w, state="uncertain", bound=True)
        preserved_n, preserved_m = historical(w, sender="Manager-Session-402", verb="rules, under [ap:9YT8P2]")
        unmatched_n, _ = historical(w, body="A quote later:\nConductor writes: 📥6 · A historical question")
        with queue.edit(w.store, "inbox") as doc:
            doc["findings"][f"salvage (in-{salvage_n})"] = {"n": 9999, "state": "reported", "at": T0}
            doc["items"][str(preserved_n)].update(state="dismissed", at=T0 - 100, decision_id="D-154")
        before_messages = [dict(r) for r in w.store.read("SELECT * FROM msg_messages")]
        with Store.reader(w.path) as reader:
            before = reader.db.total_changes
            plan = plan_reconcile(reader, inspect_range=(1, 6), now=T0 + 10)
            assert reader.db.total_changes == before
        dispositions = {r["n"]: r["disposition"] for r in plan["items"]}
        assert dispositions == {arrived_n: "arrive", salvage_n: "dismiss_salvaged", returned_n: "undelivered",
                                flight_n: "wait_in_flight", preserved_n: "preserve_already_handled",
                                unmatched_n: "unresolved"}
        applied = apply_reconcile_plan(w.store, plan, actor="manager", now=T0 + 7200)
        assert applied["applied"] == 4, "the already linked in-flight row is a zero-write no-op"
        assert current(w, arrived_n)["state"] == "new"
        assert current(w, arrived_n)["at"] == T0 + 7200
        assert current(w, arrived_n)["delivered_at"] == T0
        assert not queue.unseen(queue.read(w.store, "inbox"), older_than=1200, now=T0 + 7201)
        assert current(w, salvage_n)["state"] == "dismissed"
        assert current(w, salvage_n)["salvage_evidence"][0]["source"] == "finding"
        assert current(w, returned_n)["state"] == "undelivered"
        assert current(w, flight_n)["state"] == "sending"
        assert current(w, preserved_n)["at"] == T0 - 100
        assert current(w, preserved_n)["decision_id"] == "D-154"
        assert current(w, preserved_n)["mail_id"] == preserved_m["id"]
        assert current(w, unmatched_n)["state"] == "sending"
        assert [dict(r) for r in w.store.read("SELECT * FROM msg_messages")] == before_messages
        before = w.store.db.total_changes
        repeat = apply_reconcile_plan(w.store, plan, actor="manager", now=T0 + 8000)
        assert repeat["applied"] == 0 and w.store.db.total_changes == before
        assert not w.native.calls


@pytest.mark.parametrize("label,verb", [
    ("Conductor -184 of [ap:TE5SN4]", "writes"), ("worker on [ap:ABC123]", "writes"),
    ("Manager-Session-402", "rules, under [ap:9YT8P2]"), ("Dan", "rules")])
def test_exact_line_one_grammar_handles_ap_colons(tmp_path, monkeypatch, label, verb):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        n, msg = historical(w, sender=label, verb=verb)
        plan = plan_reconcile(w.store, now=T0)
        assert plan["items"][0]["disposition"] == "arrive"
        assert plan["items"][0]["expected_mail_id"] == msg["id"]


@pytest.mark.parametrize("fault", ["duplicate", "time", "program", "text", "quoted", "ambiguous_finding"])
def test_unknown_ambiguous_or_conflicting_evidence_is_unresolved(tmp_path, monkeypatch, fault):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        n, msg = historical(w)
        if fault == "duplicate":
            fields = dict(msg)
            for k in ("key", "id"):
                fields.pop(k)
            w.mail.send(key="second", kind="steer", sender="manager", recipient="role:inbox",
                program=PROGRAM, body=msg["body"], authority="manager", sender_actor="manager",
                sender_class="standing_role", author_kind="agent_steer")
        elif fault in ("time", "program", "text", "quoted"):
            with w.store.write("msg") as tx:
                if fault == "time":
                    tx.execute("UPDATE msg_messages SET created_at=? WHERE id=?", (T0 + 121, msg["id"]))
                elif fault == "program":
                    tx.execute("UPDATE msg_messages SET program='[ap:OTHER1]' WHERE id=?", (msg["id"],))
                else:
                    text = ("A different text" if fault == "text" else
                            f"Worker writes: 📥9999 · Quoted worker writes: 📥{n} · A historical question")
                    tx.execute("UPDATE msg_messages SET body=? WHERE id=?", (text, msg["id"]))
        else:
            with queue.edit(w.store, "inbox") as doc:
                doc["findings"][f"mentions (in-{n})"] = {"at": T0}
        plan = plan_reconcile(w.store, now=T0)
        assert plan["items"][0]["disposition"] == "unresolved"
        assert apply_reconcile_plan(w.store, plan, actor="manager")["applied"] == 0
        assert current(w, n)["state"] == "sending"


def test_stale_mail_state_item_cas_and_unique_link_collision(tmp_path, monkeypatch):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        flight_n, flight_m = historical(w, state="pending")
        moved_n, _ = historical(w)
        conflict_n, conflict_m = historical(w)
        plan = plan_reconcile(w.store, now=T0)
        w.mail.settle(flight_m["id"], attempt_id=None, state="delivered")
        with queue.edit(w.store, "inbox") as doc:
            doc["items"][str(moved_n)].update(state="held", at=T0 - 5)
            doc["items"]["999"] = {"n": 999, "state": "done", "at": T0, "mail_id": conflict_m["id"]}
        result = apply_reconcile_plan(w.store, plan, actor="manager", now=T0 + 100)
        rows = {r["n"]: r["result"] for r in result["items"]}
        assert rows[flight_n] == "cas_skipped_stale_mail_state"
        assert rows[moved_n] == "cas_skipped"
        assert rows[conflict_n] == "cas_skipped_mail_id_conflict"
        assert current(w, flight_n)["mail_id"] is None
        fresh = plan_reconcile(w.store, now=T0 + 101)
        assert next(r for r in fresh["items"] if r["n"] == flight_n)["disposition"] == "arrive"


@pytest.mark.parametrize("source", ["open_dossier", "closed_dossier", "desk_card", "batch", "batch_reply"])
def test_dossier_and_salvage_predicates_preserve_decision_identity(tmp_path, monkeypatch, source):
    with mailbox(tmp_path, monkeypatch) as w:
        live(w)
        n, msg = historical(w)
        Docket.ensure(w.store)
        docket = Docket(w.store, mail=w.mail)
        decision = docket.open(asker="manager", decider="desk", program=PROGRAM, message=msg["id"],
                               key=f"inbox:{n}", refs=[{"kind": "inbox", "ref": f"📥{n}"}], now=T0)
        with queue.edit(w.store, "inbox") as doc:
            doc["items"][str(n)]["decision_id"] = decision["id"]
        if source == "closed_dossier":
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
        plan = plan_reconcile(w.store, now=T0)
        assert plan["items"][0]["disposition"] == ("arrive" if source == "open_dossier" else "dismiss_salvaged")
        apply_reconcile_plan(w.store, plan, actor="manager")
        assert [dict(r) for r in w.store.read("SELECT * FROM dk_decisions")] == before
        assert current(w, n)["decision_id"] == decision["id"]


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
