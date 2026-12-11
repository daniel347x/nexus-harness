"""Immutable W7-P2 acceptance tests: locked rev 4 §4.4.1–2 and §9.2."""
from __future__ import annotations

from concurrent.futures import Future
import copy
import json

import pytest

import session_card
from engine.meta import Meta, closes
from engine.room import Room
from engine.store import Store
from fixtures.w1_fixtures import make_meta_store


HOST_KEYS = {
    "status", "present", "stale", "polled_at", "age_s", "observer_active", "lifecycle_active",
    "forget_neon", "antigravity_native", "lifecycle", "lifecycle_memory", "lifecycle_memory_at",
    "lifecycle_memory_stale",
}


def healthy():
    return {
        "lifecycle": {"sessions": 0},
        "antigravity": {"observer": {"active": True}, "native": {"executions": 0}},
        "implemented": ["forget_neon"],
        "lifecycle_memory": {"rss_bytes": 0, "sessions": 0},
    }


def disk_store(tmp_path, *, now=1000.0):
    seeded = make_meta_store(now=now, heartbeat_at=now)
    path = seeded.backup(tmp_path / "engine.sqlite3")
    seeded.close()
    return Store.open(path)


class PollDoor:
    def __init__(self):
        self.calls = []

    def begin_health(self, *, lifecycle_memory=False):
        future = Future()
        self.calls.append((lifecycle_memory, future))
        return future


def poller(store):
    door = PollDoor()
    return closes.Close(store, meta=Meta(store, feeds={}), door=door), door


def memo(store):
    return closes._memo(store, "health")


def test_door_forwards_memory_flag_only_on_request_and_submits_off_loop(tmp_path, monkeypatch):
    import engine.door as door_module
    with disk_store(tmp_path) as store:
        door = door_module.Door(store)
        calls, submitted = [], []
        monkeypatch.setenv("OC_ENGINE_SENDS", "on")
        monkeypatch.setattr(door_module, "_host_lifecycle",
                            lambda method, **kwargs: calls.append((method, kwargs)) or healthy())
        door.lifecycle_health(timeout=3.0)
        door.lifecycle_health(timeout=4.0, lifecycle_memory=True)
        assert calls == [("health", {"timeout": 3.0}),
                         ("health", {"timeout": 4.0, "lifecycle_memory": True})]
        monkeypatch.setattr(door, "_submit",
                            lambda method, **kwargs: submitted.append((method, kwargs)) or "future")
        assert door.begin_health(lifecycle_memory=True) == "future"
        assert submitted == [(door.lifecycle_health, {"lifecycle_memory": True})]


def test_poll_health_memory_cadence_carry_and_started_at(tmp_path):
    with disk_store(tmp_path) as store:
        close, door = poller(store)
        close._poll_health(1000.0, None)
        assert door.calls[0][0] is True, "the first off-loop health poll requests memory"
        door.calls[0][1].set_result(healthy())
        close._poll_health(1010.0, None)
        assert memo(store)["polled_at"] == 1000.0
        assert memo(store)["lifecycle_memory_at"] == 1000.0
        assert door.calls[1][0] is False
        base_only = healthy()
        base_only.pop("lifecycle_memory")
        door.calls[1][1].set_result(base_only)
        close._poll_health(1899.0, None)
        assert memo(store)["lifecycle_memory"] == {"rss_bytes": 0, "sessions": 0}
        assert memo(store)["lifecycle_memory_at"] == 1000.0
        assert door.calls[2][0] is False
        door.calls[2][1].set_result(base_only)
        close._poll_health(1900.0, None)
        assert door.calls[3][0] is True, "refresh at 900 seconds, not on every keeper pass"


@pytest.mark.parametrize("result", [{"error": "host_unreachable"}, {"error": "actuators_off"}, None, "bad host reply"])
def test_poll_health_error_clears_all_previous_host_and_memory_fields(tmp_path, result):
    with disk_store(tmp_path) as store:
        close, door = poller(store)
        close._poll_health(1000.0, healthy())
        close._poll_health(1005.0, None)
        door.calls[-1][1].set_result(result)
        close._poll_health(1015.0, None)
        value = memo(store)
        assert value.get("error")
        assert value["polled_at"] == 1005.0
        for key in ("lifecycle", "antigravity", "implemented", "lifecycle_memory", "lifecycle_memory_at"):
            assert value[key] is None


