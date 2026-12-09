"""P3 E2.6: the reaping line keeps the host's lifecycle facts separate from the watch queue's."""
from __future__ import annotations

import oc_managers
import pytest


def room_health(**changes):
    closes = {"populated_by": "w1-g", "closes_in_flight": {"claude": 1, "neon": 2, "opencode": 0},
              "close_stuck": [], "release_stuck": [],
              "host_durability": {"status": "ok", "unhealthy": [], "syncer_lag": False}}
    closes.update(changes)
    return {"ok": True, "data": {"status": "ok", "closes": closes}}


def test_reaping_line_joins_host_lifecycle_and_meta_queue():
    got = oc_managers.reaping_health(
        {"reaping": {"items_open": 3, "oldest_item_s": 120}},
        health={"lifecycle": {"resident": {"job": 5, "manager": 1}, "past_grace": {"count": 2, "by_class": {"job": 2}}}},
        room_health=room_health())
    assert got["resident"] == {"job": 5, "manager": 1} and got["past_grace"]["count"] == 2
    assert got["items_open"] == 3 and got["oldest_item_s"] == 120
    assert got["line"] == "Reaping: resident 6 · past grace 2 · watch items 3 · oldest 120 s"
    assert oc_managers.public({"reaping": got}) == {"reaping": got}


def test_an_unavailable_host_or_queue_is_not_zero():
    got = oc_managers.reaping_health({"error": "unavailable"}, health={}, room_health={})
    assert "resident unknown" in got["line"] and "watch items unknown" in got["line"]
    assert got["ok"] is False and got["available"] is False and got["degraded"] is True
    assert got["close_stuck"] is None and "close evidence unavailable" in got["line"]


def test_stores_and_reaping_survive_together_in_text_and_json():
    from test_oc_managers import state

    value = state()
    value["workflowy_size"] = {"line": "Workflowy: fixture"}
    value["stores"] = {"line": "Stores: 2 lines crossed · oldest item 60 s"}
    value["reaping"] = oc_managers.reaping_health(
        {"reaping": {"items_open": 3, "oldest_item_s": 120}},
        health={"lifecycle": {"resident": {"job": 5}, "past_grace": {"count": 1}}}, room_health=room_health())
    text = oc_managers.render(value)
    assert "\nWorkflowy: fixture\n" + value["stores"]["line"] + "\n" + value["reaping"]["line"] + "\n" in text
    public = oc_managers.public(value)
    assert public["stores"] == value["stores"] and public["reaping"] == value["reaping"]


@pytest.mark.parametrize("changes,key,value", [
    ({"close_stuck": [{"session_id": "cc-one"}]}, "close_stuck", 1),
    ({"release_stuck": [{"generation": 1}, {"generation": 2}]}, "release_stuck", 2),
    ({"host_durability": {"status": "degraded", "unhealthy": [], "syncer_lag": True}},
     "host_durability_unhealthy", True),
    ({"host_durability": {"status": "ok", "unhealthy": [{"last_error": "host_unreachable"}]}},
     "host_durability_unhealthy", True),
])
def test_fault_projection_is_numeric_and_non_green(changes, key, value):
    original = room_health(**changes)
    got = oc_managers.reaping_health({}, health={}, room_health=original)
    assert got[key] == value
    assert got["ok"] is False and got["degraded"] is True and "⚠" in got["line"]
    assert got["closes_in_flight"] == {"claude": 1, "neon": 2, "opencode": 0}
    assert isinstance(original["data"]["closes"]["close_stuck"], list)


@pytest.mark.parametrize("evidence", [
    {}, {"ok": False, "data": None},
    room_health(host_durability={"status": "unknown", "unhealthy": []}),
    room_health(close_stuck=0), room_health(closes_in_flight={"claude": []}),
])
def test_unreadable_or_malformed_room_evidence_never_becomes_clean(evidence):
    got = oc_managers.reaping_health({}, health={}, room_health=evidence)
    assert got["ok"] is False and got["degraded"] is True
    assert got["available"] is False


def test_missing_lifecycle_telemetry_is_not_a_green_overall_reaping_answer():
    got = oc_managers.reaping_health({}, health={}, room_health=room_health())
    assert got["close_stuck"] == got["release_stuck"] == 0
    assert got["resident"] is None and got["ok"] is False
    assert got["degraded"] is True and "lifecycle telemetry unavailable" in got["line"]
