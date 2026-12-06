"""U2's C3 return observations (contract [ap:YTGG90] §6.12, gate P4 · piece F): every return the engine handles is
one episode in the receiving program's existing ``returns.jsonl``, emitted through U1's unchanged
``observe_return`` — script handling and lane 2 share the stable ids U1's own owners gave them, right-censored
records gain their clock only at the real receipt, and a projection failure never gates work.

The piece-check case is not built here by name or by skip marker: the relay owner would have to supply the engine
the complete check identity, checker session and completion clock (contract §6.11 — a named dependency on that
owner, reported in the leg's Result; no id or clock is minted for it). ``test_running_clock_warm_note_and_handoff_are_
not_returns`` holds P4's half and P5's: the P3 warmth, note and hand-over halves.

Every native and Workflowy boundary is controlled: the turn-end reader, the note reader, the policy reader and the
board a route child builds are module seams the tests monkeypatch; U1's evidence owners answer from fixtures in
U1's own shape; the projection file is a module seam (``return_lanes.OBSERVATION_FILE``) pointed at the test's
temporary path — never HOME, never an environment variable.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import conductor_bookkeeping as B
from engine.door import Door
from engine.store import Store
from engine.switchboard import Switchboard, actions, commitments, digest, return_actions, return_lanes, watches
from seat_turn import TurnEnd
import test_engine_switchboard as base
from test_engine_switchboard import Meta, Seats, T0
from test_switchboard_return_actions import RoutingAdapter
from test_switchboard_return_lanes import address_meta, arm_request, matching_rule

P, COND = base.P, base.COND
SERIES = "[ap:SERIESOBS]"
SERIES_ID = "ret-relay-SERIESOBS"
OWNER_CLOCK = "2026-12-02T00:00:00Z"


def seat_id(target: str) -> str:
    """U1's owners derive the stable id from the episode's own witnesses: here, per target."""
    import hashlib
    return "ret-" + hashlib.sha256(target.encode()).hexdigest()[:12]


class Loop:
    """One file-backed engine on a temporary directory, its door adapter in hand, every child run in-process
    through ``return_actions.run``; the projection file is the module seam, never HOME."""

    def __init__(self, monkeypatch, tmp_path):
        self.mp = monkeypatch
        self.adapter = RoutingAdapter()
        self.spawns: list = []
        self.policy = {"conductor_fork": "off"}
        self.meta = Meta()
        self.turn = TurnEnd("done", None, (), {     # OpenCode's real shape: input, assistant text item, idle marker
            "messages": [{"id": "u-obs", "type": "user", "text": "the awaited input"},
                         {"id": "a-obs", "type": "assistant", "content": [{"type": "text", "text": "done [ap:RETURNED]"}]},
                         {"id": "idle-obs", "type": "idle"}],
            "idle": {"id": "idle-obs", "type": "idle"}, "record": {}})
        self.file = tmp_path / "returns.jsonl"
        monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
        monkeypatch.setattr(return_lanes, "OBSERVATION_FILE", lambda program: str(self.file))
        self.store = Store.open()
        self._board()
        self.sb.on(by="test", why="A temporary fixture program.", program=P)
        self.sb.step(T0 - 10)
        monkeypatch.setattr(return_lanes, "BOARD", lambda store: self.sb)
        monkeypatch.setattr(return_lanes, "NOTE_READER", lambda handle: "")
        monkeypatch.setattr(return_lanes, "TURN_END", lambda session: self.turn)
        monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: self.policy)
        monkeypatch.setattr(B, "seat_return_evidence", self.seat_evidence)
        monkeypatch.setattr(B, "relay_return_evidence", self.relay_evidence)
        monkeypatch.setattr(return_actions, "_witness", lambda pid: {"pid": 99000001, "start": 424242})

    def _board(self):
        def spy(store_, row, *, now=None):
            self.spawns.append({"id": row["id"], "kind": row["kind"], "rule": row.get("rule"), "key": row["key"]})
            return return_actions.annotate(store_, row["id"], spawn={"pid": 99000002, "start": 1}) or row

        self.notes = {}
        quiet = {"look": lambda target: {"phase": "running"}, "settle": lambda now: {},
                 "ring": lambda *args: None, "alert": lambda *args, **kw: {"delivery": "batch"},
                 "admission": lambda c: (True, "1 of 3"), "sessions_on": lambda socket: []}
        self.sb = Switchboard(self.store, Seats(Door(self.store, {"claude": self.adapter})), self.meta,
                              world={**quiet, "spawn_action": spy, "note": lambda handle: self.notes.get(handle, "")})

    def seat_evidence(self, target, *, program):
        """U1's owner, answering in its exact shape for the idle marker the claimed witness recorded."""
        return {"program": program, "return_id": seat_id(target), "returned_at": OWNER_CLOCK, "kind": "seat",
                "target_session": target, "completion_id": "idle-obs", "completion_call_id": "call-obs",
                "completion_basis": "fixture evidence"}

    def relay_evidence(self, series, *, program, observed_at=None):
        if series != SERIES:
            return None
        return {"program": program, "return_id": SERIES_ID, "returned_at": B._utc(T0 + 500), "kind": "relay",
                "series": series, "completion_basis": "The relay owner's terminal outcome and ended clock"}

    def reopen(self):
        self.store.close()
        self.store = Store.open()
        self._board()

    def arm(self, **over):
        request = arm_request(**over)
        request["targets"][0].setdefault("input_id", "u-obs")     # the awaited input the fixtures mirror
        return self.sb.returns.arm(request, by=COND, now=T0)

    def case_session(self, n: int) -> str:
        return f"ses_obs_case_{n}"

    def event_and_route(self, session, *, now=T0 + 60, settle=False):
        """The completion, the pass's claim, and the child through its real entry: claim, repair, handle."""
        base.ended(self.store, session, subject="WORK01", at=now)
        self.sb.step(now + 1)
        row = return_actions._row(self.store, self.spawns[-1]["id"], by_id=True)
        if settle:
            return return_actions.run(row["id"], store=self.store, settle_dispatch=return_actions.SETTLE,
                                      alive=lambda claim: False, now=now + 2)
        return return_actions.run(row["id"], store=self.store, now=now + 2)

    def records(self) -> list[dict]:
        if not self.file.exists() or self.file.is_dir():
            return []
        raw = self.file.read_bytes()
        return [json.loads(line) for line in raw[:raw.rfind(b"\n") + 1].splitlines() if line]

    def one(self, return_id: str) -> dict:
        found = [r for r in self.records() if r["return_id"] == return_id]
        assert found, f"return {return_id}: no record in the projection"
        return found[-1]          # the current record: U1's own reader scans the file reversed, last line wins

    def watch(self, watch_id):
        return watches.view(self.store.read("SELECT * FROM sb_watches WHERE id=?", (watch_id,))[0])


