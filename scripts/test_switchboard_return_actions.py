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
import time

import pytest

from engine.door import Door
from engine.store import Store
from engine.switchboard import Switchboard, actions, commitments, checks  # noqa: F401 — the board's own furniture
from engine.switchboard import return_actions
from test_engine_switchboard import Adapter, Meta, Seats, T0

P, P2 = "[ap:PROG01]", "[ap:OTHER1]"
COND = "cc-c0000000-0000-4000-8000-00000000000c"


@pytest.fixture()
def engine_dir(tmp_path, monkeypatch):
    folder = tmp_path / "engine"
    monkeypatch.setenv("OC_ENGINE_DIR", str(folder))
    return folder


def board(store: Store, **world):
    """A board on the given store, its Manager-on-duty looks quiet; the first pass starts the event cursor."""
    seats = Seats(Door(store, {"claude": Adapter()}))
    quiet = {"look": lambda target: {"phase": "running"}, "settle": lambda now: {},
             "ring": lambda w, ring, now: None, "alert": lambda text, **kw: {"delivery": "batch"}}
    sb = Switchboard(store, seats, Meta(), world={**quiet, **world})
    sb.step(T0 - 10)
    return sb, seats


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

def test_kill_points_and_uncertain_native_effects(tmp_path, monkeypatch):
    """Piece A's kill points (contract §7): before and after the intent, the spawn, the witness write, the claim, and
    a dead claimant's settlement — one effect, never two, and an effect that may have happened is never run again."""
    store = Store.memory()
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


def test_the_registered_names_exist_before_the_rules_load():
    """The four kinds joined ``actions.ACTIONS`` and the four checks joined ``CHECKS`` at import, additively; the
    shipped rules file loads with them."""
    from engine.switchboard import rules as R
    for kind in ("route_return", "run_page", "run_return_start", "prepare_message"):
        assert kind in actions.ACTIONS
    for name in ("return_outcome_available", "return_rule_matches", "prepared_target_ready", "return_clock_due"):
        assert name in checks.CHECKS
    assert set(R.load().rules) >= {"return_start", "return_route", "return_clock"}


# ---------------------------------------------------------------------------------------------- the pass's boundary

def test_pass_does_not_wait_on_action_or_once_lock(tmp_path, monkeypatch, engine_dir):
    """A real child, held, while another program's wake and a pass complete; the settler never enters a once lock; a
    child that dies before its claim is settled again, outside the pass's blocking section."""
    store = Store.open()
    sb, seats = board(store)
    row = actions.intend(store, "route_return", event=None, rule="watch:1", program=P, target="ses_w")
    return_actions.intend_once(store, row)
    spawned = return_actions.spawn(store, row, log_dir=str(tmp_path))   # the real child; its env carries OC_ENGINE_DIR
    assert spawned["pid"] > 0
    # the hold: one open write transaction keeps the real child at its own claim (BEGIN IMMEDIATE), never past it
    with store.write("sb"):
        began = time.time()
        other = actions.intend(store, "wake", event=None, rule="another-programs", program=P2, target="manager")
        actions.finish(store, other, "done", receipt={"state": "delivered"})
        report = sb.step(T0 + 5)                       # the whole pass completes while the child waits
        assert time.time() - began < 5                 # no wait on the child anywhere in the pass
        assert not any(f"watch:1" in line for line in report["did"])
    # released, the child claims and finishes: its production body is a later piece, so it closes unresolved, once
    deadline, state = time.time() + 30, None
    while time.time() < deadline:
        state = store.read("SELECT state FROM sb_actions WHERE id=?", (row["id"],))[0]["state"]
        if state != "intended":
            break
        time.sleep(0.2)
    assert state == "failed", "the real child never finished its claim-and-close"
    assert store.read("SELECT outcome FROM engine_once WHERE key=?", (row["key"],))[0]["outcome"] == "failed"

    # the settler never enters a once lock: the U2 skip reads the claim and dispatches, outside the blocking section
    row2 = actions.intend(store, "route_return", event=None, rule="watch:2", program=P, target="ses_w")
    return_actions.intend_once(store, row2)
    dead = return_actions.spawn(store, row2, launcher="/bin/true", log_dir=str(tmp_path), now=T0)
    # its child exits at once; the witness says so before the settle reads it
    witness = {"pid": dead["pid"], "start": (evidence_of(store, row2["id"])[0].get("spawn") or {}).get("start")}
    deadline = time.time() + 10
    while time.time() < deadline and return_actions.claimant_alive(witness) is True:
        time.sleep(0.05)
    assert return_actions.claimant_alive(witness) is False
    original_once = Store.once

    def no_once(self, key):   # noqa: ANN001 — the settler must not enter one
        raise AssertionError("the settler entered a once lock")

    monkeypatch.setattr(Store, "once", no_once)
    began = time.time()
    said = sb.settle(row2["key"])                  # its spawned child is provably dead: spawn again, at once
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
    assert state == "failed"
    assert store.read("SELECT outcome FROM engine_once WHERE key=?", (row2["key"],))[0]["outcome"] == "failed"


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
