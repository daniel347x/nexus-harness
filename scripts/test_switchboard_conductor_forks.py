"""U3 P3's engine chain ([ap:1AJIEE] §§5.1–5.2, 6.1, 6.4–6.6, 7, §9.1's P3 rows): the lane-3 provider installed in
U2's code-owned slot, owned only after its handling action durably claims the episode; one fork action per program
at a time through page settlement, other programs never waiting on it; the fork's one page carried out through U1's
own executor once; the named wakes and the fork_batch threshold on the one digest.

Every native and Workflowy boundary is a module seam (``conductor_forks.LAUNCH`` / ``FORK_WAIT`` / ``RUN_OPERATION``
… and U2's ``return_lanes.NOTE_READER`` / ``TURN_END`` / ``POLICY_READER``); the store, the Switchboard, U2's
dispatcher, the action child (``return_actions.run``), U1's parser and the Door are the real ones. No live backend,
store or Workflowy is touched.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import subprocess
import sys
import time

import pytest

import conductor_bookkeeping as B
import test_engine_switchboard as base
from engine.switchboard import Switchboard, digest, return_actions, return_lanes, watches
from seat_turn import TurnEnd
from test_conductor_bookkeeping_forms import fenced, run_block
from test_engine_switchboard import T0
from test_switchboard_return_lanes import _QuietDoor, route_child

P = "[ap:PROG]"                 # U1's fixture program, opted into the engine here too
Q = "[ap:OTHER1]"               # another program, never waiting on P's fork
BASE = "cc-conductor"           # U1's fixture Conductor, the engine's current tenure for P
PROVIDER = "engine.switchboard.conductor_forks:ForkLane"


def forks():
    """The module under test, imported per test so a missing capability is each test's own red."""
    return importlib.import_module("engine.switchboard.conductor_forks")


class Native:
    """The native fork boundary as a test plays it: the door's launch (reading the arm through P2's own resolver),
    the bounded observation of the fork's turn, and the fork's page."""

    def __init__(self, env):
        self.env, self.launched, self.turns, self.refuse, self.unknown, self.pending = env, [], {}, None, False, 0

    def launch(self, action_id):
        import conductor_fork_return as door
        arm = door.resolve_return_action(str(action_id))          # P2's own validation of the engine's arm
        if self.pending:
            self.pending -= 1
            raise door.Pending("the base's turn is open")
        if self.refuse:
            raise door.refuse(self.refuse, str(action_id))
        if self.unknown:
            raise RuntimeError("the native create reply was lost")
        sid = f"cc-fork-{len(self.launched) + 1}"
        self.launched.append({"action": str(action_id), "attempt": arm["attempt"], "candidate": arm["candidate"],
                              "packet": arm["packet"], "variant": arm.get("variant"), "id": sid})
        return {"execution_id": sid, "adopted": False, "action": str(action_id), "attempt": arm["attempt"]}

    def wait(self, session, max_s):
        return self.turns.get(session) or {"phase": "running", "final": ""}

    def lands(self, session, page):
        self.turns[session] = {"phase": "ended", "final": f"Done.\n\nCONDUCTOR PAGE · {page}"}

    def fails(self, session):
        self.turns[session] = {"phase": "failed", "final": "the fork's turn failed"}


def fork_page(action, *, attempt=1, returns, wake="none", question=None, run=None, decided="Accept the leg.",
              briefing="Collect the next leg.\n"):
    """A U1 return page written by a fork: producer fork with its base, and the one conductor_fork_return mapping
    inside Decided, outside run."""
    run = run or run_block(producer={"kind": "fork", "session": "cc-fork-1", "conductor_number": 3,
                                     "base_session": BASE})
    control = fenced({"conductor_fork_return": {"schema_version": 1, "action": str(action), "attempt": attempt,
                                                "returns": list(returns), "wake": wake, "question": question}})
    header = fenced({"conductor_return": {"schema_version": 1, "program": run["program"], "operation": run["id"]}}) \
        if run["next"] == {"mode": "none"} else ""             # U1's own page helper's rule
    return header + (
        "## What came back\nThe worker's leg returned.\n"
        f"## Decided\n{decided}\n\n{control}"
        "## For the next seat\n" + briefing +
        "## If it happens again\nNone.\n"
        "## For the human\nThe fork carried the return.\n"
        "## Run\n" + fenced({"run": run}))


