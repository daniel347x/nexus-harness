"""D-1 foundation acceptance. All files are private ext4 fixtures opened through Store, never a live store.

The world is the current Desk / Mail / Docket contract: Desk stores its rulings in the shared engine store and its
deliveries in Mail, the retired ``desk_deliveries`` table is dropped as on a post-cutover live store, and Docket owns
decision facts. No native transport is involved.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from engine.store import OnceCancelled, OnceRefused, ReadSnapshot, Store, StoreError, WriteRefused
from engine.desk import (Desk, OfferWithdrawn, CutoverNotLive, PROTOCOL_VERSION, ensure,
                         canonical_l5_payload_sha256, seq_chain_hash, message_key,
                         delivery_valid, mirror_mail)
from engine.desk.store import OPEN_CARDS_SQL, SETTLED_SQL, BY_ID_SQL, RUN_SQL, CHANGES_SQL, ELIGIBLE_SQL
from engine.dk import Docket
from engine.msg import Mail
from engine.msg.store import adapt_desk_valid
from engine.seats import Seats
from engine.seats import queue

NOW = 1_796_211_000_000
DAY_MS = 86_400_000
RUN = "DK-20261202-111830"
SESSION = "cc-aaaaaaaa-0000-0000-0000-000000000001"
SCRIPTS = Path(__file__).resolve().parent


def wire(desk):
    """Admit the current Mail and Docket schemas, make Mail live, and retire the table Mail replaced.

    A live store after the W2-C cutover carries no ``desk_deliveries`` table; dropping it here keeps the fixture on
    that same contract, so any Desk path that still wrote a retired delivery row would fail loudly instead of passing
    against a table production no longer owns.
    """
    store = desk.store
    Mail.ensure(store)
    Docket.ensure(store)
    queue.ensure(store)
    store.drop_retired_tables(["desk_deliveries"])
    clock = lambda: NOW / 1000
    mail = Mail(store, clock=clock, desk_mirror=mirror_mail)
    mail.desk_valid = adapt_desk_valid(store, delivery_valid)
    docket = Docket(store, mail=mail, desk=desk, clock=clock)
    mail.instruction_valid = docket.instruction_valid
    desk.mail = mail
    desk.docket = docket
    with store.write("msg") as tx:
        tx.execute("UPDATE msg_counters SET value=1,text_value='live' WHERE key='cutover_state'")
    return desk


@pytest.fixture
def desk():
    with Desk(Store.memory()) as value:
        yield wire(value)


@pytest.fixture
def file_desk(tmp_path):
    with Desk.open(tmp_path / "desk-test.sqlite3") as value:
        yield wire(value)


@pytest.fixture
def ruling_payload():
    """The full legacy shape, reusable by Range 2 without any live index, Git repository or native transport."""
    from memory import desk_records
    draft = {"item": "B0001.1", "outcome": "settled", "title": "One authority", "question": "Use one schema?",
             "waiting": {"what": "database", "critical": True},
             "gate1": {"hard_to_reverse": False, "surprising_without_context": False, "real_tradeoff": False,
                       "why": "An additive foundation."},
             "undoable": True, "ruling": "Use one schema.", "recommend": None, "show_dan": False,
             "notes": [{"n": 1, "basis": "fact", "load_bearing": True, "q": "One schema?", "a": "Yes.",
                        "pointer": "[ap:TE5SN4]", "checked_at": desk_records.iso(NOW)}],
             "see_also": ["[ap:TE5SN4]"], "custom_field": {"preserved": True}}
    evaluation = SimpleNamespace(bar=[1, 2], bar_met=True, notes=draft["notes"],
                                rests_on=[{"ref": "wf:test", "level": 2, "effective_level": 2,
                                           "current": True, "verified": True}], grill_mode="auto")
    return desk_records.build_ruling(draft, evaluation,
        {"ref": "B0001.1", "program": "[ap:TE5SN4]", "sender": "Conductor", "inbox_n": 1, "at": NOW},
        ruling_id="ignored", desk="Desk-001", run=RUN, session=SESSION, now=NOW,
        to="program:[ap:TE5SN4]", label="Desk-001")


def seed_run(desk, *, run_id=RUN, items=("B0001.1",), **kwargs):
    return desk.create_run(run_id, "Desk-001", "B0001",
        [{"ref": ref, "program": "[ap:TE5SN4]", "sender": "Conductor", "inbox_n": i, "at": NOW}
         for i, ref in enumerate(items, 1)], desk_session=SESSION, now_ms=NOW, **kwargs)


def issue(desk, payload, *, item_ref="B0001.1", run_id=RUN, standing=False, now_ms=NOW, **changes):
    p = {**payload, **changes}
    target = "role:allocator" if standing else "program:[ap:TE5SN4]"
    return desk.commit_ruling(run_id, item_ref, p,
        delivery={"target_address": target, "voice_label": "Desk-001", "message_text": "The Desk's ruling."},
        now_ms=now_ms)


def raw_ruling(desk, rid):
    return dict(desk.store.read("SELECT * FROM desk_rulings WHERE ruling_id=?", (rid,))[0])


def raw_message(desk, key):
    """One Mail row by its full key (a delivery key gets the one ``desk:`` prefix)."""
    return dict(desk.store.read("SELECT * FROM msg_messages WHERE key=?", (message_key(key),))[0])


@pytest.fixture
def snapshot_store():
    with Store.memory() as store:
        store.schema("desk", [("CREATE TABLE desk_probe(k INTEGER PRIMARY KEY, v TEXT)",)])
        yield store


def test_snapshot_nesting_and_write_truth_table(snapshot_store, tmp_path):
    store = snapshot_store
    with store.write("desk") as tx:
        tx.execute("INSERT INTO desk_probe VALUES (1, 'before')")
        with store.read_snapshot() as snap:
            assert snap.read("SELECT v FROM desk_probe")[0][0] == "before"
            with store.read_snapshot() as inner:
                assert inner is snap
            assert not snap._closed
            for sql in ("UPDATE desk_probe SET v='bad'", "CREATE TABLE desk_bad(v)",
                        "PRAGMA user_version=4", "BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT x"):
                with pytest.raises(WriteRefused):
                    snap.read(sql)
            for action in (lambda: store.write("desk"), lambda: store.once("bad"), lambda: store._own()):
                with pytest.raises(StoreError, match="read_snapshot"):
                    with action():
                        pass
            with pytest.raises(StoreError, match="read_snapshot"):
                store.backup(tmp_path / "backup.sqlite3")
            assert store.schema("desk", [("unused",)]) == 1
            with pytest.raises(StoreError, match="read_snapshot"):
                store.schema("desk.new", ["CREATE TABLE desk_new(v)"])
        with pytest.raises(StoreError, match="ended"):
            snap.read("SELECT 1")
        tx.execute("UPDATE desk_probe SET v='after'")
        with pytest.raises(LookupError):
            with store.read_snapshot():
                raise LookupError("inner failure")
        assert store.db.in_transaction
        tx.execute("UPDATE desk_probe SET v='committed'")
    with store.read_snapshot() as snap:
        with store.read_snapshot() as inner:
            assert inner is snap
        assert snap.read("SELECT v FROM desk_probe")[0][0] == "committed"
    with pytest.raises(LookupError):
        with store.read_snapshot():
            raise LookupError("outer failure")
    assert not store.db.in_transaction and store._read_tx is None


def test_snapshot_reader_and_concurrent_wal_generation(tmp_path):
    path = tmp_path / "desk-test.sqlite3"
    with Store.open(path) as first:
        first.schema("desk", [("CREATE TABLE desk_parent(v)", "CREATE TABLE desk_child(v)")])
        with first.write("desk") as tx:
            tx.execute("INSERT INTO desk_parent VALUES ('old')")
            tx.execute("INSERT INTO desk_child VALUES ('old')")
        with Store.reader(path) as reader, Store.open(path) as writer:
            with reader.read_snapshot() as snap:
                assert snap.read("SELECT v FROM desk_parent")[0][0] == "old"
                with writer.write("desk") as tx:
                    tx.execute("UPDATE desk_parent SET v='new'")
                    tx.execute("UPDATE desk_child SET v='new'")
                assert snap.read("SELECT v FROM desk_child")[0][0] == "old"
                with pytest.raises(WriteRefused):
                    snap.read("DELETE FROM desk_child")
            assert reader.read("SELECT v FROM desk_child")[0][0] == "new"


@pytest.mark.parametrize("guard", [lambda snap: False, lambda snap: 0, lambda snap: None])
def test_intent_falsy_guard_rolls_back(snapshot_store, guard):
    store = snapshot_store
    with store.once("intent") as act:
        with pytest.raises(OnceCancelled):
            act.intend({"hello": "world"}, owner_module="desk", intent_kind="test",
                       target_key="intent", guard=guard)
        assert act.intent is None
    assert store.read("SELECT * FROM engine_once") == []
    assert not store.db.in_transaction


def test_intent_guard_is_read_only_and_inside_writer_lock(snapshot_store):
    store = snapshot_store
    kept = []
    with store.once("intent") as act:
        with pytest.raises(WriteRefused):
            act.intend({}, owner_module="desk", intent_kind="test", target_key="intent",
                       guard=lambda snap: snap.read("INSERT INTO desk_probe VALUES (1, 'bad')"))
        assert act.intent is None and store.read("SELECT * FROM engine_once") == []

        def guard(snap):
            kept.append(snap)
            assert store.db.in_transaction
            assert snap.read("SELECT COUNT(*) FROM engine_once")[0][0] == 0
            with pytest.raises(StoreError):
                with store.write("desk"):
                    pass
            return True

        assert act.intend({"hello": "world"}, owner_module="desk", intent_kind="test",
                           target_key="intent", guard=guard) == {"hello": "world"}
    assert len(store.read("SELECT * FROM engine_once")) == 1
    with pytest.raises(StoreError, match="ended"):
        kept[0].read("SELECT 1")
    assert issubclass(OnceCancelled, OnceRefused)


def test_live_schema_seeds_indexes_without_retired_delivery_table_and_reader_is_noop(file_desk):
    desk = file_desk
    names = {r[0] for r in desk.store.read("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'desk_%'")}
    assert names == {"desk_counters", "desk_modes", "desk_runs", "desk_run_items", "desk_rulings",
                     "desk_ruling_bodies", "desk_ruling_notes", "desk_ruling_evidence", "desk_ruling_fates",
                     "desk_import_errors", "desk_seq_log", "desk_proxy_rounds", "desk_proxy_answers"}
    assert "desk_deliveries" not in names, "the post-cutover live store retires the old delivery table"
    assert desk.cutover_status() == (0, "pre_cutover") and not desk.is_live()
    assert desk.get_modes() == {"default": {"bar": [1, 2], "grill": "auto"}, "programs": {}}
    before = [tuple(r) for r in desk.store.read("SELECT * FROM desk_counters ORDER BY key")]
    with Desk.reader(desk.store.path) as reader:
        ensure(reader.store)
        assert reader.cutover_status() == (0, "pre_cutover")
        assert reader.history() == []
        with pytest.raises(WriteRefused):
            reader.set_mode("default", bar=[1], grill_mode="required")
    ensure(desk.store)
    assert [tuple(r) for r in desk.store.read("SELECT * FROM desk_counters ORDER BY key")] == before
    # W2-C's rebuilds removed the retired table from both FK-bearing DDLs; delivery lives in Mail now.
    for table in ("desk_rulings", "desk_runs"):
        ddl = desk.store.read("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,))[0][0]
        assert "desk_deliveries" not in ddl.lower(), table
    # Read-only cursor metadata proves the Mail delivery columns without a PRAGMA the authorizer refuses.
    cols = {c[0] for c in desk.store.db.execute("SELECT * FROM msg_messages LIMIT 0").description}
    assert {"key", "state", "recipient", "delivered_to", "about"} <= cols
    indexes = {r["name"] for r in desk.store.read("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"desk_runs_pending_acceptance", "desk_runs_explain_pending", "desk_run_items_pending",
            "desk_rulings_decision", "desk_rulings_open_cards", "desk_rulings_settled",
            "desk_rulings_updated_seq", "desk_proxy_rounds_open", "desk_proxy_answers_round"} <= indexes


@pytest.mark.parametrize("version,text,live", [(0, "pre_cutover", False), (1, "live", True),
                                              (2, "live", False), (1, "importing", False)])
def test_exact_protocol_gate(desk, version, text, live):
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_counters SET value=?, text_value=? WHERE key='cutover_state'", (version, text))
    assert desk.is_live() is live
    if not live:
        with pytest.raises(CutoverNotLive):
            desk.require_live()


def test_all_indexed_reads_and_paged_same_snapshot_watermarks(desk, ruling_payload):
    seed_run(desk, items=tuple(f"B0001.{n}" for n in range(1, 45)))
    ids = []
    for n in range(1, 45):
        result, _, _ = issue(desk, ruling_payload, item_ref=f"B0001.{n}", now_ms=NOW+n,
                             outcome="to-dan" if n % 2 else "settled")
        ids.append(result["id"])
    plans = [
        (OPEN_CARDS_SQL, (), "desk_rulings_open_cards"),
        (SETTLED_SQL, (NOW,), "desk_rulings_settled"),
        (BY_ID_SQL, (ids[0],), "sqlite_autoindex_desk_rulings_1"),
        (RUN_SQL, (RUN,), "desk_rulings_run"),
        (CHANGES_SQL, (0, 4), "desk_rulings_updated_seq"),
        (ELIGIBLE_SQL, (0, 0, "", 4), "desk_rulings_updated_at"),
    ]
    for sql, args, index in plans:
        details = " | ".join(r["detail"] for r in desk.store.read("EXPLAIN QUERY PLAN " + sql, args))
        assert index in details, details
        assert "SCAN desk_rulings" not in details, details
        assert "SCAN r" not in details or "USING INDEX" in details, details
    assert len(desk.open_cards()) == 22
    assert len(desk.settled_since(NOW)) == 22
    assert len(desk.run_rulings(RUN)) == 44 and len(desk.history()) == 44
    rows, end, chain, identity = desk.changes_since(0, limit=4)
    assert len(rows) == 4 and end == 4 and identity == desk.seq_witness(end)[0]
    assert desk.seq_witness(end)[2] == chain
    page = desk.eligible_page(0, limit=4)
    last = raw_ruling(desk, page[-1]["id"])
    next_page = desk.eligible_page(0, after_ms=last["updated_at_ms"], after_id=last["ruling_id"], limit=4)
    assert set(r["id"] for r in page).isdisjoint(r["id"] for r in next_page)
    assert desk.history(ruling_id=ids[0]) == [desk.ruling_by_id(ids[0])]


def test_legacy_projection_round_trip_and_report_modes_decision(desk, ruling_payload):
    seed_run(desk)
    ruling, delivery, created = issue(desk, ruling_payload)
    expected = {**ruling_payload, "id": ruling["id"], "sent": {**ruling_payload["sent"], "state": "pending"}}
    assert ruling == expected
    assert created and delivery["key"] == message_key("ruling:" + ruling["id"])
    assert desk.attach_decision(ruling["id"], "docket:D-42")
    assert not desk.attach_decision(ruling["id"], "docket:D-42")
    with pytest.raises(ValueError):
        desk.attach_decision(ruling["id"], "docket:D-43")
    updated = desk.update_report(ruling["id"], report_id="[ap:REPORT]", report_folder="reports/test",
        report_opened_at_ms=NOW+20, report_writer=SESSION, mark_run_done=True, now_ms=NOW+30)
    assert updated["report"]["id"] == "[ap:REPORT]" and updated["report"]["writer"] == SESSION
    assert raw_ruling(desk, ruling["id"])["updated_seq"] == 2
    assert desk.set_mode("[ap:TE5SN4]", bar=[1], grill_mode="required", set_by=SESSION) == {"bar": [1], "grill": "required"}
    assert desk.get_modes()["programs"]["[ap:TE5SN4]"] == {"bar": [1], "grill": "required"}
    assert desk.allocate_desk_label(NOW) == "Desk-001"
    assert desk.allocate_desk_label(NOW) == "Desk-002"


def test_actual_desk_hydration_does_not_mix_parent_and_fate_generations(file_desk, ruling_payload, monkeypatch):
    desk = file_desk
    seed_run(desk)
    rid = issue(desk, ruling_payload, outcome="to-dan")[0]["id"]
    with Desk.open(desk.store.path) as writer:
        read = ReadSnapshot.read
        changed = []
        def interleave(snap, sql, args=()):
            rows = read(snap, sql, args)
            if sql == OPEN_CARDS_SQL and not changed:
                changed.append(True)
                writer.record_fate(rid, "close", actor_kind="manager", note="New generation", now_ms=NOW+1)
            return rows
        monkeypatch.setattr(ReadSnapshot, "read", interleave)
        rows = desk.open_cards()
        assert changed and len(rows) == 1 and rows[0]["state"] == "active"
        assert rows[0]["fate"]["answered_by"] is None and rows[0]["fate"]["note"] is None
    assert desk.ruling_by_id(rid)["fate"]["note"] == "New generation"


def test_direct_dispatched_identity_cannot_be_rewritten_as_unsent(desk, ruling_payload):
    seed_run(desk)
    ruling, message, _ = issue(desk, ruling_payload)
    # A taken Mail row and the ruling's dispatched projection are the durable identity a fate must not rewrite.
    with desk.store.write("msg") as tx:
        tx.execute("UPDATE msg_messages SET state='delivering' WHERE id=?", (message["id"],))
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_rulings SET delivery_state='dispatched' WHERE ruling_id=?", (ruling["id"],))
    desk.record_fate(ruling["id"], "overrule", actor_kind="manager", now_ms=NOW+1)
    assert raw_message(desk, message["key"])["state"] == "delivering"
    assert desk.ruling_by_id(ruling["id"])["sent"]["state"] == "dispatched"


def test_finish_refuses_unruled_items_and_rolls_back_run_state(desk):
    seed_run(desk)
    with pytest.raises(ValueError, match="accepted items"):
        desk.finish_run(RUN, now_ms=NOW)
    assert desk.store.read("SELECT state FROM desk_runs")[0][0] == "starting"
    assert desk.store.read("SELECT * FROM msg_messages") == []


def test_delivery_required_and_schema_constraints_rollback_counters(desk, ruling_payload):
    import sqlite3
    seed_run(desk)
    with pytest.raises(ValueError, match="delivery payload"):
        desk.commit_ruling(RUN, "B0001.1", ruling_payload, now_ms=NOW)
    for field, bad in (("outcome", "invented"), ("attention", 7)):
        with pytest.raises(sqlite3.IntegrityError):
            issue(desk, ruling_payload, **{field: bad})
    assert desk.seq_witness(0)[1] == 0
    assert desk.store.read("SELECT * FROM desk_rulings") == []
    assert desk.store.read("SELECT * FROM desk_counters WHERE key LIKE 'DR-%'") == []


def test_claimed_offer_latch_survives_crash_before_desk_stamp(desk, monkeypatch):
    from engine.seats.batch import confirm_offer
    seed_run(desk, offer={"role": "inbox", "batch": "B0001", "token": "token"})
    with queue.edit(desk.store, "inbox") as doc:
        doc["batches"]["B0001"] = {"state": "done", "created_at": NOW/1000 - 8*86400,
            "desk": {"state": "claimed", "run": RUN, "token": "token"}}
    # A stopped process between the independent seats commit and desk stamp leaves precisely this durable pair.
    assert confirm_offer(desk.store, {"role": "inbox", "batch": "B0001", "token": "token", "run": RUN}) == "ok"
    seats = Seats(desk.store)
    seats.prune_queue("inbox", now=NOW/1000)
    assert "B0001" in queue.read(desk.store, "inbox")["batches"]
    assert desk.confirm_offer_for_run(RUN, now_ms=NOW) == "ok"
    assert desk.store.read("SELECT offer_accepted_at_ms FROM desk_runs")[0][0] == NOW


@pytest.mark.parametrize("method", ["commit", "finish"])
def test_offer_withdrawal_has_zero_issuance_or_finish_writes(desk, ruling_payload, method):
    seed_run(desk, items=() if method == "finish" else ("B0001.1",),
             offer={"role": "inbox", "batch": "B0001", "token": "token"})
    if method == "commit":
        call = lambda: desk.commit_ruling(
            RUN, "B0001.1", ruling_payload,
            delivery={"target_address": "program:[ap:TE5SN4]", "message_text": "Ruling"},
            confirm_fn=lambda *a: "withdrawn", now_ms=NOW)
    else:
        call = lambda: desk.finish_run(RUN, confirm_fn=lambda *a: "withdrawn", now_ms=NOW)
    with pytest.raises(OfferWithdrawn):
        call()
    assert desk.store.read("SELECT * FROM desk_rulings") == []
    assert desk.store.read("SELECT * FROM msg_messages") == []
    assert desk.store.read("SELECT * FROM desk_seq_log") == []
    assert desk.store.read("SELECT state, finished_at_ms FROM desk_runs")[0]["state"] == "withdrawn"


def test_existing_item_retry_wins_before_finished_run_and_offer_gate(desk, ruling_payload):
    seed_run(desk)
    first, d, _ = issue(desk, ruling_payload)
    desk.finish_run(RUN, now_ms=NOW+1)
    counters = [tuple(r) for r in desk.store.read("SELECT * FROM desk_counters ORDER BY key")]
    second, again, created = desk.commit_ruling(RUN, "B0001.1", {}, confirm_fn=lambda *a: pytest.fail("no offer check"))
    assert second == first and again == d and not created
    assert [tuple(r) for r in desk.store.read("SELECT * FROM desk_counters ORDER BY key")] == counters
    with pytest.raises(ValueError):
        desk.commit_ruling(RUN, "other", ruling_payload)


def test_in_transaction_offer_gate_rechecks_withdrawal(desk, ruling_payload, monkeypatch):
    seed_run(desk, offer={"role": "inbox", "batch": "B0001", "token": "token"})
    monkeypatch.setattr(desk, "confirm_offer_for_run", lambda *a, **k: "ok")
    with pytest.raises(OfferWithdrawn):
        issue(desk, ruling_payload)
    assert desk.store.read("SELECT * FROM desk_seq_log") == []


@pytest.mark.parametrize("previous", ["manager", "dan", "legacy_fate"])
def test_rank_fence_and_adapter_actor_ref(desk, ruling_payload, previous):
    seed_run(desk)
    ruling, _, _ = issue(desk, ruling_payload)
    rid = ruling["id"]
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_rulings SET authority_actor=? WHERE ruling_id=?", (previous, rid))
    with pytest.raises(PermissionError):
        desk.record_fate(rid, "confirm", actor_kind="desk", by_turn="manager impersonation", now_ms=NOW)
    assert desk.fates_for(rid) == []
    if previous == "dan":
        with pytest.raises(PermissionError):
            desk.record_fate(rid, "overrule", actor_kind="manager", actor_ref="docket:D-42", now_ms=NOW+1)
        desk.record_fate(rid, "close", actor_kind="dan", actor_ref="docket:D-42",
                         note="Dan's latest note", now_ms=NOW+2)
    else:
        desk.record_fate(rid, "overrule", actor_kind="manager", actor_ref="docket:D-42", now_ms=NOW+1)
        desk.record_fate(rid, "close", actor_kind="dan", note="Dan's latest note", now_ms=NOW+2)
    with pytest.raises(PermissionError):
        desk.record_fate(rid, "close", actor_kind="manager",
                         note="The Manager may not override Dan", now_ms=NOW+3)
    assert desk.fates_for(rid)[0]["actor_ref"] == "docket:D-42"
    assert raw_ruling(desk, rid)["authority_rev"] == (2 if previous == "dan" else 3)


def test_caller_attestation_and_closed_actor_enum(desk, ruling_payload):
    seed_run(desk)
    rid = issue(desk, ruling_payload)[0]["id"]
    desk.record_fate(rid, "confirm", caller_details=lambda: {"category": "manager", "identity": {"conversation": "cc-manager"}})
    assert desk.fates_for(rid)[0]["actor_ref"] == "cc-manager"
    with pytest.raises(PermissionError):
        desk.record_fate(rid, "wipe", caller_details=lambda: {"category": "worker"}, by_turn="Dan")
    for actor in ("inbox", "optimizer", "legacy_fate"):
        with pytest.raises(PermissionError):
            desk.record_fate(rid, "wipe", actor_kind=actor)
    desk.record_fate(rid, "wipe", caller_details=lambda: {"category": "terminal"})
    assert desk.fates_for(rid)[-1]["actor_kind"] == "dan"


def test_kind_specific_confirmation_and_cards_or_shown(desk, ruling_payload):
    seed_run(desk, items=("B0001.1", "B0001.2", "B0001.3", "B0001.4"))
    card = issue(desk, ruling_payload, item_ref="B0001.1", outcome="to-dan")[0]["id"]
    shown, program, _ = issue(desk, ruling_payload, item_ref="B0001.2", show_dan=True)
    manager, manager_message, _ = issue(desk, ruling_payload, item_ref="B0001.3", outcome="to-manager")
    issue(desk, ruling_payload, item_ref="B0001.4", outcome="parked")
    run, notice = desk.finish_run(RUN, enroll_explain=True, card_notice_payload={"message_text": "Cards and information"},
                                  now_ms=NOW+1)
    assert run["state"] == "finished" and run["explain_enrolled_at_ms"] == NOW+1
    assert (notice["key"], notice["kind"], notice["recipient"], notice["about"]) == (
        "desk:notice:" + RUN, "ruling", "role:primary", "run:" + RUN)
    desk.record_fate(card, "close", actor_kind="manager", now_ms=NOW+2)
    assert raw_message(desk, notice["key"])["state"] == "pending"
    with desk.store.write("desk") as tx:
        assert delivery_valid(tx, "run:" + RUN) is True
    desk.record_fate(shown["id"], "confirm", actor_kind="manager", now_ms=NOW+3)
    assert raw_message(desk, program["key"])["state"] == "pending"
    desk.record_fate(manager["id"], "confirm", actor_kind="manager", now_ms=NOW+4)
    assert raw_message(desk, manager_message["key"])["state"] == "withdrawn"
    assert desk.ruling_by_id(manager["id"])["sent"]["state"] == "superseded"
    desk.record_fate(shown["id"], "overrule", actor_kind="manager", now_ms=NOW+5)
    assert raw_message(desk, program["key"])["state"] == "withdrawn"
    assert desk.ruling_by_id(shown["id"])["sent"]["state"] == "superseded"
    # The notice's run identity is now delivery-invalid. Withdrawal of a card notice is MailWorker's validity gate,
    # not a Desk write: test_engine_mail_c1::test_wo1_... is its canonical coverage, so the Desk leaves the row alone.
    with desk.store.write("desk") as tx:
        assert delivery_valid(tx, "run:" + RUN) is False
    assert raw_message(desk, notice["key"])["state"] == "pending"


def test_seq_witness_restore_divergence_clock_clamp_and_730_day_window(file_desk, ruling_payload, tmp_path):
    desk = file_desk
    seed_run(desk)
    old_at = NOW - 500 * DAY_MS
    rid = issue(desk, ruling_payload, now_ms=old_at)[0]["id"]
    before = desk.seq_witness(1)
    assert len(desk.eligible_page(NOW - 730 * DAY_MS)) == 1
    copy = desk.store.backup(tmp_path / "restore.sqlite3")
    desk.record_fate(rid, "close", actor_kind="manager", note="same fate", now_ms=old_at - 1)
    assert raw_ruling(desk, rid)["updated_at_ms"] == old_at
    assert desk.seq_witness(1)[2] == before[2]
    original = desk.seq_witness(2)
    with Desk.open(copy) as restored:
        assert restored.seq_witness(1) == before
        restored.record_fate(rid, "close", actor_kind="manager", note="same fate", now_ms=old_at - 1)
        divergent = restored.seq_witness(2)
        assert original[:2] == divergent[:2] and original[2] != divergent[2]
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_counters SET value=1, text_value='live' WHERE key='cutover_state'")
    for n in range(8):
        desk.update_report(rid, report_error=f"new fact {n}", now_ms=NOW+n)
    assert desk.seq_witness(1)[2] == before[2]
    assert len(desk.store.read("SELECT * FROM desk_seq_log")) == 10
    assert canonical_l5_payload_sha256(raw_ruling(desk, rid)) == canonical_l5_payload_sha256(raw_ruling(desk, rid))
    assert seq_chain_hash("0"*64, 1, rid, "hash", nonce="fixed") == seq_chain_hash("0"*64, 1, rid, "hash", nonce="fixed")


@pytest.mark.parametrize("caller", ["prune_queue", "housekeeping", "inbox_tick"])
@pytest.mark.parametrize("dstate", ["offering", "claimed", "accepted"])
def test_all_three_production_pruners_retain_past_seven_days(desk, monkeypatch, caller, dstate):
    import oc_inbox_agent as inbox
    seats = Seats(desk.store)
    seed_run(desk, offer={"role": "inbox", "batch": "B0001", "token": "token"}, state="running")
    with queue.edit(desk.store, "inbox") as doc:
        doc["batches"]["B0001"] = {"state": "done", "created_at": NOW/1000 - 8*86400,
                                    "desk": {"state": dstate, "run": RUN, "token": "token"}}
    monkeypatch.setattr(seats, "prune_offers", lambda *a, **k: "")
    monkeypatch.setattr(inbox, "seats", lambda: seats)
    monkeypatch.setattr(inbox, "tick", lambda **kw: 0)
    monkeypatch.setattr(inbox.time, "time", lambda: NOW/1000)
    def prune():
        if caller == "inbox_tick":
            assert inbox.main(["tick"]) == 0
        elif caller == "prune_queue":
            seats.prune_queue("inbox", now=NOW/1000)
        else:
            getattr(seats, caller)(now=NOW/1000)
    prune()
    assert "B0001" in queue.read(desk.store, "inbox")["batches"]
    # Offering exits via the existing keeper reconciliation; accepted evidence transfers independently of age.
    with queue.edit(desk.store, "inbox") as doc:
        doc["batches"]["B0001"]["desk"]["state"] = "accepted"
    assert desk.confirm_offer_for_run(RUN, now_ms=NOW) == "ok"
    prune()
    assert "B0001" not in queue.read(desk.store, "inbox")["batches"]
    assert desk.confirm_offer_for_run(RUN, confirm_fn=lambda *a: pytest.fail("durable proof survives prune")) == "ok"


def test_queue_barrier_compatibility_missing_run_and_terminal_release(desk):
    def doc(state, run=None):
        return {"batches": {"B": {"state": "done", "created_at": 1, "desk": {"state": state, "run": run}}}}
    plain = doc("accepted")
    assert queue.prune(plain, 10) == 1
    with Store.memory() as empty:
        assert queue.prune(doc("offering"), 10, store=empty) == 1
    for state in ("claimed", "accepted", "offering"):
        value = doc(state)
        assert queue.prune(value, 10, store=desk.store) == 0
    seed_run(desk, state="finished")
    assert queue.prune(doc("accepted", RUN), 10, store=desk.store) == 1


def test_legacy_delivery_read_uses_the_mailbox_and_is_query_only(desk):
    assert desk.legacy_open_deliveries() == []
    open_legacy = desk.mail.send(
        key="desk:legacy:1", kind="ruling", sender="desk", recipient="role:primary",
        body="A pre-cutover delivery.", authority="desk", sender_actor="desk", sender_class="standing_role",
        author_kind="desk_ruling", about="DR-legacy", wake_landed=False, legacy=True)
    delivered_legacy = desk.mail.send(
        key="desk:legacy:2", kind="ruling", sender="desk", recipient="role:primary",
        body="A settled pre-cutover delivery.", authority="desk", sender_actor="desk",
        sender_class="standing_role", author_kind="desk_ruling", about="DR-legacy-2", wake_landed=False,
        legacy=True)
    desk.mail.send(
        key="desk:current:1", kind="ruling", sender="desk", recipient="role:primary",
        body="A current delivery.", authority="desk", sender_actor="desk", sender_class="standing_role",
        author_kind="desk_ruling", about="DR-current", wake_landed=False)
    with desk.store.write("msg") as tx:
        tx.execute("UPDATE msg_messages SET state='delivered' WHERE id=?", (delivered_legacy["id"],))
    rows = desk.legacy_open_deliveries()
    assert [row["key"] for row in rows] == [open_legacy["key"]]
    assert rows[0]["legacy"] == 1 and rows[0]["state"] == "pending"
    # W2-C retired the delivery resolver with the table; the read is the mailbox query above and nothing writes.
    assert not hasattr(desk, "resolve_legacy_delivery") and not hasattr(desk, "_new_delivery")


def child_exit(script, path, *, extra=()):
    env = {**os.environ, "PYTHONPATH": str(SCRIPTS)}
    proc = subprocess.Popen([sys.executable, "-c", script, str(path), *extra], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out, err = proc.communicate(timeout=20)
    assert proc.returncode == 1, (proc.returncode, out, err)
    assert not err, err
    return out


@pytest.mark.exclusive
@pytest.mark.parametrize("context", ["snapshot", "write"])
def test_real_process_exit_leaves_wal_clean(file_desk, context):
    path = file_desk.store.path
    child_exit("""
