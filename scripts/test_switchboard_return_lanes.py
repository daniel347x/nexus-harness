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

    sb, store, meta, seats, adapter, notes, runs = base.opted(spawn_action=spy)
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
