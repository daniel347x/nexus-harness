"""U2's detached return actions (contract [ap:YTGG90] §6.11, gate P4 · piece A): the pass never waits on an action
child or on its once lock; the child's compare-and-set claim, the pass's spawn witness, and the narrow U2 settlement
skip hold at their kill points — one effect, never two, and an effect that may have happened is never run again.

Test-only action bodies are injected through ``run(..., dispatch=...)`` at the handler boundary: production never
intends a U2 action in this piece (arming is the return-arm verb's, a later piece), so the production handlers here
close an intended row unresolved — a registered kind whose body has not landed is unreachable, never a stand-in.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import oc_client
import oc_seat
import test_engine_switchboard as base
from engine.door import Door, Native
from engine.store import Store
from engine.switchboard import Switchboard, actions, commitments, checks, digest, watches  # noqa: F401 — furniture
from engine.switchboard import return_actions, return_lanes
from test_engine_switchboard import Adapter, Meta, Seats, S, T0
from test_switchboard_return_lanes import (  # noqa: F401 — the lanes file's fixtures travel with the moved tests
    _QuietDoor, arm_request, child_on_lanes_board, done_turn, lanes_board, no_live_return_evidence, u1_page)


@pytest.fixture(autouse=True)
def no_live_observation_file(tmp_path, monkeypatch):
    """No child of these tests may reach the live projection under HOME: the seam (production None) is pointed at
    the test's own temporary path (contract §6.12's gotcha)."""
    monkeypatch.setattr(return_lanes, "OBSERVATION_FILE", lambda program: str(tmp_path / "returns.jsonl"))
from test_oc_claude import FakeHost
from test_oc_seat_first_input import OpenCodeWire

P, P2 = "[ap:PROG01]", "[ap:OTHER1]"
COND = "cc-c0000000-0000-4000-8000-00000000000c"


class RoutingAdapter(Adapter):
    """The send adapter, with an interruption mode: it admits the message on the backend, then dies before the
    Door could settle it — the intent and its exact message id stay, the reply is lost."""

    def __init__(self, state="delivered"):
        super().__init__(state)
        self.mode = "live"

    def send(self, session, message, *, message_id, stamp, when):
        if self.mode == "die-after-admit":
            self.seen[message_id] = Native("delivered", "fake", message)   # admitted on the backend
            raise KeyboardInterrupt("the child dies after the Door took its intent")
        return super().send(session, message, message_id=message_id, stamp=stamp, when=when)


def dying_witness(monkeypatch):
    """The dying child claims under a foreign, provably-dead witness: an in-process kill cannot leave the test's
    own pid as the claimant (run() would read it as this same process and re-run, never settle)."""
    gone = subprocess.Popen(["true"])
    gone.wait()
    original = return_actions._witness
    monkeypatch.setattr(return_actions, "_witness", lambda pid: {"pid": gone.pid, "start": 424242})
    return original


def first_input_fixture(monkeypatch, tmp_path, sid, *, delivered=False, mid="msg_first"):
    """The native side beneath ``oc_seat.finish_first_input``, offline: the owner's own OpenCodeWire at
    ``oc_client.oc_raw``, a cosmetic MCP/Kimi gate, and the first-input record under a tmp ``OC_FIRST_INPUT_DIR``.
    → what the call did, with the messages the wire actually admitted."""
    import contextlib
    import oc_kimi_seats
    wire = OpenCodeWire()
    wire.sessions[sid] = {"id": sid, "model": None}
    text = "the recorded first message"
    if delivered:
        wire.history[sid] = [{"id": mid, "type": "user", "text": text, "metadata": None}]
    monkeypatch.setattr(oc_client, "oc_raw", wire)
    monkeypatch.setattr(oc_seat, "wait_quick_mcp", lambda: None)
    monkeypatch.setattr(oc_kimi_seats, "launch_gate", lambda *a, **k: contextlib.nullcontext())
    record = {"v": 1, "backend": "opencode", "session": sid, "socket": "[ap:WORK02]", "message_id": mid,
              "text": text, "stamp": None, "recorded_at": T0}
    path = oc_seat.first_input_path(sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    return {"sends": wire.admitted, "wire": wire, "mid": mid, "record": record}


@pytest.fixture()
def engine_dir(tmp_path, monkeypatch):
    folder = tmp_path / "engine"
    monkeypatch.setenv("OC_ENGINE_DIR", str(folder))
    return folder


@pytest.fixture()
def file_store(tmp_path, monkeypatch):
    """A file-backed engine store under a tmp ``OC_ENGINE_DIR``: the kill points reopen it from disk."""
    folder = tmp_path / "engine"
    monkeypatch.setenv("OC_ENGINE_DIR", str(folder))
    store = Store.open()
    yield store
    store.close()


@pytest.fixture()
def u1_journal(tmp_path):
    folder = tmp_path / "u1-journal"
    folder.mkdir()
    return folder


def board(store: Store, **world):
    """A board on the given store, its Manager-on-duty looks quiet; the first pass starts the event cursor."""
    seats = Seats(Door(store, {"claude": Adapter()}))
    quiet = {"look": lambda target: {"phase": "running"}, "settle": lambda now: {},
             "ring": lambda w, ring, now: None, "alert": lambda text, **kw: {"delivery": "batch"}}
    sb = Switchboard(store, seats, Meta(), world={**quiet, **world})
    sb.step(T0 - 10)
    return sb, seats


def routing_board(store: Store, **world):
    """A board with its door adapter in hand, for the lane-2 route experiments: real Door, controlled native sends."""
    adapter = RoutingAdapter()
    spawns: list = []

    def spy(store_, row, *, now=None):
        spawns.append({"id": row["id"], "kind": row["kind"], "rule": row.get("rule"), "key": row["key"]})
        return return_actions.annotate(store_, row["id"], spawn={"pid": 700000, "start": 1, "at": now or T0}) or row

    quiet = {"look": lambda target: {"phase": "running"}, "settle": lambda now: {},
             "ring": lambda w, ring, now: None, "alert": lambda text, **kw: {"delivery": "batch"}}
    sb = Switchboard(store, Seats(Door(store, {"claude": adapter})), Meta(),
                     world={**quiet, "spawn_action": spy, "note": lambda h: base.NOTES.get(h, ""), **world})
    sb.step(T0 - 10)
    return sb, adapter, spawns


def marker():
    """A test-only action body: it records its marker only when reached, which is only after the claim."""
    seen = {"n": 0}

    def handler(store, row, act, *, now=None, settle=False):
        seen["n"] += 1
        seen["row"] = dict(row)
        seen["settling"] = settle
        act.done("done", {"marker": seen["n"]})
        actions.finish(store, row, "done", receipt={"marker": True},
                       evidence={**((row.get("evidence") or {})), "marker": True}, now=now)
        return "marker written"

    return handler, seen


def evidence_of(store, row_id):
    rows = store.read("SELECT evidence, state FROM sb_actions WHERE id=?", (row_id,))
    return (json.loads(rows[0]["evidence"]) if rows and rows[0]["evidence"] else {}), (rows[0]["state"] if rows else None)


# ---------------------------------------------------------------------------------------------- the kill points

def test_kill_points_and_uncertain_native_effects(tmp_path, monkeypatch, file_store, u1_journal):
    """Piece A's kill points (contract §7): before and after the intent, the spawn, the witness write, the claim, and
    a dead claimant's settlement — one effect, never two, and an effect that may have happened is never run again.
    The store is file-backed under a tmp ``OC_ENGINE_DIR``: the later experiments reopen it from disk."""
    store = file_store
    handler, seen = marker()
    dispatch = {"route_return": handler}

    # before the intent: nothing exists, nothing happens, nothing is claimed
    assert return_actions.run(9999, store=store, dispatch=dispatch)["did"].startswith("no such action row")

    # the intent, with neither spawn nor claim: the child claims, then — and only then — its effect runs, once
    row = actions.intend(store, "route_return", event=None, rule="watch:1", program=P, target="ses_w")
    got = return_actions.run(row["id"], store=store, dispatch=dispatch)
    assert seen["n"] == 1 and "marker written" in got["did"] and seen["settling"] is False
    claimed, _ = evidence_of(store, row["id"])
    assert claimed["claim"]["pid"] == os.getpid() and claimed["claim"]["start"] is not None
    assert store.read("SELECT outcome FROM engine_once WHERE key=?", (row["key"],))[0]["outcome"] == "done"

    # the spawn, its witness recorded after the process exists and never over a claim
    row2 = actions.intend(store, "route_return", event=None, rule="watch:2", program=P, target="ses_w")
    spawned = return_actions.spawn(store, row2, launcher="/bin/true", log_dir=str(tmp_path), now=T0)
    evidence, _ = evidence_of(store, row2["id"])
    assert evidence["spawn"]["pid"] == spawned["pid"] and "claim" not in evidence
    # the witness write never lands over a claim: the child claimed first, the pass's write skips
    claimed2 = return_actions.claim(store, return_actions._row(store, row2["id"], by_id=True), now=T0 + 1)
    return_actions.annotate(store, row2["id"], spawn={"pid": 1, "start": 2, "at": T0 + 2})
    evidence, _ = evidence_of(store, row2["id"])
    assert evidence["claim"]["at"] == T0 + 1 and evidence["spawn"]["at"] == T0   # untouched by the late witness write

    # neither claim nor live spawn witness: the settler spawns the action again — the claim keeps one claimant
    row3 = actions.intend(store, "route_return", event=None, rule="watch:3", program=P, target="ses_w")
    return_actions.spawn(store, row3, launcher="/bin/true", log_dir=str(tmp_path), now=T0)
    spawns = []
    said = return_actions.settle(store, row3["key"], alive=lambda c: False,
                                 spawner=lambda s, r, **k: spawns.append(r["id"]) or {**r, "pid": 424242})
    assert "spawned again" in said and spawns == [row3["id"]]
    said = return_actions.settle(store, row3["key"], alive=lambda c: True)   # a live claimant (or spawned child): pending
    assert "pending" in said and spawns == [row3["id"]]

    # after the claim, before any effect: the dead claimant's settlement judges, never re-runs
    original = return_actions._witness
    gone = subprocess.Popen(["true"])
    gone.wait()
    monkeypatch.setattr(return_actions, "_witness", lambda pid: {"pid": gone.pid, "start": 424242})
    row4 = actions.intend(store, "route_return", event=None, rule="watch:4", program=P, target="ses_w")
    claimed4 = return_actions.claim(store, row4, now=T0)
    monkeypatch.setattr(return_actions, "_witness", original)
    assert return_actions.claimant_alive(claimed4["evidence"]["claim"]) is False   # provably dead, not unknown
    before = seen["n"]
    got = return_actions.run(row4["id"], store=store, dispatch=dispatch)      # the respawned child: settles, never runs the body
    assert seen["n"] == before and got["did"].startswith("settled:")   # the marker body never ran again
    assert store.read("SELECT outcome FROM engine_once WHERE key=?", (row4["key"],))[0]["outcome"] == "failed"

    # two children racing for one action: one claim, the other exits with no effect
    row5 = actions.intend(store, "route_return", event=None, rule="watch:5", program=P, target="ses_w")
    living = subprocess.Popen(["sleep", "5"])     # a genuinely living other process
    real = return_actions._witness(living.pid)
    monkeypatch.setattr(return_actions, "_witness", lambda pid: real)
    first = return_actions.claim(store, row5, now=T0)            # the first child's claim, a live process's identity
    monkeypatch.setattr(return_actions, "_witness", original)
    assert return_actions.claimant_alive(first["evidence"]["claim"]) is True
    assert return_actions.claim(store, row5, now=T0) is None     # the racing child cannot claim
    assert "another process holds" in return_actions.run(row5["id"], store=store, dispatch=dispatch)["did"]
    assert seen["n"] == before                                   # and no handler ran
    living.kill()
    living.wait()                                                # the hold ends with the test, not in the pool

    # the pass's own dispatch ordering: the once key durable before the spawn, so the settler always sees it
    row6 = actions.intend(store, "route_return", event=None, rule="watch:6", program=P, target="ses_w")
    return_actions.intend_once(store, row6)
    assert store.read("SELECT intent FROM engine_once WHERE key=?", (row6["key"],))[0]["intent"] is not None

    # an exited child that is deliberately not yet reaped is not alive: a zombie still carries its start ticks,
    # and a liveness read that trusts them alone calls a dead child alive (the readiness red at the delivered bytes)
    unreaped = subprocess.Popen(["true"])
    witness = return_actions._witness(unreaped.pid)          # while it runs: its real start ticks
    assert witness is not None
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            with open(f"/proc/{unreaped.pid}/stat", "rb") as fh:
                text = fh.read().decode("utf-8", "replace")
            if text[text.rfind(")") + 2:].split()[0] == "Z":
                break
        except Exception:  # noqa: BLE001 — reaped early by an unrelated Popen: the case cannot run here
            break
        time.sleep(0.05)
    assert return_actions.claimant_alive(witness) is False, "an exited, unreaped child read as alive"
    os.waitpid(unreaped.pid, 0)                              # the test reaps only what it started

    # ------------------------------------------------------------------ the COMMITMENT create (§7)
    sb, seats = board(store)
    sb.on(by="test", why="a fixture program", program=P)
    adapter = seats.door._adapters["claude"]

    def start_commitment(socket="[ap:WORK01]", command="quick"):
        return commitments.make(store, program=P, socket=socket, watch=None, agent="quick-opus55-max",
                                command=[command, "--agent", "quick-opus55-max", "--socket", socket, "--program",
                                         P, "--no-wait"], made_by=COND, rule="return_start",
                                body={"after": "cc-a", "author_socket": None}, now=T0)

    def child_for(c):
        return actions.intend(store, "run_return_start", event=None, commitment=c["id"], program=P,
                              target=f"[ap:{c['socket']}]")

    def settle_child(row_id, *, sessions_on=None):
        """The respawned settle child, in-process: production run() with its claimant proved dead, the way the
        pass's own world proves it; the SETTLE dispatch is production's."""
        settle_dispatch = {"run_return_start": lambda s, r, a, **kw: return_lanes.start_action(
            s, r, a, settle=True, sessions_on=sessions_on)}
        return return_actions.run(row_id, store=store, settle_dispatch=settle_dispatch, alive=lambda claim: False)

    def dispatched(row_id, *, alive=lambda claim: False, spawner=None):
        return return_actions.settle(store, row_id, alive=alive, spawner=spawner or (lambda s, r, **k: r))

    # (a) stopped after the start intent, before the native create: nothing is ever started; the settlement
    # records failed once, and its one owned lane-2 notice goes out
    sessions: list = []

    def sessions_empty(socket, *, proof=False):
        sessions.append(socket)
        return []

    c = start_commitment()
    child = child_for(c)
    runs_a: list = []

    def dying_after_intent(argv, env):
        runs_a.append((argv, env))
        raise KeyboardInterrupt("the child dies after its intent, before any create")

    dispatch_a = {"run_return_start": lambda s, r, a, **kw: return_lanes.start_action(
        s, r, a, runner=dying_after_intent, sessions_on=sessions_empty,
        **{k: v for k, v in kw.items() if k in ("now", "settle")})}
    real_witness = dying_witness(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        return_actions.run(child["id"], store=store, dispatch=dispatch_a)   # the real body died at its boundary
    monkeypatch.setattr(return_actions, "_witness", real_witness)
    reopened = Store.open()                                   # the store, reopened from disk
    assert len(reopened.read("SELECT * FROM sb_actions WHERE kind='start_seat'")) == 1   # the intent is durable
    reopened.close()
    assert dispatched(child["key"]).startswith(child["key"])  # dispatched to settlement, never re-run
    settle_child(child["id"], sessions_on=sessions_empty)
    start_row, = store.read("SELECT * FROM sb_actions WHERE kind='start_seat'")
    assert start_row["state"] == "failed" and "no session" in (start_row["evidence"] or "")
    assert len(runs_a) == 1                                   # the create was attempted once and died there
    sb.step(T0 + 20)                                          # the settlement dispatcher: one owned lane-2 notice
    assert [s for s, _ in adapter.sent] == [COND] and "did not start" in adapter.sent[0][1]
    sb.step(T0 + 21)
    settle_child(child["id"], sessions_on=sessions_empty)
    sb.step(T0 + 22)
    assert len(runs_a) == 1                                   # the settlement never re-ran the create
    assert len([e for e in store.events() if e.get("kind") == "action.done" and e.get("action") == "wake"
                and not e.get("would")]) == 1                 # one notice, never two

    # (b) stopped after the create, with the reply lost: the known session is adopted, no second start, and a
    # recorded fresh quick start's first input is finished through the real owner before the adoption
    SID = "ses_new"
    finish = first_input_fixture(monkeypatch, tmp_path, SID, delivered=True)   # the first input is already there
    c2 = start_commitment(socket="[ap:WORK02]")
    child2 = child_for(c2)
    created: list = []

    def dying_after_create(argv, env):
        created.append((argv, env))
        raise KeyboardInterrupt("the child dies after the create, its reply lost")

    dispatch_b = {"run_return_start": lambda s, r, a, **kw: return_lanes.start_action(
        s, r, a, runner=dying_after_create, sessions_on=lambda socket, proof=False: [],
        **{k: v for k, v in kw.items() if k in ("now", "settle")})}
    real_witness = dying_witness(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        return_actions.run(child2["id"], store=store, dispatch=dispatch_b)   # the child dies, its reply lost
    monkeypatch.setattr(return_actions, "_witness", real_witness)
    assert created and store.read("SELECT outcome FROM engine_once WHERE key=?",
                                  (f"sb:start_seat:-:{c2['id']}",))[0]["outcome"] is None   # the reply never came
    assert dispatched(child2["key"]).startswith(child2["key"])
    settle_child(child2["id"], sessions_on=lambda socket, proof=False: [SID])
    row2, = store.read("SELECT * FROM sb_actions WHERE kind='start_seat' AND commitment=?", (c2["id"],))
    assert json.loads(row2["evidence"]).get("adopted") == SID and row2["state"] == "done"
    child_row2, = store.read("SELECT * FROM sb_actions WHERE kind='run_return_start' AND commitment=?", (c2["id"],))
    first = json.loads(child_row2["evidence"]).get("first_input") or {}
    assert first.get("state") == "delivered"                  # classified through the real owner's receipt
    assert finish["sends"] == []                              # the recorded message was already there: nothing sent
    assert len(created) == 1                                  # one create, adopted, never a second start
    sb.step(T0 + 30)                                          # the hand-off: the next return watch opens, once,
    on_socket = lambda: [w for w in watches.live(store)       # on the adopted native session (W1.3), its socket kept
                         if (w.get("return_target") or {}).get("socket") == "[ap:WORK02]"]
    opened, = on_socket()
    assert opened["rule"] == "return_route" and opened["target"] == SID
    sb.step(T0 + 31)
    assert len(on_socket()) == 1                              # never two

    # (c) the socket's sessions unreadable: pending, nothing replaced
    c3 = start_commitment(socket="[ap:WORK03]")
    child3 = child_for(c3)
    unread: list = []

    def unreadable(socket, *, proof=False):
        unread.append(socket)
        raise LookupError(f"{socket}'s sessions could not be listed whole")

    dispatch_c = {"run_return_start": lambda s, r, a, **kw: return_lanes.start_action(
        s, r, a, runner=lambda argv, env: (0, "ses_x"), sessions_on=unreadable,
        **{k: v for k, v in kw.items() if k in ("now", "settle")})}
    return_actions.run(child3["id"], store=store, dispatch=dispatch_c)
    assert dispatched(child3["key"]).startswith(child3["key"])
    settle_child(child3["id"], sessions_on=unreadable)
    row3, = store.read("SELECT * FROM sb_actions WHERE kind='start_seat' AND commitment=?", (c3["id"],))
    assert row3["state"] == "intended" and unread             # the intent waits; nothing was replaced

    # ------------------------------------------------------------------ the first send and its receipt (§7)
    rsb, radapter, rspawns = routing_board(store)
    rsb.on(by="test", why="a fixture program", program=P)
    monkeypatch.setattr(return_lanes, "BOARD", lambda s: rsb)
    monkeypatch.setattr(return_lanes, "NOTE_READER", lambda h: base.NOTES.get(h, ""))
    monkeypatch.setattr(return_lanes, "TURN_END", lambda s: done_turn("an outcome no rule names"))
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})

    def route_watch(route_row):
        """The watch the route row itself serves, by its ``watch:N`` rule — never just the newest live row."""
        wid = int(str(route_row["rule"]).split(":")[-1])
        rows = rsb.store.read("SELECT * FROM sb_watches WHERE id=?", (wid,))
        return watches.view(rows[0]) if rows else None

    def route_phase(*, kill_delivery=False, dying_adapter=None, digest_line="a queued fact", at=T0 + 60):
        """One armed return, its episode claimed, and the routing child run to its chosen interruption point."""
        digest.add(rsb.store, P, digest_line, now=at)
        rsb.returns.arm(arm_request(), by=COND, now=at)
        base.ended(rsb.store, "ses_worker", subject="WORK01", at=at + 1)
        rsb.step(at + 2)
        row = return_actions._row(rsb.store, rspawns[-1]["id"], by_id=True)
        if kill_delivery:
            real = return_lanes.deliver

            def dying_deliver(*args, **kwargs):
                raise KeyboardInterrupt("the child dies at its lane-2 send, before any wake intent")

            monkeypatch.setattr(return_lanes, "deliver", dying_deliver)
            with rsb.store.once(row["key"]) as act:
                with pytest.raises(KeyboardInterrupt):
                    return_lanes.route_action(rsb.store, row, act, now=at + 3)   # the child dies at its send
            monkeypatch.setattr(return_lanes, "deliver", real)
        elif dying_adapter:
            radapter.mode = dying_adapter
            try:
                with rsb.store.once(row["key"]) as act:
                    with pytest.raises(KeyboardInterrupt):
                        return_lanes.route_action(rsb.store, row, act, now=at + 3)   # the child dies, reply lost
            finally:
                radapter.mode = "live"
        else:
            with rsb.store.once(row["key"]) as act:
                return_lanes.route_action(rsb.store, row, act, now=at + 3)
        return row

    # (R1) stopped before the Door's admission: the notice is delivered once later, never stranded
    row = route_phase(kill_delivery=True, at=T0 + 60)
    watch = route_watch(row)
    assert watch is not None and watch["state"] != "closed"   # the return is still held by its watch
    assert return_actions.settle(rsb.store, row["key"], alive=lambda claim: False,
                                 spawner=lambda s, r, **k: r).startswith(row["key"])
    with rsb.store.once(row["key"]) as act:
        _said = return_lanes.route_action(rsb.store, row, act, now=T0 + 65, settle=True)
    assert [s for s, _ in radapter.sent] == [COND]            # delivered once, later, under the same key
    assert digest.queued(rsb.store, P) == []                  # the queued line rode it and was taken
    assert route_watch(row)["state"] == "closed"              # the return is not stranded, and not handled twice
    radapter.sent.clear()

    # (R2) stopped after the Door's admission, its reply lost: reconciled by the same message id, no second send
    row = route_phase(dying_adapter="die-after-admit", digest_line="a second fact", at=T0 + 70)
    assert return_actions.settle(rsb.store, row["key"], alive=lambda claim: False,
                                 spawner=lambda s, r, **k: r).startswith(row["key"])
    with rsb.store.once(row["key"]) as act:
        return_lanes.route_action(rsb.store, row, act, now=T0 + 75, settle=True)
    assert radapter.sent == []                                # reconciled by its own id: never re-sent
    assert digest.queued(rsb.store, P) == []                  # its lines were taken under the same key
    assert route_watch(row)["state"] == "closed"
    radapter.sent.clear()
    radapter.mode = "live"
    radapter.state = "delivered"

    # (R3) the send refused or unknown: the digest stays queued and the return stays pending
    radapter.state = "refused"
    row = route_phase(digest_line="a refused fact", at=T0 + 80)
    assert route_watch(row)["state"] != "closed" and len(digest.queued(rsb.store, P)) == 1   # pending, never stranded
    radapter.state = "uncertain"
    row = route_phase(digest_line="an uncertain fact", at=T0 + 90)
    assert route_watch(row)["state"] != "closed" and len(digest.queued(rsb.store, P)) == 2   # pending all the same
    radapter.state = "delivered"
    radapter.sent.clear()

    # ------------------------------------------------------------------ the watch registration (§7)
    c4 = start_commitment(socket="[ap:WORK04]")
    child4 = child_for(c4)
    runs_d: list = []
    dispatch_d = {"run_return_start": lambda s, r, a, **kw: return_lanes.start_action(
        s, r, a, runner=lambda argv, env: runs_d.append(argv) or (0, "ses_four"),
        sessions_on=lambda socket, proof=False: [],
        **{k: v for k, v in kw.items() if k in ("now", "settle")})}
    return_actions.run(child4["id"], store=store, dispatch=dispatch_d)
    assert store.read("SELECT state FROM sb_actions WHERE kind='start_seat' AND commitment=?",
                      (c4["id"],))[0]["state"] == "done"      # the start's outcome is durable
    assert [w for w in watches.live(store) if w.get("target") == "[ap:WORK04]"] == []   # its watch was never opened
    sb.step(T0 + 40)                                          # a later pass: only that watch and its one line
    opened4, = [w for w in watches.live(store) if w.get("target") == "[ap:WORK04]"]
    assert opened4["rule"] == "return_route"
    lines4 = [d for d in digest.queued(store, P) if "[ap:WORK04]" in d["text"]]
    assert len(lines4) == 1                                   # one factual line
    sb.step(T0 + 41)
    assert len([w for w in watches.live(store) if w.get("target") == "[ap:WORK04]"]) == 1
    assert len([d for d in digest.queued(store, P) if "[ap:WORK04]" in d["text"]]) == 1
    assert len(runs_d) == 1                                   # the commitment fired once: nothing started again

    # ------------------------------------------------------------------ the PAGE bridge (§7, §9.1)
    from test_conductor_bookkeeping_forms import run_block
    from test_oc_step import StepRuntime, full_job, install as u1_install, start_for

    prsb, padapter, pspawns = routing_board(store)
    prsb.on(by="test", why="a fixture program", program=P)
    monkeypatch.setattr(return_lanes, "BOARD", lambda s: prsb)
    monkeypatch.setattr(return_lanes, "NOTE_READER", lambda h: base.NOTES.get(h, ""))
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})
    runtime = StepRuntime(u1_journal)
    S5 = "[ap:WORK05]"
    base.NOTES[S5] = "session_role: IMPLEMENTER\nBuild the second job."
    start_rule = {"id": "start the second", "after": "job:second",
                  "when": {"source": "native_last_line", "equals": "done [ap:SECOND]"},
                  "action": {"kind": "start", "socket": S5,
                             "start": {"command": "seat.quick",
                                       "argv": ["--agent", "quick-opus55-max", "--socket", "$socket", "--program",
                                                "$program", "--no-wait"]}}}
    page_rule = {"id": "run the next page", "after": "job:main",
                 "when": {"source": "native_last_line", "equals": "done [ap:RETURNED]"},
                 "action": {"kind": "page", "page": "[ap:PAGE]"}}
    arm_request_page = arm_request(
        operation="op-page", input_sha256="e" * 64, page="[ap:PAGE]",
        targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": S, "session": "ses_page_worker"},
                 {"job": "second", "label": "job:second", "kind": "seat", "socket": S5, "session": "ses_second"}],
        then={"schema_version": 1, "waits": [], "rules": [page_rule, start_rule]})
    base.NOTES.pop("[ap:PAGE]", None)          # installed below: unread at arming, planned again at its firing
    prsb.returns.arm(arm_request_page, by=COND, now=T0)
    label = commitments.armed_on(prsb.store, S5)["label"]
    jobs = [full_job(key="main"), full_job(key="second")]
    u1_install(runtime, run_block(next=jobs, start=[start_for("main"), start_for("second")]),
               briefing="### Job · main\nDo the first job.\n### Job · second\nDo the second job.")
    base.NOTES["[ap:PAGE]"] = runtime.notes["[ap:PAGE]"][1]    # the planner reads the target page (W4)
    class Seal:
        """``oc_seal.SealClient``, replaced: the real U1 executor enters it and receives the fixture runtime."""

        async def __aenter__(self):
            return runtime

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr("oc_seal.SealClient", Seal)
    monkeypatch.setattr("conductor_bookkeeping.BookkeepingRuntime", lambda wf: runtime)
    base.ended(prsb.store, "ses_page_worker", subject="WORK01", at=T0 + 60)
    prsb.step(T0 + 61)
    with monkeypatch.context() as m:
        m.setattr(return_lanes, "TURN_END", lambda s: done_turn("done [ap:RETURNED]"))
        route_row = return_actions._row(prsb.store, [s for s in pspawns if s["kind"] == "route_return"][-1]["id"],
                                        by_id=True)
        with prsb.store.once(route_row["key"]) as act:
            return_lanes.route_action(prsb.store, route_row, act, now=T0 + 62)
    page_row = return_actions._row(prsb.store, [s for s in pspawns if s["kind"] == "run_page"][-1]["id"],
                                   by_id=True)
    assert page_row["rule"] == "page:return-17"                 # the target page's own operation (W4)
    # the child runs the real U1 operation, which dies before job two's intent: the row and its job rows stay put
    runtime.stop_at = ("before native intent", "second")
    real_witness = dying_witness(monkeypatch)
    from test_conductor_bookkeeping_effects import Interrupted
    with pytest.raises(Interrupted):
        return_actions.run(page_row["id"], store=prsb.store)   # the operation dies inside job second's start
    monkeypatch.setattr(return_actions, "_witness", real_witness)
    assert len(runtime.started) == 1                          # job main started; job second never got its intent
    per_job = prsb.store.read("SELECT * FROM sb_actions WHERE kind='start_seat' AND rule LIKE 'page:return-17:%' "
                              "ORDER BY id")
    assert per_job == []                    # W4: the target page names no socket (U1 creates them): no row before
    assert runtime.commitment_labels == {}  # its start, and the arming page's own commitment never labels its jobs
    assert label not in json.dumps(runtime.commitment_labels)
    # the settlement re-invokes the SAME operation: U1 finishes only the missing effects, job main never restarts
    assert return_actions.settle(prsb.store, page_row["key"], alive=lambda claim: False,
                                 spawner=lambda s, r, **k: r).startswith(page_row["key"])
    got = return_actions.run(page_row["id"], store=prsb.store, settle_dispatch=return_actions.SETTLE,
                             alive=lambda claim: False)
    assert len(runtime.started) == 2 and runtime.events.count("start main") == 1   # the same identity, once each
    finished = {r["rule"]: r for r in prsb.store.read(
        "SELECT * FROM sb_actions WHERE kind='start_seat' AND rule LIKE 'page:return-17:%'")}
    assert sorted(finished) == ["page:return-17:main", "page:return-17:second"]
    assert all(r["state"] == "done" for r in finished.values())   # finished from U1's own per-job receipts
    assert json.loads(finished["page:return-17:main"]["evidence"]).get("target") == "cc-created-1"

    # Fixture-supplied failed-receipt consumption, not native-refusal proof: its row fails and one lane-2 notice
    # goes out. A lost reply stays pending with its original identity, never replaced.
    prsb2, padapter2, pspawns2 = routing_board(store)
    prsb2.on(by="test", why="a fixture program", program=P)
    monkeypatch.setattr(return_lanes, "BOARD", lambda s: prsb2)
    monkeypatch.setattr(return_lanes, "NOTE_READER", lambda h: base.NOTES.get(h, ""))
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})
    runtime2 = StepRuntime(tmp_path / "u1-journal-2")
    u1_install(runtime2, run_block(id="return-page-2", next=jobs, start=[start_for("main"), start_for("second")]),
               briefing="### Job · main\nDo the first job.\n### Job · second\nDo the second job.")
    base.NOTES["[ap:PAGE]"] = runtime2.notes["[ap:PAGE]"][1]
    class Sealruntime2:
        async def __aenter__(self):
            return runtime2

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr("oc_seal.SealClient", Sealruntime2)
    monkeypatch.setattr("conductor_bookkeeping.BookkeepingRuntime", lambda wf: runtime2)
    prsb2.returns.arm(arm_request(operation="op-page-2", input_sha256="9" * 64, page="[ap:PAGE]",
                                 targets=arm_request_page["targets"], then=arm_request_page["then"]),
                      by=COND, now=T0)
    base.ended(prsb2.store, "ses_page_worker", subject="WORK01", at=T0 + 100)
    prsb2.step(T0 + 101)
    with monkeypatch.context() as m:
        m.setattr(return_lanes, "TURN_END", lambda s: done_turn("done [ap:RETURNED]"))
        route_row = return_actions._row(prsb2.store, [s for s in pspawns2 if s["kind"] == "route_return"][-1]["id"],
                                        by_id=True)
        with prsb2.store.once(route_row["key"]) as act:
            return_lanes.route_action(prsb2.store, route_row, act, now=T0 + 102)
    page_row2 = return_actions._row(prsb2.store, [s for s in pspawns2 if s["kind"] == "run_page"][-1]["id"],
                                    by_id=True)

    class RefusingRuntime(StepRuntime):
        """Supply a failed per-job receipt to test U2 consumption; the shipped native owner does not emit it."""

        refuse_job = None

        async def start(self, compiled, *, journal, job):
            if self.refuse_job == job["key"]:
                self.events.append("start " + job["key"])
                refused = {"status": "failed", "target": None, "kind": compiled["owner"], "raw_exit": 1,
                           "output": "no such agent", "error": "the launcher refused the prepared job"}
                self.native[job["key"]] = refused
                return refused
            return await super().start(compiled, journal=journal, job=job)

    runtime2.__class__ = RefusingRuntime
    runtime2.refuse_job = "second"
    got = return_actions.run(page_row2["id"], store=prsb2.store)
    assert "ran" in got["did"]
    finished2 = {r["rule"]: r for r in prsb2.store.read(
        "SELECT * FROM sb_actions WHERE kind='start_seat' AND rule LIKE 'page:return-page-2:%'")}
    assert finished2["page:return-page-2:main"]["state"] == "done"      # the first id and its watch survive
    assert finished2["page:return-page-2:second"]["state"] == "failed"  # a definite refusal, from U1's own receipt
    assert [s for s, _ in padapter2.sent] == [COND] and "refused" in padapter2.sent[0][1]   # one owned notice

    runtime3 = StepRuntime(tmp_path / "u1-journal-3")
    u1_install(runtime3, run_block(id="return-page-3", next=jobs, start=[start_for("main"), start_for("second")]),
               briefing="### Job · main\nDo the first job.\n### Job · second\nDo the second job.")
    base.NOTES["[ap:PAGE]"] = runtime3.notes["[ap:PAGE]"][1]
    prsb3, padapter3, pspawns3 = routing_board(store)
    prsb3.on(by="test", why="a fixture program", program=P)
    monkeypatch.setattr(return_lanes, "BOARD", lambda s: prsb3)
    monkeypatch.setattr(return_lanes, "NOTE_READER", lambda h: base.NOTES.get(h, ""))
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})
    class Sealruntime3:
        async def __aenter__(self):
            return runtime3

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr("oc_seal.SealClient", Sealruntime3)
    monkeypatch.setattr("conductor_bookkeeping.BookkeepingRuntime", lambda wf: runtime3)
    prsb3.returns.arm(arm_request(operation="op-page-3", input_sha256="8" * 64, page="[ap:PAGE]",
                                 targets=arm_request_page["targets"], then=arm_request_page["then"]),
                      by=COND, now=T0)
    base.ended(prsb3.store, "ses_page_worker", subject="WORK01", at=T0 + 110)
    prsb3.step(T0 + 111)
    with monkeypatch.context() as m:
        m.setattr(return_lanes, "TURN_END", lambda s: done_turn("done [ap:RETURNED]"))
        route_row = return_actions._row(prsb3.store, [s for s in pspawns3 if s["kind"] == "route_return"][-1]["id"],
                                        by_id=True)
        with prsb3.store.once(route_row["key"]) as act:
            return_lanes.route_action(prsb3.store, route_row, act, now=T0 + 112)
    page_row3 = return_actions._row(prsb3.store, [s for s in pspawns3 if s["kind"] == "run_page"][-1]["id"],
                                    by_id=True)
    runtime3.fail_start = "second"                            # the reply is lost: U1 records an unproved start
    got = return_actions.run(page_row3["id"], store=prsb3.store)
    finished3 = {r["rule"]: r for r in prsb3.store.read(
        "SELECT * FROM sb_actions WHERE kind='start_seat' AND rule LIKE 'page:return-page-3:%'")}
    assert finished3["page:return-page-3:main"]["state"] == "done"
    assert finished3["page:return-page-3:second"]["state"] == "intended"   # unknown retained, never replaced
    identity = json.loads(finished3["page:return-page-3:second"]["evidence"] or "{}")
    assert identity.get("receipt", {}).get("status") == "unknown"   # U1's own reconciliation, kept with its id
    assert padapter3.sent == []                               # no notice: an unproved start is not a failure


def board(store, **world):
    """A board on the given store, its Manager-on-duty looks quiet; the first pass starts the event cursor."""
    seats = Seats(Door(store, {"claude": Adapter()}))
    quiet = {"look": lambda target: {"phase": "running"}, "settle": lambda now: {},
             "ring": lambda w, ring, now: None, "alert": lambda text, **kw: {"delivery": "batch"}}
    sb = Switchboard(store, seats, base.Meta(), world={**quiet, **world})
    sb.step(T0 - 10)
    return sb, seats


@pytest.fixture()
def page_engine_dir(tmp_path, monkeypatch):
    folder = tmp_path / "engine"
    monkeypatch.setenv("OC_ENGINE_DIR", str(folder))
    return folder


def test_page_uses_the_whole_u1_operation_once(lanes_board, child_on_lanes_board, monkeypatch):
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    calls = []

    def run_operation(page, facts):
        calls.append((page, facts))
        return {"outcome": "completed", "operation": "op-1",
                "starts": {"main": {"status": "running", "target": "cc-fixture-main"}}}

    rule = {"id": "run the next page", "after": "job:main",
            "when": {"source": "native_last_line", "equals": "done [ap:RETURNED]"},
            "action": {"kind": "page", "page": "[ap:NEXTPAGE]"}}
    u1_page("[ap:NEXTPAGE]", "op-next", {"main": "[ap:NEXTJOB]"})   # the target page, planned at arming (W4)
    got = sb.returns.arm(arm_request(then={"schema_version": 1, "waits": [], "rules": [rule]}), by=COND, now=T0)
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 60)
    sb.step(T0 + 61)
    with monkeypatch.context() as m:
        m.setattr(return_lanes, "TURN_END", lambda s: done_turn())
        route_row = return_actions._row(store, [s for s in spawns if s["kind"] == "route_return"][-1]["id"],
                                        by_id=True)
        with store.once(route_row["key"]) as act:
            return_lanes.route_action(store, route_row, act, now=T0 + 62)
    page_rows = [s for s in spawns if s["kind"] == "run_page"]
    assert len(page_rows) == 1 and page_rows[0]["rule"] == "page:op-next"   # its own operation, not op-1's
    page_row = return_actions._row(store, page_rows[0]["id"], by_id=True)

    def page_handler(store_, row_, act_, **kw):
        return return_lanes.page_action(store_, row_, act_, run_operation=run_operation, **kw)

    got = return_actions.run(page_row["id"], store=store, dispatch={"run_page": page_handler}, now=T0 + 63)
    assert len(calls) == 1 and calls[0][0] == "[ap:NEXTPAGE]"          # the whole stored operation, once
    assert calls[0][1]["commitment_labels"] == {}                      # no then-start commitments: no identities
    assert store.read("SELECT outcome FROM engine_once WHERE key=?", (page_row["key"],))[0]["outcome"] == "done"
    assert [j["job"] for j in calls[0][1]["jobs"]] == ["main"]         # its start row claimed, unlabelled
    assert calls[0][1]["jobs"][0]["start"] == "sb:start_seat:-:page:op-next:main"
    assert store.read("SELECT target FROM sb_actions WHERE rule='page:op-next:main'")[0]["target"] == "[ap:NEXTJOB]"
    got = return_actions.run(page_row["id"], store=store, dispatch={"run_page": page_handler}, now=T0 + 64)
    assert len(calls) == 1 and "nothing done" in got["did"]            # a restart replays nothing

    # the real bridge: the whole operation runs once through U1's own executor, and a settlement re-invokes the
    # same operation from its journal — the run_operation cases above keep their shape, this one runs the owner
    from test_oc_step import StepRuntime, full_job, install as u1_install, start_for
    from test_conductor_bookkeeping_forms import run_block

    import tempfile
    page_rsb, page_adapter, page_spawns = routing_board(store)
    page_rsb.on(by="test", why="a fixture program", program=P)
    monkeypatch.setattr(return_lanes, "BOARD", lambda s: page_rsb)
    monkeypatch.setattr(return_lanes, "NOTE_READER", lambda h: base.NOTES.get(h, ""))
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})
    bridge_runtime = StepRuntime(tempfile.mkdtemp(prefix="u1-bridge-"))
    page_rule = {"id": "run the next page", "after": "job:main",
                 "when": {"source": "native_last_line", "equals": "done [ap:RETURNED]"},
                 "action": {"kind": "page", "page": "[ap:PAGE]"}}
    base.NOTES.pop("[ap:PAGE]", None)          # installed below: unread at arming, planned again at its firing
    page_rsb.returns.arm(arm_request(operation="op-bridge", input_sha256="c" * 64, page="[ap:PAGE]",
                                     then={"schema_version": 1, "waits": [], "rules": [page_rule]}), by=COND, now=T0)
    u1_install(bridge_runtime, run_block(next=full_job(), start=start_for()))
    base.NOTES["[ap:PAGE]"] = bridge_runtime.notes["[ap:PAGE]"][1]     # planned again at its firing (W4)

    class Seal:
        """``oc_seal.SealClient``, replaced: the real U1 executor enters it and receives the fixture runtime."""

        async def __aenter__(self):
            return bridge_runtime

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr("oc_seal.SealClient", Seal)
    monkeypatch.setattr("conductor_bookkeeping.BookkeepingRuntime", lambda wf: bridge_runtime)
    base.ended(page_rsb.store, "ses_worker", subject="WORK01", at=T0 + 130)
    page_rsb.step(T0 + 131)
    with monkeypatch.context() as m:
        m.setattr(return_lanes, "TURN_END", lambda s: done_turn("done [ap:RETURNED]"))
        route_row = return_actions._row(page_rsb.store,
                                        [s for s in page_spawns if s["kind"] == "route_return"][-1]["id"], by_id=True)
        with page_rsb.store.once(route_row["key"]) as act:
            return_lanes.route_action(page_rsb.store, route_row, act, now=T0 + 132)
    bridge_row = return_actions._row(page_rsb.store,
                                     [s for s in page_spawns if s["kind"] == "run_page"][-1]["id"], by_id=True)
    assert bridge_row["rule"] == "page:return-17"
    got = return_actions.run(bridge_row["id"], store=page_rsb.store)
    assert len(bridge_runtime.started) == 1 and bridge_runtime.events.count("start main") == 1
    assert got["did"].startswith("ran:")
    job_row, = page_rsb.store.read("SELECT * FROM sb_actions WHERE rule='page:return-17:main'")
    assert job_row["state"] == "done" and json.loads(job_row["evidence"]).get("target") == "cc-created-1"
    got = return_actions.run(bridge_row["id"], store=page_rsb.store,
                             settle_dispatch=return_actions.SETTLE, alive=lambda claim: False)
    assert len(bridge_runtime.started) == 1 and "nothing done" in got["did"]      # a restart replays nothing



def test_page_fanout_has_per_job_p9_claims(tmp_path, monkeypatch, page_engine_dir):
    """One operation, two prepared targets, each with its own armed commitment: the page's jobs carry their own
    identities, one start row per job so the engine's counter sees them, and the real P9 guard refuses another
    starter on the armed sockets before any backend is read."""
    store = Store.open()
    spawns: list = []

    def spy(store_, row, *, now=None):
        spawns.append({"id": row["id"], "kind": row["kind"], "rule": row.get("rule")})
        return return_actions.annotate(store_, row["id"], spawn={"pid": 700000, "start": 1, "at": now or T0}) or row

    sb, seats = board(store, spawn_action=spy, door=_QuietDoor(), note=lambda h: base.NOTES.get(h, ""))
    sb.on(by="test", why="a fixture program", program=P)
    S5 = "[ap:WORK05]"
    request = arm_request(
        targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": S, "session": "ses_worker"},
                 {"job": "second", "label": "job:second", "kind": "seat", "socket": S5, "session": "ses_second"}],
        then={"schema_version": 1, "waits": [], "rules": [
            {"id": "run the next page", "after": "job:main",
             "when": {"source": "native_last_line", "equals": "done [ap:RETURNED]"},
             "action": {"kind": "page", "page": "[ap:FANPAGE]"}},
            {"id": "start the second", "after": "job:second",
             "when": {"source": "native_last_line", "equals": "done [ap:SECOND]"},
             "action": {"kind": "start", "socket": S5,
                        "start": {"command": "seat.quick",
                                  "argv": ["--agent", "quick-opus55-max", "--socket", "$socket", "--program",
                                           "$program", "--no-wait"]}}}]})
    u1_page("[ap:FANPAGE]", "op-fanpage", {"main": "[ap:FANMAIN]", "second": S5})   # W4: the target page's own jobs
    got = sb.returns.arm(request, by=COND, now=T0)
    second = commitments.armed_on(store, S5)["id"]
    assert commitments.armed_on(store, S) is None          # the page's first job arms no commitment here
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 60)
    sb.step(T0 + 61)
    with monkeypatch.context() as m:
        m.setattr(return_lanes, "BOARD", lambda store_: sb)
        m.setattr(return_lanes, "TURN_END", lambda s: done_turn())
        m.setattr(return_lanes, "NOTE_READER", lambda h: base.NOTES.get(h, ""))
        route_row = return_actions._row(store, [s for s in spawns if s["kind"] == "route_return"][-1]["id"],
                                        by_id=True)
        with store.once(route_row["key"]) as act:
            return_lanes.route_action(store, route_row, act, now=T0 + 62)
    page_rows = [s for s in spawns if s["kind"] == "run_page"]
    assert page_rows, "the matched page rule never fired its own child"
    page_row = return_actions._row(store, page_rows[-1]["id"], by_id=True)
    calls = []

    def run_operation(page, facts):
        calls.append((page, facts))
        return {"outcome": "completed", "starts": {
            "main": {"status": "running", "target": "cc-fixture-main"},
            "second": {"status": "running", "target": "cc-fixture-second"}}}

    with store.once(page_row["key"]) as act:
        return_lanes.page_action(store, page_row, act, run_operation=run_operation, now=T0 + 63)
    assert calls == [("[ap:FANPAGE]", calls[0][1])]
    labels = calls[0][1]["commitment_labels"]
    assert labels == {"second": commitments.get(store, second)["label"]}   # its own socket's commitment identity
    rows = sorted((r["rule"], r["target"]) for r in store.read(
        "SELECT * FROM sb_actions WHERE kind='start_seat' AND rule LIKE 'page:op-fanpage:%'"))
    assert rows == [("page:op-fanpage:main", "[ap:FANMAIN]"), ("page:op-fanpage:second", S5)]   # one row per job
    # the real P9 guard refuses another starter on the armed socket, before any backend is read
    import oc_seat
    for socket, cid in ((S5, second),):
        saved = os.environ.pop("OC_SB_COMMITMENT", None)
        try:
            with pytest.raises(SystemExit) as refused:
                oc_seat.guard_socket(socket, False)
            assert commitments.get(store, cid)["label"] in str(refused.value)
        finally:
            if saved is not None:
                os.environ["OC_SB_COMMITMENT"] = saved
    # a claimed identity passes the armed check (the refusal is P9's own gate; the backends stay untouched)
    os.environ["OC_SB_COMMITMENT"] = commitments.get(store, second)["label"]
    try:
        armed = commitments.armed_on(store, S5)
        assert armed is not None and armed.get("label") == os.environ["OC_SB_COMMITMENT"]
    finally:
        os.environ.pop("OC_SB_COMMITMENT", None)

    # the real bridge: each per-job P9 identity reaches U1's launcher boundary, and the per-job start rows are
    # finished from U1's own per-job receipts
    from test_oc_step import StepRuntime, full_job, install as u1_install, start_for
    from test_conductor_bookkeeping_forms import run_block

    bruntime = StepRuntime(tmp_path / "u1-fanout")
    fan_rule = {"id": "run the next page", "after": "job:main",
                "when": {"source": "native_last_line", "equals": "done [ap:RETURNED]"},
                "action": {"kind": "page", "page": "[ap:PAGE]"}}
    sb.returns.arm(arm_request(operation="op-fan", input_sha256="d" * 64, page="[ap:PAGE]",
                               targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": S,
                                         "session": "ses_worker"},
                                        {"job": "second", "label": "job:second", "kind": "seat", "socket": S5,
                                         "session": "ses_second"}],
                               then={"schema_version": 1, "waits": [], "rules": [fan_rule]}), by=COND, now=T0 + 40)
    jobs = [full_job(key="main"), full_job(key="second")]
    u1_install(bruntime, run_block(next=jobs, start=[start_for("main"), start_for("second")]),
               briefing="### Job · main\nDo the first job.\n### Job · second\nDo the second job.")
    base.NOTES["[ap:PAGE]"] = bruntime.notes["[ap:PAGE]"][1]           # planned again at its firing (W4)

    class FanSeal:
        async def __aenter__(self):
            return bruntime

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr("oc_seal.SealClient", FanSeal)
    monkeypatch.setattr("conductor_bookkeeping.BookkeepingRuntime", lambda wf: bruntime)
    monkeypatch.setattr(return_lanes, "BOARD", lambda s: sb)
    monkeypatch.setattr(return_lanes, "NOTE_READER", lambda h: base.NOTES.get(h, ""))
    monkeypatch.setattr(return_lanes, "TURN_END", lambda s: done_turn("done [ap:RETURNED]"))
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})
    fan_spawns: list = []

    def fan_spy(store_, row, *, now=None):
        fan_spawns.append({"id": row["id"], "kind": row["kind"], "rule": row.get("rule")})
        return return_actions.annotate(store_, row["id"], spawn={"pid": 700001, "start": 1, "at": now or T0}) or row

    monkeypatch.setattr(sb, "world", {**sb.world, "spawn_action": fan_spy})
    base.ended(sb.store, "ses_worker", subject="WORK01", at=T0 + 50)
    sb.step(T0 + 51)
    route_row = return_actions._row(sb.store,
                                    [s for s in fan_spawns if s["kind"] == "route_return"][-1]["id"], by_id=True)
    with sb.store.once(route_row["key"]) as act:
        return_lanes.route_action(sb.store, route_row, act, now=T0 + 52)
    fan_row = return_actions._row(sb.store, [s for s in fan_spawns if s["kind"] == "run_page"][-1]["id"], by_id=True)
    got = return_actions.run(fan_row["id"], store=sb.store)
    assert len(bruntime.started) == 2 and bruntime.events.count("start main") == 1
    assert bruntime.commitment_labels == {}    # W4: U1 creates these jobs' sockets; the arming page's never label them
    finished = {r["rule"]: r for r in sb.store.read(
        "SELECT * FROM sb_actions WHERE kind='start_seat' AND rule LIKE 'page:return-17:%'")}
    assert finished["page:return-17:main"]["state"] == "done"
    assert json.loads(finished["page:return-17:main"]["evidence"]).get("target") == "cc-created-1"
    assert finished["page:return-17:second"]["state"] == "done"



# ---------------------------------------------------------------- them: the authored scheduled PAGE child

def test_scheduled_page_runs_the_stored_operation_once(lanes_board, child_on_lanes_board, monkeypatch):
    """An authored scheduled PAGE runs its whole stored U1 operation once (contract §6.8): the due pass spawns one
    clock-tagged child carrying the stored plan; the child executes the whole operation through the real U1 bridge,
    never its start separately, with its per-job rows under the row's own tag; a restart and missed passes never run
    it again; an unproved job keeps no once outcome."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    from datetime import datetime, timezone
    at_text = datetime.fromtimestamp(T0 + 200, timezone.utc).isoformat().replace("+00:00", "Z")
    rule = {"id": "offpeak page", "after": {"at": at_text}, "when": {"source": "clock", "equals": "due"},
            "action": {"kind": "page", "page": "[ap:PAGE]"}}
    base.NOTES.pop("[ap:PAGE]", None)          # installed below: unread at arming, planned again at its firing
    sb.returns.arm(arm_request(page="[ap:PAGE]", then={"schema_version": 1, "waits": [], "rules": [rule]}),
                   by=COND, now=T0)
    sb.step(T0 + 210)
    page_rows = [s for s in spawns if s["kind"] == "run_page"]
    assert len(page_rows) == 1 and page_rows[0]["rule"].startswith("clock:at-")
    page_row = return_actions._row(store, page_rows[0]["id"], by_id=True)
    process = (page_row.get("evidence") or {}).get("process") or {}
    assert process.get("page") == "[ap:PAGE]" and process.get("operation") == "op-1"
    assert process.get("scheduled") == page_rows[0]["rule"][len("clock:"):]

    # a restart and missed passes spawn no second child: one key, one fire
    sb.step(T0 + 220)
    sb2 = Switchboard(store, sb.seats, sb.meta, world=sb.world)
    sb2.step(T0 + 230)
    assert len([s for s in spawns if s["kind"] == "run_page"]) == 1

    # the real bridge: the whole stored operation runs once through U1's own executor
    from test_oc_step import StepRuntime, full_job, install as u1_install, start_for
    from test_conductor_bookkeeping_forms import run_block

    import tempfile
    page_rsb, page_adapter, page_spawns = routing_board(store)
    page_rsb.on(by="test", why="a fixture program", program=P)
    monkeypatch.setattr(return_lanes, "BOARD", lambda s: page_rsb)
    monkeypatch.setattr(return_lanes, "NOTE_READER", lambda h: base.NOTES.get(h, ""))
    bridge_runtime = StepRuntime(tempfile.mkdtemp(prefix="u1-clock-"))
    u1_install(bridge_runtime, run_block(next=full_job(), start=start_for()))
    base.NOTES["[ap:PAGE]"] = bridge_runtime.notes["[ap:PAGE]"][1]     # planned again at its firing (W4)

    class Seal:
        """``oc_seal.SealClient``, replaced: the real U1 executor enters it and receives the fixture runtime."""

        async def __aenter__(self):
            return bridge_runtime

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr("oc_seal.SealClient", Seal)
    monkeypatch.setattr("conductor_bookkeeping.BookkeepingRuntime", lambda wf: bridge_runtime)
    got = return_actions.run(page_row["id"], store=page_rsb.store)
    assert len(bridge_runtime.started) == 1 and bridge_runtime.events.count("start main") == 1
    assert got["did"].startswith("ran:")
    tag = page_row["rule"]
    job_row, = page_rsb.store.read("SELECT * FROM sb_actions WHERE rule=?", (f"{tag}:main",))
    assert job_row["state"] == "done" and json.loads(job_row["evidence"]).get("target") == "cc-created-1"
    assert store.read("SELECT outcome FROM engine_once WHERE key=?", (page_row["key"],))[0]["outcome"] == "done"
    got = return_actions.run(page_row["id"], store=page_rsb.store,
                             settle_dispatch=return_actions.SETTLE, alive=lambda claim: False)
    assert len(bridge_runtime.started) == 1 and "nothing done" in got["did"]     # a restart replays nothing

    # an unproved job keeps no once outcome and no second operation run
    at2 = datetime.fromtimestamp(T0 + 300, timezone.utc).isoformat().replace("+00:00", "Z")
    rule2 = {"id": "offpeak page 2", "after": {"at": at2}, "when": {"source": "clock", "equals": "due"},
             "action": {"kind": "page", "page": "[ap:CLOCKPAGE]"}}
    u1_page("[ap:CLOCKPAGE]", "op-clock-2", {"main": "[ap:CLOCKJOB]"})
    sb.returns.arm(arm_request(operation="op-2", input_sha256="b" * 64, page="[ap:CLOCKPAGE]",
                               then={"schema_version": 1, "waits": [], "rules": [rule2]}), by=COND, now=T0 + 240)
    sb.step(T0 + 310)
    row2, = [s for s in spawns if s["kind"] == "run_page" and s["id"] != page_row["id"]]
    row2 = return_actions._row(store, row2["id"], by_id=True)
    calls = []

    def run_operation(page, facts):
        calls.append(page)
        return {"outcome": "completed", "starts": {"main": {"status": "unknown"}}}

    def handler(store_, row_, act_, **kw):
        return return_lanes.page_action(store_, row_, act_, run_operation=run_operation, **kw)

    return_actions.run(row2["id"], store=store, dispatch={"run_page": handler}, now=T0 + 320)
    assert calls == ["[ap:CLOCKPAGE]"]                    # the whole stored operation, once
    job_rows = store.read("SELECT * FROM sb_actions WHERE rule LIKE ?", (f"{row2['rule']}:%",))
    assert job_rows and job_rows[0]["state"] == "intended"
    assert store.read("SELECT outcome FROM engine_once WHERE key=?", (job_rows[0]["key"],))[0]["outcome"] is None
    assert store.read("SELECT outcome FROM engine_once WHERE key=?", (row2["key"],))[0]["outcome"] is None


