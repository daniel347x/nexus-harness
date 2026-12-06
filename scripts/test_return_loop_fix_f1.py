"""U2 fix leg (WorkOrder [ap:D8JDI1] U2F-W1; Report [ap:P072AP] F1; contract [ap:YTGG90] §§6.8, 7; Ledger U2F-L1):
a U2 start suspended at its firing by a Manager's or Dan's word wakes its Conductor once, as the engine's own
suspension does — a matched start, a scheduled start (B2's W5 test, ``test_return_loop_remediation_b2.py``) and a
scheduled PAGE alike — through the same qualified delivery a failed start uses; while the Switchboard is off the same
line stays queued. A matched start its checks suspend is recorded as the Conductor's to handle, never the script's.

Every return runs through the real Switchboard pass (``Switchboard.step``) and the real route child
(``return_lanes.route_action``) on the test's own store; turn ends are read through the real native adapters patched
only at their transport (Leg A's fixtures). No live backend, store or Workflowy is touched.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import conductor_bookkeeping
import test_engine_switchboard as base
from engine.switchboard import commitments, digest, return_lanes
from test_engine_switchboard import T0
from test_return_loop_remediation_a import (  # noqa: F401 — the native transports, in their own shapes
    AGY, AGY_INPUT, DONE, REAL_SEAT_RETURN_EVIDENCE, WORKER, agy, arm, of_kind, opencode, prepared, returns,
    start_once, start_rule, target, watch)
from test_switchboard_return_lanes import (  # noqa: F401 — the fixtures (the autouse ones apply here too)
    _not_live_view, arm_request, child_on_lanes_board, lanes_board, no_live_observation_file,
    no_live_return_evidence)

P, S, COND = base.P, base.S, base.COND
LOOP = Path(__file__).resolve().parents[1] / "docs" / "conductor-return-loop.md"


def _steer(store, at):
    """A Manager's word reaching the program, as Meta journals it."""
    store.event("meta", "steer.arrived", at=at, program=P, session=COND, cause="manager", input="m-steer")


