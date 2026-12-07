"""U3 Leg 4, P3's named gaps ([ap:1AJIEE] §§5.2, 6.2, 6.3, 6.5, 6.11; the adoption ruling [ap:53GJN0]): adoption is
the program's own policy field AND stage 2; the return-fork-proof verb is a thin adapter over ForkLane.proof; an
adopted manual self-call feeds the same serial lane and launches its attempt 1 itself; FIND_PAGE's and FORK_CALLS'
defaults; the heavy signals' inputs (the size-only tree metric, the current outcome fields on U2's ReturnContext).

The fixture is test_switchboard_conductor_forks' (real store, U2 dispatcher, action child, U1 parser and Door); the
manual door's is test_oc_seat_conductor_fork's. No live Workflowy, ledger, host or engine store is touched.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

import oc_seat
from engine.switchboard import Switchboard, return_actions, return_lanes
from test_conductor_bookkeeping_forms import run_block
from test_engine_switchboard import T0
from test_oc_seat_conductor_fork import CON, PROGRAM, RET, conducting, fork  # noqa: F401
from test_switchboard_conductor_forks import (BASE, P, env, episode_of, fork_page, fork_rows, land,  # noqa: F401
                                              qualify, run_child, switchboard_verb)


class FakeWorkflowy:
    """One Workflowy client as the readers' defaults use it: ``call(family, verb, params)`` answered per verb."""

    def __init__(self, **replies):
        self.replies, self.calls = replies, []

    def __call__(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def call(self, family, verb, params=None):
        self.calls.append((family, verb, params))
        return self.replies[verb](params)


def size_reply(n):
    return lambda params: json.dumps({"rows": [{"metrics": {"subtree_bytes": n}}]})


# ---------------------------------------------------------------- item 1: adoption, ruled

def test_adoption_needs_the_policy_field_and_stage_two(env, monkeypatch):
    F = env.F
    live = {"opted_in": True, "off": False}
    assert F.adoption(P, {"return_loop": "adopted"}, live)["opted_in"] is True
    for policy in (None, {}, {"conductor_fork": "heavy"}, {"return_loop": True}, {"return_loop": "on"},
                   "return_loop: adopted"):
        assert F.adoption(P, policy, live) is None                # missing or unreadable: not adopted, no refusal
    for switch in (None, {}, {"opted_in": True}, {"opted_in": False, "off": False}, {"opted_in": True, "off": True},
                   {"opted_in": "yes", "off": False}):
        assert F.adoption(P, {"return_loop": "adopted"}, switch) is None   # an unknown switch is not adopted

    # a live-shaped program: stage 2 live for --then-start, a heavy dial, no return_loop field
    reads = []
    monkeypatch.setattr(F, "BASE_CONTEXT", lambda session: reads.append(("context", session)) or 0.30)
    monkeypatch.setattr(F, "OUTPUT_SIZE", lambda handle: reads.append(("size", handle)) or
                        {"bytes": 31_000, "metric": "subtree_utf8_bytes", "basis": "fixture"})
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "heavy"})
    assert env.sb.live(P)
    said, rid = qualify(env, "ses_live")
    assert "has not adopted the return loop" in said and "lane 2" in said
    assert fork_rows(env) == [] and reads == [] and env.native.launched == []   # no claim, no live read, no fork
    assert [s for s, _ in env.adapter.sent] == [BASE]                            # lane 2 delivered it, once
    assert episode_of(env, rid)["observation"]["value"]["handler"] == "Conductor"

    # the field with an unreadable switch: not adopted either, before any selection
    lane = F.ForkLane(env.sb)

    def unreadable(program=None):
        raise RuntimeError("the switch table is unreadable")
    monkeypatch.setattr(env.sb, "switch", unreadable)
    got = lane.route({"program": P, "policy": {"return_loop": "adopted"}, "return_id": "r", "rows": {"watch": 1},
                      "tenure": {"session": BASE}, "target": {"socket": "[ap:OUT]"}})
    assert got["route"] == "conductor" and "not adopted" in got["reason"] and reads == []


# ---------------------------------------------------------------- item 2: the return-fork-proof verb