def test_poll_health_exception_and_requested_memory_omission_fail_closed(tmp_path):
    with disk_store(tmp_path) as store:
        close, door = poller(store)
        close._poll_health(1000.0, None)
        door.calls[-1][1].set_exception(OSError("synthetic host transport failure"))
        close._poll_health(1010.0, None)
        assert memo(store)["error"] and memo(store)["polled_at"] == 1000.0
        assert door.calls[-1][0] is True
        value = healthy()
        value.pop("lifecycle_memory")
        door.calls[-1][1].set_result(value)
        close._poll_health(1020.0, None)
        assert memo(store)["lifecycle_memory"] is None
        assert memo(store)["lifecycle_memory_at"] is None
        assert memo(store)["lifecycle_memory_error"] == "missing"


def test_supplied_health_invalidates_in_flight_future_and_clears_on_error(tmp_path):
    with disk_store(tmp_path) as store:
        close, door = poller(store)
        close._poll_health(1000.0, None)
        old = door.calls[-1][1]
        supplied = healthy()
        supplied["lifecycle"] = {"source": "new explicit observation"}
        close._poll_health(1010.0, supplied)
        old.set_result({**healthy(), "lifecycle": {"source": "late old poll"}})
        close._poll_health(1011.0, None)
        assert memo(store)["lifecycle"] == supplied["lifecycle"]
        assert memo(store)["polled_at"] == 1010.0
        close._poll_health(1012.0, {"error": "actuators_off"})
        for key in ("lifecycle", "antigravity", "implemented", "lifecycle_memory", "lifecycle_memory_at"):
            assert memo(store)[key] is None


@pytest.mark.parametrize("age, retained", [(3599.0, True), (3601.0, False), (-31.0, False)])
def test_supplied_base_health_preserves_only_fresh_memory(tmp_path, age, retained):
    with disk_store(tmp_path) as store:
        close, _ = poller(store)
        close._poll_health(1000.0, healthy())
        value = healthy()
        value.pop("lifecycle_memory")
        close._poll_health(1000.0 + age, value)
        assert (memo(store)["lifecycle_memory"] is not None) is retained
        assert (memo(store)["lifecycle_memory_at"] is not None) is retained


def test_room_health_expires_after_2h_stopped_keeper(tmp_path, monkeypatch):
    with disk_store(tmp_path) as store:
        close, _ = poller(store)
        close._poll_health(1000.0, healthy())
        path = store.path
    # No Close loop exists after this point. The persisted wall-clock observation
    # survives reopening; only the read clock advances, exactly as on a quiet host.
    with Store.reader(path) as reader:
        meta = Meta(reader, feeds={}, clock=lambda: 8200.0)

        def forbidden(*args, **kwargs):
            raise AssertionError("Room.health must not make any host RPC")

        monkeypatch.setattr(meta, "_port", forbidden)
        statements = []
        reader.db.set_trace_callback(statements.append)
        room = Room.over(reader, meta=meta, clock=lambda: 8200.0)
        answer = room.health()
        assert "host" in answer["data"], "host projection belongs at data.host"
        host = answer["data"]["host"]
        assert set(host) == HOST_KEYS
        assert host["present"] is False and host["stale"] is True
        assert host["observer_active"] is False and host["lifecycle_active"] is False
        assert host["forget_neon"] is False and host["antigravity_native"] is None
        assert host["lifecycle_memory"] is None and host["lifecycle_memory_stale"] is True
        assert host["polled_at"] == 1000.0 and host["age_s"] == 7200.0
        assert not any(sql.lstrip().upper().startswith(
            ("BEGIN", "INSERT", "UPDATE", "DELETE", "CREATE", "ALTER")) for sql in statements)


