"""Independent P4 correction regressions; native and Workflowy effects stay in temporary fixtures.

Recovery closes the original engine connection and reconstructs the board on Store.open().
The fake native backend deliberately survives that caller restart.
"""
from __future__ import annotations

import copy
import contextlib
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

import conductor_bookkeeping as B
from engine.door import Door, Native
from engine.store import Store, patience
from engine.switchboard import Switchboard, actions, commitments, digest, return_actions, return_lanes, watches
from seat_turn import TurnEnd
import test_engine_switchboard as base
from test_engine_switchboard import Meta, Seats, T0
from test_switchboard_return_actions import RoutingAdapter, first_input_fixture
from test_switchboard_return_lanes import arm_request, claim_action

P, COND = base.P, base.COND
REAL_SEAT_EVIDENCE = B.seat_return_evidence


@pytest.fixture(autouse=True)
def no_live_observation_file(tmp_path, monkeypatch):
    """No child of these tests may reach the live projection under HOME: the seam (production None) is pointed at
    the test's own temporary path (contract §6.12's gotcha)."""
    monkeypatch.setattr(return_lanes, "OBSERVATION_FILE", lambda program: str(tmp_path / "returns.jsonl"))


def completed(user="input-A", idle="idle-A"):
    """A completed OpenCode turn in its real message shape: the awaited input, the assistant's text item, the closing
    idle marker."""
    return TurnEnd("done", None, (), {
        "messages": [{"id": user, "type": "user", "text": "The exact awaited input."},
                     {"id": "call-" + idle, "type": "assistant",
                      "content": [{"type": "text", "text": "An unmatched return."}],
                      "time": {"created": 2000, "completed": 2500}},
                     {"id": idle, "type": "idle", "time": {"created": 3000}}],
        "idle": {"id": idle, "type": "idle"}})


def native_turn_seam(monkeypatch, lab):
    """U1's real seat-return owner reads the shared turn adapter, not the retired ``oc_seat.wait_phase``: the seam is
    ``seat_turn.turn_end`` (the same one positional target) and it answers the test's current ``lab.turn``."""
    import seat_turn
    monkeypatch.setattr(seat_turn, "turn_end", lambda target, **kw: lab.turn)


def _migrated_relay_series(lab, *, ended: float):
    """One migrated relay series in the lab's own store, written through its typed owner (never a JSON file)."""
    from engine.relay import schema as relay_schema
    from engine.relay.store import RelayStore
    relay_schema.ensure(lab.store)
    with lab.store.write("relay") as tx:
        tx.execute("INSERT OR REPLACE INTO relay_meta(key, value) VALUES ('migrated_at', ?)", (str(T0 - 100),))
    relay = RelayStore(lab.store)
    relay.create_series(
        "[ap:SERIES]", program_ap=P, standing_prompt_ap="[ap:PROMPT]",
        standing_prompt_sha256="a" * 64, worktree_path="/w/tree", scratch_path=None,
        branch="erd/test", base_sha="1" * 40, head_sha="1" * 40, started_at=T0 - 100)
    relay.finish_series("[ap:SERIES]", outcome_code=0, outcome_reason="completed", outcome_detail="Done",
                        finished_at=ended)
    return relay


def _typed_relay_evidence(lab):
    """U1's relay evidence over the typed projection: the stopped series' own outcome and ended clock."""
    def evidence(series, *, program, observed_at=None):
        state = return_lanes._series_state(series, store=lab.store)
        if not state.get("outcome") or not state.get("ended"):
            return None
        return {"program": program, "return_id": B._digest([program, state["series"], state["ended"], state["outcome"]]),
                "returned_at": B._utc(state["ended"]), "kind": "relay", "series": series,
                "completion_basis": "The relay owner's terminal outcome and ended clock"}
    return evidence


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
    lab.reopen()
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


def test_p4chk_01b_unreadable_candidate_retains_its_armed_completion(lab, monkeypatch):
    watch = lab.arm()
    owner = lab.owner(watch, "return-idle-A")
    lab.policy = {}
    monkeypatch.setattr(return_lanes, "PROVIDER_LOADER", lambda sb: SimpleNamespace(
        route=lambda context: {"route": "owned", "action": owner}))
    lab.run(lab.event())
    lab.arm("operation-B", "input-B", T0 + 80)
    lab.turn = TurnEnd("unknown", None, ("The native witness is temporarily unreadable.",), {})
    candidate = lab.event(T0 + 90)
    lab.run(candidate, now=T0 + 92)
    assert lab.watch(watch).get("pending_episode"), "The unreadable newly armed completion lost its owner."
    lab.reopen()
    lab.turn = completed("input-B", "idle-B")
    lab.policy = {"conductor_fork": "off"}
    lab.run(candidate, now=T0 + 100)
    assert lab.watch(watch)["episode"]["return_id"] == "return-idle-B"
    assert len(lab.adapter.sent) == 1


def test_p4chk_01b_failed_owner_does_not_subscribe_to_unarmed_work(lab, monkeypatch):
    watch = lab.arm()
    owner = lab.owner(watch, "return-idle-A")
    lab.policy = {}
    monkeypatch.setattr(return_lanes, "PROVIDER_LOADER", lambda sb: SimpleNamespace(
        route=lambda context: {"route": "owned", "action": owner}))
    close = return_lanes._close
    def interrupted(store, row, act, state, evidence, **kw):
        if (evidence.get("boundary") or {}).get("route") == "owned":
            raise KeyboardInterrupt("The owned watch write landed but the route close did not.")
        return close(store, row, act, state, evidence, **kw)
    route = lab.event()
    with monkeypatch.context() as m:
        m.setattr(return_lanes, "_close", interrupted)
        with pytest.raises(KeyboardInterrupt):
            lab.run(route)
    actions.finish(lab.store, lab.row(owner), "failed", evidence={}, now=T0 + 80)
    lab.reopen()
    lab.run(route, now=T0 + 90)
    lab.turn = completed("unarmed-input", "unarmed-idle")
    before = len(lab.spawns)
    lab.event(T0 + 100)
    assert len(lab.spawns) == before, "A cleared old owner claimed a later input that nobody armed."
    assert lab.adapter.sent == []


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
    _migrated_relay_series(lab, ended=1796256000)
    monkeypatch.setattr(B, "relay_return_evidence", _typed_relay_evidence(lab))
    request = arm_request(targets=[{"kind": "relay", "series": "[ap:SERIES]", "job": "main", "label": "job:main"}])
    watch = lab.sb.returns.arm(request, by=COND, now=T0)["watches"][0]
    lab.sb.step(T0 + 60)
    lab.run(lab.spawns[-1])
    expected = B.relay_return_evidence("[ap:SERIES]", program=P)
    assert lab.watch(watch)["episode"].get("return_id") == expected["return_id"], "The typed terminal shape was rejected."