def receipt(page, *, outcome="completed", starts=None):
    """U1's receipt shape for a controlled operation (tests 1, 2 and 4; test 3 runs U1's real executor)."""
    return {"operation": f"op-{page}", "identity": ["[ap:PROG]", page], "journal": f"/journal/{page}",
            "outcome": outcome, "starts": starts or {}, "produce": {"receipt": "[ap:RCPT]"}}


def switchboard_verb(argv):
    """Run the real thin CLI against the fixture's Switchboard.open, not a published-source child."""
    import contextlib
    import io
    import oc_switchboard

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = oc_switchboard.main(argv)
    return code, output.getvalue()


@pytest.fixture()
def env(monkeypatch, tmp_path):
    F = forks()
    spawns: list = []

    def spy(store, row, *, now=None):
        spawns.append({"id": row["id"], "kind": row["kind"], "rule": row.get("rule"), "key": row["key"]})
        return return_actions.annotate(store, row["id"], spawn={"pid": 700000, "start": 1, "at": now or T0}) or row

    sb, store, meta, seats, adapter, notes, runs = base.opted(spawn_action=spy, door=_QuietDoor())
    for program in (P, Q):
        sb.on(by="test", why="a fixture program", program=program)
    meta.conductor = BASE
    notes_by = {"[ap:STATE]": "```yaml\nconductor_state:\n  next_step: Collect the leg.\n```\n",
                "[ap:JOBPAGE]": fork_page(0, returns=["prior"]).replace("Collect the next leg.",
                                                                        "Build the parser, then stop.")}
    env = type("Env", (), {})()
    env.F, env.sb, env.store, env.meta, env.adapter, env.spawns, env.notes = F, sb, store, meta, adapter, spawns, notes_by
    env.native, env.ops, env.policy = Native(env), [], {"conductor_fork": "heavy"}
    env.children = {}                     # {handle: [{"handle", "title"}]}: the packet's report-detail inventory
    monkeypatch.setattr(return_lanes, "BOARD", lambda s: sb)
    monkeypatch.setattr(return_lanes, "NOTE_READER", lambda handle: notes_by.get(handle, ""))
    # the packet's report-detail inventory: no children in these fixtures unless a test names them
    monkeypatch.setattr(F, "CHILDREN", lambda handle: env.children.get(handle, []), raising=False)
    # the fixture programs adopted the return loop by their own DECISION (the policy field) and are live in stage 2
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"return_loop": "adopted", **env.policy})
    monkeypatch.setattr(return_lanes, "OBSERVATION_FILE", lambda program: str(tmp_path / "returns.jsonl"))
    monkeypatch.setattr("conductor_bookkeeping.seat_return_evidence",
                        lambda target, *, program: {"program": program, "return_id": f"ret-{target}",
                                                    "returned_at": "2026-12-06T00:00:00Z", "kind": "seat",
                                                    "target_session": target, "completion_id": "idle-owned",
                                                    "completion_basis": "fixture evidence"})
    monkeypatch.setattr(F, "BASE_CONTEXT", lambda session: 0.30)
    monkeypatch.setattr(F, "OUTPUT_SIZE", lambda handle: {"bytes": 31_000, "metric": "subtree_utf8_bytes",
                                                          "basis": "fixture size-only read"})
    monkeypatch.setattr(F, "BASE_FACTS", lambda session: {"generation": 4, "model": "claude-opus-5-5",
                                                          "variant": "high", "variants": ["high", "xhigh", "max"]})
    monkeypatch.setattr(F, "STATE_READER", lambda program: {"handle": "[ap:STATE]", "note": notes_by["[ap:STATE]"]})
    monkeypatch.setattr(F, "LAUNCH", lambda action_id: env.native.launch(action_id))
    monkeypatch.setattr(F, "FORK_WAIT", lambda session, max_s: env.native.wait(session, max_s))
    monkeypatch.setattr(F, "FIND_PAGE", lambda program, action, attempt: None)

    def no_live_workflowy():
        raise RuntimeError("no live Workflowy in this test")
    # the readers' defaults never reach the live ledger or Workflowy here (raising=False: absent before these seams)
    monkeypatch.setattr(F, "WORKFLOWY", no_live_workflowy, raising=False)
    monkeypatch.setattr(F, "USAGE_LEDGER", str(tmp_path / "no-usage-ledger.sqlite"), raising=False)
    monkeypatch.setattr(F, "RUN_OPERATION", lambda page: env.ops.append(page) or receipt(page))

    def arm_reader(action_id):                   # P2's resolver, reading this test's store instead of the live one
        found = []
        for w in watches.live(store):
            arm = w.get("return_fork")
            if isinstance(arm, dict) and arm.get("action") == action_id:
                found.append(arm)
        return found[0] if len(found) == 1 else None
    monkeypatch.setattr("conductor_fork_return._engine_arm", arm_reader)
    return env