def _at(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def _published(tmp_path, return_id):
    """The program's returns.jsonl records for one return id, as U1's observe_return wrote them."""
    path = tmp_path / "returns.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] \
        if path.exists() else []
    return [r for r in rows if r.get("return_id") == return_id]


def test_f1_a_matched_start_after_a_managers_steer_is_suspended_and_wakes_its_conductor_once(
        lanes_board, child_on_lanes_board, agy, monkeypatch, tmp_path):
    """F1's probe, matched: a start rule armed, then a Manager's steer, then the worker's matching return. The
    commitment is suspended and exactly one Door send names ``confirm N``; a second pass sends nothing more. The
    return is recorded as the Conductor's (U2F-L1), and after ``confirm`` the job starts once, with no further send."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    monkeypatch.setattr(conductor_bookkeeping, "seat_return_evidence", REAL_SEAT_RETURN_EVIDENCE)
    NEXT = "[ap:NEXT0F]"
    prepared(notes, NEXT)
    got = arm(sb, "op-steer", [start_rule("on GO the next", NEXT, equals="GO")],
              targets=[target(AGY, input_id=AGY_INPUT)])
    cid, = got["commitments"]
    wid, = got["watches"]
    _steer(store, T0 + 30)                                         # after arming, before the return

    agy.ends(AGY, [["Reading the sources."], ["Both pieces landed.", "GO"]])
    _, new = returns(sb, store, spawns, AGY, subject="WORK01", at=T0 + 60)
    assert commitments.get(store, cid)["state"] == "suspended"
    assert not of_kind(store, new, "run_return_start")             # nothing started
    (to, text), = adapter.sent                                     # the Conductor woken, once
    assert to == COND and "is suspended because a Manager's word reached the program" in text
    assert f"oc.sh switchboard confirm {cid}" in text and f"oc.sh switchboard cancel {cid}" in text
    assert not [d for d in digest.queued(store, P) if f"confirm {cid}" in d["text"]]   # delivered, not left queued
    sb.step(T0 + 70)
    sb.step(T0 + 80)
    assert len(adapter.sent) == 1                                  # a second pass sends nothing more

    # U2F-L1: the matched return is the Conductor's to handle (confirm or cancel), never counted as the script's
    episode = watch(store, wid)["episode"]
    return_id = episode["return_id"]
    assert return_id and episode["observation"]["value"]["handler"] == "Conductor"
    assert {r["handler"] for r in _published(tmp_path, return_id)} == {"Conductor"}

    # confirm: the start fires once through its own checks, and wakes nobody
    sb.confirm(cid, by=COND, now=T0 + 100)
    sb.step(T0 + 101)
    sb.step(T0 + 102)
    child, = [r for r in of_kind(store, spawns, "run_return_start") if r["commitment"] == cid]
    assert len(start_once(store, child, "ses_next0f", NEXT, now=T0 + 103)) == 1
    sb.step(T0 + 104)
    assert commitments.get(store, cid)["state"] == "fired"
    assert len(of_kind(store, spawns, "run_return_start")) == 1 and len(adapter.sent) == 1
    finished = _published(tmp_path, return_id)[-1]
    assert finished["handler"] == "Conductor" and finished.get("handled_at")   # the same id, now finished


def test_f1_the_same_matched_start_while_off_sends_nothing_and_queues_its_line(lanes_board, child_on_lanes_board,
                                                                               opencode):
    """F1's probe with the Switchboard off for the program: the same steer and matching return suspend the start
    with no Door send, its ``confirm N`` line queued for the Conductor's next message; switching on replays nothing."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    NEXT = "[ap:NEXT0G]"
    prepared(notes, NEXT)
    cid, = arm(sb, "op-steer-off", [start_rule("start it", NEXT)])["commitments"]
    _steer(store, T0 + 30)
    sb.off(by="dan", why="maintenance", program=P, now=T0 + 40)

    opencode.ends(WORKER, DONE)
    _, new = returns(sb, store, spawns, WORKER, subject="WORK01", at=T0 + 60)
    assert commitments.get(store, cid)["state"] == "suspended" and not of_kind(store, new, "run_return_start")
    assert adapter.sent == []                                      # no Door send while off
    line, = [d for d in digest.queued(store, P) if f"confirm {cid}" in d["text"]]
    assert line["held"] == 0 and line["source_key"].startswith(f"u2:commitment:{cid}:suspended:")
    sb.step(T0 + 70)
    sb.on(by="dan", why="back", program=P, now=T0 + 80)
    sb.step(T0 + 81)
    sb.step(T0 + 91)
    assert adapter.sent == []                                      # on again: nothing replays
    assert [d["id"] for d in digest.queued(store, P) if f"confirm {cid}" in d["text"]] == [line["id"]]


def test_f1_a_scheduled_page_suspended_at_its_instant_wakes_its_conductor_once(lanes_board, child_on_lanes_board):
    """F1's PAGE half: a page that starts no worker arms an ``after: {at}`` PAGE; a Manager's steer arrives before the
    instant. At the instant the item is suspended, nothing runs, and exactly one Door send names the page to step;
    later passes send nothing more."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    NPAGE = "[ap:NPAGE9]"
    rule = {"id": "page off-peak", "after": {"at": _at(T0 + 300)}, "when": {"source": "clock", "equals": "due"},
            "action": {"kind": "page", "page": NPAGE}}
    got = sb.returns.arm(arm_request(operation="op-night-page", input_sha256="6" * 64, targets=[],
                                     then={"schema_version": 1, "waits": [], "rules": [rule]}), by=COND, now=T0)
    holder = watch(store, got["watches"][0])
    (key, item), = holder["scheduled"].items()
    assert holder["return_target"]["kind"] == "clock" and item["state"] == "waiting"
    _steer(store, T0 + 100)
    sb.step(T0 + 200)
    assert adapter.sent == []                                      # before the instant: nothing
    sb.step(T0 + 310)                                              # the instant
    assert watch(store, holder["id"])["scheduled"][key]["state"] == "suspended"
    assert not of_kind(store, spawns, "run_page")                  # nothing ran
    (to, text), = adapter.sent                                     # the Conductor woken, once
    assert to == COND and f"scheduled PAGE {NPAGE}" in text and "is suspended" in text
    assert f'oc.sh step "{NPAGE}"' in text
    assert not [d for d in digest.queued(store, P) if f"scheduled PAGE {NPAGE}" in d["text"]]
    sb.step(T0 + 320)
    sb.step(T0 + 330)
    assert len(adapter.sent) == 1                                  # once


def test_f1_a_suspension_with_nobody_home_keeps_one_keyed_held_line(lanes_board, child_on_lanes_board):
    """The held delivery: a scheduled start suspended at its instant while the program's newest Conductor is proved
    not live sends nothing and keeps exactly one held line, keyed by its commitment, state and cause, for the
    successor's first message; later passes add nothing."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    NIGHT = "[ap:NIGHT2]"
    prepared(notes, NIGHT)
    rule = {"id": "start off-peak", "after": {"at": _at(T0 + 300)}, "when": {"source": "clock", "equals": "due"},
            "action": start_rule("x", NIGHT)["action"]}
    cid, = sb.returns.arm(arm_request(operation="op-night-held", input_sha256="8" * 64, targets=[],
                                      then={"schema_version": 1, "waits": [], "rules": [rule]}), by=COND,
                          now=T0)["commitments"]
    _steer(store, T0 + 100)
    meta.program = _not_live_view                                  # nobody home at the instant
    sb.step(T0 + 310)
    assert commitments.get(store, cid)["state"] == "suspended" and adapter.sent == []
    held, = [d for d in digest.queued(store, P) if f"confirm {cid}" in d["text"]]
    assert held["held"] == 1 and held["source_key"].startswith(f"u2:commitment:{cid}:suspended:")
    sb.step(T0 + 320)
    assert [d["id"] for d in digest.queued(store, P) if f"confirm {cid}" in d["text"]] == [held["id"]]
    assert adapter.sent == []


def test_f1_the_docs_say_the_conductor_is_woken():
    """``docs/conductor-return-loop.md``: the clock paragraph and the steer-race row say a suspended start wakes the
    Conductor, and that its line is queued while off."""
    text = LOOP.read_text(encoding="utf-8")
    clock = " ".join(text.split("## Relay targets and clock starts", 1)[1].split("\n## ", 1)[0].split())
    assert "it is suspended and the Conductor is woken once" in clock and "while `off`, the line is queued" in clock
    row, = [line for line in text.splitlines() if line.startswith("| A Manager or Dan steer races a start |")]
    assert "wakes the Conductor once" in row and "`confirm N` / `cancel N`" in row and "while `off`" in row
