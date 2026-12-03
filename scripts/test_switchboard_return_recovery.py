"""Independent P4 correction regressions; native and Workflowy effects stay in temporary fixtures.

Recovery closes the original engine connection and reconstructs the board on Store.open().
The fake native backend deliberately survives that caller restart.
"""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

import conductor_bookkeeping as B
from engine.door import Door, Native
from engine.store import Store
from engine.switchboard import Switchboard, actions, commitments, digest, return_actions, return_lanes, watches
from seat_turn import TurnEnd
import test_engine_switchboard as base
from test_engine_switchboard import Meta, Seats, T0
from test_switchboard_return_actions import RoutingAdapter, first_input_fixture
from test_switchboard_return_lanes import arm_request, claim_action

P, COND = base.P, base.COND
REAL_SEAT_EVIDENCE = B.seat_return_evidence
REAL_RELAY_EVIDENCE = B.relay_return_evidence


def completed(user="input-A", idle="idle-A"):
    return TurnEnd("done", None, (), {
        "messages": [{"id": user, "type": "user", "text": "The exact awaited input."},
                     {"id": "call-" + idle, "type": "assistant", "text": "An unmatched return.",
                      "time": {"created": 2000, "completed": 2500}},
                     {"id": idle, "type": None, "text": "An unmatched return.", "time": {"created": 3000}}],
        "idle": {"id": idle}})


class Lab:
    def __init__(self, monkeypatch):
        self.mp = monkeypatch
        self.adapter = RoutingAdapter()
        self.spawns = []
        self.turn = completed()
        self.policy = {"conductor_fork": "off"}
        self.store = Store.open()
        self._board()
        self.sb.on(by="test", why="A temporary fixture program.", program=P)
        self.sb.step(T0 - 10)
        monkeypatch.setattr(return_lanes, "BOARD", lambda store: self.sb)
        monkeypatch.setattr(return_lanes, "NOTE_READER", lambda handle: "")
        monkeypatch.setattr(return_lanes, "TURN_END", lambda session: self.turn)
        monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: self.policy)
        monkeypatch.setattr(B, "seat_return_evidence", lambda target, *, program: {
            "program": program, "return_id": "return-" + self.turn.evidence["idle"]["id"],
            "completion_id": self.turn.evidence["idle"]["id"], "returned_at": "2026-12-02T00:00:00Z"})
        monkeypatch.setattr(B, "relay_return_evidence", lambda *args, **kw: None)
        # An in-process interruption leaves a foreign dead claimant, not this test runner's own live PID.
        monkeypatch.setattr(return_actions, "_witness", lambda pid: {"pid": 99000001, "start": 424242})

    def _board(self):
        def spy(store, row, *, now=None):
            self.spawns.append(row["id"])
            return return_actions.annotate(store, row["id"], spawn={"pid": 99000002, "start": 1}) or row
        quiet = {"look": lambda target: {"phase": "running"}, "settle": lambda now: {},
                 "ring": lambda *args: None, "alert": lambda *args, **kw: {"delivery": "batch"}}
        self.sb = Switchboard(self.store, Seats(Door(self.store, {"claude": self.adapter})), Meta(),
                              world={**quiet, "spawn_action": spy, "note": lambda handle: ""})

    def reopen(self):
        self.store.close()
        self.store = Store.open()
        self._board()

    def arm(self, operation="operation-A", input_id="input-A", now=T0):
        request = arm_request(operation=operation)
        request["targets"][0]["input_id"] = input_id
        return self.sb.returns.arm(request, by=COND, now=now)["watches"][0]

    def event(self, now=T0 + 60):
        base.ended(self.store, "ses_worker", subject="WORK01", at=now)
        self.sb.step(now + 1)
        return self.spawns[-1] if self.spawns else None

    def run(self, row_id, now=T0 + 62, **kw):
        return return_actions.run(row_id, store=self.store, now=now, alive=lambda claim: False, **kw)

    def watch(self, watch_id):
        return watches.view(self.store.read("SELECT * FROM sb_watches WHERE id=?", (watch_id,))[0])

    def row(self, row_id):
        return return_actions._row(self.store, row_id, by_id=True)

    def owner(self, watch_id, return_id):
        return claim_action(self.store, rule="provider-owner-" + return_id,
                            returns=[{"watch": watch_id, "return_id": return_id}])


