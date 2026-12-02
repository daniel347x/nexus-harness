"""U2's return lanes (contract [ap:YTGG90] §§6.1–6.3, 6.7, 6.10–6.11, gate P4 · piece B): one episode, one rule, one
watch owner; the complete off path and the provider slot at the no-rule boundary; lane 2 through the engine's
qualified current address — newest bound row, never an older one, UNKNOWN never a death, a sealed program none, and
the address re-resolved at the actual send.

Every native, Workflowy and provider boundary is controlled: the turn-end reader, the note reader, the policy reader
and the board a route child builds are module seams the tests monkeypatch (``return_lanes.TURN_END`` and friends);
no test touches a live backend. The provider is stubbed by setting the module's ``LANE3_PROVIDER`` slot, never a
production switch.
"""
from __future__ import annotations

from types import SimpleNamespace as NS

import os

import pytest

from engine.door import Door
from engine.store import Store
from engine.meta.rules import conductor_now
import json

from engine.switchboard import Switchboard, actions, commitments, digest, watches
from engine.switchboard import return_actions, return_lanes
from seat_turn import TurnEnd
import test_engine_switchboard as base
from test_engine_switchboard import Adapter, Seats, T0

P, S = base.P, base.S
COND, AUTHOR = base.COND, base.AUTHOR
OLDER = "cc-older000-0000-4000-8000-000000000001"
NEWER = "cc-newer000-0000-4000-8000-000000000002"


class _QuietDoor:
    """The mirror's capture door, quiet and local: what ``_tell`` writes stays in the test."""

    def __init__(self):
        self.nodes = {}

    def create(self, program, title, note):
        self.nodes[program] = f"mirror-{len(self.nodes) + 1}"
        return self.nodes[program]

    def rewrite(self, node, note):
        return node


class Stub:
    """A test-only lane-3 provider: it records the contexts it was given and answers as its ``answer`` says."""

    seen: list = []
    contexts: list = []
    answer: dict = {"route": "conductor", "reason": "the stub says so"}

    def __init__(self, switchboard):
        self.sb = switchboard
        Stub.seen.append(self)

    def route(self, context):
        Stub.contexts.append(context)
        return dict(Stub.answer)


@pytest.fixture()
def lanes_board():
    spawns: list = []

    def spy(store, row, *, now=None):
        spawns.append({"id": row["id"], "kind": row["kind"], "rule": row.get("rule"), "key": row["key"]})
        return return_actions.annotate(store, row["id"], spawn={"pid": 700000, "start": 1, "at": now or T0}) or row

    sb, store, meta, seats, adapter, notes, runs = base.opted(spawn_action=spy, door=_QuietDoor())
    return sb, store, meta, seats, adapter, notes, runs, spawns


@pytest.fixture()
def child_on_lanes_board(lanes_board, monkeypatch):
    """The route child runs on the test's own board: its Meta, its Door, its quiet world."""
    sb = lanes_board[0]
    monkeypatch.setattr(return_lanes, "BOARD", lambda store: sb)
    monkeypatch.setattr(return_lanes, "NOTE_READER", lambda handle: base.NOTES.get(handle, ""))
    yield sb


def route_child(store, action_row, *, now=T0 + 120, turn=None):
    """The routing child, in-process, against the test's board: its once intent is already durable."""
    previous = return_lanes.TURN_END
    if turn is not None:
        return_lanes.TURN_END = lambda session: turn
    try:
        with store.once(action_row["key"]) as act:
            return return_lanes.route_action(store, action_row, act, now=now)
    finally:
        return_lanes.TURN_END = previous


def done_turn(last="done [ap:RETURNED]", *, phase="done"):
    return TurnEnd(phase, None, (), {"messages": [{"text": last}], "record": {"last_input_uuid": "in-1"}})


def arm_request(**over):
    request = {
        "schema_version": 1, "program": P, "page": "[ap:PAGE01]", "operation": "op-1", "input_sha256": "a" * 64,
        "targets": [{"job": "main", "label": "job:main", "kind": "seat", "socket": S, "session": "ses_worker",
                     "max_s": 3000}],
        "then": {"schema_version": 1, "waits": [], "rules": []},
        "on_return": None,
    }
    request.update(over)
    return request


def matching_rule():
    return {"id": "record it", "after": "job:main",
            "when": {"source": "native_last_line", "equals": "done [ap:RETURNED]"},
            "action": {"kind": "none"}}


# ---------------------------------------------------------------- them: one episode, one rule, one watch owner

