"""W1-C P2 acceptance: honest check-in coverage and the public liveness seam."""
from __future__ import annotations

import pytest

from engine.door import Door, Native
from engine.seats import Seats, address, clock, health, queue, watch
from fixtures.w1_fixtures import (
    T0, make_card1, make_holder_live_callback, make_meta_store, plant_heartbeat,
)


CLAUDE = "cc-11111111-0000-4000-8000-000000000001"
OPENCODE = "ses_w1c_acceptance_holder"
NEON = "agy-22222222-0000-4000-8000-000000000002"
PRIMARY = "cc-33333333-0000-4000-8000-000000000003"
SUBJECT = "cc-44444444-0000-4000-8000-000000000004"
BACKENDS = [pytest.param(CLAUDE, id="claude"), pytest.param(OPENCODE, id="opencode"),
            pytest.param(NEON, id="neon")]


class _SendAdapter:
    """The external delivery endpoint; intent and receipt behavior remain real."""

    backend = "claude"

    def __init__(self):
        self.sent = []
        self.next_id = 0

    def mint(self):
        self.next_id += 1
        return f"w1c-p2-message-{self.next_id}"

    def send(self, session, message, *, message_id, stamp, when):
        self.sent.append({"session": session, "message": message, "message_id": message_id, "when": when})
        return Native("delivered", "The test adapter accepted the message.", message)

    def look(self, session, message_id):
        hit = next((row for row in self.sent
                    if row["session"] == session and row["message_id"] == message_id), None)
        return Native("delivered", "The test adapter retained the message.", hit["message"]) if hit else None


@pytest.fixture
def stores():
    """Track each real in-memory store so the tests leave no open connections."""
    opened = []

    def make(**kwargs):
        store = make_meta_store(**kwargs)
        opened.append(store)
        return store

    yield make
    for store in opened:
        store.close()


def _holder_card(session, case, *, at=T0):
    if case == "unindexed":
        return None
    if case == "closed":
        options = {"close_state": "closed"} if session.startswith("ses_") else {"owner_gone": True, "occupied": False}
        return make_card1(session, phase="done", updated_at=at, **options)
    if case == "forgotten":
        return make_card1(session, forgotten=True, updated_at=at)
    phase = {"open": "running", "starting": "starting", "gone": "gone", "unknown": "unknown"}[case]
    return make_card1(session, phase=phase, updated_at=at)


def _seats(store):
    adapter = _SendAdapter()
    return Seats(store, door=Door(store, {backend: adapter for backend in
                                       ("claude", "opencode", "antigravity")})), adapter


@pytest.fixture
def watch_scene(stores):
    """Build real indexed evidence and standing tenures without starting any session."""
    def make(*, session=CLAUDE, case="open", now=T0, started_at=None, heartbeat=True, due=True, silent=False):
        card = _holder_card(session, case, at=now)
        backend = "opencode" if session.startswith("ses_") else "antigravity" if session.startswith("agy-") else "claude"
        store = stores(
            sessions=[card] if card is not None else [],
            seats_tenures=[
                {"role": "watch", "session": session, "title": "The watch",
                 "started_at": now - 7200 if started_at is None else started_at},
                {"role": "primary", "session": PRIMARY, "title": "The primary", "started_at": now - 7200},
            ],
            heartbeat_at=now if heartbeat else None,
            silent_feeds=(backend,) if silent else (),
            now=now,
        )
        seats, adapter = _seats(store)
        if due:
            clock.record_done(store, "watch", "check-in", next_at=now + 1800, now=now - 60)
        return seats, adapter, make_holder_live_callback(store)
    return make


@pytest.fixture
def no_host(monkeypatch):
    """Count attempts as well as raising, including calls swallowed by production catches."""
    import oc_backend
    import oc_standing
    calls = []

    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("An external host read is forbidden in this test.")

    monkeypatch.setattr(oc_standing, "read_session", forbidden)
    monkeypatch.setattr(oc_backend, "connect", forbidden)
    return calls


def _old_todo(store, *, now=T0):
    return watch.raise_item(store, {
        "key": [SUBJECT, 1, "envelope_unreviewed"], "reason": "envelope_unreviewed",
        "raised_at": now - 7200, "disposed": None, "detail": {"class": "job", "program": None},
    }, source="card")


