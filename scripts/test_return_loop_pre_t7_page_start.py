"""U2-P3-L1: a PAGE start receipt is accounting, never its worker's completion."""
from __future__ import annotations

import json

import pytest

import test_engine_switchboard as base
from engine.switchboard import actions, return_actions, return_lanes, watches
from test_engine_switchboard import T0
from test_switchboard_return_lanes import COND, P, arm_request, lanes_board  # noqa: F401


@pytest.mark.parametrize("socket", ["[ap:NEWJOB]", None])
def test_late_page_start_row_never_targets_its_running_worker(lanes_board, socket):
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    worker = "ses_new_page_worker"
    request = arm_request(targets=[{"job": "main", "label": "job:main", "kind": "seat",
                                   "session": worker, "socket": socket}])
    sb.returns.arm(request, by=COND, now=T0)
    page = actions.intend(store, "run_page", event=None, rule="page:created-job", program=P, now=T0)
    receipt = {"outcome": "completed", "starts": {"main": {"status": "running", "target": worker}},
               "produce": {"sockets": {"main": socket} if socket else {}}}

    with store.once(page["key"]) as act:
        return_lanes._finish_page_jobs(store, page, act, [], receipt, program=P, now=T0 + 1)
    row, = store.read("SELECT * FROM sb_actions WHERE rule='page:created-job:main'")
    assert row["target"] == (socket or "main")
    assert row["state"] == "done" and json.loads(row["evidence"])["target"] == worker
    event, = [e for e in store.events() if e.get("kind") == "action.done" and e.get("action") == "start_seat"]
    assert event["session"] != worker
    sb.step(T0 + 2)
    watch, = [w for w in watches.live(store) if w.get("rule") == "return_route"]
    assert not return_lanes._episode_records(watch)
    assert not [s for s in spawns if s["kind"] == "route_return"]

    base.ended(store, worker, subject="NEWJOB", at=T0 + 3)
    sb.step(T0 + 4)
    assert len([s for s in spawns if s["kind"] == "route_return"]) == 1
    # Reconciliation adopts the same accounting row; it neither starts nor finishes it again.
    with store.once(page["key"]) as act:
        return_lanes._finish_page_jobs(store, page, act, [], receipt, program=P, now=T0 + 5)
    assert len([e for e in store.events() if e.get("kind") == "action.done"
                and e.get("action") == "start_seat"]) == 1