def test_p4chk_01b_rearmed_relay_keeps_both_terminal_episodes(lab, monkeypatch):
    series = "[ap:SERIES]"
    first = 1796256000.0
    relay = _migrated_relay_series(lab, ended=first)
    # U1's id and clock are the same typed terminal basis the lane itself reads: series, outcome and ended.
    monkeypatch.setattr(B, "relay_return_evidence", _typed_relay_evidence(lab))
    monkeypatch.setattr(return_lanes, "_series_owner_alive", lambda state: False)
    targets = [{"kind": "relay", "series": series, "job": "main", "label": "job:main"}]
    watch = lab.sb.returns.arm(arm_request(operation="relay-A", targets=targets), by=COND, now=T0)["watches"][0]
    owner = lab.owner(watch, B.relay_return_evidence(series, program=P)["return_id"])
    lab.policy = {}
    monkeypatch.setattr(return_lanes, "PROVIDER_LOADER", lambda sb: SimpleNamespace(
        route=lambda context: {"route": "owned", "action": owner}))
    lab.sb.step(T0 + 60)
    lab.run(lab.spawns[-1])
    original = copy.deepcopy(lab.watch(watch)["episode"])
    count = len(lab.spawns)
    relay.finish_series(series, outcome_code=0, outcome_reason="completed", finished_at=first + 30)
    lab.sb.step(T0 + 70)
    assert len(lab.spawns) == count
    assert lab.sb.returns.arm(arm_request(operation="relay-B", targets=targets), by=COND,
                              now=T0 + 80)["watches"] == [watch]
    relay.finish_series(series, outcome_code=0, outcome_reason="completed", finished_at=first + 60)
    lab.reopen()
    lab.policy = {"conductor_fork": "off"}
    lab.sb.step(T0 + 90)
    assert len(lab.spawns) == count + 1, "The old owned relay episode swallowed a newly armed terminal stop."
    lab.run(lab.spawns[-1], now=T0 + 92)
    episode = lab.watch(watch)["episode"]
    state = return_lanes._series_state(series, store=lab.store)
    assert episode["return_id"] == B.relay_return_evidence(series, program=P)["return_id"]
    assert episode["snapshot"]["identity"] == {
        "kind": "relay", "series": series, "outcome": state["outcome"], "ended": state["ended"]}
    assert original in (lab.watch(watch).get("return_episodes") or {}).values()
    assert len(lab.adapter.sent) == 1


def test_p4chk_05_authored_input_beats_two_agreeing_later_reads(lab, monkeypatch):
    watch = lab.arm(input_id="input-X")
    lab.turn = completed("input-Y", "idle-Y")
    monkeypatch.setattr(B, "seat_return_evidence", REAL_SEAT_EVIDENCE)
    native_turn_seam(monkeypatch, lab)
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
    native_turn_seam(monkeypatch, lab)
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


def replay_native_episode(lab, monkeypatch):
    watch = lab.arm()
    monkeypatch.setattr(B, "seat_return_evidence", REAL_SEAT_EVIDENCE)
    native_turn_seam(monkeypatch, lab)
    monkeypatch.setattr("oc_client.oc_get", lambda path: {"time": {"created": 1000}})
    route = lab.event()
    with monkeypatch.context() as m:
        m.setattr(return_lanes, "_boundary", lambda *args, **kw: (_ for _ in ()).throw(KeyboardInterrupt()))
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
    return original, lab.watch(watch)["episode"], contexts


def test_p4chk_06_replay_keeps_the_original_witness(lab, monkeypatch):
    before, after, _ = replay_native_episode(lab, monkeypatch)
    assert after["snapshot"]["identity"] == before["snapshot"]["identity"], "Replay read a different native turn."
    assert after["return_id"] == before["return_id"]


def test_p4chk_06_replay_keeps_the_original_clock(lab, monkeypatch):
    before, after, _ = replay_native_episode(lab, monkeypatch)
    assert after["returned_at"] == before["returned_at"], "Replay replaced the return's original clock."


def test_p4chk_06_context_generation_names_the_claimed_witness(lab, monkeypatch):
    before, _, contexts = replay_native_episode(lab, monkeypatch)
    assert contexts[0]["episode"]["generation"] == before["snapshot"]["identity"], (
        "The OpenCode completion generation was not named by its claimed witness.")


def interrupted_start(lab):
    c = commitments.make(lab.store, program=P, socket="[ap:WORK02]", watch=None, agent="quick-opus55-max",
                         command=["quick", "--agent", "quick-opus55-max", "--socket", "[ap:WORK02]",
                                  "--program", P, "--no-wait"], made_by=COND, rule="return_start",
                         body={"after": "cc-author", "author_socket": None}, now=T0)
    row = actions.intend(lab.store, "run_return_start", event=None, commitment=c["id"], program=P,
                         target="[ap:WORK02]", now=T0)
    creates = []

    def create(argv, env):
        creates.append((argv, env))
        raise KeyboardInterrupt("The create reply was lost.")

    with pytest.raises(KeyboardInterrupt):
        lab.run(row["id"], dispatch={"run_return_start": lambda s, r, a, **kw: return_lanes.start_action(
            s, r, a, runner=create, sessions_on=lambda socket: [], now=kw.get("now"))})
    return c, row, creates


def test_p4chk_07a_unreadable_start_keeps_its_working_owner(lab, monkeypatch, tmp_path):
    c, row, creates = interrupted_start(lab)
    reads = []

    def unread(socket, **kw):
        reads.append(socket)
        raise LookupError("The socket is temporarily unreadable.")

    monkeypatch.setattr(actions, "_sessions_on", unread)
    lab.run(row["id"], now=T0 + 70)
    lab.reopen()
    native = first_input_fixture(monkeypatch, tmp_path, "ses_original", delivered=True, mid="original-message")
    monkeypatch.setattr(actions, "_sessions_on", lambda socket, **kw: ["ses_original"])
    lab.run(row["id"], now=T0 + 90)
    start = actions.start_of(lab.store, c["id"])
    assert start["state"] == "done", "The closed parent never re-read the original session."
    assert start["evidence"]["adopted"] == "ses_original"
    assert len(creates) == 1 and reads and native["sends"] == []
    assert native["record"]["message_id"] == "original-message"
    lab.sb.step(T0 + 100)
    # W1: the started worker's watch carries its adopted native session, on its socket
    opened = [w for w in watches.live(lab.store) if (w.get("return_target") or {}).get("socket") == "[ap:WORK02]"]
    assert len(opened) == 1 and opened[0]["target"] == "ses_original"
    assert opened[0]["return_target"]["session"] == "ses_original"


def test_p4chk_07a_native_read_error_is_rechecked_without_replacement(lab, monkeypatch, tmp_path):
    import oc_client
    c, row, creates = interrupted_start(lab)
    native = first_input_fixture(monkeypatch, tmp_path, "ses_original", delivered=True, mid="original-message")
    monkeypatch.setattr(actions, "_sessions_on", lambda socket, **kw: ["ses_original"])
    wire = native["wire"]

    def unread(method, path, body=None, timeout=60):
        if method == "GET" and path.rstrip("/").endswith("ses_original") and path.count("/") == 3:
            return 500, {"error": "A temporary native read error."}
        return wire(method, path, body, timeout)

    with monkeypatch.context() as m:
        m.setattr(oc_client, "oc_raw", unread)
        lab.run(row["id"], now=T0 + 70)
    lab.reopen()
    lab.run(row["id"], now=T0 + 90)
    start = actions.start_of(lab.store, c["id"])
    assert start["state"] == "done", "A read error closed the owner needed to recheck the same input."
    assert start["evidence"]["adopted"] == "ses_original"
    assert native["record"]["message_id"] == "original-message" and native["sends"] == []
    assert len(creates) == 1