def test_scheduled_page_missing_plan_is_one_visible_notice(lanes_board, child_on_lanes_board):
    """A scheduled PAGE row whose stored plan names no page or operation ran nothing: one exact lane-2 notice, then
    the once outcome proved failed because nothing ran — never the base bytes' silent close (contract §6.8, §7)."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    row = actions.intend(store, "run_page", event=None, rule="clock:at-legacy", program=P, target=S, now=T0)
    return_actions.intend_once(store, return_actions._row(store, row["id"], by_id=True))   # the pass's durable intent
    before = len(adapter.sent)
    with store.once(row["key"]) as act:
        return_lanes.page_action(store, return_actions._row(store, row["id"], by_id=True), act, now=T0 + 1)
    assert len(adapter.sent) == before + 1
    assert (f"{P}'s scheduled page at-legacy could not run: its stored plan names no page or operation. "
            "Nothing was started.") in adapter.sent[-1][1]
    fresh = return_actions._row(store, row["id"], by_id=True)
    assert fresh["state"] == "failed"
    assert store.read("SELECT outcome FROM engine_once WHERE key=?", (row["key"],))[0]["outcome"] == "failed"
    got = return_actions.run(row["id"], store=store)
    assert "nothing done" in got["did"]                   # its once outcome is proved: never re-run


def test_scheduled_per_job_rows_resolve_to_their_page_row(lanes_board, child_on_lanes_board):
    """A scheduled page's per-job start rows (``clock:KEY:JOB``) resolve to their ``run_page`` row through the one
    parent reader and are U2-owned for the settler (contract §6.8, §6.11); a dead child is settled under that
    parent, never re-run as a fresh start."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    page = actions.intend(store, "run_page", event=None, rule="clock:at-resolve", program=P, target=S, now=T0)
    return_actions.annotate(store, page["id"], process={"intent": "spawn", "scheduled": "at-resolve",
                                                        "page": "[ap:PAGE]", "operation": "op-1", "rule": "offpeak"})
    job = actions.intend(store, "start_seat", event=None, rule="clock:at-resolve:main", program=P, target=S, now=T0)
    job_row = return_actions._row(store, job["id"], by_id=True)
    parent = return_actions._parent(store, job_row)
    assert parent is not None and parent["id"] == page["id"] and parent["kind"] == "run_page"
    assert return_actions.owned(store, job["key"]) is not None
    said = return_actions.settle(store, job["key"], alive=lambda claim: False,
                                 spawner=lambda store_, row_, **kw:
                                 return_actions.annotate(store_, row_["id"], spawn={"pid": 700000, "start": 1})
                                 or row_)
    assert "spawned again" in said