@pytest.fixture()
def loop(tmp_path, monkeypatch):
    value = Loop(monkeypatch, tmp_path)
    yield value
    value.store.close()


# ------------------------------------------------------------------ them: one stable episode per handled return

def test_script_and_paid_handlers_share_stable_episodes(loop, monkeypatch):
    """Script-only (``none``, a fired COMMITMENT start, a matched PAGE), ordinary lane 2 with the Door's actual
    message id, and a relay stop land as full records in the program's own ``returns.jsonl`` under U1's own ids and
    clocks; a repeated observation of the same completion claims nothing twice and keeps that one id."""
    # (a) script none: recorded and queued; handled at the queued line, no paid fields
    session = loop.case_session(1)
    loop.arm(targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": base.S, "session": session,
                       "input_id": "u-obs"}],
             then={"schema_version": 1, "waits": [], "rules": [matching_rule()]})
    said = loop.event_and_route(session)["did"]
    assert "record it" in said
    record = loop.one(seat_id(session))
    assert record["kind"] == "seat" and record["target_session"] == session
    assert record["handler"] == "script" and record["returned_at"] == OWNER_CLOCK
    assert record.get("handled_at") and "base_session" not in record and "input_id" not in record

    # (b) a fired COMMITMENT start: right-censored until its start child proves the start
    session = loop.case_session(2)
    start_rule = {"id": "start the next", "after": "job:main",
                  "when": {"source": "native_last_line", "equals": "done [ap:RETURNED]"},
                  "action": {"kind": "start", "socket": "[ap:WORKOBS]",
                             "start": {"command": "seat.quick",
                                       "argv": ["--agent", "quick-opus55-max", "--socket", "$socket",
                                                "--program", "$program", "--no-wait"]}}}
    got = loop.arm(operation="op-start", input_sha256="5" * 64,
                   targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": base.S,
                             "session": session, "input_id": "u-obs"}],
                   then={"schema_version": 1, "waits": [], "rules": [start_rule]})
    cid, = got["commitments"]
    loop.notes["[ap:WORKOBS]"] = "session_role: IMPLEMENTER\nOff-peak build."   # the checks pass at the pass
    loop.event_and_route(session)
    record = loop.one(seat_id(session))
    assert record["handler"] == "script" and "handled_at" not in record, record       # right-censored (debug dump)
    # its start child proves the start; the same record gains handled_at under the same id
    start_row = return_actions._row(loop.store, [s for s in loop.spawns
                                                 if s["kind"] == "run_return_start"][-1]["id"], by_id=True)
    assert start_row.get("commitment") == cid
    return_actions.run(start_row["id"], store=loop.store, dispatch={
        "run_return_start": lambda store_, row_, act_, **kw: return_lanes.start_action(
            store_, row_, act_, sessions_on=lambda socket: [],
            runner=lambda argv, env: (0, "🚀 started ses_obs_next"), **kw)}, now=T0 + 90)
    record = loop.one(seat_id(session))
    assert record["handler"] == "script" and record.get("handled_at")         # the same id, now finished

    # (c) a matched PAGE: right-censored until its page child proves every job
    session = loop.case_session(3)
    page_rule = {"id": "run the page", "after": "job:main",
                 "when": {"source": "native_last_line", "equals": "done [ap:RETURNED]"},
                 "action": {"kind": "page", "page": "[ap:OBSNEXT]"}}
    from test_switchboard_return_lanes import u1_page        # the target page, planned at arming (W4)
    loop.notes["[ap:OBSNEXT]"] = u1_page("[ap:OBSNEXT]", "op-obs-next", {"main": "[ap:OBSJOB]"})
    monkeypatch.setattr(return_lanes, "NOTE_READER", lambda handle: loop.notes.get(handle, ""))
    loop.arm(operation="op-page", input_sha256="6" * 64,
             targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": base.S, "session": session,
                       "input_id": "u-obs"}],
             then={"schema_version": 1, "waits": [], "rules": [page_rule]})
    loop.event_and_route(session)
    record = loop.one(seat_id(session))
    assert record["handler"] == "script" and "handled_at" not in record
    page_row = return_actions._row(loop.store, [s for s in loop.spawns if s["kind"] == "run_page"][-1]["id"],
                                   by_id=True)
    return_actions.run(page_row["id"], store=loop.store, dispatch={"run_page": lambda store_, row_, act_, **kw:
        return_lanes.page_action(store_, row_, act_,
                                 run_operation=lambda page, facts: {
                                     "outcome": "completed",
                                     "starts": {"main": {"status": "running", "target": "cc-obs-page"}}}, **kw)},
                       now=T0 + 100)
    record = loop.one(seat_id(session))
    assert record["handler"] == "script" and record.get("handled_at")

    # (d) ordinary lane 2: the Door's actual message id, never an action id or once key
    session = loop.case_session(4)
    loop.arm(operation="op-lane2", input_sha256="8" * 64,
             targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": base.S, "session": session,
                       "input_id": "u-obs"}])
    loop.event_and_route(session)
    wake, = [r for r in loop.store.read("SELECT * FROM sb_actions WHERE kind='wake'")]
    receipt = json.loads(wake["receipt"])
    record = loop.one(seat_id(session))
    assert record["handler"] == "Conductor" and record.get("handled_at")
    assert record["base_session"] == receipt["session"] and record["input_id"] == receipt["message_id"]
    row_ids = {str(r["id"]) for r in loop.store.read("SELECT id FROM sb_actions")}
    keys = {r["key"] for r in loop.store.read("SELECT key FROM sb_actions")}
    assert record["input_id"] not in row_ids and record["input_id"] not in keys

    # (e) a relay stop: the relay kind with its series, through lane 2, with the relay owner's own clock
    states = {"running": {"outcome": None, "ended": None, "owner": {"pid": 1, "start": 2}},
              "stopped": {"outcome": "done", "ended": T0 + 500}}
    current = {"state": states["running"]}
    loop.sb.world["series_state"] = lambda series: current["state"]
    loop.sb.world["series_owner_alive"] = lambda state: state is states["running"]
    loop.arm(operation="op-relay", input_sha256="f" * 64,
             targets=[{"job": "main", "label": "job:main", "kind": "relay", "series": SERIES, "max_s": 6900}])
    current["state"] = states["stopped"]
    loop.sb.step(T0 + 520)
    relay_row = return_actions._row(loop.store, [s for s in loop.spawns
                                                 if s["kind"] == "route_return"][-1]["id"], by_id=True)
    return_actions.run(relay_row["id"], store=loop.store, now=T0 + 531)
    record = loop.one(SERIES_ID)
    assert record["kind"] == "relay" and record["series"] == SERIES
    assert record["handler"] == "Conductor" and record.get("handled_at")
    assert record["returned_at"] == B._utc(T0 + 500)                          # the relay owner's own clock

    # (f) a repeated observation of the same completion claims nothing twice: one id, one record
    session = loop.case_session(5)
    loop.arm(operation="op-repeat", input_sha256="7" * 64,
             targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": base.S, "session": session,
                       "input_id": "u-obs"}],
             then={"schema_version": 1, "waits": [], "rules": [matching_rule()]})
    mine = len([s for s in loop.spawns if s["kind"] == "route_return"])
    base.ended(loop.store, session, subject="WORK01", at=T0 + 400)
    loop.sb.step(T0 + 401)
    first = [s for s in loop.spawns if s["kind"] == "route_return"][mine:]
    assert len(first) == 1
    base.ended(loop.store, session, subject="WORK01", at=T0 + 405)
    loop.sb.step(T0 + 406)
    assert [s for s in loop.spawns if s["kind"] == "route_return"][mine:] == first   # the duplicate claims nothing
    row = return_actions._row(loop.store, first[0]["id"], by_id=True)
    return_actions.run(row["id"], store=loop.store, now=T0 + 407)
    loop.one(seat_id(session))                                                # exactly one record for the id


