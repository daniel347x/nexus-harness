"""Range 2 production delivery proofs, using only private ext4 stores and injected transports."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from engine.desk import Desk, DeliverySeam, DeliveryFenced
from engine.desk.delivery import standing_role_guard, PROOF_HORIZON_MS
from engine.desk.store import DAY_MS
from engine.store import Store, WriteRefused
from engine.door import Door, Native
from test_engine_desk import (desk, file_desk, ruling_payload, seed_run, issue, raw_delivery, raw_ruling,
                              seat_transport, thread_call, NOW, RUN, SESSION, SUCCESSOR)


def alerts():
    calls = []
    def call(verb, payload):
        calls.append((verb, payload))
        return True
    return calls, call


def bound(seam, key, at=NOW):
    row = seam.claim_delivery(key, now_ms=at)
    seam._on_dispatch(row, at)({"conversation": SESSION, "backend": "claude", "message_id": "native-1",
        "message_sha256": hashlib.sha256("Final composed message.".encode()).hexdigest()})
    return row


@pytest.mark.parametrize("outcome,fate,valid", [
    ("settled", "confirm", True), ("settled", "close", False),
    ("to-manager", "confirm", False), ("to-manager", None, True),
])
def test_claim_and_dispatch_share_kind_validity(desk, ruling_payload, outcome, fate, valid):
    seed_run(desk)
    r, d, _ = issue(desk, ruling_payload, outcome=outcome)
    key = d["delivery_key"]
    if fate:
        desk.record_fate(r["id"], fate, actor_kind="manager", now_ms=NOW+1)
    seam = DeliverySeam(desk)
    claimed = seam.claim_delivery(key, now_ms=NOW+2)
    assert bool(claimed) == valid
    if valid:
        seam._on_dispatch(claimed, NOW+3)({"conversation": SESSION, "backend": "claude",
                                          "message_id": "native-1", "message_sha256": "hash"})
        assert raw_delivery(desk, key)["state"] == "dispatched"


def test_card_notice_exact_cards_or_shown_predicate(desk, ruling_payload):
    seed_run(desk, items=("B0001.1", "B0001.2"))
    card, _, _ = issue(desk, ruling_payload, outcome="to-dan")
    shown, _, _ = issue(desk, ruling_payload, item_ref="B0001.2", show_dan=True)
    _, d = desk.finish_run(RUN, card_notice_payload={"message_text": "One card notice."}, now_ms=NOW)
    seam = DeliverySeam(desk)
    desk.record_fate(card["id"], "close", actor_kind="manager", now_ms=NOW+1)
    claimed = seam.claim_delivery(d["delivery_key"], now_ms=NOW+2)
    assert claimed is not None
    desk.record_fate(shown["id"], "confirm", actor_kind="manager", now_ms=NOW+3)
    seam._on_dispatch(claimed, NOW+4)({"conversation": SESSION, "backend": "claude", "message_id": "notice-1"})
    assert raw_delivery(desk, d["delivery_key"])["state"] == "dispatched"


@pytest.mark.parametrize("move", ["attempt", "validity", "fate"])
def test_real_direct_path_fences_before_transport(desk, ruling_payload, move):
    seed_run(desk)
    r, d, _ = issue(desk, ruling_payload)
    sends = []
    def steer(argv, *, on_dispatch):
        if move == "fate":
            desk.record_fate(r["id"], "overrule", actor_kind="manager", now_ms=NOW+1)
        else:
            with desk.store.write("desk") as tx:
                if move == "attempt":
                    tx.execute("UPDATE desk_deliveries SET attempt_seq=attempt_seq+1")
                else:
                    tx.execute("UPDATE desk_rulings SET state='overruled'")
        on_dispatch({"conversation": SESSION, "backend": "claude", "message_id": "m"})
        sends.append(argv)
        return 0, "delivered"
    with pytest.raises(DeliveryFenced):
        DeliverySeam(desk, steer_fn=steer).deliver(d["delivery_key"], now_ms=NOW)
    assert sends == []
    assert raw_delivery(desk, d["delivery_key"])["dispatched_message_id"] is None


def test_direct_logical_target_and_durable_binding_before_native_byte(desk, ruling_payload):
    seed_run(desk)
    r, d, _ = issue(desk, ruling_payload)
    seen = []
    def steer(argv, *, on_dispatch):
        assert argv[0] == "program:[ap:TE5SN4]" and "--sid" not in argv and "--force" not in argv
        assert Path(argv[argv.index("--file")+1]).read_text() == d["message_text"]
        on_dispatch({"conversation": SESSION, "backend": "claude", "message_id": "m", "message_sha256": "composed"})
        current = raw_delivery(desk, d["delivery_key"])
        assert current["state"] == "dispatched" and current["message_sha256"] == "composed"
        seen.append(current)
        return 0, "queued"
    result = DeliverySeam(desk, steer_fn=steer).deliver(d["delivery_key"], now_ms=NOW)
    assert result.state == "queued" and len(seen) == 1
    assert raw_ruling(desk, r["id"])["delivery_state"] == "queued"


@pytest.mark.parametrize("state", ["delivered", "queued", "pending", "accepted", "consumed", "completed"])
def test_reconcile_exact_native_state_and_hash(desk, ruling_payload, state):
    seed_run(desk)
    r, d, _ = issue(desk, ruling_payload)
    calls, notify = alerts()
    lookups = []
    def look(session, mid):
        lookups.append((session, mid))
        return Native(state, "Native proof.", "Final composed message.")
    seam = DeliverySeam(desk, look_fn=look, standing_fn=notify)
    bound(seam, d["delivery_key"])
    assert seam.reconcile(d["delivery_key"], now_ms=NOW+1).state == "delivered"
    assert lookups == [(SESSION, "native-1")]
    assert raw_delivery(desk, d["delivery_key"])["delivery_native_state"] == state
    assert raw_ruling(desk, r["id"])["delivery_state"] == "delivered"
    assert all(v == "clear" for v, _ in calls)


@pytest.mark.parametrize("text", [None, "Wrong body."])
def test_mismatch_alert_once_then_actual_delivery_clears(desk, ruling_payload, text):
    seed_run(desk)
    _, d, _ = issue(desk, ruling_payload)
    calls, notify = alerts()
    native = [Native("completed", "Native proof.", text)]
    seam = DeliverySeam(desk, look_fn=lambda *a: native[0], standing_fn=notify)
    bound(seam, d["delivery_key"])
    assert seam.reconcile(d["delivery_key"], now_ms=NOW).state == "uncertain"
    before = desk.seq_witness(0)
    assert seam.reconcile(d["delivery_key"], now_ms=NOW+1).state == "uncertain"
    assert desk.seq_witness(0) == before
    assert len([x for x in calls if x[0] == "raise"]) == 1
    native[0] = Native("accepted", "", "Final composed message.")
    assert seam.reconcile(d["delivery_key"], now_ms=NOW+2).state == "delivered"
    assert any(x[0] == "clear" for x in calls)


def test_lookup_error_is_not_absence_and_passive_checks_do_not_change_witness(desk, ruling_payload):
    seed_run(desk)
    _, d, _ = issue(desk, ruling_payload)
    calls, notify = alerts()
    def unreachable(*a):
        raise OSError("Backend unreachable.")
    seam = DeliverySeam(desk, look_fn=unreachable, standing_fn=notify)
    bound(seam, d["delivery_key"])
    before = desk.seq_witness(0)
    assert seam.reconcile(d["delivery_key"], now_ms=NOW).state == "dispatched"
    assert raw_delivery(desk, d["delivery_key"])["reconcile_checks"] == 0
    seam.look_fn = lambda *a: None
    seam.reconcile(d["delivery_key"], now_ms=NOW+1)
    assert raw_delivery(desk, d["delivery_key"])["reconcile_checks"] == 1
    assert desk.seq_witness(0) == before
    assert seam.reconcile(d["delivery_key"], now_ms=NOW+2).state == "uncertain"
    assert len([x for x in calls if x[0] == "raise"]) == 1


def test_definite_unsent_retry_exhaustion_and_legacy_never_send(desk, ruling_payload):
    seed_run(desk)
    _, d, _ = issue(desk, ruling_payload)
    calls, notify = alerts()
    seam = DeliverySeam(desk, steer_fn=lambda *a, **k: (1, "REFUSED: nothing sent."), standing_fn=notify)
    for attempt, delay in ((1, 60_000), (2, 300_000), (3, None)):
        row = seam.deliver(d["delivery_key"], now_ms=NOW).row
        assert row["retry_count"] == attempt
        assert row["next_retry_at_ms"] == (NOW+delay if delay else None)
    assert len([x for x in calls if x[0] == "raise"]) == 1
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_deliveries SET legacy_imported=1, state='pending'")
    seam.steer_fn = lambda *a, **k: pytest.fail("Imported obligation was resent.")
    seam.deliver(d["delivery_key"], now_ms=NOW)


@pytest.mark.parametrize("order", ["fate_first", "intent_first", "handover"])
def test_delivery_seam_enters_real_seats_guard_chain(file_desk, ruling_payload, order, monkeypatch):
    desk = file_desk
    seed_run(desk)
    r, d, _ = issue(desk, ruling_payload, standing=True)
    seats, native = seat_transport(desk.store)
    calls, notify = alerts()
    seam = DeliverySeam(desk, seats=seats, standing_fn=notify)
    if order == "fate_first":
        original = seats.deliver
        def raced(*a, **kw):
            desk.record_fate(r["id"], "wipe", actor_kind="manager", now_ms=NOW+1)
            return original(*a, **kw)
        monkeypatch.setattr(seats, "deliver", raced)
    else:
        def race(*a):
            native.on_send = None
            if order == "handover":
                seats.hand_over("allocator", to=SUCCESSOR, tell=False, now=NOW/1000+1)
            desk.record_fate(r["id"], "overrule", actor_kind="manager", now_ms=NOW+1)
            assert raw_delivery(desk, d["delivery_key"])["state"] == "dispatched"
        native.on_send = race
    result = seam.deliver(d["delivery_key"], now_ms=NOW)
    assert len(native.sends) == (0 if order == "fate_first" else 1)
    assert result.state == ("superseded" if order == "fate_first" else "delivered")
    assert raw_ruling(desk, r["id"])["state"] in ("wiped", "overruled")
    if order == "handover":
        assert [r[0] for r in desk.store.read("SELECT key FROM engine_once")] == [d["door_key"]]
        assert desk.store.read("SELECT state FROM seats_deliveries ORDER BY id DESC")[0][0] == "cancelled"


@pytest.mark.parametrize("age", [PROOF_HORIZON_MS-1, PROOF_HORIZON_MS, 8*DAY_MS])
def test_dead_standing_claim_preserves_first_age_and_never_guesses_after_pruning(desk, ruling_payload, age):
    seed_run(desk)
    _, d, _ = issue(desk, ruling_payload, standing=True)
    seats, native = seat_transport(desk.store)
    calls, notify = alerts()
    seam = DeliverySeam(desk, seats=seats, standing_fn=notify)
    seam.claim_delivery(d["delivery_key"], pid=99999999, start_ticks="dead", now_ms=NOW-age)
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_deliveries SET claimed_at_ms=?", (NOW,))
    assert seam.claim_delivery(d["delivery_key"], now_ms=NOW) is None
    result = seam.recover_standing_claim(d["delivery_key"], now_ms=NOW)
    assert result.row["first_claimed_at_ms"] == NOW-age
    assert result.state == ("delivered" if age < PROOF_HORIZON_MS else "uncertain")
    assert len(native.sends) == (1 if age < PROOF_HORIZON_MS else 0)


def test_unheld_is_definitely_pre_door_and_clears_first_claim(desk, ruling_payload):
    from engine.seats import Seats
    seed_run(desk)
    _, d, _ = issue(desk, ruling_payload, standing=True)
    result = DeliverySeam(desk, seats=Seats(desk.store), standing_fn=lambda *a: True).deliver(d["delivery_key"], now_ms=NOW)
    assert result.state == "failed" and result.row["first_claimed_at_ms"] is None
    assert desk.store.read("SELECT * FROM engine_once") == []


def test_actual_seven_day_pruning_never_resets_a_standing_claim_age(desk, ruling_payload, monkeypatch):
    import engine.store
    from engine.store import step_retention_delete
    monkeypatch.setattr(engine.store.time, "time", lambda: NOW/1000)
    seed_run(desk)
    _, d, _ = issue(desk, ruling_payload, standing=True)
    seats, native = seat_transport(desk.store)
    seam = DeliverySeam(desk, seats=seats, standing_fn=lambda *a: True)
    claim = seam.claim_delivery(d["delivery_key"], pid=99999999, start_ticks="dead", now_ms=NOW)
    seats.deliver(d["target_address"], d["message_text"], key=d["door_key"], label="Desk-001",
                  guard=standing_role_guard(d["delivery_key"], claim["attempt_seq"]))
    assert len(native.sends) == 1
    later = NOW + 8*DAY_MS
    with desk.store.write("engine") as tx:
        step_retention_delete(tx, table="engine_once", age_expr="outcome_at", cutoff=later/1000-7*86400,
                              nullable_age=True)
    seats.prune_deliveries_step(later/1000)
    assert desk.store.read("SELECT * FROM engine_once") == []
    assert desk.store.read("SELECT * FROM seats_deliveries") == []
    result = seam.recover_standing_claim(d["delivery_key"], now_ms=later)
    assert result.state == "uncertain" and result.row["first_claimed_at_ms"] == NOW
    assert len(native.sends) == 1


@pytest.mark.parametrize("handover", [False, True])
def test_dead_claim_existing_current_intent_is_query_only_and_proved_predecessor_gap_can_forward(desk, ruling_payload, handover):
    seed_run(desk)
    _, d, _ = issue(desk, ruling_payload, standing=True)
    seats, native = seat_transport(desk.store)
    seam = DeliverySeam(desk, seats=seats, standing_fn=lambda *a: True)
    claim = seam.claim_delivery(d["delivery_key"], pid=99999999, start_ticks="dead", now_ms=NOW)
    seats.deliver(d["target_address"], d["message_text"], key=d["door_key"], label="Desk-001",
                  guard=standing_role_guard(d["delivery_key"], claim["attempt_seq"]))
    if handover:
        seats.hand_over("allocator", to=SUCCESSOR, tell=False, now=NOW/1000+1)
    result = seam.recover_standing_claim(d["delivery_key"], now_ms=NOW+1)
    assert result.state == "delivered" and result.row["first_claimed_at_ms"] == NOW
    assert len(native.sends) == (2 if handover else 1)
    assert result.row["attempt_seq"] == (2 if handover else 1)


def test_injected_guard_is_read_only_and_uses_the_same_exception_identity(desk, ruling_payload):
    seed_run(desk)
    _, d, _ = issue(desk, ruling_payload)
    seam = DeliverySeam(desk, extra_guard=lambda snap: snap.read("UPDATE desk_deliveries SET state='pending'"))
    row = seam.claim_delivery(d["delivery_key"], now_ms=NOW)
    with pytest.raises(WriteRefused):
        seam._on_dispatch(row, NOW)({"conversation": SESSION, "backend": "claude", "message_id": "m"})
    assert raw_delivery(desk, d["delivery_key"])["dispatched_message_id"] is None
    seam.extra_guard = lambda snap: False
    with pytest.raises(DeliveryFenced):
        seam._on_dispatch(row, NOW)({"conversation": SESSION, "backend": "claude", "message_id": "m"})


@pytest.mark.exclusive
@pytest.mark.parametrize("point", ["ruling", "dispatch", "intent"])
def test_real_process_exit_delivery_recovery(tmp_path, ruling_payload, point):
    path = tmp_path / "desk-test.sqlite3"
    with Desk.open(path) as desk:
        seed_run(desk)
        r, d, _ = issue(desk, ruling_payload, standing=point == "intent")
    code = """