def turn():
    return TurnEnd("done", None, (), {"messages": [{"id": "u-owned", "type": "user", "text": "the awaited input"},
                                                   {"id": "idle-owned", "type": None, "text": "an outcome no rule names"}],
                                      "idle": {"id": "idle-owned"}, "record": {}})


def qualify(env, session, *, program=P, operation=None, at=T0 + 60):
    """One worker's return through the real U2 path: arm, the completion event, the pass, the route child."""
    operation = operation or f"op-{session}"
    socket = f"[ap:OUT{len(env.spawns) + 1:03d}]"
    env.notes[socket] = f"## Result\nThe leg of {session} landed.\n"
    env.sb.returns.arm({"schema_version": 1, "program": program, "page": "[ap:JOBPAGE]", "operation": operation,
                        "input_sha256": "a" * 64,
                        "targets": [{"job": "main", "label": "job:main", "kind": "seat", "socket": socket,
                                     "session": session, "input_id": "u-owned", "max_s": 3000}],
                        "then": {"schema_version": 1, "waits": [], "rules": []}, "on_return": None},
                       by=BASE, now=at - 30)
    base.ended(env.store, session, program=program, subject=socket[4:-1], at=at)
    env.sb.step(at + 1)
    route = [s for s in env.spawns if s["kind"] == "route_return"][-1]
    said = route_child(env.store, return_actions._row(env.store, route["id"], by_id=True), now=at + 2, turn=turn())
    return said, f"ret-{session}"


def fork_rows(env, program=P):
    rows = [return_actions._row(env.store, r["id"], by_id=True)
            for r in env.store.read("SELECT id FROM sb_actions WHERE kind='fork_return' ORDER BY id")]
    return [r for r in rows if return_lanes._core(r["program"]) == return_lanes._core(program)]


def run_child(env, action_id):
    """The production child for one already-intended action: claim, then the registered handler."""
    return return_actions.run(action_id, store=env.store)


def episode_of(env, return_id):
    for r in env.store.read("SELECT * FROM sb_watches WHERE rule='return_route'"):
        for e in return_lanes._episode_records(watches.view(r)).values():
            if e.get("return_id") == return_id:
                return e
    return None


def land(env, action, page, **kw):
    """The fork of ``action`` writes its page and ends with the CONDUCTOR PAGE line."""
    row = return_actions._row(env.store, action, by_id=True)
    attempt = (row["evidence"] or {}).get("attempt", 1)
    returns = [r["return_id"] for r in (row["evidence"] or {}).get("returns", [])]
    env.notes[page] = fork_page(action, attempt=attempt, returns=returns, **kw)
    env.native.lands(env.native.launched[-1]["id"], page)


# ---------------------------------------------------------------- the hook: owned only after a durable claim