def test_one_episode_one_rule_one_watch_owner(lanes_board, child_on_lanes_board, monkeypatch):
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    monkeypatch.setattr(return_lanes, "TURN_END", lambda session: done_turn())
    got = sb.returns.arm(arm_request(then={"schema_version": 1, "waits": [], "rules": [matching_rule()]}), by=COND,
                         now=T0)
    assert got["operation"] == "op-1" and len(got["watches"]) == 1 and got["commitments"] == []
    row, = [w for w in watches.live(store) if w.get("rule") == "return_route"]
    assert row["owner"] == f"conductor:{P}" and row["mode"] == "deliver" and row["target"] == "ses_worker"
    assert row.get("return_arms")["op-1:job:main"]["then"]["rules"][0]["id"] == "record it"

    # a repeat of the identical request adopts; a change under the same identity is an input conflict
    again = sb.returns.arm(arm_request(then={"schema_version": 1, "waits": [], "rules": [matching_rule()]}), by=COND,
                           now=T0 + 1)
    assert again["receipts"][0].get("adopted") == "op-1:job:main"
    from relay_piece_checks import ReturnRuleError
    with pytest.raises(ReturnRuleError) as conflict:
        sb.returns.arm(arm_request(input_sha256="b" * 64), by=COND, now=T0 + 2)
    assert conflict.value.code == "input_conflict"

    # the completion: the pass claims one episode and dispatches its own child; the doorbell machinery keeps out
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 60)
    sb.step(T0 + 61)
    assert len(spawns) == 1 and spawns[0]["kind"] == "route_return"
    row, = [w for w in watches.live(store) if w.get("rule") == "return_route"]
    assert row.get("episode", {}).get("state") == "claimed" and not row.get("landing")
    assert [a for a in store.events() if a.get("kind") == "action.done" and a.get("action") == "wake"
            and not a.get("would")] == []                     # no default doorbell wake for the U2 row
    assert digest.queued(store, P) == []                      # and nothing queued yet

    # a repeated observer of the same completion claims nothing twice
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 65)
    sb.step(T0 + 66)
    assert len(spawns) == 1

    # a waiter's own mirrored row on the same session stays the doorbell rule's, independent of the U2 row
    sb.watch("ses_worker", by=COND, mirror=True, now=T0 + 67)
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 70)
    sb.step(T0 + 71)
    mirrored, = [w for w in watches.live(store) if w.get("mode") == "mirror"]
    assert mirrored.get("state") in ("open", "rang") and not mirrored.get("landing")

    # the child: the fixed evidence gathered and persisted, the first authored rule matched, the outcome recorded
    action_row = return_actions._row(store, spawns[0]["id"], by_id=True)
    said = route_child(store, action_row, turn=done_turn())
    assert "record it" in said
    closed = watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (row["id"],))[0])
    assert closed.get("episode", {}).get("state") == "handled"
    line, = digest.queued(store, P)
    assert "record it" in line["text"] and "matched" in line["text"]
    assert adapter.sent == []                                 # lane 1 never wakes anybody

    # the child's own receipt: done, once, its claim kept as evidence
    done, = store.read("SELECT * FROM sb_actions WHERE id=?", (spawns[0]["id"],))
    assert done["state"] == "done" and store.read(
        "SELECT outcome FROM engine_once WHERE key=?", (done["key"],))[0]["outcome"] == "done"


# ---------------------------------------------------------------- them: the off path and the provider slot