def test_running_clock_warm_note_and_handoff_are_not_returns(loop):
    """§9.1 row, at the actual projection boundary (contract §6.12). P4's half: still-running re-arms and clock
    firings — a scheduled PAGE among them — add no completion episode, and a carried completion keeps its original id
    and its owner's original clock. P3's warmth half: an armed wait keeps its Conductor's base warm, and that base's
    own maintenance turn is never the awaited worker episode. P5's halves: a quiet note queues one line and records no
    return; a Conductor hand-over moves the wait claims to the successor and adds no episode, the carried completion
    keeping its id and clock."""
    # a still-running re-arm records nothing
    session = loop.case_session(11)
    rearm_rule = {"id": "keep waiting", "after": "job:main",
                  "when": {"source": "native_last_line", "equals": "still working"},
                  "action": {"kind": "rearm"}}
    loop.arm(operation="op-rearm", input_sha256="f" * 64,      # its own identity: a retained watch keeps its arm
             targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": base.S, "session": session,
                       "input_id": "u-obs"}],
             then={"schema_version": 1, "waits": [], "rules": [rearm_rule]})
    turn = TurnEnd("done", None, (), {"messages": [{"id": "u-obs", "type": "user", "text": "the awaited input"},
                                                   {"id": "a-obs", "type": "assistant",
                                                    "content": [{"type": "text", "text": "still working"}]}],
                                      "record": {"last_input_uuid": "u-obs"}})
    loop.mp.setattr(return_lanes, "TURN_END", lambda s: turn)
    loop.event_and_route(session)
    assert loop.records() == []
    loop.mp.setattr(return_lanes, "TURN_END", lambda s: loop.turn)             # the real completion reader again
    # a clock firing — an authored scheduled PAGE among them — records nothing
    from datetime import datetime, timezone
    at_text = datetime.fromtimestamp(T0 + 200, timezone.utc).isoformat().replace("+00:00", "Z")
    clock = {"id": "offpeak page", "after": {"at": at_text}, "when": {"source": "clock", "equals": "due"},
             "action": {"kind": "page", "page": "[ap:OBSNEXT]"}}
    loop.arm(operation="op-clock", input_sha256="e" * 64, page="[ap:OBSNEXT]",
             targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": base.S,
                       "session": loop.case_session(12), "input_id": "u-obs"}],
             then={"schema_version": 1, "waits": [], "rules": [clock]})
    loop.sb.step(T0 + 210)
    assert [s for s in loop.spawns if s["kind"] == "run_page"], [
        s["kind"] for s in loop.spawns] + [w.get("scheduled")
                                           for r in loop.store.read("SELECT * FROM sb_watches")
                                           for w in [watches.view(r)]]
    assert loop.records() == []                                               # the scheduled PAGE is not a return
    # a carried completion keeps its original id and its owner's clock: the same completion observed twice
    session = loop.case_session(13)
    loop.arm(targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": base.S, "session": session,
                       "input_id": "u-obs"}],
             then={"schema_version": 1, "waits": [], "rules": [matching_rule()]})
    loop.event_and_route(session)
    record = loop.one(seat_id(session))
    first_clock = record["returned_at"]
    base.ended(loop.store, session, subject="WORK01", at=T0 + 700)
    loop.sb.step(T0 + 701)
    record = loop.one(seat_id(session))
    assert record["returned_at"] == first_clock == OWNER_CLOCK                # never a pass time

    # P3's warmth half: the open watch keeps its Conductor's base warm; that base's own maintenance turn ending is
    # no worker episode — no route child, no record, the waiting watch untouched
    import oc_base_warm
    waiting = loop.case_session(14)
    watch_id = loop.arm(operation="op-warm", input_sha256="f" * 64,
                        targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": base.S,
                                  "session": waiting, "input_id": "u-obs"}])["watches"][0]
    claims = json.loads((oc_base_warm.state_root() / (COND.removeprefix("cc-") + ".json")).read_text())
    assert f"watch:{watch_id}" in claims["waits"] and claims["active"] is True
    before, spawned = loop.records(), len(loop.spawns)
    base.ended(loop.store, COND, at=T0 + 800)                                   # the maintenance ping's own turn
    loop.sb.step(T0 + 801)
    assert loop.records() == before and len(loop.spawns) == spawned
    assert not loop.watch(watch_id).get("episode")

    # P5's note half: a quiet note queues one line and records no return
    from test_switchboard_quiet_notes import FakeWorkflowy
    wf = FakeWorkflowy()
    loop.mp.setattr(return_lanes, "NOTE_CLIENT", lambda: wf)
    loop.mp.setattr(return_lanes, "RECORD_HOME", lambda program: ("uuid-working-notes", "📁 Working notes"))
    got = loop.sb.returns.note({"schema_version": 1, "program": P, "id": "n-obs", "kind": "record",
                                "sender": {"session": COND, "label": "Conductor -002 of [ap:PROG01]"},
                                "text": "The audit is green; nothing needs an answer."}, by=COND)
    assert got["state"] == "recorded" and got["digest_id"] in [r["id"] for r in digest.queued(loop.store, P)]
    assert loop.records() == before and len(loop.spawns) == spawned and not loop.watch(watch_id).get("episode")

    # P5's hand-over half: the successor seated, the claims move with the next arm; no episode, the carried
    # completion's id and clock unchanged, nothing sent
    successor = "cc-d0000000-0000-4000-8000-00000000000d"
    sent = len(loop.adapter.sent)
    loop.meta.conductor = successor
    loop.store.event("meta", "conductor.seated", at=T0 + 900, program=P, session=successor)
    loop.sb.step(T0 + 901)
    later = loop.arm(operation="op-after", input_sha256="0" * 64,
                     targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": base.S,
                               "session": loop.case_session(15), "input_id": "u-obs"}])["watches"][0]
    old = json.loads((oc_base_warm.state_root() / (COND.removeprefix("cc-") + ".json")).read_text())
    new = json.loads((oc_base_warm.state_root() / (successor.removeprefix("cc-") + ".json")).read_text())
    assert f"watch:{watch_id}" not in old["waits"]
    assert {f"watch:{watch_id}", f"watch:{later}"} <= set(new["waits"]) and new["active"] is True
    assert loop.records() == before and len(loop.spawns) == spawned and len(loop.adapter.sent) == sent
    assert loop.one(seat_id(session))["returned_at"] == OWNER_CLOCK