def _notices(adapter):
    return [row for row in adapter.sent if "WATCH COVERAGE NOTICE" in row["message"]]


def test_old_watch_todo_keeps_coverage_and_sends_no_primary_notice(watch_scene):
    """T12: Reach the backlog bug through the compatible API, not a missing keyword."""
    seats, adapter, live = watch_scene()
    assert live(CLAUDE) is True
    _old_todo(seats.store)
    reading = seats.health("watch", now=T0)
    health.coverage_step(seats, now=T0)
    row = health.coverage(seats.store)
    assert reading.state == "covering"
    assert row["covering"] == 1
    assert _notices(adapter) == []


def test_watch_backlog_facts_and_reaping_age_are_preserved(watch_scene):
    """T13: Preserve queue facts and old-item visibility independently of the changed state."""
    seats, _, _ = watch_scene()
    _old_todo(seats.store)
    reading = seats.health("watch", now=T0)
    assert reading.facts["open"] == 0
    assert reading.facts["unhandled"] == 1
    counts = watch.reaping(seats.store, at=T0)
    assert counts["items_open"] == 1
    assert counts["oldest_item_s"] >= 7200


def test_late_check_in_changes_coverage_and_notifies_primary_once(watch_scene):
    """T14: Preserve late-check-in detection, the primary notice, and its idempotent key."""
    seats, adapter, _ = watch_scene()
    health.coverage_step(seats, now=T0)
    initial = health.coverage(seats.store)
    assert initial["covering"] == 1 and _notices(adapter) == []
    clock.record_done(seats.store, "watch", "check-in", next_at=T0 - 660, now=T0 - 720)
    reading = seats.health("watch", now=T0)
    health.coverage_step(seats, now=T0)
    health.coverage_step(seats, now=T0)
    row = health.coverage(seats.store)
    assert reading.state == "overdue"
    assert row["covering"] == 0 and row["revision"] > initial["revision"]
    notices = _notices(adapter)
    assert len(notices) == 1 and notices[0]["session"] == PRIMARY
    key = f"watch:coverage:{row['revision']}:{PRIMARY}"
    receipt = seats.door.receipt(key)
    assert receipt is not None and receipt.key == key and receipt.state == "delivered"


def test_missing_keeper_beat_is_unknown_with_empty_facts(watch_scene):
    """T15: An otherwise healthy watch cannot cover before the first keeper heartbeat."""
    seats, _, _ = watch_scene(heartbeat=False)
    reading = seats.health("watch", now=T0)
    health.coverage_step(seats, now=T0)
    row = health.coverage(seats.store)
    assert reading.state == "unknown"
    assert reading.facts == {}
    assert row["covering"] == 0


@pytest.mark.parametrize("age, state", [(health.STALE_AFTER, "covering"), (health.STALE_AFTER + 1, "unknown")],
                         ids=["at-bound", "past-bound"])
def test_keeper_staleness_uses_the_existing_strict_boundary(watch_scene, age, state):
    """T16: Preserve the strict greater-than keeper freshness boundary."""
    seats, _, _ = watch_scene()
    assert seats.health("watch", now=T0 + age).state == state


@pytest.mark.parametrize("role, state", [("primary", "unknown"), ("watch", "stopped"), ("inbox", "stopped"),
                                       ("allocator", "stopped")], ids=["adopted", "elected", "held", "stood-down"])
def test_missing_holders_keep_the_existing_role_states(stores, role, state):
    """T17: A fresh keeper does not change existing absent-holder and stand-down states."""
    tenures = [{"role": "allocator", "session": CLAUDE, "started_at": T0 - 7200}] if role == "allocator" else []
    store = stores(seats_tenures=tenures, now=T0, heartbeat_at=T0)
    seats, _ = _seats(store)
    if role == "allocator":
        seats.stand_down("allocator", now=T0, tell=False)
    assert seats.health(role, now=T0).state == state


@pytest.mark.parametrize("session", BACKENDS)
@pytest.mark.parametrize("case", ["starting", "open", "closed"])
@pytest.mark.parametrize("entry", ["seats", "module"])
def test_real_indexed_starting_open_and_closed_holders_cover(watch_scene, session, case, entry):
    """T18: The genuinely new keyword carries real resumable lifecycle evidence."""
    seats, _, live = watch_scene(session=session, case=case)
    assert live(session) is True
    if entry == "seats":
        reading = seats.health("watch", now=T0, check_host=False, holder_live=live)
    else:
        reading = health.health(seats, "watch", now=T0, check_host=False, holder_live=live)
    assert reading.state == "covering"
    assert reading.facts["alive"] is True


