"""P3 E2.6: the reaping line keeps the host's lifecycle facts separate from the watch queue's."""
from __future__ import annotations

import oc_managers


def test_reaping_line_joins_host_lifecycle_and_meta_queue():
    got = oc_managers.reaping_health(
        {"reaping": {"items_open": 3, "oldest_item_s": 120}},
        health={"lifecycle": {"resident": {"job": 5, "manager": 1}, "past_grace": {"count": 2, "by_class": {"job": 2}}}})
    assert got["resident"] == {"job": 5, "manager": 1} and got["past_grace"]["count"] == 2
    assert got["items_open"] == 3 and got["oldest_item_s"] == 120
    assert got["line"] == "Reaping: resident 6 · past grace 2 · watch items 3 · oldest 120 s"
    assert oc_managers.public({"reaping": got}) == {"reaping": got}


def test_an_unavailable_host_or_queue_is_not_zero():
    got = oc_managers.reaping_health({"error": "unavailable"}, health={})
    assert "resident unknown" in got["line"] and "watch items unknown" in got["line"]


def test_stores_and_reaping_survive_together_in_text_and_json():
    from test_oc_managers import state

    value = state()
    value["workflowy_size"] = {"line": "Workflowy: fixture"}
    value["stores"] = {"line": "Stores: 2 lines crossed · oldest item 60 s"}
    value["reaping"] = oc_managers.reaping_health(
        {"reaping": {"items_open": 3, "oldest_item_s": 120}},
        health={"lifecycle": {"resident": {"job": 5}, "past_grace": {"count": 1}}})
    text = oc_managers.render(value)
    assert "\nWorkflowy: fixture\n" + value["stores"]["line"] + "\n" + value["reaping"]["line"] + "\n" in text
    public = oc_managers.public(value)
    assert public["stores"] == value["stores"] and public["reaping"] == value["reaping"]