import os, sys
from engine.desk import Desk
d = Desk.open(sys.argv[1])
if sys.argv[2] == 'write':
    with d.store.write('desk') as tx:
        tx.execute("UPDATE desk_counters SET value=999 WHERE key='ruling_seq'")
        os._exit(1)
else:
    with d.store.read_snapshot() as snap:
        snap.read("SELECT * FROM desk_counters")
        os._exit(1)
""", path, extra=(context,))
    with Desk.open(path) as fresh:
        assert fresh.store.read("PRAGMA integrity_check")[0][0] == "ok"
        assert fresh.seq_witness(0)[1] == 0


@pytest.mark.exclusive
@pytest.mark.parametrize("before_commit", [True, False])
def test_real_process_issuance_crash_atomic_and_idempotent(file_desk, ruling_payload, before_commit):
    seed_run(file_desk)
    child_exit("""
import json, os, sys
from engine.desk import Desk
d = Desk.open(sys.argv[1])
if sys.argv[2] == 'before':
    old = d._advance_ruling
    def crash(*args):
        old(*args)
        os._exit(1)
    d._advance_ruling = crash
r, delivery, created = d.commit_ruling(sys.argv[3], 'B0001.1', json.loads(sys.argv[4]),
    delivery={'target_address':'role:allocator','message_text':'Ruling'}, now_ms=int(sys.argv[5]))