@pytest.fixture()
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    value = Lab(monkeypatch)
    yield value
    value.store.close()


def test_p4chk_01a_duplicate_completion_keeps_notice_identity(lab):
    lab.adapter.state = "uncertain"
    watch = lab.arm()
    route = lab.event()
    lab.run(route)
    original = copy.deepcopy(lab.watch(watch)["episode"])
    wake, = lab.store.read("SELECT * FROM sb_actions WHERE kind='wake'")
    with lab.store.once(wake["key"]) as once:
        message_id = once.intent["message_id"]
    lab.reopen()
    lab.event(T0 + 70)
    if lab.spawns[-1] != route:
        lab.run(lab.spawns[-1], now=T0 + 72)
    assert lab.watch(watch)["episode"]["event"] == original["event"], "A duplicate replaced the original claim."
    assert lab.watch(watch)["episode"]["returned_at"] == original["returned_at"]
    assert lab.watch(watch)["episode"]["return_id"] == original["return_id"]
    assert len(lab.store.read("SELECT * FROM sb_actions WHERE kind='wake'")) == 1
    with lab.store.once(wake["key"]) as once:
        assert once.intent["message_id"] == message_id
    assert len(lab.adapter.sent) == 1


def test_p4chk_01b_only_a_new_arm_can_own_a_later_completion(lab, monkeypatch):
    watch = lab.arm()
    owner = lab.owner(watch, "return-idle-A")
    monkeypatch.setattr(return_lanes, "PROVIDER_LOADER", lambda sb: SimpleNamespace(
        route=lambda context: {"route": "owned", "action": owner}))
    lab.policy = {}
    route = lab.event()
    lab.run(route)
    previous = copy.deepcopy(lab.watch(watch)["episode"])
    lab.turn = completed("unarmed-input", "unarmed-idle")
    lab.event(T0 + 70)
    assert lab.spawns[-1] == route, "An old one-shot watch claimed an unarmed completion."
    assert lab.arm("operation-B", "input-B", T0 + 80) == watch
    lab.turn = completed("input-B", "idle-B")
    lab.policy = {"conductor_fork": "off"}
    lab.event(T0 + 90)
    assert lab.spawns[-1] != route, "The owned watch swallowed a completion armed after ownership."
    lab.run(lab.spawns[-1], now=T0 + 92)
    current = lab.watch(watch)
    assert current["episode"]["return_id"] == "return-idle-B"
    assert len(lab.adapter.sent) == 1
    assert previous in list((current.get("return_episodes") or {}).values()), "The prior owner record was destroyed."
    assert current["episode"]["snapshot"]["identity"]["last_user"] == "input-B"


def test_p4chk_02_malformed_owner_falls_back_visibly(lab, monkeypatch):
    lab.arm()
    lab.policy = {}
    monkeypatch.setattr(return_lanes, "PROVIDER_LOADER", lambda sb: SimpleNamespace(
        route=lambda context: {"route": "owned", "action": []}))
    route = lab.event()
    lab.run(route)
    assert len(lab.adapter.sent) == 1, "A malformed action stranded the route instead of reaching lane 2."
    assert lab.row(route)["state"] == "done"
    assert "action" in lab.row(route)["receipt"]["boundary"]["reason"]


def test_p4chk_03_durable_owner_survives_before_owned_record(lab, monkeypatch):
    watch = lab.arm()
    lab.policy = {}
    owner = lab.owner(watch, "return-idle-A")
    monkeypatch.setattr(return_lanes, "PROVIDER_LOADER", lambda sb: SimpleNamespace(
        route=lambda context: {"route": "owned", "action": owner}))
    update = watches.update

    def interrupted(store, wid, **fields):
        if (fields.get("episode") or {}).get("state") == "owned":
            raise KeyboardInterrupt("After the ownership predicate, before the watch write.")
        return update(store, wid, **fields)

    route = lab.event()
    with monkeypatch.context() as m:
        m.setattr(watches, "update", interrupted)
        with pytest.raises(KeyboardInterrupt):
            lab.run(route)
    assert lab.watch(watch)["episode"]["state"] == "claimed"
    lab.reopen()
    lab.policy = {"conductor_fork": "off"}
    lab.run(route, now=T0 + 90)
    assert lab.adapter.sent == [], "A durable owner was replaced by U2's default wake."
    assert lab.watch(watch)["episode"]["owner"] == {"action": owner}