def test_hook_owned_only_after_durable_claim(env, monkeypatch):
    F = env.F
    # the real provider is installed in U2's code-owned slot (U2-F6: an absent dial reaches it)
    assert return_lanes.LANE3_PROVIDER == PROVIDER
    assert isinstance(return_lanes.lane3_provider(env.sb), F.ForkLane)
    assert "fork_return" in return_actions.ACTION_KINDS and return_actions.DISPATCH.get("fork_return")

    # explicit off (the string, and YAML's false) with the real provider installed: lane 2, the lane never built
    def never(self, switchboard):
        raise AssertionError("an off program constructed the fork lane")
    for n, dial in enumerate(("off", False)):
        env.policy = {"conductor_fork": dial}
        with monkeypatch.context() as m:
            m.setattr(F.ForkLane, "__init__", never)
            said, _ = qualify(env, f"ses_off{n}")
        assert "The fork lane is off." in said and fork_rows(env) == []
    assert [s for s, _ in env.adapter.sent] == [BASE, BASE] and all("The fork lane is off." in t
                                                                    for _, t in env.adapter.sent)
    env.adapter.sent.clear()
    env.policy = {"conductor_fork": "heavy"}

    # a provider failure before its action exists leaves U2's lane 2 responsible: one delivery, no action row
    def broken(self, context, selection):
        raise RuntimeError("the claim could not be written")
    with monkeypatch.context() as m:
        m.setattr(F.ForkLane, "_claim", broken)
        qualify(env, "ses_w0")
    assert [s for s, _ in env.adapter.sent] == [BASE] and "fork provider failed" in env.adapter.sent[0][1]
    assert fork_rows(env) == []

    # an absent dial on the adopted path is heavy; the claim is durable before owned is answered
    env.policy = {}
    said, rid = qualify(env, "ses_w1")
    assert "owned by action" in said
    row, = fork_rows(env)
    assert row["state"] == "intended" and row["would"] == 0
    assert row["evidence"]["returns"] == [{"watch": row["evidence"]["returns"][0]["watch"], "return_id": rid}]
    assert row["evidence"]["entry"] == "automatic" and row["evidence"]["adoption"]["opted_in"] is True
    holds, why = return_lanes.owned_return(env.store, row["id"], P, row["evidence"]["returns"][0]["watch"], rid)
    assert holds, why
    assert env.store.read("SELECT outcome FROM engine_once WHERE key=?", (row["key"],))[0]["outcome"] is None
    assert len(env.adapter.sent) == 1                           # no default doorbell for the owned episode
    assert episode_of(env, rid)["state"] == "owned"
    assert [s["kind"] for s in env.spawns].count("fork_return") == 1

    # the same episode reaching the provider again joins the same action: no second handling claim
    lane = F.ForkLane(env.sb)
    again = lane.route({**F.last_context(env.store, row["id"]), "policy": {"return_loop": "adopted"}})
    assert again == {"route": "owned", "action": row["id"]} and len(fork_rows(env)) == 1

    # the one action settles: launch, the fork's page, U1 once, one delta — never a base wake below the batch
    run_child(env, row["id"])
    assert env.native.launched and env.native.launched[0]["attempt"] == 1
    land(env, row["id"], "[ap:FPAGE1]")
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "done" and env.ops == ["[ap:FPAGE1]"]
    lines = [q for q in digest.queued(env.store, P) if q.get("source_key") == f"fork:{row['id']}:delta"]
    assert len(lines) == 1 and "[ap:FPAGE1]" in lines[0]["text"]
    assert len(env.adapter.sent) == 1                           # still only the earlier lane-2 notice
    assert episode_of(env, rid)["state"] == "handled"
    run_child(env, row["id"])                                   # a finished action is never run again
    assert env.ops == ["[ap:FPAGE1]"] and len(digest.queued(env.store, P)) == 1


# ---------------------------------------------------------------- one fork at a time; other programs never wait

def test_one_program_fork_at_a_time_and_other_program_progress(env, monkeypatch):
    F = env.F
    _, r1 = qualify(env, "ses_a1")
    _, r2 = qualify(env, "ses_a2", at=T0 + 70)
    first, second = fork_rows(env)
    assert [s["id"] for s in env.spawns if s["kind"] == "fork_return"] == [first["id"]]   # only the head spawned
    assert env.store.read("SELECT outcome FROM engine_once WHERE key=?", (second["key"],))[0]["outcome"] is None
    assert "behind" in return_actions.settle(env.store, second["key"], alive=lambda claim: False,
                                             spawner=lambda *a, **k: pytest.fail("a queued action spawned"))

    # a manual self-call's transfer of another episode joins the same serialization (§6.3)
    manual = F.ForkLane(env.sb).transfer_manual(P, [{"watch": second["evidence"]["returns"][0]["watch"],
                                                     "return_id": "ret-manual"}],
                                                proof={"call": "toolu_manual", "variant": "xhigh"},
                                                delivery={"input_id": "in-lane2", "message_id": "m-1"})
    assert manual["action"] not in (first["id"], second["id"]) and manual["queued_behind"] == first["id"]
    again = F.ForkLane(env.sb).transfer_manual(P, [{"watch": second["evidence"]["returns"][0]["watch"],
                                                    "return_id": "ret-manual"}],
                                               proof={"call": "toolu_manual", "variant": "xhigh"},
                                               delivery={"input_id": "in-lane2", "message_id": "m-1"})
    assert again["action"] == manual["action"] and len(fork_rows(env)) == 3   # a repeat joins, never a second

    # a real pipe-held child holds the head; the keeper's settler leaves it pending and never blocks on it
    child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    try:
        witness = return_actions._witness(child.pid)
        F._merge(env.store, first["id"], claim=witness)
        assert "alive" in return_actions.settle(env.store, first["key"])
        began = time.monotonic()
        _, rq = qualify(env, "ses_q1", program=Q, at=T0 + 80)   # another program's pass and route complete
        env.sb.step(T0 + 90)
        assert time.monotonic() - began < 5
        (q_row,) = fork_rows(env, Q)
        assert [s["id"] for s in env.spawns if s["kind"] == "fork_return"][-1] == q_row["id"]   # its own head
    finally:
        child.stdin.close()
        child.wait(timeout=10)

    # pending returns survive a restart: a new board on the same store still holds them, in order
    reborn = Switchboard(env.store, env.sb.seats, env.meta, world=env.sb.world)
    assert [r["id"] for r in fork_rows(env)] == [first["id"], second["id"], manual["action"]]
    assert F.head(reborn.store, P)["id"] == first["id"]

    # the head settles through its page; only then does the next one become head and get its child
    F._merge(env.store, first["id"], claim=None)
    run_child(env, first["id"])
    land(env, first["id"], "[ap:FPAGEA]")
    run_child(env, first["id"])
    assert return_actions._row(env.store, first["id"], by_id=True)["state"] == "done"
    assert F.head(env.store, P)["id"] == second["id"]
    assert [s["id"] for s in env.spawns if s["kind"] == "fork_return"][-1] == second["id"]