def test_the_registered_names_exist_before_the_rules_load():
    """The four kinds joined ``actions.ACTIONS`` and the four checks joined ``CHECKS`` at import, additively; the
    shipped rules file loads with them."""
    from engine.switchboard import rules as R
    for kind in ("route_return", "run_page", "run_return_start", "prepare_message"):
        assert kind in actions.ACTIONS
    for name in ("return_outcome_available", "return_rule_matches", "prepared_target_ready", "return_clock_due"):
        assert name in checks.CHECKS
    assert set(R.load().rules) >= {"return_start", "return_route", "return_clock"}


def test_a_u2_commitments_start_never_reaches_the_synchronous_settler(monkeypatch, engine_dir):
    """The narrow skip on the one settler: a start armed by a U2 rule with a live claimant is pending — never
    ``settle_start``'s failed, never a second start; the existing non-U2 settlement is unchanged."""
    import test_engine_switchboard as base
    store = Store.memory()
    runs: list = []
    sb, seats = board(store, runner=lambda argv, env: runs.append((argv, env)) or (0, "ses_worker"),
                      sessions_on=lambda s: ["ses_worker"] if "WORK02" in s else [],
                      admission=lambda c: (True, "1 of 3"), note=lambda h: base.NOTES.get(h, ""))
    sb.on(by="test", why="a fixture program", program=P)
    c = commitments.make(store, program=P, socket="[ap:WORK01]", watch=None, agent="quick-opus55-max",
                         command=["quick", "--agent", "quick-opus55-max", "--socket", "[ap:WORK01]", "--program",
                                  P, "--no-wait"], made_by=COND, rule="return_start",
                         body={"after": "cc-a", "author_socket": "[ap:AUTH01]"}, now=T0)
    row = actions.intend(store, "start_seat", event=None, commitment=c["id"], program=P, target="[ap:WORK01]")
    return_actions.intend_once(store, row)
    child = actions.intend(store, "run_return_start", event=None, commitment=c["id"], program=P, target="[ap:WORK01]")
    claimed = return_actions.claim(store, child, now=T0)
    assert claimed is not None
    said = sb.settle(row["key"])                   # its child is alive: pending, never a synchronous settle_start
    assert "pending" in said and runs == []
    assert commitments.get(store, c["id"])["state"] == "armed"
    # a non-U2 start keeps its existing settlement: a session there is adopted, none ever started a second time
    other = commitments.make(store, program=P, socket="[ap:WORK02]", watch=None, agent="quick-opus55-max",
                             command=["quick", "--agent", "quick-opus55-max", "--socket", "[ap:WORK02]", "--program",
                                      P, "--no-wait"], made_by=COND, rule="author_to_worker",
                             body={"after": "cc-a", "author_socket": "[ap:AUTH02]"}, now=T0)
    row2 = actions.intend(store, "start_seat", event=None, commitment=other["id"], program=P, target="[ap:WORK02]")
    return_actions.intend_once(store, row2)
    said = sb.settle(row2["key"])
    assert "ses_worker" in said and "done" in said   # settle_start's own meaning, unchanged