import os, sys
from engine.desk import Desk, DeliverySeam
from test_engine_desk import seat_transport, NOW
path, key, point = sys.argv[1:]
with Desk.open(path) as desk:
    if point == 'intent':
        seats, native = seat_transport(desk.store)
        native.on_send = lambda *a: os._exit(1)
        DeliverySeam(desk, seats=seats).deliver(key, now_ms=NOW)
    elif point == 'dispatch':
        def steer(argv, *, on_dispatch):
            import hashlib
            on_dispatch({'conversation':'cc-fixture', 'backend':'claude', 'message_id':'m-crash',
                         'message_sha256':hashlib.sha256(b'Proof.').hexdigest()})
            os._exit(1)
        DeliverySeam(desk, steer_fn=steer).deliver(key, now_ms=NOW)
    else:
        DeliverySeam(desk).claim_delivery(key, now_ms=NOW)
        os._exit(1)
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parent)}
    child = subprocess.Popen([sys.executable, "-c", code, str(path), d["delivery_key"], point], env=env)
    assert child.wait(timeout=30) == 1
    with Desk.open(path) as desk:
        if point == "dispatch":
            seam = DeliverySeam(desk, look_fn=lambda *a: Native("delivered", "", "Proof."),
                                steer_fn=lambda *a, **k: pytest.fail("Crash recovery resent."), standing_fn=lambda *a: True)
            assert seam.deliver(d["delivery_key"], now_ms=NOW+1).state == "delivered"
        elif point == "intent":
            from engine.seats import Seats
            from test_engine_door import FakeBackend
            native = FakeBackend("claude")
            native.send = lambda *a, **k: pytest.fail("Existing intent was resent.")
            seats = Seats(desk.store, door=Door(desk.store, {"claude": native}))
            result = DeliverySeam(desk, seats=seats).recover_standing_claim(d["delivery_key"], now_ms=NOW+1)
            assert result.state == "dispatched"
            assert len(desk.store.read("SELECT * FROM engine_once")) == 1
        else:
            old = desk.seq_witness(0)
            existing = desk.commit_ruling(RUN, "B0001.1", ruling_payload, now_ms=NOW+1)
            assert not existing[2] and existing[0]["id"] == r["id"]
            assert desk.seq_witness(0) == old
            assert DeliverySeam(desk).claim_delivery(d["delivery_key"], now_ms=NOW+1)["attempt_seq"] == 2