def test_projection_failure_does_not_gate_work(loop):
    """A projection append that fails keeps the exact pending value with its error, undoes no start, closes no
    watch and buys no wake; a reopened store's later existing child repairs it under the same id (contract
    §6.12, §7)."""
    session = loop.case_session(21)
    loop.arm(targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": base.S, "session": session,
                       "input_id": "u-obs"}],
             then={"schema_version": 1, "waits": [], "rules": [matching_rule()]})
    loop.file.mkdir()                                                          # the append cannot succeed
    before = len(loop.adapter.sent)
    loop.event_and_route(session)
    assert len(loop.adapter.sent) == before                                    # no extra Door send
    record_id = seat_id(session)
    assert loop.records() == []                                                # nothing published
    status = return_lanes.ReturnLanes(loop.sb).status(P)
    assert status["observations"]["unpublished"]
    assert status["observations"]["unpublished"][0]["return_id"] == record_id
    watch_rows = loop.store.read("SELECT * FROM sb_watches WHERE rule='return_route'")
    handled = [watches.view(r) for r in watch_rows]
    assert any(w.get("episode", {}).get("state") == "handled" for w in handled)   # the work itself is not gated

    # a reopened store repairs the same id under a later existing child — no new poller, no new service
    loop.reopen()
    loop.file.rmdir()
    session2 = loop.case_session(22)
    loop.arm(operation="op-repair", input_sha256="d" * 64,
             targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": base.S, "session": session2,
                       "input_id": "u-obs"}],
             then={"schema_version": 1, "waits": [], "rules": [matching_rule()]})
    loop.event_and_route(session2)
    published = {r["return_id"] for r in loop.records()}
    assert record_id in published and seat_id(session2) in published
    repaired = loop.one(record_id)
    assert repaired["handler"] == "script" and repaired.get("handled_at")      # repaired under the same id
    status = return_lanes.ReturnLanes(loop.sb).status(P)
    assert status["observations"]["unpublished"] == []


