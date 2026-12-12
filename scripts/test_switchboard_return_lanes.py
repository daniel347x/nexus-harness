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
from engine.meta.views import coverage_entry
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


STABLE_RETURN = "ret-stable-0001"   # the return id U1's patched owner hands back in the ownership cases


@pytest.fixture(autouse=True)
def no_live_return_evidence(monkeypatch):
    """U1's return-identity owners are native reads: no test here reaches a live backend, so every route child sees
    a qualified absence unless the test itself supplies the owner's fixture answer."""
    monkeypatch.setattr("conductor_bookkeeping.seat_return_evidence", lambda target, *, program: None)
    monkeypatch.setattr("conductor_bookkeeping.relay_return_evidence",
                        lambda series, *, program, observed_at=None: None)


@pytest.fixture(autouse=True)
def no_live_observation_file(tmp_path, monkeypatch):
    """No child of these tests may reach the live projection under HOME: the seam (production None) is pointed at
    the test's own temporary path (contract §6.12's gotcha)."""
    monkeypatch.setattr(return_lanes, "OBSERVATION_FILE", lambda program: str(tmp_path / "returns.jsonl"))


def owned_turn(last="an outcome no rule names"):
    """A completed OpenCode turn in its real message shape (the awaited user input, the assistant's text item, the
    closing idle marker) whose idle marker and awaited input the identity fixtures mirror."""
    return TurnEnd("done", None, (), {"messages": [{"id": "u-owned", "type": "user", "text": "the awaited input"},
                                                   {"id": "a-owned", "type": "assistant",
                                                    "content": [{"type": "text", "text": last}]},
                                                   {"id": "idle-owned", "type": "idle"}],
                                      "idle": {"id": "idle-owned", "type": "idle"}, "record": {}})


def patch_owned_identity(monkeypatch, *, completion_id="idle-owned"):
    """U1's own owner, answering in its exact shape for the idle marker the claimed witness recorded."""
    monkeypatch.setattr("conductor_bookkeeping.seat_return_evidence",
                        lambda target, *, program: {"program": program, "return_id": STABLE_RETURN,
                                                    "returned_at": "2026-12-02T00:00:00Z", "kind": "seat",
                                                    "target_session": target, "completion_id": completion_id,
                                                    "completion_call_id": "call-owned",
                                                    "completion_basis": "fixture evidence"})


def claim_action(store, *, rule, program=P, returns=None, state="intended"):
    """One existing ``sb_actions`` row, as a provider's owner would have written it before answering."""
    row = actions.intend(store, "wake", event=None, rule=rule, program=program, now=T0)
    if returns is not None:
        return_actions.annotate(store, row["id"], returns=returns)
    if state != "intended":
        fresh = return_actions._row(store, row["id"], by_id=True)
        actions.finish(store, fresh, state, evidence={"returns": returns} if returns else {}, now=T0)
    return row["id"]


def indexed_board(**world):
    """``test_engine_switchboard.board`` with the meta index admitted through its own owner: a program row carrying
    the typed schema's NOT NULL ``version`` and ``updated_at`` (a partial row would be a hand-made stale admission)."""
    from engine.meta import index
    store, meta = Store.memory(), base.Meta()
    index.ensure(store)
    with store.write("meta") as tx:
        index.put_program(tx, {"handle": P, "conductor": COND, "version": 0, "updated_at": T0})
    seats = base.Seats(Door(store, {"claude": base.Adapter()}))
    quiet = {"look": lambda target: {"phase": "running"}, "settle": lambda now: {},
             "ring": lambda w, ring, now: pytest.fail(f"no Manager-on-duty ring here: {ring}"),
             "alert": lambda text, **kw: pytest.fail(f"no alert to the Manager on duty here: {text}")}
    sb = Switchboard(store, seats, meta, world={"note": lambda h: base.NOTES.get(h, ""), "restarts": lambda: [],
                                                **quiet, **world})
    sb.step(T0 - 10)
    return sb, store, meta, seats


def opted(**world):
    """``test_engine_switchboard.opted`` on ``indexed_board``: the fixture program opted into stage 2."""
    notes = {base.A: base.AUTHOR_NOTE, base.S: ""}
    runs: list = []
    sb, store, meta, seats = indexed_board(**{"note": lambda h: notes.get(h, ""),
                                              "admission": lambda c: (True, "1 of 3"),
                                              "sessions_on": lambda s: [],
                                              "runner": lambda argv, env: runs.append((argv, env)) or (0, "ses_worker"),
                                              **world})
    sb.on(by="test", why="a fixture program (S1)", program=P)
    meta.sockets[base.A] = {"status": "done", "heading": "## Result"}
    meta.sessions[base.AUTHOR] = {"socket": base.A, "program": P, "place": "PROGRAM"}
    return sb, store, meta, seats, seats.door._adapters["claude"], notes, runs


@pytest.fixture()
def lanes_board():
    spawns: list = []

    def spy(store, row, *, now=None):
        spawns.append({"id": row["id"], "kind": row["kind"], "rule": row.get("rule"), "key": row["key"]})
        return return_actions.annotate(store, row["id"], spawn={"pid": 700000, "start": 1, "at": now or T0}) or row

    sb, store, meta, seats, adapter, notes, runs = opted(spawn_action=spy, door=_QuietDoor())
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
    """A turn whose messages carry OpenCode's real typed shape (the user prompt, then the assistant's text item): the
    return reader reads the assistant's reply, never the prompt. No idle marker, as before: no completion witness."""
    return TurnEnd(phase, None, (), {"messages": [{"id": "u-1", "type": "user", "text": "the awaited input"},
                                                  {"id": "a-1", "type": "assistant",
                                                   "content": [{"type": "text", "text": last}]}],
                                     "record": {"last_input_uuid": "in-1"}})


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