def test_p4chk_07a_first_input_record_probe_error_is_not_acceptance(lab, monkeypatch, tmp_path):
    import oc_seat
    c, row, creates = interrupted_start(lab)
    first_input_fixture(monkeypatch, tmp_path, "ses_original", delivered=True, mid="original-message")
    monkeypatch.setattr(actions, "_sessions_on", lambda socket, **kw: ["ses_original"])
    with monkeypatch.context() as m:
        m.setattr(oc_seat, "first_input_path", lambda session: SimpleNamespace(
            is_file=lambda: (_ for _ in ()).throw(OSError("The first-input record cannot be inspected yet."))))
        lab.run(row["id"], now=T0 + 70)
    assert actions.start_of(lab.store, c["id"])["state"] == "intended", "An unreadable record was treated as acceptance."
    lab.reopen()
    lab.run(row["id"], now=T0 + 90)
    assert actions.start_of(lab.store, c["id"])["evidence"]["adopted"] == "ses_original"
    assert len(creates) == 1


def test_p4chk_07b_attention_notice_survives_unreachable_conductor(lab, monkeypatch, tmp_path):
    import oc_seat
    from test_oc_claude import FakeHost
    c, row, creates = interrupted_start(lab)
    path = oc_seat.first_input_path("cc-original")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"v": 1, "backend": "claude", "session": "cc-original", "socket": "[ap:WORK02]",
                               "message_id": "original-input", "text": "The recorded first input.",
                               "stamp": None, "recorded_at": T0}), encoding="utf-8")
    host = FakeHost(tmp_path)
    calls = []
    monkeypatch.setattr("oc_claude.connect", lambda **kw: host)
    monkeypatch.setattr(host, "call", lambda verb, **kw: calls.append((verb, kw)) or (
        {"status": "uncertain"} if verb == "receipt" else None))
    monkeypatch.setattr(actions, "_sessions_on", lambda socket, **kw: ["cc-original"])
    with monkeypatch.context() as m:
        m.setattr(lab.sb.meta, "program", lambda *args, **kw: (_ for _ in ()).throw(
            LookupError("The Conductor registry is temporarily unreadable.")))
        lab.run(row["id"], now=T0 + 70)
    classified_calls = len(calls)
    lab.reopen()
    lab.run(row["id"], now=T0 + 90)
    assert len(lab.adapter.sent) == 1, "The undelivered attention notice lost its next action."
    assert "not adopted" in lab.adapter.sent[0][1] and "original-input" in lab.adapter.sent[0][1]
    assert actions.start_of(lab.store, c["id"])["state"] == "intended"
    assert len(creates) == 1 and len(calls) == classified_calls, "Attention was automatically classified again."
    spawned = []
    return_actions.settle(lab.store, actions.start_of(lab.store, c["id"])["key"], alive=lambda claim: False,
                          spawner=lambda *args, **kw: spawned.append(args) or {"pid": 999}, now=T0 + 100)
    assert spawned == [], "A delivered escalation still spawned a no-op child on every pass."


def test_p4chk_08_refused_notice_retries_the_same_key(lab):
    lab.adapter.state = "refused"
    watch = lab.arm()
    route = lab.event()
    lab.run(route)
    wake, = lab.store.read("SELECT * FROM sb_actions WHERE kind='wake'")
    assert len(lab.adapter.sent) == 1
    lab.reopen()
    lab.adapter.state = "delivered"
    lab.sb.step(T0 + 90)
    for row_id in list(lab.spawns):
        lab.run(row_id, now=T0 + 92)
    lab.run(route, now=T0 + 94)
    assert len(lab.adapter.sent) == 2, "The refused notice never reached its existing again path."
    wakes = lab.store.read("SELECT * FROM sb_actions WHERE kind='wake'")
    assert len(wakes) == 1 and wakes[0]["key"] == wake["key"] and wakes[0]["state"] == "done"
    assert lab.watch(watch)["state"] == "closed"


def test_p4chk_08_unknown_notice_is_reconciled_never_resent(lab):
    lab.adapter.state = "uncertain"
    watch = lab.arm()
    route = lab.event()
    lab.run(route)
    wake, = lab.store.read("SELECT * FROM sb_actions WHERE kind='wake'")
    with lab.store.once(wake["key"]) as once:
        mid = once.intent["message_id"]
    lab.reopen()
    lab.sb.step(T0 + 200)
    lab.run(route, now=T0 + 201)
    assert len(lab.adapter.sent) == 1
    assert lab.watch(watch)["state"] != "closed"
    with lab.store.once(wake["key"]) as once:
        assert once.intent["message_id"] == mid


def test_p4chk_08_uncollected_snapshot_keeps_the_consumed_event(lab, monkeypatch):
    watch = lab.arm()
    route = lab.event()
    with monkeypatch.context() as m:
        m.setattr(return_lanes, "_snapshot", lambda *args, **kw: (_ for _ in ()).throw(KeyboardInterrupt()))
        with pytest.raises(KeyboardInterrupt):
            lab.run(route)
    original_event = lab.watch(watch)["episode"]["event"]
    lab.reopen()
    lab.run(route, now=T0 + 90)
    assert len(lab.adapter.sent) == 1, "The consumed completion event was discarded with its uncollected snapshot."
    assert lab.watch(watch)["episode"]["event"] == original_event


def interrupted_unsent_wake(lab, monkeypatch, *, nobody=False):
    watch = lab.arm()
    route = lab.event()
    with monkeypatch.context() as m:
        m.setattr(actions, "wake", lambda *args, **kw: (_ for _ in ()).throw(KeyboardInterrupt()))
        with pytest.raises(KeyboardInterrupt):
            lab.run(route)
    wake, = lab.store.read("SELECT * FROM sb_actions WHERE kind='wake'")
    lab.reopen()
    with monkeypatch.context() as m:
        if nobody:
            m.setattr(lab.sb.meta, "program", lambda *args, **kw: SimpleNamespace(
                conductor=None, tenures=(), coverage={}, lifecycle={}))
        else:
            m.setattr(lab.sb.meta, "program", lambda *args, **kw: (_ for _ in ()).throw(LookupError()))
        lab.run(route, now=T0 + 90)
    lab.reopen()
    lab.run(route, now=T0 + 100)
    return watch, wake


def test_p4chk_08_registry_error_keeps_the_original_unsent_wake(lab, monkeypatch):
    watch, wake = interrupted_unsent_wake(lab, monkeypatch)
    assert len(lab.adapter.sent) == 1, "An unreadable registry closed the owner of the existing wake."
    assert lab.row(wake["id"])["key"] == wake["key"] and lab.watch(watch)["state"] == "closed"