# ---------------------------------------------------------------------------------------------- the PAGE bridge

def test_parent_resolves_a_per_job_page_start_to_its_operation(file_store):
    """``_parent`` resolves a PAGE's per-job start row (``page:OP:JOB``) to the ``run_page`` row that owns it
    (``page:OP``): the settler's narrow skip finds the owning child, never 'no owning action child'."""
    store = file_store
    run_page = actions.intend(store, "run_page", event=None, rule="page:op-9", program=P, target="[ap:WORK09]")
    job = actions.intend(store, "start_seat", event=None, rule="page:op-9:second", program=P, target="[ap:WORK05]")
    parent = return_actions._parent(store, return_actions._row(store, job["id"], by_id=True))
    assert parent is not None and parent["id"] == run_page["id"]
    assert return_actions.owned(store, job["key"]) is not None
    assert "no owning action child" not in return_actions.settle(
        store, job["key"], alive=lambda claim: False, spawner=lambda s, r, **k: r)


@pytest.mark.parametrize("case", ["delivered", "sent", "acknowledged", "accepted", "uncertain", "withheld",
                                  "no-such-session", "seat-error", "opencode-error"])
def test_first_input_classification_decides_the_adoption(tmp_path, monkeypatch, file_store, case):
    """A recorded fresh quick start's first input is finished or classified through ``oc_seat.finish_first_input``
    in the settle child, and its exact result decides: ``sent`` True or a delivered · pending · acknowledged ·
    accepted receipt adopts the known session; ``uncertain`` or ``withheld`` is attention, never an adoption, the
    Conductor told once with the receipt; ``SystemExit``, ``SeatError`` or a read error sent nothing — the identity
    is kept, pending and exposed. The native side beneath it is the owner's own offline wire; never a live send."""
    import oc_backend
    store = file_store
    SID = "ses_case" if case in ("delivered", "sent", "opencode-error", "no-such-session") else "cc-case"
    backend = "claude" if SID.startswith("cc-") else "opencode"
    sb, seats = board(store)
    sb.on(by="test", why="a fixture program", program=P)
    adapter = seats.door._adapters["claude"]
    monkeypatch.setattr(return_lanes, "BOARD", lambda s: sb)
    c = commitments.make(store, program=P, socket="[ap:WORK06]", watch=None, agent="quick-opus55-max",
                         command=["quick", "--agent", "quick-opus55-max", "--socket", "[ap:WORK06]", "--program",
                                  P, "--no-wait"], made_by=COND, rule="return_start",
                         body={"after": "cc-a", "author_socket": None}, now=T0)
    child = actions.intend(store, "run_return_start", event=None, commitment=c["id"], program=P, target="[ap:WORK06]")
    created: list = []
    dispatch = {"run_return_start": lambda s, r, a, **kw: return_lanes.start_action(
        s, r, a, runner=lambda argv, env: created.append(argv) or (_ for _ in ()).throw(
            KeyboardInterrupt("the child dies after the create, its reply lost")),
        sessions_on=lambda socket, proof=False: [],   # the child's own read: the create was not known yet
        **{k: v for k, v in kw.items() if k in ("now", "settle")})}
    real_witness = dying_witness(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        return_actions.run(child["id"], store=store, dispatch=dispatch)   # the create happened; the reply is lost
    monkeypatch.setattr(return_actions, "_witness", real_witness)

    if backend == "opencode":
        fixture = first_input_fixture(monkeypatch, tmp_path, SID, delivered=(case == "delivered"))
        if case == "sent":
            fixture["wire"].history[SID] = []                          # nothing there yet: the call sends it
        if case == "no-such-session":
            fixture["wire"].sessions.pop(SID)                          # the wire answers 404: SystemExit, nothing sent
        if case == "opencode-error":
            class BrokenWire(OpenCodeWire):
                def __call__(self, method, path, body=None, timeout=60):
                    if method == "GET" and path.rstrip("/").endswith(SID) and path.count("/") == 3:
                        return 500, {"_tag": "Boom"}                   # a read error: OpenCodeError, nothing sent
                    return super().__call__(method, path, body, timeout)
            fixture["wire"].__class__ = BrokenWire
    else:
        folder = tmp_path / "first-inputs"
        monkeypatch.setenv("OC_FIRST_INPUT_DIR", str(folder))
        record = {"v": 1, "backend": "claude", "session": SID, "socket": "[ap:WORK06]",
                  "message_id": "cc-message-1", "text": "the recorded first message", "stamp": None,
                  "recorded_at": T0}
        path = oc_seat.first_input_path(SID)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record), encoding="utf-8")
        host = FakeHost(tmp_path)
        monkeypatch.setattr("oc_claude.connect", lambda **kw: host)
        wanted = {"acknowledged": {"acknowledged": True}, "accepted": {"status": "accepted"},
                  "uncertain": {"status": "uncertain"}, "withheld": {"status": "withheld"}}.get(case)
        if wanted is None:                                             # seat-error: the host refuses before any send
            monkeypatch.setattr("oc_claude.wait_ready",
                                lambda *a, **k: (_ for _ in ()).throw(
                                    oc_backend.SeatError("the host refuses the session", exit_code=1)))
        monkeypatch.setattr(host, "call",
                            lambda verb, **kw: dict(wanted) if verb == "receipt" and wanted else None)

    said = return_actions.run(child["id"], store=store, settle_dispatch={
        "run_return_start": lambda s, r, a, **kw: return_lanes.start_action(
            s, r, a, settle=True, sessions_on=lambda socket, proof=False: [SID])}, alive=lambda claim: False)
    start_row, = store.read("SELECT * FROM sb_actions WHERE kind='start_seat' AND commitment=?", (c["id"],))
    child_row, = store.read("SELECT * FROM sb_actions WHERE kind='run_return_start' AND commitment=?", (c["id"],))
    wakes = [e for e in store.events() if e.get("kind") == "action.done" and e.get("action") == "wake"
             and not e.get("would")]
    if case in ("delivered", "sent", "acknowledged", "accepted"):
        assert start_row["state"] == "done" and json.loads(start_row["evidence"]).get("adopted") == SID
        first = (json.loads(child_row["evidence"]).get("first_input") or {})
        assert first.get("state") in ("delivered", "acknowledged", "accepted", "pending") \
            or first.get("sent") is True
        assert wakes == []                                             # the ordinary adoption needs no notice
        if case == "sent":
            assert len(fixture["sends"]) == 1                          # the recorded message went once, under its id
    elif case in ("uncertain", "withheld"):
        assert start_row["state"] == "intended"                        # never adopted on an unproved first input
        first = (json.loads(child_row["evidence"]).get("first_input") or {})
        assert first.get("state") == case
        assert len(wakes) == 1 and case in adapter.sent[0][1]          # the Conductor is told once, with the receipt
    else:
        assert start_row["state"] == "intended"                        # nothing was sent: retain and expose
        first = (json.loads(child_row["evidence"]).get("first_input") or {})
        assert first.get("nothing_sent") and wakes == []
    assert len(created) == 1                                           # never a second create or input