def test_lane3_off_and_absent_provider_use_lane2(lanes_board, child_on_lanes_board, monkeypatch):
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    from relay_piece_checks import ReturnRuleError

    def arm_and_event():
        digest.add(store, P, "an earlier fact", now=T0)       # a queued line the notice must carry and take
        got = sb.returns.arm(arm_request(on_return={"route": "fork"}), by=COND, now=T0)   # a conflicting opaque hint
        base.ended(store, "ses_worker", subject="WORK01", at=T0 + 60)
        sb.step(T0 + 61)
        row, = spawns[-1:]
        return return_actions._row(store, row["id"], by_id=True)

    # no provider installed: every return routes to the current Conductor with its queue, whatever the policy says
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "on"})
    said = route_child(store, arm_and_event(), turn=done_turn("an outcome no rule names"))
    assert "no fork provider is installed" in said and [s for s, _ in adapter.sent] == [COND]
    assert "an earlier fact" in adapter.sent[0][1] and digest.HEADER in adapter.sent[0][1]
    assert digest.queued(store, P) == []                      # taken on the delivered receipt

    # explicit off: lane3_off's exact answer, the provider never resolved or imported, and lane 2 all the same
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})
    monkeypatch.setattr(return_lanes, "LANE3_PROVIDER", "no_such_provider_module:Nope")   # an import would be loud
    said = route_child(store, arm_and_event(), turn=done_turn("an outcome no rule names"))
    done = json.loads(store.read("SELECT receipt FROM sb_actions WHERE id=?", (spawns[-1]["id"],))[0]["receipt"])
    assert done["boundary"] == {"route": "conductor", "reason": "The fork lane is off."}
    assert [s for s, _ in adapter.sent] == [COND, COND]
    assert return_lanes.lane3_off({}) == {"route": "conductor", "reason": "The fork lane is off."}

    # the policy turns off after arming: still nothing resolved, imported or called (U2-F6's added case)
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {})
    got = sb.returns.arm(arm_request(operation="op-2", input_sha256="c" * 64), by=COND, now=T0 + 5)
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 75)
    sb.step(T0 + 76)
    said = route_child(store, return_actions._row(store, spawns[-1]["id"], by_id=True),
                       turn=done_turn("an outcome no rule names"))
    done = json.loads(store.read("SELECT receipt FROM sb_actions WHERE id=?", (spawns[-1]["id"],))[0]["receipt"])
    assert done["boundary"]["reason"] == "The fork lane is off."

    # a stub provider installed in the slot: absent and legacy-on both reach it, with the policy mapping as data
    Stub.seen, Stub.contexts = [], []
    monkeypatch.setattr(return_lanes, "LANE3_PROVIDER", "test_switchboard_return_lanes:Stub")
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {})                  # the dial is absent
    route_child(store, arm_and_event(), turn=done_turn("an outcome no rule names"))
    assert Stub.seen and Stub.contexts and Stub.contexts[-1].get("policy") == {}             # U2-F6's case
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": True})   # legacy on
    route_child(store, arm_and_event(), turn=done_turn("an outcome no rule names"))
    assert Stub.contexts[-1].get("policy") == {"conductor_fork": True}

    # an unowned provider result falls back visibly: a claimed action id that does not exist is lane 2
    Stub.answer = {"route": "owned", "action": 99999}
    said = route_child(store, arm_and_event(), turn=done_turn("an outcome no rule names"))
    done = json.loads(store.read("SELECT receipt FROM sb_actions WHERE id=?", (spawns[-1]["id"],))[0]["receipt"])
    assert "does not exist" in done["boundary"]["reason"]
    Stub.answer = {"route": "somewhere"}
    said = route_child(store, arm_and_event(), turn=done_turn("an outcome no rule names"))
    done = json.loads(store.read("SELECT receipt FROM sb_actions WHERE id=?", (spawns[-1]["id"],))[0]["receipt"])
    assert "unowned result" in done["boundary"]["reason"]

    # a policy that cannot be read routes to lane 2 with that reason, and no provider is resolved
    monkeypatch.setattr(return_lanes, "LANE3_PROVIDER", None)

    def broken(program):
        raise LookupError("its registry is unreadable")
    monkeypatch.setattr(return_lanes, "POLICY_READER", broken)
    said = route_child(store, arm_and_event(), turn=done_turn("an outcome no rule names"))
    done = json.loads(store.read("SELECT receipt FROM sb_actions WHERE id=?", (spawns[-1]["id"],))[0]["receipt"])
    assert "the policy could not be read" in done["boundary"]["reason"]


# ---------------------------------------------------------------- them: the armed start is the engine's own

def start_request(operation="op-1", socket=S, rule_id="start the prepared job", command="seat.quick",
                  argv=None, after="job:main", **over):
    rule = {"id": rule_id, "after": after,
            "when": {"source": "native_last_line", "equals": "done [ap:RETURNED]"},
            "action": {"kind": "start", "socket": socket,
                       "start": {"command": command,
                                 "argv": argv or ["--agent", "quick-opus55-max", "--socket", "$socket",
                                                  "--program", "$program", "--no-wait"]}}}
    over.setdefault("input_sha256", ("d" * 60) + f"{len(operation):04d}")
    return arm_request(operation=operation, then={"schema_version": 1, "waits": [], "rules": [rule]}, **over)


def run_child(store, action_row, **kw):
    with store.once(action_row["key"]) as act:
        return return_lanes.start_action(store, action_row, act, **kw)