def test_p4chk_08_no_current_conductor_keeps_the_original_unsent_wake(lab, monkeypatch):
    watch, wake = interrupted_unsent_wake(lab, monkeypatch, nobody=True)
    assert len(lab.adapter.sent) == 1, "No current Conductor closed the owner of the existing wake."
    assert lab.row(wake["id"])["key"] == wake["key"] and lab.watch(watch)["state"] == "closed"


def test_p4chk_08_repeated_nobody_hold_keeps_one_queued_fact(lab, monkeypatch):
    lab.arm()
    route = lab.event()
    with monkeypatch.context() as m:
        m.setattr(lab.sb.meta, "program", lambda *args, **kw: SimpleNamespace(
            conductor=None, tenures=(), coverage={}, lifecycle={}))
        lab.run(route)
        lab.run(route, now=T0 + 80)
        lab.run(route, now=T0 + 90)
    assert len(digest.queued(lab.store, P)) == 1, "Continuing the same hold queued the same notice repeatedly."


def test_p4chk_08_successor_digest_receipt_finishes_the_held_notice(lab, monkeypatch):
    watch = lab.arm()
    route = lab.event()
    with monkeypatch.context() as m:
        m.setattr(lab.sb.meta, "program", lambda *args, **kw: SimpleNamespace(
            conductor=None, tenures=(), coverage={}, lifecycle={}))
        lab.run(route)
    queued, = digest.queued(lab.store, P)
    lab.sb.digest.take([queued["id"]], "delivered", "successor-original-message")
    lab.reopen()
    lab.run(route, now=T0 + 90)
    assert lab.adapter.sent == [], "A fact already delivered by the successor's message bought a second wake."
    assert lab.watch(watch)["state"] == "closed"
    assert lab.row(route)["receipt"]["digest_receipt"]["key"] == "successor-original-message"


def test_p4chk_09_door_exception_is_not_delivery(lab, monkeypatch):
    watch = lab.arm()
    monkeypatch.setattr(lab.sb.seats.door, "send", lambda *args, **kw: (_ for _ in ()).throw(
        ConnectionError("An ordinary Door failure before any receipt.")))
    route = lab.event()
    lab.run(route)
    assert lab.watch(watch)["state"] != "closed", "A failed action without a receipt was called delivered."
    assert lab.row(route)["state"] == "intended"
    assert "ConnectionError" in json.dumps(lab.row(route)["evidence"])
    lab.reopen()
    lab.run(route, now=T0 + 100)
    assert lab.watch(watch)["state"] != "closed" and lab.adapter.sent == []


def test_p4chk_10_exact_prepared_rows_survive_lost_admission_reply(lab, monkeypatch):
    watch = lab.arm()
    digest.add(lab.store, P, "The earlier factual line.", now=T0)
    original, = digest.queued(lab.store, P)
    prepare = lab.sb.digest.prepare
    snapshots = []

    def between(session, message, **kw):
        mapping = prepare(session, message, **kw)
        snapshots.append(copy.deepcopy(mapping))
        digest.add(lab.store, P, "The earlier factual line.", now=T0 + 63)
        digest.add(lab.store, P, "earlier factual", now=T0 + 64)
        return mapping

    monkeypatch.setattr(lab.sb.digest, "prepare", between)
    lab.adapter.mode = "die-after-admit"
    route = lab.event()
    with pytest.raises(KeyboardInterrupt):
        lab.run(route)
    wake, = lab.store.read("SELECT * FROM sb_actions WHERE kind='wake'")
    with lab.store.once(wake["key"]) as once:
        mid, intent_message = once.intent["message_id"], once.intent["message"]
    before = copy.deepcopy(lab.watch(watch)["episode"])
    lab.reopen()
    taken = []
    take = lab.sb.digest.take

    def owner_take(ids, state, key):
        taken.append((list(ids), state, key))
        return take(ids, state, key)

    monkeypatch.setattr(lab.sb.digest, "take", owner_take)
    lab.run(route, now=T0 + 90)
    queued = digest.queued(lab.store, P)
    assert [r["text"] for r in queued] == ["The earlier factual line.", "earlier factual"], (
        "Rows queued after the actual prepare were taken by text membership.")
    assert snapshots == [{"message": snapshots[0]["message"], "digest_ids": [original["id"]]}]
    assert taken == [([original["id"]], "delivered", wake["key"])]
    assert before["notice"]["key"] == wake["key"] and before["notice"]["prepared"] == snapshots[0]
    assert snapshots[0]["message"] in intent_message
    assert lab.adapter.seen[mid].state == "delivered" and lab.adapter.sent == []
    assert lab.watch(watch)["state"] == "closed"


@pytest.mark.parametrize("state", ["refused", "uncertain"])
def test_p4chk_10_unaccepted_prepared_rows_stay_queued(lab, state):
    lab.adapter.state = state
    watch = lab.arm()
    digest.add(lab.store, P, "A retained fact.", now=T0)
    row, = digest.queued(lab.store, P)
    lab.run(lab.event())
    assert [r["id"] for r in digest.queued(lab.store, P)] == [row["id"]]
    assert lab.watch(watch)["state"] != "closed"


def page_fixture(lab, monkeypatch, tmp_path, *, fail_start=None):
    from test_conductor_bookkeeping_forms import run_block
    from test_oc_step import StepRuntime, full_job, install, start_for
    runtime = StepRuntime(tmp_path / "u1-journal")
    install(runtime, run_block(next=[full_job(key="main"), full_job(key="second")],
                              start=[start_for("main"), start_for("second")]),
            briefing="### Job · main\nThe first job.\n### Job · second\nThe second job.")
    runtime.fail_start = fail_start

    class Seal:
        async def __aenter__(self):
            return runtime

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr("oc_seal.SealClient", Seal)
    monkeypatch.setattr(B, "BookkeepingRuntime", lambda wf: runtime)
    targets = [{"kind": "seat", "session": "ses_" + job, "socket": socket, "job": job, "label": "job:" + job}
               for job, socket in (("main", base.S), ("second", "[ap:SECOND]"))]
    lab.sb.returns.arm(arm_request(operation="page-operation", targets=targets, page="[ap:PAGE]"), by=COND, now=T0)
    # W4: a matched PAGE's row is tagged by the target page's own operation (its run.id) and planned from its note
    monkeypatch.setattr(return_lanes, "NOTE_READER", lambda h: runtime.notes[h][1] if h in runtime.notes else "")
    row = actions.intend(lab.store, "run_page", event=None, rule="page:return-17", program=P, now=T0)
    return_actions.annotate(lab.store, row["id"], process={"page": "[ap:PAGE]", "operation": "return-17",
                                                           "arming_operation": "page-operation"})
    return_actions.intend_once(lab.store, row)
    return row, runtime