print(r['id'], flush=True)
os._exit(1)
""", file_desk.store.path, extra=("before" if before_commit else "after", RUN, json.dumps(ruling_payload), str(NOW)))
    with Desk.open(file_desk.store.path) as fresh:
        assert len(fresh.history()) == (0 if before_commit else 1)
        ruling, d, created = issue(fresh, ruling_payload, standing=True)
        assert created is before_commit and len(fresh.history()) == 1
        assert fresh.seq_witness(1)[1] == 1


# ------------------------------------------------------------------ D-2 Chain 1 r1 regressions (WO-4, WO-6)


def test_wo4_open_cards_include_all_excludes_wiped(desk, ruling_payload):
    states = (("active", None), ("answered", "close"), ("confirmed", "confirm"),
              ("overruled", "overrule"), ("wiped", "wipe"))
    refs = [f"B0001.{n}" for n in range(1, len(states) * 2 + 1)]
    seed_run(desk, items=tuple(refs))
    cards, index = {}, 0
    for outcome in ("to-dan", "to-manager"):
        for state, _command in states:
            index += 1
            cards[(outcome, state)] = issue(desk, ruling_payload, item_ref=refs[index - 1],
                                            outcome=outcome)[0]["id"]
    for outcome in ("to-dan", "to-manager"):
        for state, command in states:
            if command is not None:
                desk.record_fate(cards[(outcome, state)], command, actor_kind="manager", now_ms=NOW + 1)
    active = {cards[(outcome, "active")] for outcome in ("to-dan", "to-manager")}
    assert {r["id"] for r in desk.open_cards()} == active
    every = {r["id"] for r in desk.open_cards(include_all_cards=True)}
    assert every == {rid for (outcome, state), rid in cards.items() if state != "wiped"}
    assert every.isdisjoint({cards[(outcome, "wiped")] for outcome in ("to-dan", "to-manager")})


def test_wo6_finish_run_idempotent_retry_never_resurrects_an_uncertain_notice(desk, ruling_payload):
    seed_run(desk)
    issue(desk, ruling_payload, outcome="to-dan")
    run, notice = desk.finish_run(RUN, card_notice_payload={"message_text": "Notice"}, now_ms=NOW + 1)
    original = run["finished_at_ms"]
    with desk.store.write("msg") as tx:
        tx.execute("UPDATE msg_messages SET state='uncertain' WHERE id=?", (notice["id"],))
    again, requeued = desk.finish_run(RUN, card_notice_payload={"message_text": "Notice"},
                                      confirm_fn=lambda *a: pytest.fail("no offer check"), now_ms=NOW + 50)
    assert again["state"] == "finished" and again["finished_at_ms"] == original
    # Mail.send's key returns the stored row unchanged: an uncertain notice is never resurrected as pending.
    assert requeued["id"] == notice["id"] and requeued["state"] == "uncertain"
    assert desk.store.read("SELECT COUNT(*) FROM msg_messages WHERE key=?", (notice["key"],))[0][0] == 1

    for state in ("abandoned", "failed", "none accepted"):
        run_id = "DK-WO6-" + state.replace(" ", "-")
        seed_run(desk, run_id=run_id, items=(), state=state)
        with pytest.raises(ValueError):
            desk.finish_run(run_id, now_ms=NOW + 60)
    seed_run(desk, run_id="DK-WO6-WITHDRAWN", items=(), state="withdrawn")
    with pytest.raises(OfferWithdrawn):
        desk.finish_run("DK-WO6-WITHDRAWN", now_ms=NOW + 60)