def test_pass_does_not_wait_on_action_or_once_lock(tmp_path, monkeypatch, engine_dir):
    """A real, separate child process has claimed its action and is inside its body, holding its once record,
    blocked on a pipe the test holds; while it waits, another program's return is delivered through the real Door
    and the pass completes in under five seconds, and ``Switchboard.settle`` on the held key answers pending without
    entering ``Store.once``; then the child dies, and its settlement runs outside the pass's blocking section with
    no second effect. A standalone dead spawn (``/bin/true``) is settled again in under five seconds with
    ``Store.once`` forbidden, and its respawned child closes the row once: the body never runs twice."""
    store = Store.open()
    sb, seats = board(store)
    row = actions.intend(store, "route_return", event=None, rule="watch:900000001", program=P, target="ses_w")
    return_actions.intend_once(store, row)
    body_marker = tmp_path / "body-marker"

    child_code = f"""
import sys
sys.path.insert(0, {str(Path(__file__).parent)!r})
from engine.store import Store
from engine.switchboard import actions, return_actions

def held_body(store_, row_, act_, *, now=None, settle=False):
    with open({str(body_marker)!r}, "a", encoding="utf-8") as fh:
        fh.write("entered the body once\\n")     # after the claim, inside the once record
    sys.stdin.readline()                          # blocked: the test holds the pipe
    act.done("done", {{"held": True}})
    actions.finish(store_, row_, "done", receipt={{"held": True}}, now=now)
    return "the held body finished"

return_actions.run({row['id']}, dispatch={{"route_return": held_body}})
"""
    child = subprocess.Popen([sys.executable, "-c", child_code], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env={**os.environ, "OC_ENGINE_DIR": str(engine_dir)})
    try:
        deadline = time.time() + 30
        while time.time() < deadline and not body_marker.exists():
            time.sleep(0.05)
        claim = (return_actions._row(store, row["id"], by_id=True).get("evidence") or {}).get("claim")
        assert body_marker.exists()                          # the body is inside its once record
        assert claim and claim.get("pid") == child.pid       # the child claimed with its own real witness
        witness = {"pid": claim["pid"], "start": claim["start"]}
        assert return_actions.claimant_alive(witness) is True

        # while it waits, another program's return is delivered through the real Door in a pass, and the whole
        # pass completes without waiting on the held child or its once lock
        sb.on(by="test", why="a second fixture program", program=P2)
        sb.watch("ses_other", owner=f"conductor:{P2}", program=P2, by=COND, now=T0 + 4)
        base.ended(store, "ses_other", subject="OTHER01", at=T0 + 5, program=P2)
        began = time.time()
        report = sb.step(T0 + 6)                             # P2's delivered doorbell wakes through the Door
        assert time.time() - began < 5                       # no wait on the held child anywhere in the pass
        assert not any(f"watch:1" in line for line in report["did"])
        p2_wakes = [r for r in store.read("SELECT * FROM sb_actions WHERE kind='wake' AND program=?", (P2,))
                    if r["state"] == "done"]
        assert p2_wakes and any("ses_other" in (t or "") for _, t in
                                seats.door._adapters["claude"].sent)   # delivered, visible in the sent list

        # the held key answers pending, and the settler never enters a once lock to learn it
        original_once = Store.once

        def no_once(self, key):   # noqa: ANN001
            raise AssertionError("the settler entered a once lock")

        monkeypatch.setattr(Store, "once", no_once)
        began = time.time()
        said = sb.settle(row["key"])
        assert time.time() - began < 5
        monkeypatch.setattr(Store, "once", original_once)
        assert "pending" in said and str(child.pid) in said

        # the child dies — a zombie the test deliberately does not reap — and its settlement is dispatched
        # outside the pass's blocking section, the body never running a second time
        child.kill()
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                with open(f"/proc/{child.pid}/stat", "rb") as fh:
                    state = fh.read().decode("utf-8", "replace")
                if state[state.rfind(")") + 2:].split()[0] in ("Z", "X"):
                    break
            except Exception:  # noqa: BLE001 — already reaped
                break
            time.sleep(0.05)
        monkeypatch.setattr(Store, "once", no_once)
        began = time.time()
        said = sb.settle(row["key"])                         # the dead claimant dispatches, no once lock entered
        assert time.time() - began < 5
        monkeypatch.setattr(Store, "once", original_once)
        assert "spawned again" in said                       # its settlement is dispatched, outside the pass
        assert body_marker.read_text(encoding="utf-8").count("entered the body once") == 1
        # the respawned settle child closes the row from the receipts, and the body never runs again
        said = return_actions.run(row["id"], store=store, settle_dispatch=return_actions.SETTLE,
                                  alive=lambda claim_: False)
        assert store.read("SELECT outcome FROM engine_once WHERE key=?", (row["key"],))[0]["outcome"] is not None
        assert store.read("SELECT state FROM sb_actions WHERE id=?", (row["id"],))[0]["state"] == "failed"
        assert store.read("SELECT outcome FROM engine_once WHERE key=?", (row["key"],))[0]["outcome"] == "failed"
        assert body_marker.read_text(encoding="utf-8").count("entered the body once") == 1   # no second effect

        # a standalone dead spawn: its child is provably dead before the settle reads it, so the U2 skip reads the
        # witness and dispatches again — outside the blocking section, never entering a once lock
        row2 = actions.intend(store, "route_return", event=None, rule="watch:900000002", program=P, target="ses_w")
        return_actions.intend_once(store, row2)
        dead = return_actions.spawn(store, row2, launcher="/bin/true", log_dir=str(tmp_path), now=T0)
        witness = {"pid": dead["pid"], "start": (evidence_of(store, row2["id"])[0].get("spawn") or {}).get("start")}
        deadline = time.time() + 10
        while time.time() < deadline and return_actions.claimant_alive(witness) is True:
            time.sleep(0.05)
        assert return_actions.claimant_alive(witness) is False
        monkeypatch.setattr(Store, "once", no_once)
        began = time.time()
        said = sb.settle(row2["key"])                        # its spawned child is provably dead: spawn again, at once
        took = time.time() - began
        monkeypatch.setattr(Store, "once", original_once)
        assert took < 5 and "spawned again" in said
        # the respawned real child settles the row; the once key closes; nothing was run twice
        deadline, state = time.time() + 30, None
        while time.time() < deadline:
            state = store.read("SELECT state FROM sb_actions WHERE id=?", (row2["id"],))[0]["state"]
            if state != "intended":
                break
            time.sleep(0.2)
        assert state == "failed", "the respawned child never finished its settlement"
        assert store.read("SELECT outcome FROM engine_once WHERE key=?", (row2["key"],))[0]["outcome"] == "failed"
        assert body_marker.read_text(encoding="utf-8").count("entered the body once") == 1   # nothing ran twice
    finally:
        try:
            os.waitpid(child.pid, 0)                         # the test reaps only what it started
        except (ChildProcessError, OSError):
            pass


def test_claim_witness_carries_the_boot_id_and_reads_through_the_shared_process_witness():
    """New claims and spawns keep pid and start tick for stored compatibility and add the boot id; a claim from
    another boot, another start tick or a dead pid is provably dead, never alive."""
    from proc_witness import boot_id, proc_witness
    mine = proc_witness(os.getpid())
    assert mine is not None and boot_id() is not None
    seen = return_actions._witness(os.getpid())
    assert seen == {"pid": os.getpid(), "start": mine["start_ticks"], "boot_id": mine["boot_id"]}
    assert return_actions.claimant_alive(seen) is True
    assert return_actions.claimant_alive({**seen, "start": mine["start_ticks"] + 1}) is False
    assert return_actions.claimant_alive({**seen, "boot_id": "another boot"}) is False
    assert return_actions.claimant_alive({"pid": mine["pid"], "start": mine["start_ticks"]}) is True  # old record
    assert return_actions.claimant_alive(None) is None