@pytest.mark.parametrize("session", BACKENDS)
@pytest.mark.parametrize("case", ["gone", "forgotten"])
def test_real_ended_holder_is_overdue_and_notifies_primary(watch_scene, session, case):
    """T19: Real ended evidence makes coverage overdue and sends the existing keyed primary notice."""
    seats, adapter, live = watch_scene(session=session, case=case)
    assert live(session) is False
    reading = seats.health("watch", now=T0, holder_live=live)
    health.coverage_step(seats, now=T0, holder_live=live)
    health.coverage_step(seats, now=T0, holder_live=live)
    row = health.coverage(seats.store)
    assert reading.state == "overdue" and reading.facts["alive"] is False
    assert row["covering"] == 0
    notices = _notices(adapter)
    assert len(notices) == 1 and notices[0]["session"] == PRIMARY
    key = f"watch:coverage:{row['revision']}:{PRIMARY}"
    assert seats.door.receipt(key).state == "delivered"


@pytest.mark.parametrize("session", BACKENDS)
@pytest.mark.parametrize("case", ["unindexed", "unknown", "silent"])
def test_real_unread_holder_is_unknown_on_the_first_reading(watch_scene, session, case):
    """T20: Unknown index evidence fails closed on the first reading and first coverage pass."""
    seats, _, live = watch_scene(session=session, case="open" if case == "silent" else case, silent=case == "silent")
    assert live(session) is None
    reading = seats.health("watch", now=T0, holder_live=live)
    assert reading.state == "unknown" and reading.facts["alive"] is None
    health.coverage_step(seats, now=T0, holder_live=live)
    row = health.coverage(seats.store)
    assert row["state"] == "unknown" and row["covering"] == 0


def test_raising_holder_callback_fails_closed_without_escaping(watch_scene):
    """T21: An exception from the named injection seam is unread evidence, not a crash."""
    seats, _, _ = watch_scene()

    def unread(session):
        raise RuntimeError("The fixture reader cannot read its evidence.")

    reading = seats.health("watch", now=T0, holder_live=unread)
    assert reading.state == "unknown" and reading.facts["alive"] is None
    health.coverage_step(seats, now=T0, holder_live=unread)
    assert health.coverage(seats.store)["covering"] == 0


def test_legacy_host_probe_none_is_unknown(watch_scene):
    """T22: The existing host-only seam must not turn unread liveness into covering."""
    seats, _, _ = watch_scene()
    reading = seats.health("watch", now=T0, check_host=True,
                           alive=lambda session: (None, "The external host has no reading."))
    assert reading.state == "unknown"
    assert reading.facts["alive"] is None


@pytest.mark.parametrize("live, state", [(True, "covering"), (False, "overdue")], ids=["live", "ended"])
def test_legacy_host_true_and_false_keep_their_existing_states(watch_scene, live, state):
    """T23: Preserve the existing host-only True and False outcomes."""
    seats, _, _ = watch_scene()
    reading = seats.health("watch", now=T0, check_host=True,
                           alive=lambda session: (live, "The external host supplied a reading."))
    assert reading.state == state and reading.facts["alive"] is live


@pytest.mark.parametrize("case, state, covering", [("open", "covering", 1), ("gone", "overdue", 0),
                                                  ("unindexed", "unknown", 0)])
def test_coverage_step_uses_the_injected_index_reader_without_host_rpc(watch_scene, no_host, case, state, covering):
    """T24: The new coverage keyword carries real Meta evidence without a host probe."""
    seats, _, live = watch_scene(case=case)
    assert live(CLAUDE) is {"open": True, "gone": False, "unindexed": None}[case]
    health.coverage_step(seats, now=T0, holder_live=live)
    row = health.coverage(seats.store)
    assert row["state"] == state and row["covering"] == covering
    assert no_host == []