def u1_page(handle, run_id, jobs=None):
    """A complete U1 return page in the note reader, as a page rule's planner reads it at arming (W4): ``jobs`` maps
    each job key to its pre-made socket (``next.mode: existing``); its run.id is the PAGE's own operation id."""
    from test_conductor_bookkeeping_forms import QUICK, page, run_block
    jobs = jobs or {"main": "[ap:NEXTJOB]"}
    nexts = [{"mode": "existing", "form": "quick", "handle": socket, "key": key} for key, socket in jobs.items()]
    starts = [{"job": key, "command": "seat.quick", "argv": ["--agent", "sol61-xhigh", "--socket", "$socket",
                                                              "--program", "$program", "--no-wait"]} for key in jobs]
    base.NOTES[handle] = page(run_block(id=run_id, next=nexts, start=starts), header="", briefing=QUICK)
    return base.NOTES[handle]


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
    cases = []

    def arm_and_event(**over):
        digest.add(store, P, "an earlier fact", now=T0)       # a queued line the notice must carry and take
        targets = [dict(t) for t in arm_request()["targets"]]
        targets[0].setdefault("input_id", "u-owned")          # the awaited input the identity fixtures mirror
        # These are independent provider cases, not successive subscriptions to one completed input.
        cases.append(len(cases) + 1)
        targets[0]["session"] = f"ses_provider_case_{cases[-1]}"
        got = sb.returns.arm(arm_request(targets=targets, on_return={"route": "fork"}, **over), by=COND, now=T0)
        base.ended(store, targets[0]["session"], subject="WORK01", at=T0 + 60)
        sb.step(T0 + 61)
        row, = spawns[-1:]
        return return_actions._row(store, row["id"], by_id=True)

    # no provider installed: every return routes to the current Conductor with its queue, whatever the policy says
    monkeypatch.setattr(return_lanes, "LANE3_PROVIDER", None)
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

    # ---- an owned answer is honoured only for an action that durably owns THIS exact return (§6.10; DECISION
    # XFNOKE item 2). The stable return id is established in the child from U1's existing owners first.
    patch_owned_identity(monkeypatch)

    def current_watch_id():
        """The watch the newest route child serves: a delivered fallback closes its watch, so the next arm opens
        a fresh one and every owning action must name the watch its own episode actually lives on."""
        return int(str(spawns[-1]["rule"]).split(":")[-1])

    def owned_watch():
        rows = store.read("SELECT * FROM sb_watches WHERE id=?", (current_watch_id(),))
        return watches.view(rows[0])

    def settle_like_the_spawned_child(route_row, *, now=T0 + 90, turn=None):
        """The respawned child's settle branch, in-process: production route_action with settle=True."""
        previous = return_lanes.TURN_END
        if turn is not None:
            return_lanes.TURN_END = lambda session: turn
        try:
            with store.once(route_row["key"]) as act:
                return return_lanes.route_action(store, route_row, act, now=now, settle=True)
        finally:
            return_lanes.TURN_END = previous

    Stub.answer = {"route": "owned", "action": None}

    # an episode whose identity cannot be established cannot be owned: lane 2, with the qualified reason
    patch_owned_identity(monkeypatch, completion_id="idle-other")     # U1's newest turn is another completion
    Stub.answer = {"route": "owned", "action": claim_action(store, rule="owned-unproved")}
    sent = len(adapter.sent)
    said = route_child(store, arm_and_event(operation="op-owned0", input_sha256="f" * 64), turn=owned_turn())
    done = json.loads(store.read("SELECT receipt FROM sb_actions WHERE id=?", (spawns[-1]["id"],))[0]["receipt"])
    assert "no established return id" in done["boundary"]["reason"] and len(adapter.sent) == sent + 1

    # an unrelated existing action is never an owner: another program's, this program's naming another return,
    # and a failed one, each fall back visibly with its reason
    patch_owned_identity(monkeypatch)
    Stub.answer = {"route": "owned",
                   "action": claim_action(store, rule="owned-other-program", program="[ap:NOTPROG]")}
    route_child(store, arm_and_event(operation="op-owned1", input_sha256="a" * 60 + "0001"), turn=owned_turn())
    done = json.loads(store.read("SELECT receipt FROM sb_actions WHERE id=?", (spawns[-1]["id"],))[0]["receipt"])
    assert "another program" in done["boundary"]["reason"] and len(adapter.sent) == sent + 2

    route_row = arm_and_event(operation="op-owned2", input_sha256="a" * 60 + "0002")
    Stub.answer = {"route": "owned",
                   "action": claim_action(store, rule="owned-other-return",
                                          returns=[{"watch": current_watch_id() + 90, "return_id": STABLE_RETURN}])}
    route_child(store, route_row, turn=owned_turn())
    done = json.loads(store.read("SELECT receipt FROM sb_actions WHERE id=?", (spawns[-1]["id"],))[0]["receipt"])
    assert "another return or watch" in done["boundary"]["reason"] and len(adapter.sent) == sent + 3

    route_row = arm_and_event(operation="op-owned3", input_sha256="a" * 60 + "0003")
    Stub.answer = {"route": "owned",
                   "action": claim_action(store, rule="owned-failed",
                                          returns=[{"watch": current_watch_id(), "return_id": STABLE_RETURN}],
                                          state="failed")}
    route_child(store, route_row, turn=owned_turn())
    done = json.loads(store.read("SELECT receipt FROM sb_actions WHERE id=?", (spawns[-1]["id"],))[0]["receipt"])
    assert "failed" in done["boundary"]["reason"] and len(adapter.sent) == sent + 4

    # a genuinely owning action: the default lane-2 attempt is suppressed — the Door sends nothing, the queued
    # line stays queued, the claim records the owner and points at the action, and the watch row stays
    route_row = arm_and_event(operation="op-owned4", input_sha256="a" * 60 + "0004")
    owner = claim_action(store, rule="owned-mine", returns=[{"watch": current_watch_id(), "return_id": STABLE_RETURN}])
    Stub.answer = {"route": "owned", "action": owner}
    route_child(store, route_row, turn=owned_turn())
    assert len(adapter.sent) == sent + 4                              # no fifth send: lane 2 suppressed
    queued = digest.queued(store, P)
    assert len(queued) == 1 and "an earlier fact" in queued[0]["text"]  # the queue was not consumed
    watch = owned_watch()
    assert watch.get("episode", {}).get("state") == "owned"
    assert watch.get("episode", {}).get("owner") == {"action": owner}   # the claim points at the owning action
    assert watch["state"] in ("open", "rang")                           # the watch row stays, not closed
    done = json.loads(store.read("SELECT receipt FROM sb_actions WHERE id=?", (spawns[-1]["id"],))[0]["receipt"])
    assert done["boundary"] == {"route": "owned", "action": owner}
    assert Stub.contexts[-1].get("return_id") == STABLE_RETURN          # the context names the stable id
    route_row = return_actions._row(store, spawns[-1]["id"], by_id=True)
    assert store.read("SELECT outcome FROM engine_once WHERE key=?", (route_row["key"],))[0]["outcome"] == "done"

    # a repeated event for the owned return claims nothing new, even under a new event id
    before = len(spawns)
    base.ended(store, owned_watch()["target"], subject="WORK01", at=T0 + 70)
    sb.step(T0 + 71)
    assert len(spawns) == before and owned_watch().get("episode", {}).get("owner") == {"action": owner}

    # an interrupted owned route settles by the same predicate against the store, never a default delivery
    real_close = return_lanes._close

    def dying_close(store_, row_, act_, state_, evidence_, **kw):
        if isinstance(evidence_, dict) and (evidence_.get("boundary") or {}).get("route") == "owned":
            raise KeyboardInterrupt("the child dies before its own close")
        return real_close(store_, row_, act_, state_, evidence_, **kw)

    with monkeypatch.context() as m2:
        m2.setattr(return_lanes, "_close", dying_close)
        route_row2 = arm_and_event(operation="op-owned4b", input_sha256="a" * 60 + "0006")
        owner2 = claim_action(store, rule="owned-mine-2",
                              returns=[{"watch": current_watch_id(), "return_id": STABLE_RETURN}])
        Stub.answer = {"route": "owned", "action": owner2}
        with pytest.raises(KeyboardInterrupt):
            route_child(store, route_row2, turn=owned_turn())         # owned decided, the child dies at its close
    watch = owned_watch()
    assert watch.get("episode", {}).get("state") == "owned"           # the claim outlived the child
    settle_like_the_spawned_child(route_row2)                          # the predicate holds: done, nothing delivered
    assert len(adapter.sent) == sent + 4 and owned_watch().get("episode", {}).get("state") == "owned"

    # the owner no longer holds it (its action failed): the claim yields, the episode routes again — lane 2
    with monkeypatch.context() as m3:
        m3.setattr(return_lanes, "_close", dying_close)
        route_row3 = arm_and_event(operation="op-owned4c", input_sha256="a" * 60 + "0007")
        owner3 = claim_action(store, rule="owned-mine-3",
                              returns=[{"watch": current_watch_id(), "return_id": STABLE_RETURN}])
        Stub.answer = {"route": "owned", "action": owner3}
        with pytest.raises(KeyboardInterrupt):
            route_child(store, route_row3, turn=owned_turn())
    actions.finish(store, return_actions._row(store, owner3, by_id=True), "failed", evidence={}, now=T0 + 85)
    settle_like_the_spawned_child(route_row3, now=T0 + 95)             # the predicate fails: the claim yields
    assert owned_watch().get("episode", {}).get("state") != "owned"
    # This next fallback is a separately armed return, not an old watch's subscription to unarmed future input.
    route_row3b = arm_and_event(operation="op-owned4c-next", input_sha256="a" * 60 + "0009")
    base.ended(store, owned_watch()["target"], subject="WORK01", at=T0 + 96)
    sb.step(T0 + 97)
    route_child(store, return_actions._row(store, spawns[-1]["id"], by_id=True), turn=owned_turn())
    done = json.loads(store.read("SELECT receipt FROM sb_actions WHERE id=?", (spawns[-1]["id"],))[0]["receipt"])
    assert "owns nothing" in done["boundary"]["reason"]                 # the failed owner answers unowned again
    assert len(adapter.sent) == sent + 5                                # the re-route reached lane 2

    # the stable return id survives an interrupted route's re-route unchanged (established once, never re-derived)
    monkeypatch.setattr(return_lanes, "LANE3_PROVIDER", None)
    Stub.answer = {"route": "conductor", "reason": "the stub says so"}

    def dying_boundary(sb_, store_, row_, act_, w_, episode_, snapshot_, **kw):
        assert episode_.get("return_id") == STABLE_RETURN               # established and persisted before the boundary
        raise KeyboardInterrupt("the child dies here, its claim and snapshot durable")

    route_row4 = arm_and_event(operation="op-owned5", input_sha256="a" * 60 + "0008")
    with monkeypatch.context() as m4:
        m4.setattr(return_lanes, "_boundary", dying_boundary)
        with pytest.raises(KeyboardInterrupt):
            route_child(store, route_row4, turn=owned_turn())           # the child dies inside its boundary
    assert owned_watch().get("episode", {}).get("return_id") == STABLE_RETURN
    settle_like_the_spawned_child(route_row4, now=T0 + 99, turn=owned_turn())   # re-routed in place by settlement
    assert owned_watch().get("episode", {}).get("return_id") == STABLE_RETURN   # the same id, never re-derived
    assert len(adapter.sent) == sent + 6                                # the re-route's lane 2 went out



    # a policy that cannot be read routes to lane 2 with that reason, and no provider is resolved
    monkeypatch.setattr(return_lanes, "LANE3_PROVIDER", None)

    def broken(program):
        raise LookupError("its registry is unreadable")
    monkeypatch.setattr(return_lanes, "POLICY_READER", broken)
    said = route_child(store, arm_and_event(), turn=done_turn("an outcome no rule names"))
    done = json.loads(store.read("SELECT receipt FROM sb_actions WHERE id=?", (spawns[-1]["id"],))[0]["receipt"])
    assert "the policy could not be read" in done["boundary"]["reason"]