def test_p4chk_11_unknown_page_job_has_no_success_sentinel(lab, monkeypatch, tmp_path):
    row, runtime = page_fixture(lab, monkeypatch, tmp_path, fail_start="second")
    lab.run(row["id"])
    jobs = {r["rule"].split(":")[-1]: dict(r) for r in lab.store.read(
        "SELECT * FROM sb_actions WHERE kind='start_seat'")}
    assert jobs["second"]["state"] == "intended"
    lab.reopen()
    lab.sb.step(T0 + 90)
    later = lab.row(jobs["second"]["id"])
    assert later["state"] == "intended", "Ordinary reconciliation turned an unknown PAGE job into done."
    with lab.store.once(later["key"]) as once:
        assert once.outcome is None
    lab.run(row["id"], now=T0 + 100)
    later = lab.row(jobs["second"]["id"])
    assert later["state"] == "done" and later["evidence"]["target"] == "cc-created-2"
    assert runtime.events.count("start main") == runtime.events.count("start second") == 1
    assert lab.row(jobs["main"]["id"])["evidence"]["target"] == "cc-created-1"
    assert runtime.waited and {target for _, target, _ in runtime.waited} >= {"cc-created-1", "cc-created-2"}


def test_p4chk_11_delivered_unknown_escalation_stops_respawning(lab, monkeypatch, tmp_path):
    row, runtime = page_fixture(lab, monkeypatch, tmp_path, fail_start="second")
    async def unknown(compiled, *, journal, job, receipt):
        return {"status": "unknown", "target": runtime.native[job["key"]]["target"], "kind": compiled["owner"]}
    monkeypatch.setattr(runtime, "reconcile_start", unknown)
    lab.run(row["id"])
    lab.reopen()
    lab.run(row["id"], now=T0 + 90)
    assert len(lab.adapter.sent) == 1, "The continuing unknown has no owned escalation."
    assert "cc-created-2" in lab.adapter.sent[0][1]
    spawned = []
    for pending in lab.store.read("SELECT key FROM sb_actions WHERE state='intended'"):
        return_actions.settle(lab.store, pending["key"], alive=lambda claim: False,
                              spawner=lambda *args, **kw: spawned.append(args) or {"pid": 999}, now=T0 + 100)
    assert spawned == [], "A delivered escalation respawned its completed parent."
    assert runtime.events.count("start main") == runtime.events.count("start second") == 1


def test_p4chk_11_attention_notice_recovery_does_not_poll_u1(lab, monkeypatch, tmp_path):
    row, runtime = page_fixture(lab, monkeypatch, tmp_path, fail_start="second")
    reads = []
    async def unknown(compiled, *, journal, job, receipt):
        reads.append(job["key"])
        return {"status": "unknown", "target": runtime.native[job["key"]]["target"], "kind": compiled["owner"]}
    monkeypatch.setattr(runtime, "reconcile_start", unknown)
    lab.run(row["id"])
    lab.reopen()
    with monkeypatch.context() as m:
        m.setattr(lab.sb.meta, "program", lambda *args, **kw: (_ for _ in ()).throw(LookupError()))
        lab.run(row["id"], now=T0 + 90)
    checked = list(reads)
    lab.reopen()
    lab.run(row["id"], now=T0 + 100)
    assert len(lab.adapter.sent) == 1, "The undelivered PAGE attention notice lost its working owner."
    assert reads == checked, "A retained attention notice automatically polled U1 again."
    assert runtime.events.count("start main") == runtime.events.count("start second") == 1


def test_p4chk_12a_page_exceptions_retain_the_exact_operation(lab, monkeypatch, tmp_path):
    row, runtime = page_fixture(lab, monkeypatch, tmp_path)
    read_note = runtime.read_note
    async def unread(handle):
        raise LookupError("The existing U1 page cannot be read yet.")
    monkeypatch.setattr(runtime, "read_note", unread)
    lab.run(row["id"])
    lab.reopen()
    lab.run(row["id"], now=T0 + 90)
    monkeypatch.setattr(runtime, "read_note", read_note)
    lab.run(row["id"], now=T0 + 100)
    assert len(runtime.started) == 2, "A run or settle exception closed the only resumable PAGE owner."
    assert runtime.events.count("start main") == runtime.events.count("start second") == 1
    assert lab.row(row["id"])["receipt"]["operation"] == "return-17"     # the target page's own (W4)
    assert Path(lab.row(row["id"])["receipt"]["operation_receipt"]["journal"]).is_file()


def test_p4chk_12b_page_evidence_links_the_u1_receipt(lab, monkeypatch, tmp_path):
    row, runtime = page_fixture(lab, monkeypatch, tmp_path)
    lab.run(row["id"])
    evidence = lab.row(row["id"])["receipt"]["operation_receipt"]
    assert isinstance(evidence, dict), "The U1 receipt was reduced to outcome prose."
    assert evidence["operation"] and evidence["operation"] != "page-operation"
    assert evidence["identity"] and evidence["journal"] and evidence["receipt"]
    journal = json.loads(Path(evidence["journal"]).read_text())
    assert evidence["operation"] == journal["operation"] and evidence["identity"] == journal["identity"]
    assert evidence["receipt"] == journal["produce"]["receipt"]


def test_p4chk_12a_settle_exception_keeps_the_u1_operation_resumable(lab, monkeypatch, tmp_path):
    from test_conductor_bookkeeping_effects import Interrupted
    row, runtime = page_fixture(lab, monkeypatch, tmp_path)
    runtime.stop_at = ("before native intent", "second")
    with pytest.raises(Interrupted):
        lab.run(row["id"])
    lab.reopen()
    async def unread(handle):
        raise LookupError("The existing U1 operation cannot be read during settlement.")
    with monkeypatch.context() as m:
        m.setattr(runtime, "read_note", unread)
        lab.run(row["id"], now=T0 + 90)
    lab.run(row["id"], now=T0 + 100)
    assert len(runtime.started) == 2, "The settle exception closed the same operation instead of retaining custody."
    assert runtime.events.count("start main") == runtime.events.count("start second") == 1


def test_p4chk_12a_incomplete_u1_receipt_keeps_missing_bookkeeping_owned(lab, monkeypatch, tmp_path):
    row, runtime = page_fixture(lab, monkeypatch, tmp_path)
    runtime.fail_card = True
    lab.run(row["id"])
    lab.reopen()
    lab.run(row["id"], now=T0 + 90)
    assert len(runtime.cards) == 1, "An incomplete U1 operation lost its owner after the native starts were proved."
    assert len(runtime.started) == 2
    assert runtime.events.count("start main") == runtime.events.count("start second") == 1
    assert lab.row(row["id"])["receipt"]["operation_receipt"]["outcome"] == "completed"


# Leg 9: each interleaving uses distinct real SQLite connections and deterministic events, never sleeps.