def test_observation_seam_default_is_u1_path(monkeypatch):
    """With the seam unset, the computed path is exactly U1's OperationJournal convention (compared as strings;
    nothing is written under HOME); a program with no ``[ap:…]`` core names no path at all."""
    assert hasattr(return_lanes, "OBSERVATION_FILE"), "no observation seam exists"
    assert callable(getattr(return_lanes, "observation_file_for", None)), "no seam resolver exists"
    monkeypatch.setattr(return_lanes, "OBSERVATION_FILE", None)
    got = return_lanes.observation_file_for("[ap:PROG01]")
    assert got == str(Path.home() / ".local/state/opencode-companion/conductor-bookkeeping" / "PROG01"
                      / "returns.jsonl")
    assert return_lanes.observation_file_for("no core names this program") is None


def test_lane2_record_carries_the_wake_receipt(loop):
    """A delivered boundary notice's record carries the wake's actual receipt — session and message id, handled_at
    at that receipt; a held one stays right-censored until the successor's exact Digest receipt, and then gains
    only that row's clock (a once key or digest key is never an input id)."""
    # delivered: the actual receipt
    session = loop.case_session(31)
    loop.arm(targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": base.S, "session": session,
                       "input_id": "u-obs"}])
    loop.event_and_route(session)
    wake, = [r for r in loop.store.read("SELECT * FROM sb_actions WHERE kind='wake'")]
    receipt = json.loads(wake["receipt"])
    record = loop.one(seat_id(session))
    assert record["base_session"] == receipt["session"] == COND
    assert record["input_id"] == receipt["message_id"]
    assert record["handled_at"] == B._utc(wake["done_at"])

    # held: right-censored until the successor's Digest receipt on that exact row
    session = loop.case_session(32)
    # the newest bound row is proven not live: nobody home, the notice held for the successor
    loop.mp.setattr(loop.meta, "program",
                    lambda handle, *, shape=False, fresh=False: address_meta((
                        {"number": 2, "session": COND, "state": "open", "live": False},)).program(handle))
    loop.arm(operation="op-held", input_sha256="9" * 64,
             targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": base.S, "session": session,
                       "input_id": "u-obs"}])
    loop.event_and_route(session)
    route_row = return_actions._row(loop.store, loop.spawns[-1]["id"], by_id=True)
    notices = (route_row.get("evidence") or {}).get("held_notices") or {}
    held, = loop.store.read("SELECT * FROM sb_digest WHERE id=?", (next(iter(notices.values())),))
    record = loop.one(seat_id(session))
    assert record["handler"] == "Conductor" and "handled_at" not in record     # right-censored
    assert "input_id" not in record
    # the successor's message is accepted: the existing Digest owner takes the row under its message key
    loop.sb.digest.take([held["id"]], "delivered", "msg-successor-1")
    settle_row = return_actions._row(loop.store, loop.spawns[-1]["id"], by_id=True)
    got = return_actions.run(settle_row["id"], store=loop.store, settle_dispatch=return_actions.SETTLE,
                             alive=lambda claim: False, now=T0 + 120)
    taken, = loop.store.read("SELECT * FROM sb_digest WHERE id=?", (held["id"],))
    record = loop.one(seat_id(session))
    assert record.get("handled_at") == B._utc(taken["taken_at"]), (record, dict(taken), got)   # only the taken clock
    assert "input_id" not in record and "base_session" not in record           # a digest key is never an input id