# ---------------------------------------------------------------- them: the current policy through its real owner

def policy_note(dial):
    """A program's root note in U1's own shapes: the interface, its state handle, and (when given) the policy dial
    left unquoted, so U1's parser decides its type — ``false`` and bare ``off`` both parse to YAML's False."""
    import yaml
    structure = {"program_interface": {"sessions": [{"n": 3, "opencode_session_id": "cc-conductor"}],
                                       "state": "[ap:STATE]"}}
    text = "```yaml\n" + yaml.safe_dump(structure, sort_keys=True)
    if dial is not None:
        text += f"policy:\n  conductor_fork: {dial}\n"
    return text + "```"


def real_policy_owner(monkeypatch, program=P):
    """U1's real ``_context`` owner with only the Workflowy reads beneath it controlled (``ReadRuntime``): the
    boundary reads the program's *current* policy through it, never a test reader and never an arm-time copy.
    → the fixture runtime (its notes the test tunes) and its swappable runtime wiring."""
    from test_conductor_bookkeeping_forms import ReadRuntime

    class ProgramRuntime(ReadRuntime):
        """ReadRuntime whose program root is this test's own program handle, so U1's real ``_context`` reads it."""

        def __init__(self, handle):
            super().__init__()
            self.program = handle
            self.notes = {(handle if key == "[ap:PROG]" else key): value
                          for key, value in self.notes.items()}

        async def inventory(self, handle):
            tree = await super().inventory(handle)
            tree["root"] = self.program
            for row in tree["nodes"]:
                if row["id"] == "[ap:PROG]":
                    row.update(id=self.program, parent=None)
            return tree

    fixture = ProgramRuntime(program)

    class Seal:
        """The live Workflowy client, replaced: ``_policy_map`` enters it before ``_context`` runs."""

        async def __aenter__(self):
            return current["runtime"]

        async def __aexit__(self, *exc):
            return False

    current = {"runtime": fixture}
    monkeypatch.setattr("oc_seal.SealClient", Seal)
    monkeypatch.setattr("conductor_bookkeeping.BookkeepingRuntime", lambda wf: current["runtime"])
    return fixture, current


def route_through_run(store, spawns):
    """The pass's fresh routing child, driven through production ``return_actions.run``: the completed-action guard
    is the child's own — only the intended row the pass spawned runs, never a finished row re-run. → (what the
    child said, the finished row, its parsed receipt)."""
    row = return_actions._row(store, spawns[-1]["id"], by_id=True)
    assert row is not None and row["state"] == "intended"     # the fresh child, never a completed row
    got = return_actions.run(row["id"], store=store)
    fresh = return_actions._row(store, row["id"], by_id=True)
    return got, fresh, (fresh.get("receipt") or {})


def install_the_working_stub(monkeypatch):
    """A real, importable provider in the code-owned slot — installed before any arm, so a resolution at the
    boundary would work — its class-level records reset for the test."""
    Stub.seen, Stub.contexts = [], []
    Stub.answer = {"route": "conductor", "reason": "the stub says so"}
    monkeypatch.setattr(return_lanes, "LANE3_PROVIDER", "test_switchboard_return_lanes:Stub")
    import importlib
    module_name, _, class_name = return_lanes.LANE3_PROVIDER.partition(":")
    assert getattr(importlib.import_module(module_name), class_name) is Stub   # a working provider, not a dead path