def race_watch_writers(lab, monkeypatch, writer_a, writer_b, install_pause):
    ready, attempted, finished_b = threading.Event(), threading.Event(), threading.Event()
    errors, results, trace = [], {}, []
    with patience(1.0):
        other = Store.open()
    board_b = Switchboard(other, Seats(Door(other, {"claude": lab.adapter})), Meta(), world=lab.sb.world)
    original_write = other.write
    observed = {"paused": False}

    def pause():
        if threading.current_thread().name != "custody-A" or observed["paused"]:
            return
        observed["paused"] = True
        # If A owns the existing write transaction, B must wait for A to commit. Otherwise force the witnessed
        # stale-read schedule: B commits before A resumes. Inspecting this test connection prevents a deliberate
        # deadlock; both writers still run on real connections and all outcome assertions are unchanged.
        observed["inside_transaction"] = lab.store._tx is not None
        trace.append("A paused")
        ready.set()
        assert attempted.wait(3), "B never attempted its real transaction."
        if not observed["inside_transaction"]:
            assert finished_b.wait(5), "B did not complete outside A's transaction."

    @contextlib.contextmanager
    def announced_write(module):
        trace.append("B attempted")
        attempted.set()
        with original_write(module) as tx:
            yield tx

    def run_a():
        try:
            results["A"] = writer_a(lab.store, lab.sb)
            trace.append("A finished")
        except BaseException as error:
            errors.append(error)

    def run_b():
        try:
            assert ready.wait(3), "A never reached its controlled read."
            results["B"] = writer_b(other, board_b)
            trace.append("B finished")
        except BaseException as error:
            errors.append(error)
        finally:
            finished_b.set()

    try:
        with monkeypatch.context() as m:
            m.setattr(other, "write", announced_write)
            m.setattr(return_lanes, "BOARD", lambda store: lab.sb if store is lab.store else board_b)
            install_pause(m, pause)
            a = threading.Thread(target=run_a, name="custody-A", daemon=True)
            b = threading.Thread(target=run_b, name="custody-B", daemon=True)
            b.start()
            a.start()
            a.join(8)
            b.join(8)
            assert not a.is_alive() and not b.is_alive(), "A controlled writer did not finish."
            assert not errors, f"The interleaving failed before its outcome assertion: {errors!r}"
            assert observed["paused"] and attempted.is_set()
    finally:
        ready.set()
        finished_b.set()
        other.close()
    return results, observed, trace


def pause_watch_read(store, *, active=lambda: True):
    def install(m, pause):
        read = store.read
        def controlled(sql, args=()):
            rows = read(sql, args)
            if "FROM sb_watches" in sql and active():
                pause()
            return rows
        m.setattr(store, "read", controlled)
    return install


def pause_handled_save(store):
    def install(m, pause):
        saving = {"handled": False}
        save = return_lanes._save_episode
        def controlled_save(store_, watch, episode, **kw):
            previous = saving["handled"]
            saving["handled"] = store_ is store and episode.get("state") == "handled"
            try:
                return save(store_, watch, episode, **kw)
            finally:
                saving["handled"] = previous
        m.setattr(return_lanes, "_save_episode", controlled_save)
        pause_watch_read(store, active=lambda: saving["handled"])(m, pause)
    return install


def paused_return(lab, monkeypatch, state="claimed"):
    watch = lab.arm()
    route = lab.event()
    with monkeypatch.context() as m:
        if state == "claimed":
            m.setattr(return_lanes, "_boundary", lambda *a, **kw: (_ for _ in ()).throw(KeyboardInterrupt()))
        else:
            m.setattr(return_lanes, "deliver", lambda *a, **kw: (_ for _ in ()).throw(KeyboardInterrupt()))
        with pytest.raises(KeyboardInterrupt):
            lab.run(route)
    return watch, route, copy.deepcopy(lab.watch(watch)["episode"])


def interleaved_owned_return(lab, monkeypatch):
    lab.adapter.state = "refused"
    watch = lab.arm()
    route_a = lab.event()
    lab.run(route_a)
    original = copy.deepcopy(lab.watch(watch)["episode"])
    lab.arm("operation-B", "input-B", T0 + 80)
    lab.turn = completed("input-B", "idle-B")
    lab.event(T0 + 90)
    route_b = next(row["id"] for row in lab.store.read("SELECT * FROM sb_actions WHERE kind='route_return'")
                   if row["id"] != route_a)
    owner = lab.owner(watch, "return-idle-B")
    lab.policy = {}
    lab.adapter.state = "delivered"
    monkeypatch.setattr(return_lanes, "PROVIDER_LOADER", lambda sb: SimpleNamespace(
        route=lambda context: {"route": "owned", "action": owner}))
    race_watch_writers(
        lab, monkeypatch,
        lambda store, sb: return_actions.run(route_a, store=store, now=T0 + 100, alive=lambda claim: False),
        lambda store, sb: return_actions.run(route_b, store=store, now=T0 + 101, alive=lambda claim: False),
        pause_handled_save(lab.store))
    return watch, route_a, route_b, owner, original


def test_p4af_03a_concurrent_route_history_keeps_the_owned_current(lab, monkeypatch):
    watch, route_a, route_b, owner, original = interleaved_owned_return(lab, monkeypatch)
    lab.reopen()
    w = lab.watch(watch)
    episodes = w.get("return_episodes") or {}
    assert str(route_b) in episodes, "A's stale save erased B's committed episode."
    assert w["episode"]["route_action"] == route_b and w["episode"]["state"] == "owned"
    assert episodes[str(route_b)]["return_id"] == "return-idle-B"
    assert episodes[str(route_b)]["owner"] == {"action": owner}
    assert episodes[str(route_b)]["arm_keys"] == ["operation-B:job:main"]
    assert episodes[str(route_a)]["return_id"] == original["return_id"]
    assert episodes[str(route_a)]["returned_at"] == original["returned_at"]


def test_p4af_03a_concurrent_save_cannot_restore_a_default_wake(lab, monkeypatch):
    watch, route_a, route_b, owner, original = interleaved_owned_return(lab, monkeypatch)
    lab.reopen()
    lab.policy = {"conductor_fork": "off"}
    before = set(lab.spawns)
    lab.sb.step(T0 + 150)
    for route in set(lab.spawns) - before:
        lab.run(route, now=T0 + 151)
    assert len(lab.adapter.sent) == 2, "A's action.done bought a default B wake after B was already owned."
    assert lab.watch(watch)["episode"]["owner"] == {"action": owner}
    assert len(lab.store.read("SELECT * FROM sb_actions WHERE kind='route_return'")) == 2


def racing_owner_patch(lab, monkeypatch, *, prepare=False):
    watch, route, original = paused_return(lab, monkeypatch)
    owner = lab.owner(watch, "return-idle-A")
    if prepare:
        writer_a = lambda store, sb: return_lanes._prepare_notice(
            sb, lab.row(route), watch, COND, P, "The authored notice.", event=lab.row(route)["event"],
            rule="return:authored")
    else:
        writer_a = lambda store, sb: return_lanes._hold(sb, watch, "unknown", "A temporary registry gap.", now=T0 + 80)
    race_watch_writers(
        lab, monkeypatch, writer_a,
        lambda store, sb: return_actions.run(route, store=store, now=T0 + 81, alive=lambda claim: False),
        pause_watch_read(lab.store))
    lab.reopen()
    return watch, route, owner, original


def test_p4af_03b_stale_hold_does_not_roll_back_ownership(lab, monkeypatch):
    watch, route, owner, original = racing_owner_patch(lab, monkeypatch)
    episode = lab.watch(watch)["episode"]
    assert episode["state"] == "owned", "A stale hold rolled a committed owned episode back to claimed."
    assert episode["owner"] == {"action": owner} and episode["return_id"] == original["return_id"]
    assert episode["returned_at"] == original["returned_at"] and lab.adapter.sent == []