def test_commitment_start_reuses_the_engine_owner(lanes_board, child_on_lanes_board, monkeypatch):
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    monkeypatch.setattr(return_lanes, "TURN_END", lambda s: done_turn())
    notes[S] = "session_role: IMPLEMENTER\nBuild the prepared thing."      # the prepared job's own prompt
    got = sb.returns.arm(start_request(), by=COND, now=T0)
    cid, = got["commitments"]
    c = commitments.get(store, cid)
    assert c["rule"] == "return_start" and c["socket"] == "WORK01"
    assert c["command"] == ["quick", "--agent", "quick-opus55-max", "--socket", S, "--program", P,
                            "--no-wait"]
    assert commitments.armed_on(store, S)["id"] == cid                     # P9's read names it

    # an identical existing arrangement joins; a conflicting one is refused, never a second owner
    same = sb.returns.arm(start_request(operation="op-9", input_sha256="e" * 64), by=COND, now=T0 + 1)
    assert same["commitments"] == [cid]
    from relay_piece_checks import ReturnRuleError
    with pytest.raises(ReturnRuleError) as conflict:
        sb.returns.arm(start_request(operation="op-8", argv=["--agent", "quick-sol61-low", "--socket", "$socket",
                                                             "--program", "$program", "--no-wait"]), by=COND,
                       now=T0 + 2)
    assert conflict.value.code == "input_conflict"

    # the after-session's turn end runs the checks in the pass and dispatches its own child; nothing starts there
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 60)
    sb.step(T0 + 61)
    assert runs == [] and sorted(s["kind"] for s in spawns) == ["route_return", "run_return_start"]
    assert commitments.get(store, cid)["state"] == "armed"                 # fired only by its own child

    # the child starts through the engine's own starter, with its exact OC_SB_COMMITMENT
    child_row = return_actions._row(store, [s for s in spawns if s["kind"] == "run_return_start"][0]["id"], by_id=True)
    runs2: list = []
    said = run_child(store, child_row, runner=lambda argv, env: runs2.append((argv, env)) or (0, "ses_new"),
                     sessions_on=lambda s: [], now=T0 + 62)
    assert runs2 == [(c["command"], {"OC_SB_COMMITMENT": c["label"]})]
    assert store.read("SELECT state FROM sb_actions WHERE kind='start_seat'")[0]["state"] == "done"

    # the settlement dispatcher's U2 kind: the next return watch and the factual line, never the default doorbell
    sb.step(T0 + 63)
    assert commitments.get(store, cid)["state"] == "fired"
    opened, = [w for w in watches.live(store) if w.get("target") == S]
    assert opened["rule"] == "return_route" and opened["owner"] == f"conductor:{P}"
    assert [w for w in watches.live(store) if w.get("rule") == "doorbell"] == []
    line, = [d for d in digest.queued(store, P) if "as the return rule arranged" in d["text"]]
    assert c["label"] in line["text"]

    # a start definitely refused: its commitment failed and its Conductor told once — the one owned lane-2 notice
    S2 = "[ap:WORK02]"
    meta.sockets[S2] = {"status": "done"}
    notes[S2] = "session_role: IMPLEMENTER\nBuild it."
    got2 = sb.returns.arm(start_request(operation="op-2", input_sha256="0" * 64, socket=S2), by=COND, now=T0 + 10)
    cid2, = got2["commitments"]
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 80)
    sb.step(T0 + 81)
    child2 = return_actions._row(store, spawns[-1]["id"], by_id=True)
    run_child(store, child2, runner=lambda argv, env: (1, "no such agent"), sessions_on=lambda s: [], now=T0 + 82)
    sb.step(T0 + 83)                                       # the settlement dispatcher: failed, the Conductor told
    assert commitments.get(store, cid2)["state"] == "failed"
    assert [s for s, _ in adapter.sent] == [COND] and "did not start" in adapter.sent[0][1]
    notices = [a for a in store.events() if a.get("kind") == "action.done" and a.get("action") == "wake"
               and not a.get("would")]
    sb.step(T0 + 84)
    run_child(store, child2, runner=lambda argv, env: (1, "no such agent"), sessions_on=lambda s: [], now=T0 + 85)
    sb.step(T0 + 86)
    assert len([a for a in store.events() if a.get("kind") == "action.done" and a.get("action") == "wake"
                and not a.get("would")]) == len(notices) == 1      # one notice, never two