def test_absent_policy_reaches_the_installed_provider_through_the_real_owner(lanes_board, child_on_lanes_board,
                                                                            monkeypatch):
    """U2-F6's absent dial through U1's real ``_context`` owner: with no ``conductor_fork`` in the root note the
    boundary hands the provider U1's own mapping (``{"profile": "minimal"}``) and the provider's answer is lane 2;
    ``POLICY_READER`` stays ``None`` and the arm stored no policy copy."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    fixture, current = real_policy_owner(monkeypatch)
    assert return_lanes.POLICY_READER is None                   # the real owner, never the test reader
    install_the_working_stub(monkeypatch)
    monkeypatch.setattr(return_lanes, "TURN_END", lambda s: done_turn("an outcome no rule names"))

    sb.returns.arm(arm_request(operation="op-real-absent", input_sha256="b" * 60 + "0001"), by=COND, now=T0)
    arm_row, = [w for w in watches.live(store) if w.get("rule") == "return_route"]
    assert "policy" not in (arm_row.get("return_arms") or {}).get("op-real-absent:job:main", {})   # no arm-time copy
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 60)
    sb.step(T0 + 61)
    assert [s["kind"] for s in spawns] == ["route_return"]     # the pass's own fresh child, not yet run
    said, fresh, receipt = route_through_run(store, spawns)
    assert Stub.contexts and Stub.contexts[-1].get("policy") == {"profile": "minimal"}   # U1's own absent mapping
    assert len(Stub.seen) == 1                                 # one construction, at this first boundary
    assert receipt["boundary"] == {"route": "conductor", "reason": "the stub says so"}
    assert fresh["state"] == "done"
    assert [s for s, _ in adapter.sent] == [COND]              # the stub's answer went out once, as lane 2
    assert "the stub says so" in adapter.sent[0][1]


def test_policy_off_after_arming_through_the_real_owner(lanes_board, child_on_lanes_board, monkeypatch):
    """[ap:XFNOKE] item 1 and [ap:XNS9VL]'s check-after: the boundary reads the program's current policy through
    U1's own ``_context`` lookup — ``POLICY_READER`` stays ``None``, only the Workflowy reads beneath it are
    controlled — so a policy that turns ``off`` after arming, before any route child runs, is honoured at that first
    boundary: ``lane3_off``'s exact answer, the working provider never resolved, constructed or called, and one real
    Door notice. The pass's own fresh row is driven through ``return_actions.run``, never a completed row re-run."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    fixture, current = real_policy_owner(monkeypatch)
    assert return_lanes.POLICY_READER is None                   # the real owner, never the test reader
    install_the_working_stub(monkeypatch)                       # working, and installed before the arm
    monkeypatch.setattr(return_lanes, "TURN_END", lambda s: done_turn("an outcome no rule names"))

    sb.returns.arm(arm_request(operation="op-real-off", input_sha256="c" * 60 + "0001"), by=COND, now=T0)
    arm_row, = [w for w in watches.live(store) if w.get("rule") == "return_route"]
    assert "policy" not in (arm_row.get("return_arms") or {}).get("op-real-off:job:main", {})   # no arm-time copy

    fixture.notes[P] = ("[ap:PROG] Program", policy_note("off"))    # off after arming, before any route child runs
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 60)
    sb.step(T0 + 61)
    assert [s["kind"] for s in spawns] == ["route_return"]      # one fresh child is claimed; nothing ran it
    assert Stub.seen == [] and Stub.contexts == []              # nothing resolved or constructed at the spawn
    said, fresh, receipt = route_through_run(store, spawns)
    assert receipt["boundary"] == {"route": "conductor", "reason": "The fork lane is off."}   # lane3_off, verbatim
    assert fresh["state"] == "done"
    assert "lane 2" in said["did"]
    assert Stub.seen == [] and Stub.contexts == []              # never constructed, never called
    assert [s for s, _ in adapter.sent] == [COND]               # one real Door notice ...
    assert "The fork lane is off." in adapter.sent[0][1]        # ... carrying the boundary's own reason


def test_yaml_false_is_the_off_path_through_the_real_owner(lanes_board, child_on_lanes_board, monkeypatch):
    """Both unquoted YAML spellings of false — ``false`` and bare ``off`` — are the off path at the boundary, each
    through its own fresh arm and its own first boundary; the installed provider is never resolved or constructed."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    fixture, current = real_policy_owner(monkeypatch)
    assert return_lanes.POLICY_READER is None                   # the real owner, never the test reader
    install_the_working_stub(monkeypatch)
    monkeypatch.setattr(return_lanes, "TURN_END", lambda s: done_turn("an outcome no rule names"))
    sent = len(adapter.sent)
    for index, dial in enumerate(("false", "off")):
        at = T0 + 20 * index
        fixture.notes[P] = ("[ap:PROG] Program", policy_note(dial))
        sb.returns.arm(arm_request(operation=f"op-real-yaml-{index}", input_sha256="d" * 60 + f"{index:04d}"),
                       by=COND, now=at)
        base.ended(store, "ses_worker", subject="WORK01", at=at + 1)
        sb.step(at + 2)
        said, fresh, receipt = route_through_run(store, spawns)
        assert receipt["boundary"] == {"route": "conductor", "reason": "The fork lane is off."}, dial
        assert fresh["state"] == "done"
        assert Stub.seen == [] and Stub.contexts == []          # neither spelling resolves the provider
    assert len(adapter.sent) == sent + 2                        # one real Door notice per fresh first boundary
    assert all("The fork lane is off." in text for _, text in adapter.sent[sent:])


def test_unreadable_policy_routes_to_lane_2_through_the_real_owner(lanes_board, child_on_lanes_board, monkeypatch):
    """An unreadable policy (the program's root note raises inside U1's own ``_context``) routes to lane 2 with that
    reason: the provider loader is never consulted, the installed provider is never resolved, and one real Door
    notice goes to the current Conductor."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    fixture, current = real_policy_owner(monkeypatch)
    assert return_lanes.POLICY_READER is None                   # the real owner, never the test reader
    install_the_working_stub(monkeypatch)
    monkeypatch.setattr(return_lanes, "TURN_END", lambda s: done_turn("an outcome no rule names"))
    loader_calls: list = []
    monkeypatch.setattr(return_lanes, "PROVIDER_LOADER",
                        lambda sb_: loader_calls.append(sb_) or None)    # an instrumented loader, recording

    sb.returns.arm(arm_request(operation="op-real-unreadable", input_sha256="e" * 60 + "0001"), by=COND, now=T0)

    class Unreadable(type(fixture)):
        async def read_note(self, handle):
            raise LookupError(f"{handle} is unreadable")

    current["runtime"] = Unreadable(P)                           # the real owner's reads now fail
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 60)
    sb.step(T0 + 61)
    said, fresh, receipt = route_through_run(store, spawns)
    assert "the policy could not be read" in receipt["boundary"]["reason"]
    assert fresh["state"] == "done"
    assert loader_calls == []                                   # the loader is never consulted
    assert Stub.seen == [] and Stub.contexts == []              # nothing resolved or imported
    assert [s for s, _ in adapter.sent] == [COND]               # lane 2 went to the current Conductor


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


def route_newest(store, spawns, **kw):
    """The newest claimed return's route child: a return_start fires only from its rule matched there (W1)."""
    route = [s for s in spawns if s["kind"] == "route_return"][-1]
    return route_child(store, return_actions._row(store, route["id"], by_id=True), **kw)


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

    # the after-session's turn end only claims the return in the pass (W1: never a raw firing); its route child
    # matches the rule and runs the checks, dispatching the start's own child; nothing starts there
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 60)
    sb.step(T0 + 61)
    assert runs == [] and sorted(s["kind"] for s in spawns) == ["route_return"]
    route_newest(store, spawns, now=T0 + 61)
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
    before = len(spawns)
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 80)
    sb.step(T0 + 81)
    for s in spawns[before:]:          # op-2's own route child (the fixture's started job also sits on S)
        if s["kind"] == "route_return" and s["rule"] == f"watch:{got2['watches'][0]}":
            route_child(store, return_actions._row(store, s["id"], by_id=True), now=T0 + 81)
    child2, = [return_actions._row(store, s["id"], by_id=True) for s in spawns
               if s["kind"] == "run_return_start"
               and return_actions._row(store, s["id"], by_id=True).get("commitment") == cid2]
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
    route_newest(store, spawns, now=T0 + 61)                        # W1: the matched rule fires it, in the child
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
    route_newest(store, spawns, now=T0 + 71)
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
    cid3, = got["commitments"]
    notes[S3] = "session_role: IMPLEMENTER\nBuild it, version two — changed since arming."
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 90)
    sb.step(T0 + 91)
    route_newest(store, spawns, now=T0 + 91)
    current_starts = [s for s in spawns if s["kind"] == "run_return_start"
                      and return_actions._row(store, s["id"], by_id=True).get("commitment") == cid3]
    assert [s["kind"] for s in current_starts] == ["run_return_start"]   # exactly this job, not incidental spawn order

    # an unwritten prompt is still a failure (the author's own rule keeps its authored-output checks)
    S4 = "[ap:WORK04]"
    meta.sockets[S4] = {"status": "done"}
    got = sb.returns.arm(start_request(operation="op-4", input_sha256="4" * 64, socket=S4), by=COND, now=T0 + 15)
    cid4, = got["commitments"]
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 95)
    sb.step(T0 + 96)
    route_newest(store, spawns, now=T0 + 96)
    assert commitments.get(store, cid4)["state"] == "failed" and "holds no prompt" in adapter.sent[-1][1]