def test_p4af_03b_stale_notice_preparation_does_not_roll_back_ownership(lab, monkeypatch):
    watch, route, owner, original = racing_owner_patch(lab, monkeypatch, prepare=True)
    episode = lab.watch(watch)["episode"]
    assert episode["state"] == "owned", "A stale notice save rolled a committed owned episode back to claimed."
    assert episode["owner"] == {"action": owner} and episode["returned_at"] == original["returned_at"]
    assert episode["notice"]["rule"] == "return:authored"
    assert lab.adapter.sent == []


def test_p4af_03b_arm_and_delivery_close_keep_the_new_wait(lab, monkeypatch):
    watch, route, original = paused_return(lab, monkeypatch)
    def install(m, pause):
        saved = {"done": False}
        save = return_lanes._save_episode
        def controlled_save(*args, **kw):
            result = save(*args, **kw)
            if threading.current_thread().name == "custody-A":
                saved["done"] = True
            return result
        m.setattr(return_lanes, "_save_episode", controlled_save)
        pause_watch_read(lab.store, active=lambda: saved["done"])(m, pause)
    request = arm_request(operation="operation-B")
    request["targets"][0]["input_id"] = "input-B"
    result, _, _ = race_watch_writers(
        lab, monkeypatch,
        lambda store, sb: return_lanes._finish_delivery(store, lab.watch(watch), original, now=T0 + 80),
        lambda store, sb: sb.returns.arm(request, by=COND, now=T0 + 81),
        install)
    lab.reopen()
    target = result["B"]["watches"][0]
    assert lab.watch(target)["state"] != "closed", "Delivery closed the row after the new arm had landed on it."
    assert lab.watch(target)["return_arms"]["operation-B:job:main"]["target"]["input_id"] == "input-B"
    lab.turn = completed("input-B", "idle-B")
    lab.run(lab.event(T0 + 100), now=T0 + 102)
    assert lab.watch(target)["episode"]["return_id"] == "return-idle-B"


def test_p4af_03b_concurrent_arms_merge_their_records(lab, monkeypatch):
    watch = lab.arm()
    request_b, request_c = arm_request(operation="operation-B"), arm_request(operation="operation-C")
    request_b["targets"][0]["input_id"], request_c["targets"][0]["input_id"] = "input-B", "input-C"
    def install(m, pause):
        open_row = watches.open_row
        def controlled(store, **kw):
            result = open_row(store, **kw)
            if store is lab.store:
                pause()
            return result
        m.setattr(watches, "open_row", controlled)
    race_watch_writers(
        lab, monkeypatch,
        lambda store, sb: sb.returns.arm(request_b, by=COND, now=T0 + 80),
        lambda store, sb: sb.returns.arm(request_c, by=COND, now=T0 + 81),
        install)
    lab.reopen()
    assert set(lab.watch(watch)["return_arms"]) == {
        "operation-A:job:main", "operation-B:job:main", "operation-C:job:main"}, "One arm replaced the other's committed record."


def test_p4af_03b_arm_metadata_merge_keeps_a_concurrent_arm(lab, monkeypatch):
    watch = lab.arm()
    record = lab.watch(watch)["return_arms"]["operation-A:job:main"]
    request = arm_request(operation="operation-B")
    request["targets"][0]["input_id"] = "input-B"
    race_watch_writers(
        lab, monkeypatch,
        lambda store, sb: sb.returns._merge_arm(record, receipts={"receipt": "receipt-A"}),
        lambda store, sb: sb.returns.arm(request, by=COND, now=T0 + 81),
        pause_watch_read(lab.store))
    lab.reopen()
    arms = lab.watch(watch)["return_arms"]
    assert "operation-B:job:main" in arms, "A stale metadata merge erased a newly committed arm."
    assert arms["operation-A:job:main"]["receipts"] == {"receipt": "receipt-A"}


def interleave_busy_route(lab, monkeypatch, state, *, arm_b=True):
    watch = lab.arm()
    route_a = lab.event()
    observed, owner = {}, {}
    lab.adapter.state = "uncertain" if state == "routing" else "delivered"
    def install(m, pause):
        original = return_lanes._boundary if state == "claimed" else return_lanes.deliver
        def controlled(*args, **kw):
            if threading.current_thread().name == "custody-A":
                observed["episode"] = copy.deepcopy(lab.watch(watch)["episode"])
                pause()
            return original(*args, **kw)
        m.setattr(return_lanes, "_boundary" if state == "claimed" else "deliver", controlled)
        m.setattr(return_actions, "_witness", lambda pid: {"pid": pid, "start": return_actions._proc_start(pid)})
        m.setattr(return_lanes, "PROVIDER_LOADER", lambda sb: SimpleNamespace(
            route=lambda context: {"route": "owned", "action": owner["A"]}))
    def work_b(store, sb):
        if arm_b:
            request = arm_request(operation="operation-B")
            request["targets"][0]["input_id"] = "input-B"
            sb.returns.arm(request, by=COND, now=T0 + 80)
            lab.turn = completed("input-B", "idle-B")
            base.ended(store, "ses_worker", subject="WORK01", at=T0 + 90)
            sb.step(T0 + 91)
        else:
            base.ended(store, "ses_worker", subject="WORK01", at=T0 + 80)
            sb.step(T0 + 81)
            lab.turn = completed("unarmed-input", "unarmed-idle")
            base.ended(store, "ses_worker", subject="WORK01", at=T0 + 90)
            sb.step(T0 + 91)
        if state == "claimed":
            owner["A"] = claim_action(store, rule="busy-A-owner",
                                      returns=[{"watch": watch, "return_id": "return-idle-A"}])
            lab.policy = {}
    race_watch_writers(
        lab, monkeypatch,
        lambda store, sb: return_actions.run(route_a, store=store, now=T0 + 62),
        work_b, install)
    lab.reopen()
    return watch, route_a, observed["episode"], owner.get("A")


def busy_route_completion(lab, monkeypatch, state):
    watch, route_a, original, owner = interleave_busy_route(lab, monkeypatch, state)
    rows = [dict(row) for row in lab.store.read("SELECT * FROM sb_actions WHERE kind='route_return'")
            if row["id"] != route_a]
    assert len(rows) == 1, "The busy route consumed B's event without retaining its own action."
    route_b = rows[0]["id"]
    lab.sb.step(T0 + 99)
    assert route_b in lab.spawns, "The retained claim had no dispatcher on the later ordinary pass."
    lab.policy = {"conductor_fork": "off"}
    lab.adapter.state = "delivered"
    lab.run(route_b, now=T0 + 100)
    w = lab.watch(watch)
    assert w["episode"]["return_id"] == "return-idle-B"
    assert w["episode"]["arm_keys"] == ["operation-B:job:main"]
    old = w["return_episodes"][str(route_a)]
    assert old["return_id"] == original["return_id"] and old["returned_at"] == original["returned_at"]
    if state == "claimed":
        assert old["owner"] == {"action": owner}
    else:
        assert old["state"] == "waking" and old["notice"]["event"] == original["event"]
        wake_key = actions.key_of("wake", original["event"], rule=f"return:watch:{watch}")
        with lab.store.once(wake_key) as once:
            assert once.intent["session"] == COND and once.intent["message_id"]
    assert len(lab.adapter.sent) == (1 if state == "claimed" else 2)