@pytest.mark.parametrize("age, keeper_stale, marker, present", [
    (120.0, False, None, True), (120.01, False, None, False),
    (-30.0, False, None, True), (-30.01, False, None, False),
    (0.0, True, None, False), (0.0, False, "restore_pending", False),
    (0.0, False, "restore_marker_corrupt", False),
])
def test_host_projection_exact_freshness_keeper_and_restore_predicate(tmp_path, age, keeper_stale, marker, present):
    with disk_store(tmp_path) as store:
        assert hasattr(closes, "host_health_view"), "W7 requires the read-time host projection"
        value = {**healthy(), "polled_at": 1000.0, "lifecycle_memory_at": 1000.0}
        closes._remember(store, "health", value, 1000.0)
        host = closes.host_health_view(store, now=1000.0 + age, keeper_stale=keeper_stale,
                                      store_restore_marker=marker)
        assert set(host) == HOST_KEYS
        assert host["present"] is present and host["stale"] is (not present)
        assert host["observer_active"] is present
        assert (host["lifecycle_memory"] is not None) is present


@pytest.mark.parametrize("timestamp", [True, False, None, "1000", float("inf"), float("nan")])
def test_host_projection_rejects_nonfinite_boolean_or_non_numeric_timestamp(tmp_path, timestamp):
    with disk_store(tmp_path) as store:
        assert hasattr(closes, "host_health_view")
        closes._remember(store, "health", {**healthy(), "polled_at": timestamp,
                                         "lifecycle_memory_at": timestamp}, 1000.0)
        host = closes.host_health_view(store, now=1000.0, keeper_stale=False, store_restore_marker=None)
        assert host["present"] is False and host["polled_at"] is None and host["age_s"] is None
        assert host["lifecycle_memory"] is None


def test_room_host_exact_fresh_shape_and_memory_expires_independently(tmp_path):
    with disk_store(tmp_path, now=5000.0) as store:
        assert hasattr(closes, "host_health_view")
        closes._remember(store, "health", {**healthy(), "polled_at": 5000.0,
                                         "lifecycle_memory_at": 1000.0}, 5000.0)
        host = Room.over(store, meta=Meta(store, feeds={}), clock=lambda: 5000.0).health()["data"]["host"]
        assert set(host) == HOST_KEYS
        assert host["status"] == "ok" and host["present"] is True
        assert host["observer_active"] is True and host["lifecycle_active"] is True and host["forget_neon"] is True
        assert host["lifecycle"] == healthy()["lifecycle"]
        assert host["antigravity_native"] == healthy()["antigravity"]["native"]
        assert host["lifecycle_memory"] is None and host["lifecycle_memory_at"] is None
        assert host["lifecycle_memory_stale"] is True


@pytest.mark.parametrize("gone", [False, True])
def test_claude_incident_unpersisted_is_a_card_fault_and_assessment_code(gone):
    from claude_headless.card_writer import claude_card
    record = {"execution_id": "cc-w7-incident", "generation": 1, "owner": "gone" if gone else "host",
              "state": "exited" if gone else "ready", "incident_unpersisted": True,
              "native_session_state": "idle", "last_input_uuid": "input-1",
              "last_outcome": {"input": "input-1", "outcome": "succeeded"}}
    before = copy.deepcopy(record)
    card = claude_card(record, live=(not gone, None, False, None))
    assert {"code": "incident_unpersisted", "detail": "host incident did not persist"} in card["faults"]
    assert "infrastructure_error" not in {fault["code"] for fault in card["faults"]}
    assessment = session_card.assess(card, context={"coverage_state": "ok"}, now=1000.0)
    assert any(isinstance(c, dict) and set(c) == {"code", "subtype", "detail"} and c["code"] == "incident_unpersisted" and c["subtype"] is None for c in assessment["diagnostics"]["codes"])
    assert record == before


@pytest.mark.parametrize("durability, uncertain", [(None, False), ("verified", False), ("unhealthy", True), ("pending", True)])
def test_neon_defensive_durability_fault_without_protocol_reason(durability, uncertain):
    from claude_headless.card_writer import neon_card
    record = {"execution_id": "agy-w7-durable", "generation": 1, "owner": "gone", "state": "exited",
              "own_turn": "idle", "durability": durability}
    card = neon_card(record, source={}, delivery={})
    faults = [fault for fault in card["faults"] if fault["code"] == "uncertain_input"]
    assert bool(faults) is uncertain
    if uncertain:
        assert faults == [{"code": "uncertain_input", "detail": f"durability={durability!r}"}]