# ---------------------------------------------------------------- one page, U1 once, every watch kept

def test_one_page_uses_u1_once_and_keeps_all_watches(env, monkeypatch, tmp_path):
    from test_oc_step import StepRuntime, full_job, install, start_for

    class Adopted(StepRuntime):
        async def return_loop_enabled(self, program):
            return True

        async def arm_returns(self, request):
            got = env.sb.returns.arm(request, by="fork-page", now=T0 + 200)
            return {"armed": True, "owner": "Switchboard", "watches": got["watches"]}

    runtime = Adopted(tmp_path / "u1")
    calls = []

    def run_operation(page):
        calls.append(page)
        return asyncio.run(B.execute_step(page, runtime=runtime))
    monkeypatch.setattr(env.F, "RUN_OPERATION", run_operation)

    _, rid = qualify(env, "ses_b1")
    row, = fork_rows(env)
    run_child(env, row["id"])
    run = run_block(producer={"kind": "fork", "session": "cc-fork-1", "conductor_number": 3, "base_session": BASE},
                    next=[full_job(key="a"), full_job(key="b")], start=[start_for("a"), start_for("b")])
    jobs = "### Job · a\nDo the first job.\n### Job · b\nDo the second job.\n"
    install(runtime, run, briefing=jobs)                        # U1's own fixture page shape …
    note = fork_page(row["id"], returns=[rid], run=run, briefing=jobs)   # … with the fork's control mapping
    runtime.notes["[ap:PAGE]"] = (runtime.notes["[ap:PAGE]"][0], note)
    env.notes["[ap:PAGE]"] = note
    env.native.lands("cc-fork-1", "[ap:PAGE]")
    run_child(env, row["id"])

    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "done", {k: done["evidence"].get(k) for k in ("phase", "continuation", "why",
                                                                        "operation_error", "page")}
    assert calls == ["[ap:PAGE]"] and len(runtime.started) == 2           # U1 started both jobs, once
    assert done["evidence"]["operation_receipt"]["outcome"] == "completed"
    assert sorted(done["evidence"]["started"]) == sorted(r["target"] for r in runtime.native.values())
    starts = env.store.read("SELECT * FROM sb_actions WHERE kind='start_seat' AND rule LIKE ?",
                            (f"fork:{row['id']}:%",))
    assert len(starts) == 2                                     # the engine's start counter sees both PAGE starts
    assert "account" not in json.dumps(done["evidence"]).lower()   # no separate account is owed or made
    open_rows = [w for w in watches.live(env.store) if w.get("rule") == "return_route"
                 and w.get("target") in {r["target"] for r in runtime.native.values()}]
    assert len(open_rows) == 2                                  # custody of both next jobs went to U2

    # a second run of the same action never re-executes U1 or queues a second delta
    run_child(env, row["id"])
    assert calls == ["[ap:PAGE]"] and len(runtime.started) == 2
    assert len([q for q in digest.queued(env.store, P) if q.get("source_key") == f"fork:{row['id']}:delta"]) == 1

    # the first next completion does not abandon the other watch
    first, second = sorted(r["target"] for r in runtime.native.values())
    base.ended(env.store, first, program=P, at=T0 + 400)
    env.sb.step(T0 + 401)
    still = [w for w in watches.live(env.store) if w.get("rule") == "return_route" and w.get("target") == second]
    assert len(still) == 1 and not (still[0].get("episode") or {}).get("state")