# ---------------------------------------------------------------- them: the PAGE child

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
            self.coverage = coverage or {"claude": coverage_entry("ok"), "opencode": coverage_entry("ok")}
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


def test_p22_return_snapshot_dispatches_three_backends_and_preserves_waiting_gone(monkeypatch):
    """P22 §7.2: return_lanes._snapshot uses rules.backend_of across claude, antigravity, and opencode,
    populates antigravity identity & last_words, and preserves waiting/gone/owner/delivery_attention."""
    agy_id = "agy-11111111-2222-4333-8444-555555555555"
    agy_done = TurnEnd(
        "done", None, (),
        {"record": {"execution_id": agy_id, "generation": 2, "last_input_uuid": "in-agy",
                    "last_rpc_cursor": "cur-agy", "last_words": "Finished cleanly."}},
        owner="owned", resumable=False, delivery_attention=False,
    )
    monkeypatch.setattr(return_lanes, "TURN_END", lambda sid: agy_done)
    monkeypatch.setattr(return_lanes, "NOTE_READER", lambda h: "")
    snap = return_lanes._snapshot(None, {"target": agy_id, "socket": None, "return_arms": {}}, now=T0)
    assert (snap["native"]["phase"], snap["native"]["raw_phase"], snap["native"]["owner"],
            snap["native"]["delivery_attention"]) == ("ended", "done", "owned", False)
    assert snap["identity"] == {"kind": "seat", "backend": "antigravity", "input": "in-agy",
                                "generation": 2, "cursor": "cur-agy"}
    assert snap["native"]["messages"] == ["Finished cleanly."]

    agy_wait = TurnEnd("waiting", None, ("1 background task",),
                       {"record": {"execution_id": agy_id, "generation": 2}},
                       owner="owned", delivery_attention=True)
    monkeypatch.setattr(return_lanes, "TURN_END", lambda sid: agy_wait)
    snap_w = return_lanes._snapshot(None, {"target": agy_id, "socket": None, "return_arms": {}}, now=T0)
    assert (snap_w["native"]["phase"], snap_w["native"]["raw_phase"],
            snap_w["native"]["delivery_attention"]) == ("live", "waiting", True)

    agy_gone = TurnEnd("gone", None, ("absent",), {}, owner=None)
    monkeypatch.setattr(return_lanes, "TURN_END", lambda sid: agy_gone)
    snap_g = return_lanes._snapshot(None, {"target": agy_id, "socket": None, "return_arms": {}}, now=T0)
    assert (snap_g["native"]["phase"], snap_g["native"]["raw_phase"]) == ("ended", "gone")

    # Claude & OpenCode identity dispatch via rules.backend_of
    cc_id = "cc-11111111-2222-4333-8444-555555555555"
    cc_done = TurnEnd("done", None, (), {"record": {"last_input_uuid": "in-cc"},
                                         "result": {"cursor": "cur-cc", "text": "cc done"}}, owner="host")
    monkeypatch.setattr(return_lanes, "TURN_END", lambda sid: cc_done)
    snap_cc = return_lanes._snapshot(None, {"target": cc_id, "socket": None, "return_arms": {}}, now=T0)
    assert snap_cc["identity"] == {"kind": "seat", "backend": "claude", "input": "in-cc", "cursor": "cur-cc"}

    oc_done = TurnEnd("done", None, (), {"idle": {"id": "m2"},
                                         "messages": [{"id": "m1", "type": "user", "text": "go"},
                                                      {"id": "m2", "type": "assistant", "text": "ok"}]})
    monkeypatch.setattr(return_lanes, "TURN_END", lambda sid: oc_done)
    snap_oc = return_lanes._snapshot(None, {"target": "ses_oc_1", "socket": None, "return_arms": {}}, now=T0)
    assert snap_oc["identity"] == {"kind": "seat", "backend": "opencode", "idle": "m2", "last_user": "m1"}


def test_unclean_end_reads_only_an_attention_end_and_never_the_dead_failed_phase():
    """The lane-1 gate uses the canonical phases: an attention end is unclean, gone is a clean ended episode, and
    ``failed`` is no phase at all (a failed turn is an attention end of the one card/1)."""
    assert "attention" in return_lanes._unclean_end({"native": {"raw_phase": "attention", "error": {"text": "boom"}}})
    assert return_lanes._unclean_end({"native": {"raw_phase": "gone"}}) is None
    assert return_lanes._unclean_end({"native": {"raw_phase": "done"}}) is None
    assert return_lanes._unclean_end({"native": {"raw_phase": "failed"}}) is None
    assert return_lanes._unclean_end({"native": {"raw_phase": "attention"},
                                      "identity": {"kind": "relay"}}) is None    # a relay's own route decides


# ---------------------------------------------------------------- them: the authored scheduled clock starts

def clock_rule(rule_id, at_epoch, *, action):
    """One authored clock rule at an exact epoch, as an author writes it (contract §6.2, §6.8)."""
    from datetime import datetime, timezone
    at_text = datetime.fromtimestamp(at_epoch, timezone.utc).isoformat().replace("+00:00", "Z")
    return {"id": rule_id, "after": {"at": at_text}, "when": {"source": "clock", "equals": "due"},
            "action": action}, at_text


def clock_items(store, program=P):
    """Every scheduled item the program's return watches carry, closed rows included."""
    found = {}
    for r in store.read("SELECT * FROM sb_watches WHERE rule='return_route'"):
        w = watches.view(r)
        if return_lanes._core(w.get("program")) != return_lanes._core(program):
            continue
        for key, item in (w.get("scheduled") or {}).items():
            found[key] = {**item, "watch": w["id"]}
    return found