def test_prepared_job_is_not_an_unwritten_author_target(lanes_board, child_on_lanes_board, monkeypatch):
    """U2-F1's behaviour, kept exactly: a prepared resume onto a socket already holding a session is refused by the
    U2 check and wakes the Conductor (P9 does not cover oc_seat resume — no exemption and no new resume guard); a
    resume into a fresh socket works; a prompt changed since arming is not an ``unchanged since arming`` failure."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    monkeypatch.setattr(return_lanes, "TURN_END", lambda s: done_turn())
    # a resume whose socket already holds a session: refused, the Conductor told
    R1 = "[ap:RESUME01]"
    meta.sockets[R1] = {"sessions": ["ses_there"], "status": "done"}
    notes[R1] = "session_role: IMPLEMENTER\nFinish it."
    got = sb.returns.arm(start_request(operation="op-r1", input_sha256="1" * 64, socket=R1, rule_id="resume held",
                                       command="seat.resume", argv=["ses_there", "--socket", "$socket", "--no-wait"]),
                         by=COND, now=T0)
    cid, = got["commitments"]
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 60)
    sb.step(T0 + 61)
    assert commitments.get(store, cid)["state"] == "failed"
    assert "socket_never_started" in adapter.sent[0][1] and [s for s, _ in adapter.sent] == [COND]
    assert runs == []                                                # P9 covers starts, never a resume: no guard ran

    # a resume into a fresh socket works through the same child
    R2 = "[ap:RESUME02]"
    meta.sockets[R2] = {"status": "done"}
    notes[R2] = "session_role: IMPLEMENTER\nFinish it."
    got = sb.returns.arm(start_request(operation="op-r2", input_sha256="2" * 64, socket=R2, rule_id="resume fresh",
                                       command="seat.resume", argv=["ses_gone", "--socket", "$socket", "--no-wait"]),
                         by=COND, now=T0 + 5)
    cid2, = got["commitments"]
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 70)
    sb.step(T0 + 71)
    runs2: list = []
    start_children = [s for s in spawns if s["kind"] == "run_return_start"]
    run_child(store, return_actions._row(store, start_children[-1]["id"], by_id=True),
              runner=lambda argv, env: runs2.append((argv, env)) or (0, "ses_resumed"),
              sessions_on=lambda s: [], now=T0 + 72)
    assert runs2 and runs2[0][0][:2] == ["resume", "ses_gone"] and runs2[0][1] == {"OC_SB_COMMITMENT":
                                                                                   commitments.get(store, cid2)["label"]}

    # a prompt changed since arming is not a failure: the prepared job's own check asks for a prompt, not a fingerprint
    S3 = "[ap:WORK03]"
    meta.sockets[S3] = {"status": "done"}
    notes[S3] = "session_role: IMPLEMENTER\nBuild it, version one."
    got = sb.returns.arm(start_request(operation="op-3", input_sha256="3" * 64, socket=S3), by=COND, now=T0 + 10)
    notes[S3] = "session_role: IMPLEMENTER\nBuild it, version two — changed since arming."
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 90)
    sb.step(T0 + 91)
    assert [s["kind"] for s in spawns[-1:]] == ["run_return_start"]   # dispatched: changed since arming is fine

    # an unwritten prompt is still a failure (the author's own rule keeps its authored-output checks)
    S4 = "[ap:WORK04]"
    meta.sockets[S4] = {"status": "done"}
    got = sb.returns.arm(start_request(operation="op-4", input_sha256="4" * 64, socket=S4), by=COND, now=T0 + 15)
    cid4, = got["commitments"]
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 95)
    sb.step(T0 + 96)
    assert commitments.get(store, cid4)["state"] == "failed" and "holds no prompt" in adapter.sent[-1][1]


# ---------------------------------------------------------------- them: the PAGE child

def test_page_uses_the_whole_u1_operation_once(lanes_board, child_on_lanes_board, monkeypatch):
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    calls = []

    def run_operation(page, facts):
        calls.append((page, facts))
        return {"outcome": "completed", "operation": "op-1"}

    rule = {"id": "run the next page", "after": "job:main",
            "when": {"source": "native_last_line", "equals": "done [ap:RETURNED]"},
            "action": {"kind": "page", "page": "[ap:NEXTPAGE]"}}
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
    assert len(page_rows) == 1 and page_rows[0]["rule"] == "page:op-1"
    page_row = return_actions._row(store, page_rows[0]["id"], by_id=True)

    def page_handler(store_, row_, act_, **kw):
        return return_lanes.page_action(store_, row_, act_, run_operation=run_operation, **kw)

    got = return_actions.run(page_row["id"], store=store, dispatch={"run_page": page_handler}, now=T0 + 63)
    assert len(calls) == 1 and calls[0][0] == "[ap:NEXTPAGE]"          # the whole stored operation, once
    assert calls[0][1]["commitment_labels"] == {}                      # no then-start commitments: no identities
    assert store.read("SELECT outcome FROM engine_once WHERE key=?", (page_row["key"],))[0]["outcome"] == "done"
    assert [j["job"] for j in calls[0][1]["jobs"]] == ["main"]         # its start row claimed, unlabelled
    assert calls[0][1]["jobs"][0]["start"].startswith("sb:start_seat:-:page:op-1:")
    got = return_actions.run(page_row["id"], store=store, dispatch={"run_page": page_handler}, now=T0 + 64)
    assert len(calls) == 1 and "nothing done" in got["did"]            # a restart replays nothing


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
        return {"outcome": "completed"}

    with store.once(page_row["key"]) as act:
        return_lanes.page_action(store, page_row, act, run_operation=run_operation, now=T0 + 63)
    assert calls == [("[ap:FANPAGE]", calls[0][1])]
    labels = calls[0][1]["commitment_labels"]
    assert labels == {"second": commitments.get(store, second)["label"]}   # its own commitment's identity
    rows = sorted(r["rule"] for r in store.read(
        "SELECT * FROM sb_actions WHERE kind='start_seat' AND rule LIKE 'page:op-1:%'"))
    assert rows == ["page:op-1:main", "page:op-1:second"]                 # one claimed start row per job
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


# ---------------------------------------------------------------- them: the clock and the relay

def test_clock_start_once_across_restart(lanes_board, child_on_lanes_board, monkeypatch):
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    got = sb.returns.arm(arm_request(), by=COND, now=T0)       # the watch the schedule lives on
    watch_id = got["watches"][0]
    sb.returns.schedule(P, "at-120", {"at": T0 + 120, "action": {"kind": "page", "page": "[ap:CLOCKPAGE]"},
                                      "target": S}, now=T0)
    # before the instant: the timer ticks, nothing is due, no action child
    sb.step(T0 + 100)
    assert not [s for s in spawns if s["rule"] == "clock:at-120"]
    # at the instant, and on the missed passes after it: one key, one child
    sb.step(T0 + 125)
    fired = [s for s in spawns if s["rule"] == "clock:at-120"]
    assert len(fired) == 1
    fired_watch = watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (watch_id,))[0])
    assert fired_watch["scheduled"]["at-120"]["state"] == "fired"
    sb.step(T0 + 131)
    sb.step(T0 + 140)
    assert len([s for s in spawns if s["rule"] == "clock:at-120"]) == 1   # never once per missed pass
    # a restart reads the same rows: the same key stays fired, nothing fires again
    sb2 = Switchboard(store, sb.seats, sb.meta, world=sb.world)
    sb2.step(T0 + 150)
    assert len([s for s in spawns if s["rule"] == "clock:at-120"]) == 1
    # while off: the armed row stays, nothing starts
    sb.off(by="test", why="quiet", program=P, now=T0 + 160)
    sb.returns.schedule(P, "at-200", {"at": T0 + 200, "action": {"kind": "page", "page": "[ap:CLOCKPAGE]"},
                                      "target": S}, now=T0 + 160)
    sb.step(T0 + 210)
    assert not [s for s in spawns if s["rule"] == "clock:at-200"]
    sb.on(by="test", why="back", program=P, now=T0 + 220)
    sb.step(T0 + 230)
    assert len([s for s in spawns if s["rule"] == "clock:at-200"]) == 1
    # a Manager's word suspends the schedule: a later item does not fire
    store.event("meta", "steer.arrived", at=T0 + 240, program=P, session=COND, cause="manager")
    sb.returns.schedule(P, "at-300", {"at": T0 + 300, "action": {"kind": "page", "page": "[ap:CLOCKPAGE]"},
                                      "target": S}, now=T0 + 240)
    sb.step(T0 + 310)
    assert not [s for s in spawns if s["rule"] == "clock:at-300"]
    # a scheduled start whose admission would fail reaches lane 2 with the failed check
    S7 = "[ap:WORK07]"
    meta.sockets[S7] = {"status": "dispatched"}
    c = commitments.make(store, program=P, socket=S7, watch=None, agent="quick-opus55-max",
                         command=["quick", "--agent", "quick-opus55-max", "--socket", S7, "--program", P,
                                  "--no-wait"], made_by=COND, rule="return_start",
                         body={"after": "ses_worker", "author_socket": None}, now=T0 + 320)
    sb.returns.schedule(P, "at-400", {"at": T0 + 400, "action": {"kind": "start", "socket": S7},
                                      "target": S7}, now=T0 + 320)      # the socket holds no prompt: prepared fails
    before = len([s for s, _ in adapter.sent])
    sb.step(T0 + 410)
    assert len(adapter.sent) == before + 1 and "did not start" in adapter.sent[-1][1]   # lane 2, once


def test_relay_check_phase_is_not_an_external_stop(lanes_board):
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    SERIES = "[ap:SERIES01]"
    states = {"running": {"outcome": None, "ended": None, "owner": {"pid": 1, "start": 2}},
              "stopped": {"outcome": "done", "ended": T0 + 500},
              "dead": {"outcome": None, "ended": None}}
    current = {"state": states["running"]}
    sb.world["series_state"] = lambda series: current["state"]
    sb.world["series_owner_alive"] = lambda state: state is states["running"]
    got = sb.returns.arm(arm_request(
        targets=[{"job": "main", "label": "job:main", "kind": "relay", "series": SERIES, "max_s": 6900}]),
        by=COND, now=T0)
    # an active check or repair is running work: no return, no episode, no wake
    sb.step(T0 + 10)
    sb.step(T0 + 20)
    assert spawns == [] and digest.queued(store, P) == []
    # an exposed stop is the external return, exactly once
    current["state"] = states["stopped"]
    sb.step(T0 + 30)
    routed = [s for s in spawns if s["kind"] == "route_return"]
    assert len(routed) == 1
    row, = [w for w in watches.live(store) if w.get("rule") == "return_route"]
    assert row.get("episode", {}).get("state") == "claimed"
    sb.step(T0 + 40)
    assert len([s for s in spawns if s["kind"] == "route_return"]) == 1    # one episode, never two
    # a dead owner with no outcome, on a watch whose episode is not claimed: its recovery routes to the Conductor
    # once per stop generation, never relay start
    sb.returns.arm(arm_request(operation="op-relay2", input_sha256="7" * 64,
                               targets=[{"job": "main", "label": "job:main", "kind": "relay", "series": "[ap:SERIES02]",
                                         "max_s": 6900}]), by=COND, now=T0 + 45)
    current["state"] = states["dead"]
    sb.step(T0 + 50)
    assert "not started again" in digest.queued(store, P)[-1]["text"]
    assert all(s["kind"] in ("route_return",) for s in spawns)             # no relay start, no second owner
    sb.step(T0 + 60)
    lines = [d for d in digest.queued(store, P) if "not started again" in d["text"]]
    assert len(lines) == 1                                                 # told once per generation


# ---------------------------------------------------------------- them: the qualified current address at the send

def address_meta(tenures, *, sealed=None, coverage=None):
    """A Meta whose answer is the real rule over tenures that carry ``live``, with lifecycle and coverage — never a
    hard-coded conductor."""
    class Meta:
        def __init__(self):
            self.tenures, self.sealed = tenures, sealed
            self.coverage = coverage or {"claude": "ok", "opencode": "ok"}
            self.fresh_reads = 0

        def program(self, handle, fresh=False):
            self.fresh_reads += 1 if fresh else 0
            found, _ = conductor_now(self.tenures, sealed=self.sealed)
            return NS(handle=handle, conductor=dict(found) if found else None, tenures=tuple(self.tenures),
                      lifecycle={"sealed": self.sealed}, coverage=self.coverage, running=(),
                      records={"quick": None, "card": None, "why": []})

        def socket(self, handle):
            return NS(handle=handle, status="done", heading=None, sessions=())

        def session(self, sid):
            raise LookupError(sid)
    return Meta()


def address_board(meta):
    store = Store.memory()
    seats = Seats(Door(store, {"claude": Adapter()}))
    quiet = {"look": lambda target: {"phase": "running"}, "settle": lambda now: {},
             "ring": lambda w, ring, now: None, "alert": lambda text, **kw: {"delivery": "batch"}}
    sb = Switchboard(store, seats, meta, world=quiet)
    sb.step(T0 - 10)
    return sb, store, seats.door._adapters["claude"]


def test_current_address_successor_and_conductor_gone():
    text = "A return waits for its Conductor."
    live = {"live": True}

    # the newest bound row against an older live row: the newest, never the older
    meta = address_meta(({"number": 1, "session": OLDER, "state": None, "live": True},
                         {"number": 2, "session": NEWER, "state": "open", "live": True}))
    sb, store, adapter = address_board(meta)
    got = return_lanes.deliver(sb, P, text, now=T0)
    assert got.get("delivered") == NEWER and [s for s, _ in adapter.sent] == [NEWER]

    # the newest session gone: never an older row — held for the successor, never a wake of the predecessor
    meta = address_meta(({"number": 1, "session": OLDER, "state": None, "live": True},
                         {"number": 2, "session": NEWER, "state": "open", "live": False}))
    sb, store, adapter = address_board(meta)
    got = return_lanes.deliver(sb, P, text, now=T0)
    assert got.get("held") == "nobody" and adapter.sent == []
    held, = digest.queued(store, P)
    assert held["held"] == 1 and text in held["text"]         # the successor's first message carries it

    # the newest bound row on an unreadable backend: UNKNOWN — held pending, no wake row, no held digest, no death
    meta = address_meta(({"number": 1, "session": OLDER, "state": None, "live": True},
                         {"number": 2, "session": NEWER, "state": "open", "live": None}))
    sb, store, adapter = address_board(meta)
    got = return_lanes.deliver(sb, P, text, now=T0)
    assert got.get("held") == "unknown" and adapter.sent == [] and digest.queued(store, P) == []
    assert store.read("SELECT * FROM sb_actions WHERE kind='wake'") == []

    # a newest closed row whose session lives: still the Conductor (a finished program's last one)
    meta = address_meta(({"number": 2, "session": NEWER, "state": "closed", "live": True},))
    sb, store, adapter = address_board(meta)
    got = return_lanes.deliver(sb, P, text, now=T0)
    assert got.get("delivered") == NEWER and [s for s, _ in adapter.sent] == [NEWER]

    # a sealed program: none — its notice is held as nobody-home, and the rule says why
    meta = address_meta(({"number": 2, "session": NEWER, "state": "closed", "live": True},), sealed="completed")
    sb, store, adapter = address_board(meta)
    got = return_lanes.deliver(sb, P, text, now=T0)
    assert got.get("held") == "nobody" and adapter.sent == [] and "sealed" in got.get("why", "")

    # tenure changing between observation and the actual send: resolved fresh at the send, never the observed row
    lanes = [( {"number": 2, "session": NEWER, "state": "open", "live": True},)]
    meta = address_meta(tuple(lanes[0]))
    spawns: list = []

    def spy(store_, row, *, now=None):
        spawns.append(row["id"])
        return return_actions.annotate(store_, row["id"], spawn={"pid": 700000, "start": 1, "at": T0}) or row

    quiet = {"look": lambda target: {"phase": "running"}, "settle": lambda now: {},
             "ring": lambda w, ring, now: None, "alert": lambda text, **kw: {"delivery": "batch"},
             "spawn_action": spy, "note": lambda h: base.NOTES.get(h, "")}
    store = Store.memory()
    seats = Seats(Door(store, {"claude": Adapter()}))
    sb = Switchboard(store, seats, meta, world=quiet)
    sb.step(T0 - 10)
    sb.on(by="test", why="a fixture program", program=P)
    adapter = seats.door._adapters["claude"]
    monkey = pytest.MonkeyPatch()
    monkey.setattr(return_lanes, "BOARD", lambda store_: sb)
    monkey.setattr(return_lanes, "NOTE_READER", lambda handle: base.NOTES.get(handle, ""))
    monkey.setattr(return_lanes, "TURN_END", lambda session: done_turn("an outcome no rule names"))
    monkey.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})   # lane 2, deterministically
    try:
        got = sb.returns.arm(arm_request(), by=COND, now=T0)                 # observed under tenure -002
        base.ended(store, "ses_worker", subject="WORK01", at=T0 + 60)
        sb.step(T0 + 61)
        # the successor binds before the child runs
        meta.tenures = ({"number": 2, "session": NEWER, "state": "closed", "live": False},
                        {"number": 3, "session": OLDER, "state": "open", "live": True})
        said = route_child(store, return_actions._row(store, spawns[0], by_id=True), now=T0 + 120)
        assert [s for s, _ in adapter.sent] == [OLDER]                       # the send reached the fresh answer
    finally:
        monkey.undo()