# ---------------------------------------------------------------- the batch, the boundaries, halt and questions

def test_batch_boundary_halt_and_question_wakes(env):
    F = env.F

    def handled(session, page, **kw):
        qualify(env, session, at=T0 + 60 + 10 * len(env.native.launched))
        row = fork_rows(env)[-1]
        run_child(env, row["id"])
        land(env, row["id"], page, **kw)
        run_child(env, row["id"])
        return return_actions._row(env.store, row["id"], by_id=True)

    # quiet, script and retry lines are queued too, but they never count toward fork_batch
    digest.add(env.store, P, "Recorded note from the Manager · [ap:NOTE1] · no answer requested.", key="note:1")
    digest.add(env.store, P, "ses_x returned: rule r matched; recorded and queued", key="script:1")
    handled("ses_c1", "[ap:FP1]")
    handled("ses_c2", "[ap:FP2]")
    assert env.adapter.sent == []                               # two settled pages, below the default of three
    third = handled("ses_c3", "[ap:FP3]")
    (session, text), = env.adapter.sent
    assert session == BASE and "3" in text and all(p in text for p in ("[ap:FP1]", "[ap:FP2]", "[ap:FP3]"))
    assert "[ap:NOTE1]" in text                                 # the queue rides the real wake, whole
    assert digest.queued(env.store, P) == []                    # taken on the delivered receipt
    assert third["evidence"]["wake"]["route"] == "batch"

    # an earlier real wake carries the pending snapshot: one delta pending, then a halt page
    handled("ses_c4", "[ap:FP4]")
    assert len(env.adapter.sent) == 1
    handled("ses_c5", "[ap:FP5]", wake="halt", decided="Halt: the contract contradicts the spec.")
    session, text = env.adapter.sent[-1]
    assert "halt" in text.lower() and "[ap:FP4]" in text and "[ap:FP5]" in text
    assert digest.queued(env.store, P) == []

    # a question for the Manager: its authored words go out once, on the named route, with no second fork
    before = len(fork_rows(env))
    asked = handled("ses_c6", "[ap:FP6]", wake="manager",
                    question={"text": "May the audit run tonight?", "recommendation": "Yes, after the merge.",
                              "evidence": ["[ap:FP6]"]})
    session, text = env.adapter.sent[-1]
    assert "May the audit run tonight?" in text and "Yes, after the merge." in text
    assert asked["evidence"]["wake"]["route"] == "manager" and len(fork_rows(env)) == before + 1   # its own only
    assert not [r for r in fork_rows(env) if r["state"] == "intended"]   # no question fork was started

    # unit and wave boundaries take their own named route
    for n, wake in enumerate(("unit", "wave")):
        got = handled(f"ses_d{n}", f"[ap:FW{n}]", wake=wake)
        assert got["evidence"]["wake"]["route"] == wake and wake in env.adapter.sent[-1][1].lower()


# ---------------------------------------------------------------- P3's halves of two P2 rows (called from them)

def watch_of(env, return_id):
    for r in env.store.read("SELECT * FROM sb_watches WHERE rule='return_route'"):
        for e in return_lanes._episode_records(watches.view(r)).values():
            if e.get("return_id") == return_id:
                return r["id"]
    return None