def test_authored_clock_page_is_stored_at_arm(lanes_board):
    """An authored `after: {at}` page rule is stored on the program's return watch at arm time, with the plan its
    execution needs (contract §6.8); a fresh board reading the same rows sees it; an identical re-arm adopts and a
    different plan under the same clock identity is an input conflict."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    rule, at_text = clock_rule("offpeak page", T0 + 3600, action={"kind": "page", "page": "[ap:CLOCKPAGE]"})
    got = sb.returns.arm(arm_request(then={"schema_version": 1, "waits": [], "rules": [rule]}), by=COND, now=T0)
    items = clock_items(store)
    assert len(items) == 1 and got["watches"]
    key, item = next(iter(items.items()))
    assert key.startswith("at-") and ":" not in key       # colon-free, so clock:KEY:JOB tags split cleanly
    assert item["state"] == "waiting" and item["watch"] == got["watches"][0]
    assert item["action"] == {"kind": "page", "page": "[ap:CLOCKPAGE]"}
    assert item["operation"] == "op-1" and item["rule_id"] == "offpeak page" and item["at_text"] == at_text
    from datetime import datetime
    assert item["at"] == datetime.fromisoformat(at_text.replace("Z", "+00:00")).timestamp()

    # the restart read: a fresh board on the same rows sees the same waiting item
    sb2 = Switchboard(store, sb.seats, sb.meta, world=sb.world)
    assert clock_items(sb2.store)[key]["state"] == "waiting"

    # the identical re-arm adopts the whole request; the stored item is untouched
    again = sb.returns.arm(arm_request(then={"schema_version": 1, "waits": [], "rules": [rule]}), by=COND, now=T0 + 1)
    assert again["receipts"][0].get("adopted") == "op-1:job:main"
    assert len(clock_items(store)) == 1 and clock_items(store)[key]["state"] == "waiting"

    # a different plan under the same clock identity (operation + rule id) is refused, never a second schedule
    other, _ = clock_rule("offpeak page", T0 + 7200, action={"kind": "page", "page": "[ap:CLOCKPAGE]"})
    from relay_piece_checks import ReturnRuleError
    with pytest.raises(ReturnRuleError) as conflict:
        sb.returns.arm(arm_request(
            targets=[{"job": "second", "label": "job:second", "kind": "seat", "socket": S, "session": "ses_second"}],
            then={"schema_version": 1, "waits": [], "rules": [other]}), by=COND, now=T0 + 2)
    assert conflict.value.code == "input_conflict"
    assert len(clock_items(store)) == 1 and clock_items(store)[key]["state"] == "waiting"


def test_waiting_schedule_survives_watch_closure(lanes_board, child_on_lanes_board, monkeypatch):
    """A return completes and its watch would close while an authored item waits: the item holds the watch open and
    still fires on its clock — never dropped by closure (contract §6.8)."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    got = sb.returns.arm(arm_request(then={"schema_version": 1, "waits": [], "rules": [matching_rule()]}),
                         by=COND, now=T0)
    watch_id = got["watches"][0]
    sb.returns.schedule(P, "at-survive", {"at": T0 + 500, "action": {"kind": "page", "page": "[ap:CLOCKPAGE]"},
                                          "operation": "op-1", "rule_id": "scheduled", "target": S}, now=T0)
    monkeypatch.setattr(return_lanes, "TURN_END", lambda session: done_turn())
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 60)
    sb.step(T0 + 61)
    route_child(store, return_actions._row(store, spawns[0]["id"], by_id=True))
    w = watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (watch_id,))[0])
    assert w.get("state") != "closed"                     # the waiting item holds the watch open
    assert w["scheduled"]["at-survive"]["state"] == "waiting"
    sb.step(T0 + 510)
    fired = [s for s in spawns if s["rule"] == "clock:at-survive"]
    assert len(fired) == 1                                # the item still fires, once
    w = watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (watch_id,))[0])
    assert w["scheduled"]["at-survive"]["state"] == "fired"


def test_authored_clock_start_arms_its_commitment_and_fires_once(lanes_board, monkeypatch):
    """An authored `after: {at}` start rule arms one `return_start` commitment with no after-session and one waiting
    item (contract §6.8); an identical re-arm joins; the due pass fires it once through `fire_start`; a failed check
    reaches lane 2 once; the commitment never rides the arm record's commitments map."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    S6 = "[ap:WORK06]"
    start = {"kind": "start", "socket": S6,
             "start": {"command": "seat.quick",
                       "argv": ["--agent", "quick-opus55-max", "--socket", "$socket", "--program", "$program",
                                "--no-wait"]}}
    rule, _ = clock_rule("offpeak start", T0 + 120, action=start)
    got = sb.returns.arm(arm_request(then={"schema_version": 1, "waits": [], "rules": [rule]}), by=COND, now=T0)
    assert got["commitments"], "an authored clock start arms no commitment"   # the base bytes: none
    cid, = got["commitments"]
    c = commitments.get(store, cid)
    assert c["rule"] == "return_start" and c.get("after") is None and c["state"] == "armed"
    items = clock_items(store)
    (key, item), = items.items()
    assert item["commitment"] == cid and item["action"] == {"kind": "start", "socket": S6}
    assert item["state"] == "waiting"
    # never in the arm record's commitments map: `_matched`'s start branch can never reach it
    record = watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (got["watches"][0],))[0])
    assert cid not in ((record["return_arms"]["op-1:job:main"].get("commitments") or {}).values())
    # an identical re-arm joins the same arrangement: no second commitment, the one waiting item untouched
    again = sb.returns.arm(arm_request(then={"schema_version": 1, "waits": [], "rules": [rule]}), by=COND, now=T0 + 1)
    assert again["commitments"] == []
    assert commitments.armed_on(store, S6)["id"] == cid   # the same arrangement, never a second owner
    assert len(clock_items(store)) == 1 and clock_items(store)[key]["state"] == "waiting"
    # before the instant nothing fires
    sb.step(T0 + 90)
    assert [s for s in spawns if s["kind"] == "run_return_start"] == []
    # at the instant the clock fires it once; missed passes and a restart never fire it again
    notes[S6] = "session_role: IMPLEMENTER\nOff-peak build."
    meta.sockets[S6] = {"status": "done"}
    sb.step(T0 + 130)
    starts = [s for s in spawns if s["kind"] == "run_return_start"
              and return_actions._row(store, s["id"], by_id=True).get("commitment") == cid]
    assert len(starts) == 1
    assert clock_items(store)[key]["state"] == "fired"
    sb.step(T0 + 140)
    sb2 = Switchboard(store, sb.seats, sb.meta, world=sb.world)
    sb2.step(T0 + 150)
    starts = [s for s in spawns if s["kind"] == "run_return_start"
              and return_actions._row(store, s["id"], by_id=True).get("commitment") == cid]
    assert len(starts) == 1
    # a check failure (this socket holds no prompt) reaches lane 2 once, with the failed check
    S7 = "[ap:WORK07]"
    meta.sockets[S7] = {"status": "dispatched"}
    rule2, _ = clock_rule("offpeak start 2", T0 + 180, action={**start, "socket": S7})
    got2 = sb.returns.arm(arm_request(operation="op-2", input_sha256="c" * 64,
                                      then={"schema_version": 1, "waits": [], "rules": [rule2]}),
                          by=COND, now=T0 + 170)
    cid2, = got2["commitments"]
    before = len(adapter.sent)
    sb.step(T0 + 185)
    assert len(adapter.sent) == before + 1 and "did not start" in adapter.sent[-1][1]
    sb.step(T0 + 195)
    assert len(adapter.sent) == before + 1                # lane 2, once
    # W5: the item says what its commitment's checks decided (fired, suspended, held or failed), never hidden
    assert clock_items(store)[[k for k in clock_items(store) if k != key][0]]["state"] == "failed"


def test_scheduled_start_fires_only_on_its_clock(lanes_board, child_on_lanes_board, monkeypatch):
    """Guard: an authored scheduled start is clock-only. A seat's turn end — including the exact awaited session's —
    and the commitment's own arming event fire nothing before the instant, and a completed return whose arm carries
    the clock rule cannot match it (the clock source never reads a return snapshot). At the base bytes this passes
    vacuously (no commitment exists): it is a guard, not a fixed defect."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    S8 = "[ap:WORK08]"
    notes[S8] = "session_role: IMPLEMENTER\nOff-peak only."
    meta.sockets[S8] = {"status": "done"}
    rule, _ = clock_rule("offpeak start", T0 + 400, action={
        "kind": "start", "socket": S8,
        "start": {"command": "seat.quick",
                  "argv": ["--agent", "quick-opus55-max", "--socket", "$socket", "--program", "$program",
                           "--no-wait"]}})
    got = sb.returns.arm(arm_request(then={"schema_version": 1, "waits": [], "rules": [rule]}), by=COND, now=T0)
    assert got["commitments"], "an authored clock start arms no commitment (guard: vacuous at base)"
    cid, = got["commitments"]
    # turn ends of any session, and the arming event the commitment itself journaled, fire nothing
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 60)
    base.ended(store, "ses_other", subject="WORK01", at=T0 + 61)
    sb.step(T0 + 62)
    assert [s for s in spawns if s["kind"] == "run_return_start"] == []
    # a completed return cannot match the clock rule: the route runs, the commitment stays armed
    monkeypatch.setattr(return_lanes, "TURN_END", lambda session: done_turn())
    route_child(store, return_actions._row(store, spawns[0]["id"], by_id=True))
    assert commitments.get(store, cid)["state"] == "armed"
    assert [s for s in spawns if s["kind"] == "run_return_start"] == []
    # only its clock fires it
    sb.step(T0 + 410)
    starts = [s for s in spawns if s["kind"] == "run_return_start"]
    assert len(starts) == 1 and return_actions._row(store, starts[0]["id"], by_id=True).get("commitment") == cid


