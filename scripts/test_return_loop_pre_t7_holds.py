"""U2U3-L4 / U2F-L5: recipient holds rest, and return CLI evidence is scoped."""
from __future__ import annotations

import json

import pytest

import oc_switchboard
import test_engine_switchboard as base
from engine.switchboard import Switchboard, actions, return_actions, return_lanes, watches
from test_switchboard_return_lanes import (COND, P, T0, arm_request, child_on_lanes_board, done_turn,  # noqa: F401
                                           lanes_board, no_live_observation_file, no_live_return_evidence,
                                           route_child)


def test_held_return_rests_without_a_recipient_or_while_off_then_resumes_its_original_action(
        lanes_board, child_on_lanes_board, monkeypatch):
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})
    sb.world["alert"] = lambda text, **kw: {"delivery": "batch"}
    meta.conductor = None
    sb.returns.arm(arm_request(), by=COND, now=T0)
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 1)
    sb.step(T0 + 2)
    original, = [s for s in spawns if s["kind"] == "route_return"]
    row = return_actions._row(store, original["id"], by_id=True)
    route_child(store, row, now=T0 + 3, turn=done_turn())
    assert watches.view(store.read("SELECT * FROM sb_watches WHERE rule='return_route'")[0])["episode"]["hold"]
    before = len(spawns)

    return_actions.settle(store, row["key"], alive=lambda claim: False,
                          spawner=sb.world["spawn_action"], now=T0 + 4)
    for now in (T0 + 5, T0 + 10, T0 + 15):
        sb.step(now)
    assert len(spawns) == before
    sb.off(by="test", why="the program is off", program=P)
    meta.conductor = COND
    sb.step(T0 + 20)
    assert len(spawns) == before
    sb.on(by="test", why="the same program is on", program=P)
    sb.step(T0 + 25)
    resumed = [s for s in spawns[before:] if s["kind"] == "route_return"]
    assert [s["id"] for s in resumed] == [row["id"]]
    return_actions.run(row["id"], store=store, now=T0 + 26)
    assert len(adapter.sent) == 1 and adapter.sent[0][0] == COND
    assert return_actions._row(store, row["id"], by_id=True)["state"] == "done"


@pytest.mark.parametrize("content", [None, "{not JSON"])
def test_return_arm_file_read_errors_are_malformed_input(lanes_board, monkeypatch, tmp_path, content):
    monkeypatch.setattr(Switchboard, "open", lambda: lanes_board[0])
    path = tmp_path / "request.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    assert oc_switchboard.main(["return-arm", "--file", str(path), "--json"]) == 2


def test_return_status_filters_actions_and_pending_before_the_display_window(lanes_board, monkeypatch, capsys):
    sb, store = lanes_board[:2]
    own = actions.intend(store, "run_page", event=None, rule="own-old-action", program=P, now=T0)
    return_actions.intend_once(store, own)
    for n in range(55):
        other = actions.intend(store, "run_page", event=None, rule=f"other-action-{n}",
                               program="[ap:OTHER1]", now=T0 + n + 1)
        return_actions.intend_once(store, other)
    monkeypatch.setattr(Switchboard, "open", lambda: sb)
    capsys.readouterr()
    assert oc_switchboard.main(["return-status", "--program", P, "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert [row["id"] for row in got["actions"]] == [own["id"]]
    assert [row["key"] for row in got["pending"]] == [own["key"]]
    assert len(sb.returns.status()["actions"]) == 50


def test_route_reconciliation_can_use_the_saved_receipt_when_the_door_row_is_missing(lanes_board):
    sb, store = lanes_board[:2]
    sb.returns.arm(arm_request(), by=COND, now=T0)
    watch, = [w for w in watches.live(store) if w.get("rule") == "return_route"]
    row = actions.intend(store, "route_return", event=None, rule=f"watch:{watch['id']}", program=P, now=T0)
    return_actions.intend_once(store, row)
    episode = {"state": "waking", "route_action": row["id"]}
    return_lanes._save_episode(store, watch["id"], episode, promote=True)
    wake = {"key": "sb:wake:missing-door-row", "receipt": {
        "state": "delivered", "message_id": "the-saved-input", "session": COND}}
    with store.once(row["key"]) as act:
        return_lanes._settle_route_reconcile(sb, store, row, act, watch, episode, wake, {}, now=T0 + 1)
    done = return_actions._row(store, row["id"], by_id=True)
    assert done["state"] == "done" and done["evidence"]["message_id"] == "the-saved-input"
    assert done["evidence"]["session"] == COND