def manual_transfer_half(env, monkeypatch):
    """P3's half of test_manual_and_return_proofs_remain_distinct ([ap:1AJIEE] §6.3, W2): a lane-2 return reaches an
    adopted base at 50%; its real self-call transfers exactly that wake's episode into one serial action, which waits
    behind another program action; the base stops being its handler (no default re-delivery); its one fork page runs
    one U1 operation and queues one delta; the episode keeps the lane-2 input and the fork session together."""
    F = env.F
    monkeypatch.setattr(F, "BASE_CONTEXT", lambda session: 0.50)
    said, rid = qualify(env, "ses_m1")
    assert "lane 2" in said and fork_rows(env) == []
    lane2 = episode_of(env, rid)["observation"]["value"]
    assert lane2["handler"] == "Conductor" and lane2.get("input_id")
    sent = len(env.adapter.sent)
    monkeypatch.setattr(F, "BASE_CONTEXT", lambda session: 0.30)
    qualify(env, "ses_m0", at=T0 + 200)
    holder = fork_rows(env)[-1]
    lane = F.ForkLane(env.sb)
    request = dict(proof={"call": "toolu_current_turn", "variant": "xhigh"},
                   delivery={"input_id": lane2["input_id"], "session": BASE}, tenure={"session": BASE, "number": 2})
    got = lane.transfer_manual(P, [{"watch": watch_of(env, rid), "return_id": rid}], **request)
    assert got["queued_behind"] == holder["id"]
    assert lane.transfer_manual(P, [{"watch": watch_of(env, rid), "return_id": rid}], **request)["action"] == \
        got["action"]                                           # a repeated call joins, never a second handler
    assert episode_of(env, rid)["state"] == "owned" and episode_of(env, rid)["owner"] == {"action": got["action"]}
    run_child(env, got["action"])                              # it waits behind the holder: nothing launched
    assert return_actions._row(env.store, got["action"], by_id=True)["evidence"]["phase"] == "queued"
    run_child(env, holder["id"])
    land(env, holder["id"], "[ap:HOLDPG]")
    run_child(env, holder["id"])
    manual = []
    monkeypatch.setattr(F, "LAUNCH_MANUAL", lambda action_id, proof, delivery:
                        manual.append((action_id, proof, delivery)) or {"execution_id": "cc-manual-fork"})
    run_child(env, got["action"])
    assert manual == [(str(got["action"]), request["proof"], request["delivery"])]   # the captured manual proof
    env.notes["[ap:MANPAGE]"] = fork_page(got["action"], returns=[rid])
    env.native.lands("cc-manual-fork", "[ap:MANPAGE]")
    run_child(env, got["action"])
    assert env.ops[-1] == "[ap:MANPAGE]" and env.ops.count("[ap:MANPAGE]") == 1
    assert len([q for q in digest.queued(env.store, P) if q.get("source_key") == f"fork:{got['action']}:delta"]) == 1
    assert len(env.adapter.sent) == sent                        # no default doorbell re-delivered the episode
    value = episode_of(env, rid)["observation"]["value"]
    assert value["return_id"] == rid and value["handler"] == "fork" and value["fork_session"] == "cc-manual-fork"
    assert value["input_id"] == lane2["input_id"]               # the lane-2 first look and the fork, one episode


def base_input_race_half(env):
    """P3's half of test_base_input_race_and_unknown_launch: a real base input winning the idle race leaves the
    engine's action pending — no attempt spent, no notice — and the next run launches the same candidate."""
    env.native.pending = 1
    qualify(env, "ses_race")
    row = fork_rows(env)[-1]
    run_child(env, row["id"])
    ev = return_actions._row(env.store, row["id"], by_id=True)["evidence"]
    assert ev["phase"] == "launch" and env.native.launched == [] and len(ev["attempts"]) == 1
    assert ev["attempts"][0]["outcome"] is None and env.adapter.sent == []
    run_child(env, row["id"])
    assert env.native.launched[-1]["candidate"] == ev["attempts"][0]["candidate"]
    assert env.native.launched[-1]["attempt"] == 1 and env.adapter.sent == []


def test_fork_observation_reads_the_canonical_ended_class(monkeypatch):
    """The fork lane's one observation maps seat_turn's canonical class: gone is an ended fork (never unknown), a live
    phase is a running fork, and no separate failed phase is classified."""
    F = forks()
    lanes = F._lanes()
    monkeypatch.setattr(F, "FORK_WAIT", None)
    monkeypatch.setattr(F.subprocess, "run", lambda *a, **k: None)
    turns = {}
    monkeypatch.setattr(lanes, "TURN_END", lambda session: turns[session])
    lane = F.ForkLane(type("Board", (), {"store": None})())
    for phase, expected in (("gone", "ended"), ("done", "ended"), ("attention", "ended"),
                            ("waiting", "running"), ("running", "running"), ("unknown", "unknown")):
        turns["ses_fork"] = TurnEnd(phase, None, (), {})
        assert lane._observe("ses_fork")["phase"] == expected