def test_cannot_run_due_item_is_one_visible_notice(lanes_board):
    """A due start item whose commitment is gone is one visible lane-2 notice with the exact failure (contract
    §6.8: never silently postponed forever) — never the old queued line alone, never a repeat on later passes."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    sb.returns.arm(arm_request(), by=COND, now=T0)        # the watch the schedule lives on
    sb.returns.schedule(P, "at-gone", {"at": T0 + 100, "at_text": "2026-12-05T08:00:00Z",
                                       "action": {"kind": "start", "socket": S}, "operation": "op-1",
                                       "rule_id": "gone", "commitment": 424242, "target": S}, now=T0)
    before_sent = len(adapter.sent)
    sb.step(T0 + 110)
    items = clock_items(store)
    assert items["at-gone"]["state"] == "failed"
    assert len(adapter.sent) == before_sent + 1
    text = adapter.sent[-1][1]
    assert (f"{P}'s scheduled start at-gone (rule gone, due 2026-12-05T08:00:00Z) could not run" in text
            and "Nothing was started." in text)
    # later passes add no notice, line or child for that key
    sb.step(T0 + 120)
    sb.step(T0 + 130)
    assert len(adapter.sent) == before_sent + 1
    assert digest.queued(store, P) == []
    assert [s for s in spawns if s.get("rule") == "clock:at-gone"] == []


def test_one_item_per_clock_rule_across_fanout_and_rearm(lanes_board):
    """One authored clock rule holds exactly one stored item across a two-target fan-out, and a later partial re-arm
    never resets a fired item (contract §6.8: one key, one fire)."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    rule, _ = clock_rule("offpeak page", T0 + 300, action={"kind": "page", "page": "[ap:CLOCKPAGE]"})
    sb.returns.arm(arm_request(
        targets=[{"job": "main", "label": "job:main", "kind": "seat", "socket": S, "session": "ses_worker"},
                 {"job": "second", "label": "job:second", "kind": "seat", "socket": "[ap:WORK05]",
                  "session": "ses_second"}],
        then={"schema_version": 1, "waits": [], "rules": [rule]}), by=COND, now=T0)
    items = clock_items(store)
    assert len(items) == 1                                # one item per authored clock rule, not per target
    (key, item), = items.items()
    sb.step(T0 + 310)
    assert clock_items(store)[key]["state"] == "fired"
    # a partial re-arm under the same operation adopts the same item; a fired item is never reset
    sb.returns.arm(arm_request(
        targets=[{"job": "third", "label": "job:third", "kind": "seat", "socket": S, "session": "ses_third"}],
        then={"schema_version": 1, "waits": [], "rules": [rule]}), by=COND, now=T0 + 320)
    items = clock_items(store)
    assert len(items) == 1 and items[key]["state"] == "fired"


# ---------------------------------------------------------------- them: every U2 queue line carries its source key (C4)

def _not_live_view(handle, *, shape=False, fresh=False):
    """Meta's answer for a program whose newest bound Conductor is proved not live: nobody is home (not UNKNOWN)."""
    return NS(handle=handle, conductor=None, lifecycle={},
              tenures=({"number": 2, "session": COND, "state": None, "live": False},),
              coverage={"claude": coverage_entry("ok")}, records={"quick": None, "card": None, "why": []})