def test_return_fork_proof_verb_is_a_thin_adapter(env, monkeypatch, capsys):
    import oc_switchboard
    monkeypatch.setattr(Switchboard, "open", lambda *a, **k: env.sb)
    qualify(env, "ses_p1")
    row, = fork_rows(env)
    run_child(env, row["id"])                                    # packet, arm: attempt 1 reserved and bound
    entry = return_actions._row(env.store, row["id"], by_id=True)["evidence"]["attempts"][0]
    argv = ["return-fork-proof", "--id", str(row["id"]), "--attempt", "1", "--candidate", entry["candidate"]]
    capsys.readouterr()
    assert oc_switchboard.main(argv + ["--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got == json.loads(json.dumps(env.F.ForkLane(env.sb).proof(row["id"], 1, entry["candidate"])))
    assert hashlib.sha256(got["nonce"].encode()).hexdigest() == entry["nonce_hash"]   # an identical repeat adopts
    assert got["returns"] == [r["return_id"] for r in row["evidence"]["returns"]]
    assert oc_switchboard.main(argv) == 0
    text = capsys.readouterr().out
    assert entry["candidate"] in text and got["nonce"] not in text                   # no token in the human line
    before = return_actions._row(env.store, row["id"], by_id=True)["evidence"]
    assert oc_switchboard.main(argv[:-1] + ["another-candidate", "--json"]) == 4
    assert json.loads(capsys.readouterr().out)["refused"] == "input_conflict"
    assert oc_switchboard.main(argv[:2] + ["999999"] + argv[3:]) == 4
    assert "missing_source" in capsys.readouterr().out
    assert return_actions._row(env.store, row["id"], by_id=True)["evidence"] == before   # nothing changed
    with pytest.raises(SystemExit) as malformed:
        oc_switchboard.main(["return-fork-proof", "--id", str(row["id"])])
    assert malformed.value.code == 2


# ---------------------------------------------------------------- item 3: the manual door feeds the same lane

def manual_setup(env, conducting, monkeypatch, tmp_path, *, policy):
    """A lane-2 return delivered into the manual door's own Conductor, its input the base's current wake."""
    F = env.F
    env.sb.on(by="test", why="the manual door's program", program=PROGRAM)
    env.meta.conductor = CON
    monkeypatch.setattr(F, "BASE_CONTEXT", lambda session: 0.50)   # heavy not selected: lane 2 delivers it
    said, rid = qualify(env, "ses_man", program=PROGRAM)
    assert "lane 2" in said and fork_rows(env, PROGRAM) == []
    lane2 = episode_of(env, rid)["observation"]["value"]
    assert lane2["base_session"] == CON and lane2["input_id"]
    conducting["host"].record["last_input_uuid"] = lane2["input_id"]
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: dict(policy))
    monkeypatch.setattr(Switchboard, "open", lambda *a, **k: env.sb)
    from engine import store as engine_store       # the door checks the store exists; here it is this test's board
    monkeypatch.setattr(engine_store, "default_path", lambda: tmp_path)
    monkeypatch.setattr("oc_switchboard.VERB", switchboard_verb)
    return rid, lane2


def test_adopted_manual_self_call_transfers_its_wake_and_launches_at_its_turn(conducting, env, monkeypatch,
                                                                              tmp_path):
    rid, lane2 = manual_setup(env, conducting, monkeypatch, tmp_path,
                              policy={"return_loop": "adopted", "conductor_fork": "heavy"})
    pauses = []

    def pause(seconds):                    # the door waits for its action's turn; the engine's child runs meanwhile
        pauses.append(seconds)
        run_child(env, fork_rows(env, PROGRAM)[-1]["id"])
    monkeypatch.setattr(oc_seat, "_turn_pause", pause)
    started = fork(conducting, RET)
    row, = fork_rows(env, PROGRAM)
    ev = row["evidence"]
    assert pauses and ev["entry"] == "manual" and [r["return_id"] for r in ev["returns"]] == [rid]
    assert ev["adoption"]["policy"] == {"return_loop": "adopted"} and ev["delivery"]["input_id"] == lane2["input_id"]
    assert ev["manual_proof"]["call"] == "toolu_c1" and "the-binding" not in json.dumps(ev)   # never stored
    kw = conducting["started"][-1]
    assert kw["fork_self_binding"] == "the-binding" and "fork_return_proof" not in kw   # the manual native branch
    assert kw["labels"]["fork_point"] == "call" and kw["labels"]["fork_call"] == "toolu_c1"
    assert "CONDUCTOR PAGE" in kw["prompt"] and ev["packet"] in kw["prompt"]          # the common page prompt
    assert ev["manual_launch"]["native_id"] == started.eid == kw["execution_id"]
    assert ev["manual_launch"]["state"] == "launched" and episode_of(env, rid)["owner"] == {"action": row["id"]}

    # the engine's chain carries the fork's one page: U1 once, one delta, the episode settled by the fork
    run = run_block(producer={"kind": "fork", "session": started.eid, "conductor_number": 7, "base_session": CON})
    env.notes["[ap:MANPG]"] = fork_page(row["id"], returns=[rid], run=run)
    env.native.lands(started.eid, "[ap:MANPG]")
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "done" and env.ops == ["[ap:MANPG]"] and env.native.launched == []
    value = episode_of(env, rid)["observation"]["value"]
    assert value["handler"] == "fork" and value["fork_session"] == started.eid
    assert value["input_id"] == lane2["input_id"] and value["base_session"] == CON   # one episode, both looks

    # a repeated call joins the same action and launches nothing
    count = len(conducting["started"])
    again = fork(conducting, RET)
    assert again.eid == started.eid and len(conducting["started"]) == count and len(fork_rows(env, PROGRAM)) == 1


def test_manual_self_call_without_adoption_or_delivery_is_todays_fork(conducting, env, monkeypatch, tmp_path):
    manual_setup(env, conducting, monkeypatch, tmp_path, policy={"conductor_fork": "heavy"})   # no return_loop
    monkeypatch.setattr(oc_seat, "_turn_pause", lambda s: pytest.fail("an unadopted call waited for an action"))
    fork(conducting, RET)
    kw = conducting["started"][-1]
    assert "copied just after the call that started you" in kw["prompt"] and fork_rows(env, PROGRAM) == []
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"return_loop": "adopted"})
    conducting["host"].record["last_input_uuid"] = "another-input"   # the current wake delivered no return
    fork(conducting, RET)
    assert "copied just after the call" in conducting["started"][-1]["prompt"] and fork_rows(env, PROGRAM) == []