def test_p4chk_04_real_relay_owner_shape_is_consumed(lab, monkeypatch):
    state = {"series": "[ap:SERIES]", "outcome": "completed", "ended": 1796256000}
    monkeypatch.setattr("oc_relay.SeriesStore", lambda series: SimpleNamespace(read=lambda: dict(state)))
    monkeypatch.setattr(B, "relay_return_evidence", REAL_RELAY_EVIDENCE)
    request = arm_request(targets=[{"kind": "relay", "series": "[ap:SERIES]", "job": "main", "label": "job:main"}])
    watch = lab.sb.returns.arm(request, by=COND, now=T0)["watches"][0]
    lab.sb.world.update(series_state=lambda series: dict(state), series_owner_alive=lambda state: False)
    lab.sb.step(T0 + 60)
    lab.run(lab.spawns[-1])
    expected = REAL_RELAY_EVIDENCE("[ap:SERIES]", program=P)
    assert lab.watch(watch)["episode"].get("return_id") == expected["return_id"], "The real terminal shape was rejected."


def test_p4chk_05_authored_input_beats_two_agreeing_later_reads(lab, monkeypatch):
    watch = lab.arm(input_id="input-X")
    lab.turn = completed("input-Y", "idle-Y")
    monkeypatch.setattr(B, "seat_return_evidence", REAL_SEAT_EVIDENCE)
    monkeypatch.setattr("oc_seat.wait_phase", lambda session: ("done", lab.turn.evidence["messages"], "Own idle."))
    monkeypatch.setattr("oc_client.oc_get", lambda path: {"time": {"created": 1000}})
    lab.policy = {}
    owner = lab.owner(watch, REAL_SEAT_EVIDENCE("ses_worker", program=P)["return_id"])
    monkeypatch.setattr(return_lanes, "PROVIDER_LOADER", lambda sb: SimpleNamespace(
        route=lambda context: {"route": "owned", "action": owner}))
    lab.run(lab.event())
    episode = lab.watch(watch)["episode"]
    assert not episode.get("return_id"), "Two later reads replaced the authored awaited input."
    assert len(lab.adapter.sent) == 1
    assert "no established return id" in lab.row(lab.spawns[-1])["receipt"]["boundary"]["reason"]
    assert lab.watch(watch)["return_arms"]["operation-A:job:main"]["target"]["input_id"] == "input-X"


def test_p4chk_06_snapshot_precedes_identity_and_replay_keeps_clock(lab, monkeypatch):
    watch = lab.arm()
    seen = []
    real_owner = REAL_SEAT_EVIDENCE
    monkeypatch.setattr("oc_seat.wait_phase", lambda session: ("done", lab.turn.evidence["messages"], "Own idle."))
    monkeypatch.setattr("oc_client.oc_get", lambda path: {"time": {"created": 1000}})

    def owner(session, *, program):
        seen.append(copy.deepcopy(lab.watch(watch).get("episode") or {}))
        return real_owner(session, program=program)

    monkeypatch.setattr(B, "seat_return_evidence", owner)
    route = lab.event()
    with monkeypatch.context() as m:
        m.setattr(return_lanes, "_boundary", lambda *args, **kw: (_ for _ in ()).throw(
            KeyboardInterrupt("Before the first boundary.")))
        with pytest.raises(KeyboardInterrupt):
            lab.run(route)
    original = copy.deepcopy(lab.watch(watch)["episode"])
    lab.reopen()
    lab.turn = completed("input-B", "idle-B")
    contexts = []
    lab.policy = {}
    monkeypatch.setattr(return_lanes, "PROVIDER_LOADER", lambda sb: SimpleNamespace(
        route=lambda context: contexts.append(context) or {"route": "conductor", "reason": "Judgment is needed."}))
    lab.run(route, now=T0 + 120)
    recovered = lab.watch(watch)["episode"]
    assert seen[0].get("snapshot"), "The native witness was not durable before U1's identity read."
    assert recovered["snapshot"]["identity"] == original["snapshot"]["identity"]
    assert recovered["return_id"] == original["return_id"]
    assert recovered["returned_at"] == original["returned_at"]
    assert contexts[0]["episode"]["generation"] == original["snapshot"]["identity"]