def test_every_u2_queue_line_carries_its_deterministic_source_key(lanes_board, child_on_lanes_board, monkeypatch):
    """Contract §5.2, §6.8 (C4): every U2 line enters sb_digest through ``digest.add`` with a deterministic source
    key — a completed rule, a COMMITMENT outcome and a relay recovery pointer alike. A replay of the same source
    adopts the first line (its id, never a second paid line), and the enqueue receipt keeps the returned id."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    # a completed rule (lane 1 `none`): keyed by its route child and rule; a replayed route child adopts the line
    monkeypatch.setattr(return_lanes, "TURN_END", lambda session: done_turn())
    sb.returns.arm(arm_request(then={"schema_version": 1, "waits": [], "rules": [matching_rule()]}), by=COND, now=T0)
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 60)
    sb.step(T0 + 61)
    action_row = return_actions._row(store, spawns[0]["id"], by_id=True)
    route_child(store, action_row, turn=done_turn())
    line, = digest.queued(store, P)
    assert line["source_key"] == f"u2:route:{action_row['id']}:rule:record it"
    receipt = json.loads(store.read("SELECT receipt FROM sb_actions WHERE id=?", (action_row["id"],))[0]["receipt"])
    assert receipt["digest_id"] == line["id"]                 # the enqueue receipt keeps the returned id
    route_child(store, action_row, turn=done_turn())          # a lost reply replayed: the same line, never a second
    assert [r["id"] for r in digest.queued(store, P)] == [line["id"]]

    # a COMMITMENT outcome: the started line keyed by its commitment; a held line by commitment, state and cause
    S5, S6 = "[ap:WORK05]", "[ap:WORK06]"

    def commitment(socket):
        return commitments.make(store, program=P, socket=socket, watch=None, agent="quick-opus55-max",
                                command=["quick", "--agent", "quick-opus55-max", "--socket", socket, "--program", P,
                                         "--no-wait"], made_by=COND, rule="return_start",
                                body={"after": "ses_x", "author_socket": None}, now=T0)
    c = commitment(S5)
    said = sb.returns._handoff_return(c, {"state": "done", "evidence": {}}, T0 + 70)
    started, = [d for d in digest.queued(store, P) if S5 in d["text"]]
    assert started["source_key"] == f"u2:commitment:{c['id']}:started"
    assert f"digest {started['id']}" in " ".join(said)        # the pass's receipt names the line's id
    c2 = commitment(S6)
    for at in (T0 + 80, T0 + 81):                             # the same source told twice: one line
        sb.returns._not_started(commitments.get(store, c2["id"]), "held", "report_says_clear: no clear line",
                                "the held line of C2", {"id": 77}, at)
    held = [d for d in digest.queued(store, P) if d["text"] == "the held line of C2"]
    assert len(held) == 1 and held[0]["source_key"] == f"u2:commitment:{c2['id']}:held:77"

    # a relay recovery pointer: keyed by its watch and stop generation; the told-once mark keeps its id, and a lost
    # mark (a crash between the line and the mark) replays into the same line
    SERIES = "[ap:SERIES09]"
    sb.world["series_state"] = lambda series: {"outcome": None, "ended": None, "stop_generation": "g-1"}
    sb.world["series_owner_alive"] = lambda state: False
    sb.returns.arm(arm_request(operation="op-relay", input_sha256="9" * 64,
                               targets=[{"job": "main", "label": "job:main", "kind": "relay", "series": SERIES,
                                         "max_s": 6900}]), by=COND, now=T0 + 90)
    sb.step(T0 + 95)
    w, = [w for w in watches.live(store) if w.get("target") == SERIES]
    pointer, = [d for d in digest.queued(store, P) if "not started again" in d["text"]]
    assert pointer["source_key"] == f"u2:relay-recovery:{w['id']}:g-1"
    assert w["mark"]["relay_recovery_digest"] == pointer["id"]
    watches.update(store, w["id"], mark={})
    sb.step(T0 + 100)
    assert [d["id"] for d in digest.queued(store, P) if "not started again" in d["text"]] == [pointer["id"]]


def test_a_lane2_notice_held_for_nobody_is_one_keyed_line(lanes_board):
    """Contract §6.7, §6.8 (C4): a lane-2 notice with nobody to receive it (the newest Conductor proved not live) is
    held as exactly one keyed line for the successor — a scheduled item that cannot run (Leg 10's notice) and a U2
    start whose check failed alike — never the delivery's held line plus the caller's own second copy; the item's
    receipt keeps the line's id, and nothing is sent."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    sb.returns.arm(arm_request(), by=COND, now=T0)            # the watch the schedule lives on
    meta.program = _not_live_view
    sb.returns.schedule(P, "at-nobody", {"at": T0 + 100, "at_text": "2026-12-05T08:00:00Z",
                                         "action": {"kind": "start", "socket": S}, "operation": "op-1",
                                         "rule_id": "nobody", "commitment": 424242, "target": S}, now=T0)
    sb.returns.clock(None, P, 9001, T0 + 110, sb.world)
    held = [d for d in digest.queued(store, P) if "at-nobody" in d["text"]]
    assert len(held) == 1 and held[0]["held"] == 1 and str(held[0]["source_key"]).startswith("u2:")
    item = clock_items(store)["at-nobody"]
    assert item["state"] == "failed" and item["digest_id"] == held[0]["id"]
    sb.returns.clock(None, P, 9002, T0 + 120, sb.world)       # later passes add nothing
    assert len([d for d in digest.queued(store, P) if "at-nobody" in d["text"]]) == 1

    S9 = "[ap:WORK09]"                                        # its socket holds no prompt: prepared_target_ready fails
    c = commitments.make(store, program=P, socket=S9, watch=None, agent="quick-opus55-max",
                         command=["quick", "--agent", "quick-opus55-max", "--socket", S9, "--program", P,
                                  "--no-wait"], made_by=COND, rule="return_start",
                         body={"after": "ses_x", "author_socket": None}, now=T0)
    sb.returns.fire_start(c, {"id": 501, "kind": "seat.ended"}, {"id": 501}, T0 + 130, sb.world)
    failed = [d for d in digest.queued(store, P) if S9 in d["text"]]
    assert len(failed) == 1 and failed[0]["held"] == 1
    assert failed[0]["source_key"] == f"u2:commitment:{c['id']}:failed:501"
    assert adapter.sent == []


# ---------------------------------------------------------------- P5: the armed waits' warmth (§6.9)

SUCCESSOR = "cc-d0000000-0000-4000-8000-00000000000d"


def _warm_row(eid):
    """The warmer's own per-base record (oc_base_warm, under the test's private OC_BASE_WARM_DIR)."""
    import oc_base_warm
    path = oc_base_warm.state_root() / (eid.removeprefix("cc-") + ".json")
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _arm_one(sb, operation, session, **over):
    return sb.returns.arm(arm_request(operation=operation, targets=[
        {"job": "main", "label": "job:main", "kind": "seat", "socket": S, "session": session, "max_s": 3000}],
        **over), by=COND, now=T0)


def test_armed_waits_keep_the_current_conductor_warm(lanes_board, child_on_lanes_board, monkeypatch):
    """§6.9 through the one reconciler (P5): every acknowledged deliver-mode return watch is one wait claim
    (``watch:ID``) on the current native Claude Conductor's base, retained after ``arm`` and released when its watch
    closes in a route child, the others kept; a hand-over moves the claims to the successor and sends nothing; an
    owner's release is never undone by the reconciler (an explicit arm is the only re-entry); UNKNOWN moves nothing;
    an OpenCode Conductor is not applicable; the keeper's pass never reconciles."""
    import oc_base_warm
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    monkeypatch.setattr(return_lanes, "TURN_END", lambda session: done_turn())
    w1 = _arm_one(sb, "op-1", "ses_worker",
                  then={"schema_version": 1, "waits": [], "rules": [matching_rule()]})["watches"][0]
    w2 = _arm_one(sb, "op-2", "ses_second")["watches"][0]
    row = _warm_row(COND)
    assert set(row["waits"]) == {f"watch:{w1}", f"watch:{w2}"} and row["active"] is True
    assert row["waits"][f"watch:{w1}"]["owner"] == f"conductor:{P}" and "expires_at" not in row   # no invented horizon

    # the keeper's pass never reconciles warmth: the completion is claimed there, nothing more
    real, calls = return_lanes.reconcile_warmth, []
    monkeypatch.setattr(return_lanes, "reconcile_warmth", lambda *a, **k: calls.append(a))
    base.ended(store, "ses_worker", subject="WORK01", at=T0 + 60)
    sb.step(T0 + 61)
    assert calls == [] and len(spawns) == 1
    monkeypatch.setattr(return_lanes, "reconcile_warmth", real)

    # the route child closes watch 1: its claim alone is released; watch 2 keeps the base warm
    said = route_child(store, return_actions._row(store, spawns[0]["id"], by_id=True), turn=done_turn())
    assert "record it" in said
    row = _warm_row(COND)
    assert set(row["waits"]) == {f"watch:{w2}"} and row["active"] is True

    # a hand-over: the successor holds every open claim, the old base none (and nothing is sent to either)
    meta.conductor = SUCCESSOR
    w3 = _arm_one(sb, "op-3", "ses_third")["watches"][0]
    old, new = _warm_row(COND), _warm_row(SUCCESSOR)
    assert old["waits"] == {} and old["active"] is False and old["reason"] == "last wait claim released"
    assert set(new["waits"]) == {f"watch:{w2}", f"watch:{w3}"} and new["active"] is True
    assert adapter.sent == []

    # the owner's release stays: the reconciler records the claim but never reactivates the base
    oc_base_warm.release(SUCCESSOR, now=T0 + 100)
    w4 = _arm_one(sb, "op-4", "ses_fourth")["watches"][0]
    new = _warm_row(SUCCESSOR)
    assert f"watch:{w4}" in new["waits"] and new["released_by_owner"] is True and new["active"] is False

    # UNKNOWN: an unread registry moves nothing
    real_program = meta.program
    meta.program = lambda handle, **kw: (_ for _ in ()).throw(OSError("registry offline"))
    w5 = _arm_one(sb, "op-5", "ses_fifth")["watches"][0]
    assert f"watch:{w5}" not in _warm_row(SUCCESSOR)["waits"] and _warm_row(COND)["waits"] == {}
    meta.program = real_program

    # an OpenCode Conductor: not applicable, never enrolled; the native claims are released
    meta.conductor = "ses_opencode_conductor"
    got = return_lanes.reconcile_warmth(sb, P)
    assert got["maintenance"] == oc_base_warm.NOT_APPLICABLE and got["retained"] == []
    assert _warm_row(SUCCESSOR)["waits"] == {}
    assert not list(oc_base_warm.state_root().glob("ses_*"))