# ---------------------------------------------------------------- item 4: FIND_PAGE's and FORK_CALLS' defaults

def test_find_page_and_fork_calls_defaults(env, monkeypatch, tmp_path):
    F = env.F
    ledger = tmp_path / "usage.sqlite"
    db = sqlite3.connect(ledger)
    db.execute("CREATE TABLE calls (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, timestamp REAL NOT NULL)")
    db.executemany("INSERT INTO calls VALUES (?,?,?)", [("c2", "cc-fork-1", 2.0), ("c1", "cc-fork-1", 1.0),
                                                        ("c3", "cc-fork-1/agent-a", 3.0), ("x", "cc-other", 1.0)])
    db.commit()
    db.close()
    monkeypatch.setattr(F, "USAGE_LEDGER", str(ledger))
    monkeypatch.setattr(F, "FORK_CALLS", None)
    monkeypatch.setattr(F, "FIND_PAGE", None)
    assert F.fork_calls("cc-fork-1") == ["c1", "c2", "c3"]       # the fork's own calls and its native subagents'
    assert F.fork_calls("cc-unseen") is None                     # not ingested yet: a gap, never zero
    monkeypatch.setattr(F, "USAGE_LEDGER", str(tmp_path / "absent.sqlite"))
    assert F.fork_calls("cc-fork-1") is None
    monkeypatch.setattr(F, "USAGE_LEDGER", str(ledger))

    # attempt 1 lands its page, then its turn fails without announcing it: the search finds it and it is adopted
    _, rid = qualify(env, "ses_f1")
    row, = fork_rows(env)
    run_child(env, row["id"])
    sid = env.native.launched[-1]["id"]
    run = run_block(producer={"kind": "fork", "session": sid, "conductor_number": 3, "base_session": BASE})
    env.notes["[ap:LANDED]"] = fork_page(row["id"], returns=[rid], run=run)
    env.notes["[ap:OTHERPG]"] = fork_page(row["id"] + 50, returns=[rid], run=run)   # another action's page
    hits = ("Source: cached subtree.\n\n"
            'Matched 1 lines in 0a1b2c3d-0000-4000-8000-000000000001 "[ap:OTHERPG] Conductor return · x":\n'
            "  12 | action: '57'\n"
            'Matched 1 lines in 0a1b2c3d-0000-4000-8000-000000000002 "[ap:LANDED] Conductor return · y":\n'
            f'  12 | action: "{row["id"]}"\n')
    wf = FakeWorkflowy(search=lambda params: hits)
    monkeypatch.setattr(F, "WORKFLOWY", wf)
    env.native.fails(sid)
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "done" and env.ops == ["[ap:LANDED]"] and len(env.native.launched) == 1   # no retry
    (family, verb, params), = wf.calls
    assert (family, verb, params["root_handle"], params["is_regex"]) == ("node", "search", P, True)
    assert str(row["id"]) in params["query"]
    attempt = done["evidence"]["attempts"][0]
    assert sid == "cc-fork-1" and attempt["call_ids"] == ["c1", "c2", "c3"] and attempt["call_ids_gap"] is None
    assert episode_of(env, rid)["observation"]["value"]["fork_call_ids"] == ["c1", "c2", "c3"]   # the paid join
    assert F.ForkLane(env.sb)._find_page(P, row["id"] + 1, 1) is None          # nothing of that action validates


