"""Range 2 production delivery proofs, using only private ext4 stores and injected transports."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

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


@pytest.fixture
def default_direct_transport(desk, tmp_path, monkeypatch):
    """Keep the real parser, run, run_manager, composition and dispatch hook; replace only external boundaries."""
    import oc_claude
    import oc_managers
    import oc_steer
    import oc_allocator_queue
    from engine.seats.address import Resolved, ResolveStatus
    from test_oc_claude import FakeHost, live

    class BoundaryHost(FakeHost):
        def m_send(self, execution_id, generation, mid, submitted, original):
            row = raw_delivery(desk, self.key)
            assert row["state"] == "dispatched"
            assert (row["dispatched_session"], row["dispatched_backend"], row["dispatched_message_id"]) == (
                execution_id, "claude", mid)
            assert row["message_sha256"] == hashlib.sha256(submitted.encode("utf-8")).hexdigest()
            self.dispatches.append(mid)
            if self.busy_once:
                from oc_backend import SeatBusy
                self.busy_once = False
                if self.on_busy is not None:
                    self.on_busy()
                raise SeatBusy("The fixture target began a turn; nothing delivered.", "own_turn")
            return super().m_send(execution_id, generation, mid, submitted, original)

    record = live(101, role="conductor", labels={"kind": "conductor"}, primary_turn_open=False)
    host = BoundaryHost(tmp_path, record)
    host.dispatches, host.busy_once, host.on_busy = [], False, None
    caller = {"kind": "unknown", "label": None, "conversation": None, "reply": None}
    conv = {"id": record["execution_id"], "backend": "claude", "numbers": ["401"], "title": "",
            "status": "idle", "busy": False, "active_at": NOW / 1000}
    state = oc_managers.assemble((401, {"uuid": "fixture-manager-dock"}), {}, {conv["id"]: conv},
                                {"claude": True, "opencode": True},
                                dict(caller))

    async def manager_state(**kwargs):
        return state

    async def record_steer(*args, **kwargs):
        return '{"success": true, "ap_id": "STEER1"}'

    async def no_resume(*args, **kwargs):
        return False

    verify_calls = []
    async def no_manager_identity(*args, **kwargs):
        verify_calls.append((args, kwargs))
        pytest.fail("A detached Desk deliverer tried to verify a Manager identity.")

    async def queue_event(*args, **kwargs):
        return None

    async def record_home(*args, **kwargs):
        return "fixture-manager-dock", "the fixture Manager's Dock"

    seen = []
    original_run = oc_steer.run

    async def observed_run(ns):
        seen.append(SimpleNamespace(**vars(ns)))
        assert callable(ns.on_dispatch)
        return await original_run(ns)

    monkeypatch.setattr(oc_steer, "run", observed_run)
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(caller))
    monkeypatch.setattr(oc_managers, "manager_state", manager_state)
    monkeypatch.setattr(oc_steer, "manager_record_home", record_home)
    monkeypatch.setattr(oc_steer, "oc_sessions", lambda: [])
    monkeypatch.setattr(oc_steer, "standing_role", lambda *args: None)
    monkeypatch.setattr(oc_steer, "_seats_resolve_fresh", lambda address, **kwargs: Resolved(
        address, "program", target="[ap:TE5SN4]", status=ResolveStatus.LIVE,
        session=record["execution_id"], canonical=address, program="[ap:TE5SN4]"))
    monkeypatch.setattr(oc_claude, "connect", lambda *args, **kwargs: host)
    monkeypatch.setattr(oc_steer, "program_digest", lambda args, eid, text, who: (text, None))
    monkeypatch.setattr(oc_steer, "may_resume", no_resume)
    monkeypatch.setattr(oc_steer, "manager_session_and_source", lambda args: ("401", "fixture"))
    monkeypatch.setattr(oc_steer, "verify_manager_session", no_manager_identity)
    monkeypatch.setattr(oc_allocator_queue, "steer_event", queue_event)
    monkeypatch.setattr(oc_steer, "record_steer", record_steer)
    return SimpleNamespace(host=host, record=record, seen=seen, caller=caller, verify_calls=verify_calls)


@pytest.mark.parametrize("transport_kind", ["real_claude", "injected"])
@pytest.mark.parametrize("invalidate", [None, "fate", "attempt", "validity", "legacy", "binding", "extra_guard"])
def test_direct_busy_retry_rebinds_only_within_attempt(
        desk, ruling_payload, default_direct_transport, transport_kind, invalidate):
    """A real queue retry replaces only its own refused ID; every ownership predicate still fences callback two."""
    from oc_backend import SeatBusy
    seed_run(desk)
    ruling, delivery, _ = issue(desk, ruling_payload)
    key = delivery["delivery_key"]
    transport = default_direct_transport
    transport.host.key, transport.host.busy_once = key, True
    seam = DeliverySeam(desk)
    dispatches = transport.host.dispatches
    sends = transport.host.sent

    def race():
        if invalidate == "fate":
            # A separate actor commits after the first callback but before the retry's native send.
            errors = []
            def record_fate():
                try:
                    desk.record_fate(ruling["id"], "overrule", actor_kind="manager", now_ms=NOW+1)
                except BaseException as exc:
                    errors.append(exc)
            worker = threading.Thread(target=record_fate)
            worker.start()
            worker.join(timeout=5)
            assert not worker.is_alive() and not errors
        elif invalidate == "extra_guard":
            seam.extra_guard = lambda snap: False
        elif invalidate is not None:
            with desk.store.write("desk") as tx:
                sql = {
                    "attempt": "UPDATE desk_deliveries SET attempt_seq=attempt_seq+1",
                    "validity": "UPDATE desk_rulings SET state='overruled'",
                    "legacy": "UPDATE desk_deliveries SET legacy_imported=1",
                    "binding": "UPDATE desk_deliveries SET dispatched_message_id='another-attempt'",
                }[invalidate]
                tx.execute(sql)

    transport.host.on_busy = race
    if transport_kind == "injected":
        dispatches, sends = [], []
        def steer(argv, *, on_dispatch):
            for n in (1, 2):
                info = {"conversation": SESSION, "backend": "claude", "message_id": f"busy-retry-{n}",
                        "message_sha256": hashlib.sha256(f"Composed attempt {n}.".encode()).hexdigest()}
                on_dispatch(info)
                dispatches.append(info["message_id"])
                assert raw_delivery(desk, key)["dispatched_message_id"] == info["message_id"]
                try:
                    if n == 1:
                        race()
                        raise SeatBusy("The fixture target began a turn; nothing delivered.", "own_turn")
                    sends.append(info["message_id"])
                    return 0, "Delivered after the host's busy refusal."
                except SeatBusy:
                    continue
        seam.steer_fn = steer

    if invalidate is not None:
        with pytest.raises(DeliveryFenced):
            seam.deliver(key, now_ms=NOW)
        assert len(dispatches) == 1 and sends == []
        current = raw_delivery(desk, key)
        assert current["dispatched_message_id"] == (
            "another-attempt" if invalidate == "binding" else dispatches[0])
    else:
        result = seam.deliver(key, now_ms=NOW)
        assert result.state == "delivered", result.row["receipt_text"]
        assert len(dispatches) == 2 and len(set(dispatches)) == 2 and len(sends) == 1
        assert result.row["dispatched_message_id"] == dispatches[1]
        assert result.row["attempt_seq"] == 1 and result.row["reconcile_checks"] == 0
        assert result.row["retry_count"] == 0 and result.row["last_error"] is None
        if transport_kind == "injected":
            assert result.row["message_sha256"] == hashlib.sha256(b"Composed attempt 2.").hexdigest()


def test_direct_persisted_binding_is_query_only_for_a_separate_attempt(desk, ruling_payload):
    seed_run(desk)
    _, delivery, _ = issue(desk, ruling_payload)
    key = delivery["delivery_key"]
    first = DeliverySeam(desk)
    row = bound(first, key)
    other = DeliverySeam(desk, steer_fn=lambda *a, **kw: pytest.fail("Another attempt resent a bound message."),
                         look_fn=lambda *a: Native("delivered", "", "Final composed message."))
    with pytest.raises(DeliveryFenced):
        other._on_dispatch(row, NOW)({"conversation": SESSION, "backend": "claude", "message_id": "foreign"})
    result = other.deliver(key, now_ms=NOW+1)
    assert result.state == "delivered" and result.row["dispatched_message_id"] == "native-1"
    assert result.row["attempt_seq"] == 1


@pytest.mark.parametrize("kind", ["ruling_to_manager", "card_notice"])
def test_default_direct_manager_deliveries_ask_primary_and_bind_before_send(
        desk, ruling_payload, default_direct_transport, kind):
    import oc_steer
    transport = default_direct_transport
    seed_run(desk)
    if kind == "ruling_to_manager":
        _, delivery, _ = issue(desk, ruling_payload, outcome="to-manager")
        with desk.store.write("desk") as tx:
            tx.execute("UPDATE desk_deliveries SET target_address='role:primary' WHERE delivery_key=?",
                       (delivery["delivery_key"],))
        delivery = raw_delivery(desk, delivery["delivery_key"])
    else:
        issue(desk, ruling_payload, outcome="to-dan")
        _, delivery = desk.finish_run(RUN, card_notice_payload={"message_text": "One card notice."}, now_ms=NOW)
    transport.record["role"] = "Manager"
    transport.host.key = delivery["delivery_key"]
    seam = DeliverySeam(desk)
    result = seam.deliver(delivery["delivery_key"], now_ms=NOW)
    assert result.state == "delivered", result.row["receipt_text"]
    voice, _ = seam._voice(delivery)
    assert not voice["rules"] and voice["under"] is None
    ns, = transport.seen
    assert ns.manager == "primary" and ns.program is None and ns.asks and not ns.rules and ns.under is None
    assert ns.queue and ns.desk == "001"
    assert len(transport.host.sent) == 1
    assert oc_steer.DESK_PERMISSION not in transport.host.sent[0]
    assert transport.caller["kind"] == "unknown" and transport.verify_calls == []
    assert "Manager-Session-" not in transport.host.sent[0]


@pytest.mark.parametrize("outcome", ["settled", "going-ahead", "decided", "returned"])
def test_default_direct_program_voice_and_permission(desk, ruling_payload, default_direct_transport, outcome):
    import oc_steer
    seed_run(desk)
    _, delivery, _ = issue(desk, ruling_payload, outcome=outcome)
    transport = default_direct_transport
    transport.host.key = delivery["delivery_key"]
    seam = DeliverySeam(desk)
    voice, _ = seam._voice(delivery)
    result = seam.deliver(delivery["delivery_key"], now_ms=NOW)
    assert result.state == "delivered", result.row["receipt_text"]
    ns, = transport.seen
    rules = outcome != "returned"
    assert ns.program == "program:[ap:TE5SN4]" and ns.manager is None
    assert ns.rules == voice["rules"] == rules and ns.asks != rules
    assert ns.under == voice["under"] == (oc_steer.DESK_PERMISSION if rules else None)
    assert len(transport.host.sent) == 1
    assert transport.caller["conversation"] is None and transport.verify_calls == []
    assert "Manager-Session-" not in transport.host.sent[0]


@pytest.mark.parametrize("run_label,voice_label,number", [
    (None, None, None), ("Desk", None, None), ("Desk-unknown", None, None),
    (None, "Desk-unknown", None), ("Desk-017", None, "017"), (None, "Desk-023", "023"),
    ("Desk-000", None, "000"), (None, "Desk-1", "1"),
])
@pytest.mark.parametrize("outcome", ["settled", "going-ahead", "decided", "returned", "to-manager", "card_notice"])
def test_default_direct_numeric_labels_or_definite_pre_send_failure(
        desk, ruling_payload, default_direct_transport, run_label, voice_label, number, outcome):
    seed_run(desk)
    if outcome == "card_notice":
        issue(desk, ruling_payload, outcome="to-dan")
        _, delivery = desk.finish_run(RUN, card_notice_payload={"message_text": "One card notice."}, now_ms=NOW)
    else:
        _, delivery, _ = issue(desk, ruling_payload, outcome=outcome)
    with desk.store.write("desk") as tx:
        tx.execute("UPDATE desk_runs SET desk_label=?", (run_label,))
        tx.execute("UPDATE desk_deliveries SET voice_label=?", (voice_label,))
        if outcome in ("to-manager", "card_notice"):
            tx.execute("UPDATE desk_deliveries SET target_address='role:primary'")
    transport = default_direct_transport
    transport.host.key = delivery["delivery_key"]
    if outcome in ("to-manager", "card_notice"):
        transport.record["role"] = "Manager"
    result = DeliverySeam(desk).deliver(delivery["delivery_key"], now_ms=NOW)
    assert transport.caller["kind"] == "unknown" and transport.caller["conversation"] is None
    assert transport.verify_calls == []
    if number is None:
        assert result.state == "failed" and result.row["delivery_native_state"] == "failed"
        assert "numeric Desk label" in result.row["last_error"]
        assert result.row["receipt_text"].startswith("NOT SENT:")
        assert result.row["dispatched_message_id"] is None and result.row["retry_count"] == 1
        assert transport.seen == [] and transport.host.sent == [] and transport.host.dispatches == []
    else:
        assert result.state == "delivered", result.row["receipt_text"]
        ns, = transport.seen
        assert ns.desk == number
        assert len(transport.host.sent) == 1
        assert "Manager-Session-" not in transport.host.sent[0]


def test_delivery_module_has_no_legacy_desk_dependency():
    import engine.desk.delivery as module
    source = Path(module.__file__).read_text(encoding="utf-8")
    assert "import oc_desk" not in source and "oc_desk." not in source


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