@pytest.mark.parametrize("case, state", [("gone", "overdue"), ("unindexed", "unknown")])
def test_seats_step_threads_holder_liveness_from_world(watch_scene, no_host, case, state):
    """T25: The existing world argument must reach the real coverage evaluator."""
    seats, _, live = watch_scene(case=case)
    assert live(CLAUDE) is {"gone": False, "unindexed": None}[case]
    report = seats.step(T0, world={"holder_live": live})
    assert report["errors"] == []
    row = health.coverage(seats.store)
    assert row["state"] == state and row["covering"] == 0
    assert no_host == []


@pytest.mark.parametrize("row_exists", [False, True], ids=["missing-row", "null-due"])
@pytest.mark.parametrize("offset", [-1, 0], ids=["before-bound", "at-bound"])
def test_missing_wake_due_is_allowed_through_the_initial_bound(watch_scene, row_exists, offset):
    """T26: Missing wake scheduling does not fail before the contract's initial period expires."""
    seats, _, _ = watch_scene(started_at=T0, due=False)
    if row_exists:
        clock.ensure(seats.store)
        with seats.store.write("seats") as tx:
            clock.write(tx, "watch", "check-in", due_at=None)
    every = next(d.every for d in seats.roles.role("watch").duties if d.name == "check-in")
    now = T0 + every + clock.LATE_AFTER + offset
    plant_heartbeat(seats.store, at=now)
    assert seats.health("watch", now=now).state == "covering"


@pytest.mark.parametrize("row_exists", [False, True], ids=["missing-row", "null-due"])
def test_missing_wake_due_past_initial_bound_is_unknown(watch_scene, row_exists):
    """T27: A missing due time must not cover forever after the initial period."""
    seats, _, _ = watch_scene(started_at=T0, due=False)
    if row_exists:
        clock.ensure(seats.store)
        with seats.store.write("seats") as tx:
            clock.write(tx, "watch", "check-in", due_at=None)
    every = next(d.every for d in seats.roles.role("watch").duties if d.name == "check-in")
    now = T0 + every + clock.LATE_AFTER + 1
    plant_heartbeat(seats.store, at=now)
    reading = seats.health("watch", now=now)
    health.coverage_step(seats, now=now)
    assert reading.state == "unknown"
    assert health.coverage(seats.store)["covering"] == 0


def test_old_inbox_undisposed_item_still_routes_to_primary(stores):
    """T28: Preserve inbox backlog gating and the existing manager fallback."""
    store = stores(seats_tenures=[{"role": "inbox", "session": CLAUDE, "started_at": T0 - 7200}],
                   now=T0, heartbeat_at=T0)
    seats, _ = _seats(store)
    queue.admit(store, "inbox", {"state": "new", "sender": "A program"}, now=T0 - 1260)
    reading = seats.health("inbox", now=T0)
    assert reading.state == "overdue"
    assert reading.facts["unhandled"] == 1
    assert address.manager_role(reading.state) == "primary"


@pytest.mark.parametrize("world", [None, {}], ids=["omitted-world", "empty-world"])
def test_health_and_step_remain_compatible_when_holder_live_is_omitted(watch_scene, no_host, world):
    """T29: Preserve the existing optional-callback API and host-free keeper coverage path."""
    seats, _, _ = watch_scene()
    assert seats.health("watch", now=T0).state == "covering"
    report = seats.step(T0) if world is None else seats.step(T0, world=world)
    assert report["errors"] == []
    assert health.coverage(seats.store)["covering"] == 1
    assert no_host == []


def test_watch_fallback_and_inbox_routing_remain_distinct(stores):
    """T52: Sharing the inbox holder does not make watch coverage read the inbox queue."""
    store = stores(
        sessions=[make_card1(CLAUDE)],
        seats_tenures=[{"role": "inbox", "session": CLAUDE, "title": "The inbox", "started_at": T0 - 7200}],
        now=T0, heartbeat_at=T0,
    )
    seats, _ = _seats(store)
    clock.record_done(store, "watch", "check-in", next_at=T0 + 1800, now=T0 - 60)
    queue.admit(store, "inbox", {"state": "new", "sender": "A program"}, now=T0 - 1260)
    watch_reading = seats.health("watch", now=T0)
    inbox_reading = seats.health("inbox", now=T0)
    assert seats.holder("watch").session == CLAUDE
    assert watch_reading.state == "covering" and watch_reading.facts["through"] == "inbox"
    assert inbox_reading.state == "overdue" and address.manager_role(inbox_reading.state) == "primary"