def test_p4af_01a_armed_completion_during_claimed_route(lab, monkeypatch):
    busy_route_completion(lab, monkeypatch, "claimed")


def test_p4af_01a_armed_completion_during_routing(lab, monkeypatch):
    busy_route_completion(lab, monkeypatch, "routing")


def test_p4af_01b_unarmed_and_duplicate_busy_observations_are_preserved(lab, monkeypatch):
    watch, route, original, owner = interleave_busy_route(lab, monkeypatch, "claimed", arm_b=False)
    assert len(lab.store.read("SELECT * FROM sb_actions WHERE kind='route_return'")) == 1
    episode = lab.watch(watch)["episode"]
    for key in ("event", "return_id", "returned_at", "snapshot"):
        assert episode[key] == original[key]
    assert lab.adapter.sent == []


def test_p4af_01c_third_armed_completion_survives_a_pending_candidate(lab, monkeypatch):
    watch, route_a, original = paused_return(lab, monkeypatch)
    lab.owner(watch, "return-idle-A")
    lab.run(route_a, now=T0 + 70)
    lab.arm("operation-B", "input-B", T0 + 80)
    lab.turn = completed("input-B", "idle-B")
    route_b = lab.event(T0 + 90)
    seen = {}
    def install(m, pause):
        save = return_lanes._save_episode
        def controlled(store, wid, episode, **kw):
            result = save(store, wid, episode, **kw)
            if not kw.get("promote") and episode.get("route_action") == route_b and episode.get("snapshot"):
                pause()
            return result
        m.setattr(return_lanes, "_save_episode", controlled)
        m.setattr(return_actions, "_witness", lambda pid: {"pid": pid, "start": return_actions._proc_start(pid)})
    def work_c(store, sb):
        w = watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (watch,))[0])
        seen["B was pending"] = (w.get("pending_episode") or {}).get("route_action") == route_b
        request = arm_request(operation="operation-C")
        request["targets"][0]["input_id"] = "input-C"
        sb.returns.arm(request, by=COND, now=T0 + 100)
        lab.turn = completed("input-C", "idle-C")
        base.ended(store, "ses_worker", subject="WORK01", at=T0 + 110)
        sb.step(T0 + 111)
    race_watch_writers(
        lab, monkeypatch,
        lambda store, sb: return_actions.run(route_b, store=store, now=T0 + 92),
        work_c, install)
    lab.reopen()
    assert seen["B was pending"]
    rows = [dict(row) for row in lab.store.read("SELECT * FROM sb_actions WHERE kind='route_return'")
            if row["id"] not in (route_a, route_b)]
    assert len(rows) == 1, "C's completion was dropped because B occupied the candidate slot."
    route_c = rows[0]["id"]
    lab.sb.step(T0 + 119)
    assert route_c in lab.spawns, "The occupied-slot continuation had no effective next dispatcher."
    lab.run(route_c, now=T0 + 120)
    w = lab.watch(watch)
    assert w["episode"]["return_id"] == "return-idle-C"
    assert w["episode"]["arm_keys"] == ["operation-C:job:main"]
    assert w["return_episodes"][str(route_a)]["return_id"] == original["return_id"]
    assert (w.get("pending_episode") or {}).get("route_action") == route_b \
        or str(route_b) in w.get("return_episodes", {})
    assert lab.row(route_b)["state"] == "done" and len(lab.adapter.sent) == 2


def authored_wake(lab):
    request = arm_request(then={"schema_version": 1, "waits": [], "rules": [{
        "id": "authored wake", "after": "job:main",
        "when": {"source": "native_last_line", "equals": "An unmatched return."},
        "action": {"kind": "wake"}}]})
    request["targets"][0]["input_id"] = "input-A"
    watch = lab.sb.returns.arm(request, by=COND, now=T0)["watches"][0]
    return watch, lab.event()


def test_p4af_02a_held_authored_wake_uses_the_successor_receipt(lab, monkeypatch):
    watch, route = authored_wake(lab)
    with monkeypatch.context() as m:
        m.setattr(lab.sb.meta, "program", lambda *a, **kw: SimpleNamespace(
            conductor=None, tenures=(), coverage={}, lifecycle={}))
        lab.run(route)
    held, = digest.queued(lab.store, P)
    text = held["text"]
    key = actions.key_of("wake", lab.row(route)["event"], rule="return:authored wake")
    lab.sb.digest.take([held["id"]], "delivered", "successor-original-message")
    lab.reopen()
    lab.run(route, now=T0 + 100)
    assert lab.adapter.sent == [], "A held authored wake missed the successor's receipt and sent a second notice."
    assert lab.watch(watch)["state"] == "closed"
    assert lab.row(route)["receipt"]["digest_receipt"]["key"] == "successor-original-message"
    assert lab.row(route)["evidence"]["held_notices"] == {key: held["id"]}
    assert lab.watch(watch)["episode"]["notice"]["text"] == text


def test_p4af_02a_held_authored_wake_sends_its_original_text_later(lab, monkeypatch):
    watch, route = authored_wake(lab)
    with monkeypatch.context() as m:
        m.setattr(lab.sb.meta, "program", lambda *a, **kw: SimpleNamespace(
            conductor=None, tenures=(), coverage={}, lifecycle={}))
        lab.run(route)
    held, = digest.queued(lab.store, P)
    expected = actions.key_of("wake", lab.row(route)["event"], rule="return:authored wake")
    lab.reopen()
    lab.run(route, now=T0 + 100)
    wake, = lab.store.read("SELECT * FROM sb_actions WHERE kind='wake'")
    assert wake["key"] == expected, "Recovery replaced the authored wake key with its route's fallback key."
    assert held["text"] in lab.adapter.sent[0][1] and "returned: None." not in lab.adapter.sent[0][1]
    assert lab.watch(watch)["state"] == "closed"


def direct_authored_wake(lab, state):
    lab.adapter.state = state
    watch, route = authored_wake(lab)
    lab.run(route)
    wake, = lab.store.read("SELECT * FROM sb_actions WHERE kind='wake'")
    expected = wake["key"]
    message = lab.adapter.sent[0][1]
    lab.reopen()
    if state == "refused":
        lab.adapter.state = "delivered"
    lab.run(route, now=T0 + 100)
    rows = lab.store.read("SELECT * FROM sb_actions WHERE kind='wake'")
    assert len(rows) == 1 and rows[0]["key"] == expected
    assert "return:authored wake" in expected and "returned: None." not in message
    assert all(text == message for _, text in lab.adapter.sent)
    assert len(lab.adapter.sent) == (2 if state == "refused" else 1)


def test_p4af_02b_refused_authored_wake_preserves_identity(lab):
    direct_authored_wake(lab, "refused")


def test_p4af_02b_uncertain_authored_wake_preserves_identity(lab):
    direct_authored_wake(lab, "uncertain")