# ---------------------------------------------------------------- item 5: the heavy signals' inputs

def test_heavy_signals_read_size_and_current_outcome(env, monkeypatch):
    F = env.F
    monkeypatch.setattr(F, "OUTPUT_SIZE", None)
    sizes = {"n": 30_000}
    wf = FakeWorkflowy(ancestors=lambda params: size_reply(sizes["n"])(params))
    monkeypatch.setattr(F, "WORKFLOWY", wf)
    got = F.output_size("[ap:OUT001]")
    assert got["bytes"] == 30_000 and got["metric"] == "subtree_utf8_bytes" and got["at"] and "tree" in got["basis"]
    assert wf.calls[-1][:2] == ("node", "ancestors") and wf.calls[-1][2]["metrics"] is True
    assert "unavailable" in F.output_size(None) and "unavailable" in F.output_size("ses_x")

    # the current outcome fields, from the episode's own snapshot by the established readers
    cur = return_lanes._current_fields
    assert cur({}) == {} and cur({"note": ""}) == {}
    assert cur({"note": "prompt\n## PARTIAL\nstopped at the parser\n"})["outcome"] == "PARTIAL"
    fenced = "prompt\n```\n## PARTIAL\n```\n## Result\ndone\n"
    assert cur({"note": fenced})["landing"] == "result" and "outcome" not in cur({"note": fenced})
    audit = {"note": "## Result\nfindings\n", "gate_records": [
        {"target": "[ap:T]", "target_version": "a", "fields": {"verdict": "AMEND", "findings": ["F1"]}}]}
    assert cur(audit)["verdict"] == "AMEND" and cur(audit)["findings"] == ["F1"]
    stale = {"note": "## Result\nold\n## Continuation\nresumed\n", "gate_records": audit["gate_records"]}
    assert "verdict" not in cur(stale)                           # no current report: its old record is not current
    relay = {"note": "", "identity": {"kind": "relay", "outcome": {"code": 3, "reason": "blocked"}}}
    assert cur(relay)["outcome"] == "blocked"

    # through the real path: 30,000 bytes qualifies heavy; 29,999 with a plain Result does not
    _, rid = qualify(env, "ses_big")
    row, = fork_rows(env)
    assert [s["signal"] for s in row["evidence"]["selection"]["signals"]] == ["output_size"]
    sizes["n"] = 29_999
    said, _ = qualify(env, "ses_small", at=T0 + 70)
    assert "No established heavy-return signal" in said and len(fork_rows(env)) == 1
    assert row["evidence"]["context"]["current"]["landing"] == "result"

    # a PARTIAL is a current-outcome signal: the ReturnContext carries it to the selection
    env.notes["[ap:PARTIAL]"] = "prompt\n## PARTIAL\nstopped at the parser\n"
    real = return_lanes._snapshot

    def partial_output(sb, w, *, now):
        snap = real(sb, w, now=now)
        return {**snap, "note": env.notes["[ap:PARTIAL]"]}
    monkeypatch.setattr(return_lanes, "_snapshot", partial_output)
    qualify(env, "ses_part", at=T0 + 80)
    newest = fork_rows(env)[-1]
    assert newest["id"] != row["id"]
    assert [s["signal"] for s in newest["evidence"]["selection"]["signals"]] == ["current_outcome"]
    assert newest["evidence"]["context"]["current"]["outcome"] == "PARTIAL"
