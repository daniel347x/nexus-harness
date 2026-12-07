"""Neon Piece 1, engine side ([ap:IA22MR] §3; contract [ap:BSHD66] with the owner's stored-only rulings; build go
[ap:6LTMGP]): Program Core's third session feed, ``antigravity``, and the watch and inbox following ``agy-`` sessions.

Every scenario reads MemoryAntigravity (the merged host's stored Antigravity reads in memory, their exact shapes)
through HostAntigravity, the production adapter, into the real Meta, watches and inbox on an in-memory store: one test
or more for each of §3.4's fourteen outcomes and §3.5's failures, Desk-189's programless watch, the reused socket's
unattributed Result, required delivery, the live writer, a silent host and a host that predates the feed. The double is
pinned to the real host: its card's keys and the three read shapes are compared with ``Runtime``'s own over a store.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import oc_agy
import oc_landing
import oc_inbox_agent as inbox
import oc_meta
from claude_headless import agy_reads
from engine.meta import Meta, rules
from engine.meta import feeds as F
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.store import Store
from engine.switchboard import death
from engine.switchboard import watches as W
from test_agy_runtime import stored

T0 = 1_800_000_000.0
AGY = "agy-ce8ae5de-bd72-4258-98d6-7037333bcdf9"      # Desk-189's programless reproduction ([ap:E99ZCX])
AGY2 = "agy-11111111-2222-4333-8444-555555555555"
OTHER = "agy-99999999-2222-4333-8444-555555555555"
CC = "cc-c01ac000-0000-4000-8000-0000000000c1"
MID = "4f9a7c1e-0000-4000-8000-000000000001"
SOCK, PROG = "[ap:SOCK01]", "[ap:PROG01]"
LAUNCH = {"v": 1, "kind": "launch", "sender": CC, "sender_kind": "manager", "socket": SOCK}
LIVE = "native writer may still be active; do not start a replacement"
SETTLED = {"phase": "done", "own_turn": "idle", "fully_idle": True, "wake_pending": False, "occupied": False,
           "delivery": {"complete": True, "required_incomplete": False, "observation_pending": False,
                        "hook_coverage_known": True, "incomplete_count": 0, "source": "stored host delivery report"}}


def marker(eid=AGY, mid=MID, socket=SOCK):
    return oc_landing.result_boundary(eid, socket, mid)["marker"]


def note(*sections) -> str:
    """A socket's note: the task, then each landed section (heading, attribution line, words), oldest first."""
    return "the task\n" + "".join(f"{heading}\n{first}\nI did the work.\n" for heading, first in sections)


def launch(host, eid=AGY, *, program=None, socket=SOCK, mid=MID, **card):
    """A fresh quick worker as oc_seat.start_quick_agy launches it: its first input's stored receipt, then its card
    with the launch labels (vocab.antigravity: the boundary as a JSON string) and launch facts."""
    host.take_input(eid, mid, LAUNCH, at=T0 - 29)
    labels = {"kind": "seat", "quick": True, "title": f"⚡ quick worker · {socket}",
              "result_boundary": json.dumps(oc_landing.result_boundary(eid, socket, mid), ensure_ascii=False),
              **({"program": program} if program else {})}
    return host.put(eid, program=program, socket=socket, labels=labels, created=T0 - 30, recency=T0 - 29,
                    **{"phase": "running", **card})


class Agy:
    """One engine store: Meta over the in-memory feeds (MemoryAntigravity behind HostAntigravity), the watches over
    Meta's journal; ``step`` is one keeper pass (Meta's look, then the watches on its new events). Every ring kept."""

    def __init__(self, *, feed=True, restarts=(), store=None):
        self.host = F.MemoryAntigravity(feed=feed)
        self.records = MemoryRecords()
        self.claude = MemoryClaude()
        self.feeds = {"claude": self.claude, "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
                      "records": self.records, "antigravity": F.HostAntigravity(self.host)}
        self.store = store or Store.memory()
        self.clock, self.rings, self.cursor, self.restarts = T0 - 60, [], 0, list(restarts)
        self.meta = self.open()
        self.watches = W.Watches(self.store, None, self.meta)
        self.first = self.meta.step(T0 - 60)            # the look before: later sessions are news

    def open(self):
        return Meta(self.store, None, feeds=self.feeds, clock=lambda: self.clock,
                    watched=lambda: {w["target"] for w in W.live(self.store) if w.get("target")})

    def world(self):
        return {"ring": lambda w, ring, now: self.rings.append(ring) or {"n": len(self.rings), "to": "inbox",
                                                                        "summary": ring["kind"]},
                "settle": lambda now: {}, "restarts": lambda: self.restarts,
                "classify": lambda event, w: SimpleNamespace(cls="batch", why="every event rung (test)")}

    def watch(self, target=AGY, socket=SOCK, program=None):
        return W.register(self.store, key=target, target=target, program=program, socket=socket, now=self.clock)[0]

    def socket(self, text, handle=SOCK):
        self.records.sockets[handle] = {"name": f"{handle} ⚡ QUICK · job #prog-result", "note": text}

    def step(self, at):
        self.clock = at
        said = self.meta.step(at)
        events = [e for e in self.store.events() if e["id"] > self.cursor]
        self.cursor = max([self.cursor] + [e["id"] for e in events])
        return said, self.watches.step(at, events, world=self.world())

    def events(self, kind):
        return [e for e in self.store.events() if e["kind"] == kind]

    def state(self, sid=AGY):
        return self.meta.session(sid).state.value


def ran(env: Agy, eid=AGY, **card):
    """Launched, read once while running (the watch is open on it)."""
    env.watch(eid)
    launch(env.host, eid, **card)
    env.step(T0)
    return env


# ------------------------------------------------------------------ the double is the merged host's shape

def _runtime(tmp_path):
    import uuid
    from claude_headless.antigravity import Runtime
    from claude_headless.store import Store as HostStore
    store = HostStore(tmp_path / "host store")
    runtime = Runtime(SimpleNamespace(store=store))
    sid = str(uuid.uuid4())
    record = {"host_uuid": sid, "execution_id": "agy-" + sid, "backend": "antigravity", "generation": 1,
              "owner": "owned", "durability": "verified", "state": "ready", "role": "worker",
              "agent": "quick-neon-xhigh", "model": "gemini-4-neon", "effort": "xhigh", "native_session_id": None,
              "first_launched_at": 10, "setup_complete": True, "choices": {"verified": True}, "own_turn": "idle",
              "tasks": {"coverage": "complete", "items": []}, "wake_pending": False, "fully_idle": True,
              "pending_inputs": [], "active_response": None, "final_response": {"stopReason": "end_turn"},
              "hook_coverage": {"state": "observed", "counts": {}}, "program": PROG, "socket": SOCK,
              "parent": CC, "labels": {"title": "t"}, "run_dir": str(tmp_path / "run")}
    store.agy_put("execution", sid, record)
    store.agy_put("receipt", sid, {"message_uuid": MID, "generation": 1, "accepted_at": 11.0, "status": "responded",
                                   "consumed": True, "completed": True, "stamp": LAUNCH}, MID)
    return store, runtime, record["execution_id"]


class RuntimeHost:
    """The real host's Antigravity read operations as a connection answers them (Runtime.changes/select/inputs)."""

    def __init__(self, runtime):
        self.runtime, self.health = runtime, {**runtime.health(), "protocol_version": 1}

    def call(self, method, *, wait=None, **params):
        if method == "health":
            return self.health
        op = params.pop("operation")
        assert op in ("changes", "select", "inputs"), op
        if op == "inputs":
            return agy_reads.answer(self.runtime.store.db, "inputs", **params)  # part 1 R3: Runtime.inputs is deleted
        return stored(self.runtime, op, **params)  # part 1 R2: stored reads, once the card publisher has run


CARD_FIELDS = {"card1", "card_version", "card_pending"}   # P3 [ap:Y1I5DT] E2.1: the row's card/1, published beside it


def test_the_double_card_and_reads_have_the_merged_hosts_shapes(tmp_path):
    """MemoryAntigravity's card has exactly Runtime.card's keys, and its changes · select · inputs envelopes exactly the
    host's; the rows publish their card/1 beside the host's own fields (part 1's read, P3 E2.1: three keys the host's
    answers do not carry yet), which part 2's adapter reads as the phase its row states. HostAntigravity decodes the
    real host's answers (a store of the merged host code, no live service)."""
    import session_card as sc
    store, runtime, eid = _runtime(tmp_path)
    try:
        real = stored(runtime, "changes", since=0, limit=10)
        mem = F.MemoryAntigravity()
        mem.take_input(AGY, MID, LAUNCH, at=11.0)
        mine = mem.call("antigravity", operation="changes", since=0, limit=10)
        assert set(mine) == set(real) == {"store", "version", "has_more", "rows"}
        # Part 1 R2 adds the stored card's fields to the host's card ([ap:NQ6Z23] §5.5, §5.7); the double publishes
        # card1 with its currency (P3 E2.1) and has the rest.
        assert set(real["rows"][0]) - set(mine["rows"][0]) <= {"card_version", "delivery_report", "context"}
        assert set(mine["rows"][0]) - set(real["rows"][0]) <= CARD_FIELDS
        assert set(mine["rows"][0]["delivery"]) == set(real["rows"][0]["delivery"])
        # Part 1 R4 pages select (§5.8): the host adds the page keys; the double answers one whole page.
        assert set(mem.call("antigravity", operation="select", by="execution_id", value=AGY)) == {"store", "rows"}
        assert set(stored(runtime, "select", by="execution_id", value=eid)) == {
            "store", "rows", "has_more", "next_after", "version"}
        got, want = (mem.call("antigravity", operation="inputs", execution_id=AGY),
                     agy_reads.answer(store.db, "inputs", execution_id=eid))
        # Part 1 R3 pages inputs by the receipt index ([ap:NQ6Z23] §5.8): has_more, next_after and version beside.
        assert set(want) - set(got) == {"has_more", "next_after", "version"} and set(got) <= set(want)
        assert set(got["inputs"][0]) == set(want["inputs"][0])
        port = F.HostAntigravity(RuntimeHost(runtime))       # the production adapter on the real host's answers
        page = F.read_antigravity(port, None)
        assert [c["id"] for c in page.items] == [eid] and page.cursor["store"] == store.identity
        assert port.select("program", PROG)[0]["id"] == eid and port.select("socket", "SOCK01")[0]["id"] == eid
        assert port.select("parent", CC)[0]["id"] == eid and port.session(eid)["program"] == PROG
        assert port.inputs(eid, None, MID) == ([{"id": MID, "stamp": LAUNCH, "read": True, "consumed": True}], True)
        row = mem.call("antigravity", operation="select", by="execution_id", value=AGY)["rows"][0]
        card = sc.from_neon_body(row, version=row["version"], card_version=row["card_version"],
                                 card_pending=row["card_pending"], store_identity=mem.store)
        assert sc.phase(card) == row["phase"] == "running"    # its card/1 reads the phase its host row states
    finally:
        store.db.close()


def test_the_double_keeps_the_catalogs_complete_through_version():
    host = F.MemoryAntigravity()
    for n in range(3):
        host.put(f"agy-0000000{n}-2222-4333-8444-555555555555")
    page = host.call("antigravity", operation="changes", since=0, limit=2)
    assert page["has_more"] and page["version"] == page["rows"][-1]["version"] == 2
    rest = host.call("antigravity", operation="changes", since=page["version"], limit=2)
    assert not rest["has_more"] and rest["version"] == host.head == 3 and len(rest["rows"]) == 1
    with pytest.raises(AssertionError):            # the feed reads stored facts only: never state or receipt
        host.call("antigravity", operation="state", execution_id=AGY)


# ------------------------------------------------------------------ the cursor rule, the capability, the host's silence

def test_read_antigravity_pages_and_resyncs_on_a_new_store():
    host = F.MemoryAntigravity()
    port = F.HostAntigravity(host)
    for n in range(12):
        host.put(f"agy-{n:08d}-2222-4333-8444-555555555555")
    first = F.read_antigravity(port, None, limit=5, pages=2)
    assert len(first.items) == 10 and not first.complete and first.cursor == {"v": 10, "store": "agy-store-1"}
    second = F.read_antigravity(port, first.cursor, limit=5, pages=2)
    assert len(second.items) == 2 and second.complete and second.cursor["v"] == 12
    host.store = "agy-store-2"                       # a new host store: its identity changed, so resync from 0
    again = F.read_antigravity(port, second.cursor, limit=50)
    assert again.reset and len(again.items) == 12 and (F.AGY_LIMIT, F.AGY_PAGES) == (200, 5)


def test_a_host_that_predates_the_feed_is_not_offered_and_costs_nothing():
    """§3.1 P1-I8: no antigravity_feed → the feed's cursor row says why (silent: host predates antigravity_feed), the
    keeper's report carries no error, Claude and OpenCode are read on the same pass, and no answer reads silent from
    it (Switchboard checks and oc.sh meta's exit code stay as they were); a host restarted with the feed is read on its
    next pass, its sessions history (never announced)."""
    env = Agy(feed=False)
    env.claude.put({"id": CC, "busy": True, "created": T0, "labels": {}, "role": "seat", "state": "ready"})
    launch(env.host, AGY)
    said, _ = env.step(T0)
    assert not said["errors"] and env.meta.session(CC).state.value == "busy"
    row = env.store.read("SELECT * FROM meta_cursors WHERE feed='antigravity'")[0]
    assert (row["state"], row["why"]) == ("silent", F.AGY_ABSENT) == ("silent", "host predates antigravity_feed")
    from engine.meta.views import coverage_state, format_coverage, is_not_offered
    cover = env.meta.session(CC).coverage
    assert is_not_offered(cover["antigravity"]) and format_coverage(cover["antigravity"]).startswith("not offered")
    assert not oc_meta._silent(cover)
    assert env.state(AGY) == "UNKNOWN"                # no record of it, and the feed cannot read one
    env.host.health["antigravity_feed"] = 1          # the host restarted with the feed
    said, _ = env.step(T0 + 5)
    assert not said["errors"] and env.meta.session(AGY).backend == "antigravity"
    assert not env.events("seat.started") or all(e["session"] != AGY for e in env.events("seat.started"))
    assert coverage_state(env.meta.session(AGY).coverage["antigravity"]) == "ok"


def test_a_meta_without_the_adapter_reads_not_offered_and_raises_nothing():
    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
             "records": MemoryRecords()}
    meta = Meta(Store.memory(), None, feeds=feeds, clock=lambda: T0)
    assert not meta.step(T0)["errors"]
    with pytest.raises(Exception) as found:
        meta.program("[ap:NOPE01]")
    assert type(found.value).__name__ == "NoSuchProgram"     # every offered source answered: none has it, as before


def test_a_silent_host_decides_nothing_and_the_other_feeds_continue():
    """§3.5 host down: the feed reads silent (its error named), an indexed agy- session reads UNKNOWN (never gone or
    idle), no seat.gone, and the Claude feed is read on the same pass; back up, it resumes from its cursor."""
    env = ran(Agy())
    env.host.down = True
    env.claude.put({"id": CC, "busy": True, "created": T0, "labels": {}, "role": "seat", "state": "ready"})
    said, _ = env.step(T0 + 5)
    from engine.meta.views import format_coverage, is_silent
    assert any(e.startswith("antigravity:") for e in said["errors"]) and env.state(AGY) == "UNKNOWN"
    assert is_silent(env.meta.session(AGY).coverage["antigravity"])
    assert format_coverage(env.meta.session(AGY).coverage["antigravity"]).startswith("silent since")
    assert env.meta.session(CC).state.value == "busy" and not env.events("seat.ended") and not env.rings
    env.host.down = False
    env.host.put(AGY, **SETTLED)
    env.socket(note(("## Result", marker())))
    env.step(T0 + 10)
    assert [e["phase"] for e in env.events("seat.ended")] == ["done"] and env.rings[-1]["kind"] == "result"
    assert len([e for e in env.events("seat.started") if e["session"] == AGY]) == 1


# ------------------------------------------------------------------ §3.4: the outcomes, one or more tests each

def test_a_fresh_launch_starting_then_running_is_busy_and_announced_once():
    env = Agy()
    env.watch()
    launch(env.host, AGY, phase="starting")
    env.step(T0)
    assert env.state() == "busy" and env.meta.session(AGY).backend == "antigravity"
    env.host.put(AGY, phase="running")                    # a complete generic tool ERROR row keeps it running
    env.step(T0 + 5)
    assert env.state() == "busy" and len([e for e in env.events("seat.started") if e["session"] == AGY]) == 1
    arrived = [e for e in env.events("steer.arrived") if e["session"] == AGY]
    assert [(e["input"], e["cause"]) for e in arrived] == [(MID, "resume")] and not env.rings


def test_observation_pending_with_active_work_stays_running():
    env = ran(Agy(), delivery={**SETTLED["delivery"], "observation_pending": True, "complete": False})
    env.host.put(AGY, phase="running")
    env.step(T0 + 5)
    assert env.state() == "busy" and not env.events("seat.ended") and not env.rings


def test_waiting_on_its_own_background_work_is_logged_as_waiting_never_finished():
    env = ran(Agy())
    env.host.put(AGY, phase="waiting", own_turn="idle", fully_idle=False, wake_pending=True, occupied=True)
    env.step(T0 + 5)
    assert env.state() == "waiting" and env.rings[-1]["kind"] == "waiting"


@pytest.mark.parametrize("unsure", [
    {"phase": "unknown", "owner": "owned", "own_turn": "idle", "occupied": True,
     "delivery": {**SETTLED["delivery"], "observation_pending": True, "complete": False}},
    {"phase": "unknown", "owner": "unknown", "occupied": True, "reasons": ["legacy pipe frontend is not adoptable"]},
], ids=["observation pending, no active work", "owner unknown after a restart"])
def test_an_unsure_host_reads_unknown_and_the_watch_holds_until_it_settles(unsure):
    env = ran(Agy())
    env.host.put(AGY, **unsure)
    env.step(T0 + 5)
    assert env.state() == "UNKNOWN" and not env.rings
    env.step(T0 + 10)                                       # read again every pass: still unsure, still holding
    assert env.state() == "UNKNOWN" and not env.rings
    env.host.put(AGY, owner="owned", reasons=[], **SETTLED)
    env.socket(note(("## Result", marker())))
    env.step(T0 + 15)
    assert env.rings[-1]["kind"] == "result" and env.rings[-1]["event"] == "socket.landed"


def test_done_with_an_attributed_result_and_complete_delivery_rings_finished():
    env = ran(Agy())
    env.host.put(AGY, **SETTLED)
    env.socket(note(("## Result", marker())))
    env.step(T0 + 5)
    ring = env.rings[-1]
    assert (ring["kind"], ring["event"]) == ("result", "socket.landed") and env.state() == "idle"
    ended = env.events("seat.ended")[-1]
    assert ended["native"]["agy_version"] == env.host.cards[AGY]["agy_version"] and ended["native"]["updated_at"]


def test_done_with_an_attributed_partial_rings_partial():
    env = ran(Agy())
    env.host.put(AGY, **SETTLED)
    env.socket(note(("## PARTIAL", marker())))
    env.step(T0 + 5)
    assert env.rings[-1]["kind"] == "partial" and env.rings[-1]["event"] == "seat.halted"


@pytest.mark.parametrize("text, why", [
    (note(), "without a current socket Result or PARTIAL"),
    (note(("## Result", marker(OTHER, "1d1d1d1d-0000-4000-8000-000000000009"))), "attributed"),
    (note(("## Result", "Done: see below.")), "attributed"),
], ids=["no Result", "a reused socket's older Result", "a Result with no attribution line"])
def test_done_without_its_own_result_is_attention_never_finished(text, why):
    env = ran(Agy())
    env.host.put(AGY, **SETTLED)
    env.socket(text)
    env.step(T0 + 5)
    ring = env.rings[-1]
    assert ring["kind"] == "attention" and why in ring["reasons"][0] and "result" not in ring["changes"]


def test_required_delivery_incomplete_is_attention_never_finished():
    """Both shapes: the host's own phase (attention) and a done card whose stored report says incomplete (guarded)."""
    env = ran(Agy())
    env.host.put(AGY, **{**SETTLED, "delivery": {**SETTLED["delivery"], "required_incomplete": True,
                                                 "complete": False, "incomplete_count": 1}})
    env.socket(note(("## Result", marker())))
    env.step(T0 + 5)
    assert env.rings[-1]["kind"] == "attention" and "delivery is incomplete" in env.rings[-1]["reasons"][0]
    other = ran(Agy(), AGY2)
    other.host.put(AGY2, phase="attention", occupied=False, reasons=["required result r1 incomplete"],
                   delivery={**SETTLED["delivery"], "required_incomplete": True, "incomplete_count": 1})
    other.step(T0 + 5)
    assert other.rings[-1]["kind"] == "attention"


def test_delivery_coverage_unavailable_is_doubt_never_finished():
    env = ran(Agy())
    env.host.put(AGY, **{**SETTLED, "delivery": None})
    env.socket(note(("## Result", marker())))
    env.step(T0 + 5)
    assert env.rings[-1]["kind"] == "unreadable" and "result" not in env.rings[-1]["changes"]


@pytest.mark.parametrize("error, kind", [
    ({"category": "provider", "message": "429 from the model provider"}, "failed"),
    ({"category": "interrupted", "message": "cancelled by its operator"}, "attention"),
    ("legacy terminal error text", "attention"),
], ids=["structured provider error", "interrupted", "legacy string"])
def test_a_terminal_error_rings_failed_only_when_structured_and_not_interrupted(error, kind):
    env = ran(Agy())
    env.host.put(AGY, phase="attention", occupied=False, terminal_error=error,
                 reasons=[error["message"] if isinstance(error, dict) else error])
    env.step(T0 + 5)
    assert env.rings[-1]["kind"] == kind and env.events("seat.ended")[-1]["phase"] == kind
    assert LIVE not in env.rings[-1]["reasons"]


def test_attention_while_the_native_writer_may_be_live_warns_and_never_reads_idle():
    """P3 [ap:Y1I5DT] E2.1: the attention comes from the host's card (its last episode interrupted), and the
    Switchboard's LIVE warning from the raw ``occupied`` fact on the seat.ended native block — never an idle reading."""
    env = ran(Agy())
    env.host.put(AGY, phase="attention", occupied=True, own_turn="idle", terminal_error=None,
                 reasons=["required result r1 compacted"])
    env.step(T0 + 5)
    ring = env.rings[-1]
    assert ring["kind"] == "attention" and ring["reasons"][:2] == ["the last episode interrupted", LIVE]  # P3 E2.1: card's
    assert env.state() == "attention"                    # P22: Bug-2 occupied mask deleted; stopped faulted owned -> attention
    facts = inbox.ring_facts({"target": AGY, "key": AGY}, 4, "", kind="attention", reasons_=ring["reasons"])
    assert LIVE in facts["summary"] and facts["summary"].startswith("agy-ce8ae5de")


def test_a_gone_owner_after_a_warm_restart_is_attention_named_never_rested():
    """§3.5 warm host restart on card/1 (P3 [ap:Y1I5DT] E2.1: the host's card decides, P2 §3.7's rows): gone+attention
    -> attention whether or not absence is proved (the LIVE warning still comes from the raw occupied fact);
    gone+done+!occupied -> idle (a done card, its process absent and resumable, never busy); never rested by a restart."""
    env = ran(Agy(restarts=[{"cause": "a Claude host restart", "at": T0 + 2, "sessions": None}]))
    env.host.put(AGY, phase="attention", owner="gone", occupied=False,
                 reasons=["native frontend exited without settled completion"])
    env.step(T0 + 5)
    ring = env.rings[-1]
    assert ring["kind"] == "attention" and any("closed its native pipe" in r for r in ring["reasons"])
    assert env.state() == "attention" and LIVE not in ring["reasons"]
    gone = ran(Agy(), AGY2)
    gone.host.put(AGY2, phase="attention", owner="gone", occupied=True, reasons=["no process witness"])
    gone.step(T0 + 5)
    assert gone.rings[-1]["kind"] == "attention" and LIVE in gone.rings[-1]["reasons"]
    assert gone.state(AGY2) == "attention"               # P3 E2.1: its card says attention; unproved absence warns
    settled_gone = ran(Agy(), OTHER)
    settled_gone.host.put(OTHER, owner="gone", **SETTLED)
    settled_gone.socket(note(("## Result", marker(OTHER))))
    settled_gone.step(T0 + 5)
    assert settled_gone.state(OTHER) == "idle"           # P3 E2.1: a done card, its process absent and resumable


def test_an_execution_absent_on_a_reachable_host_rings_gone_and_closes():
    """An execution the host no longer has, re-expressed on card/1 (P3 [ap:Y1I5DT] E2.1): the host that still answers
    publishes its gone card (part 1's forgotten: its record a tombstone), so Meta tells seat.ended gone, the watch rings
    gone and closes, and the session reads ended. A row Meta already marked unread is read again each pass; what
    decides it is the card, never a phase read."""
    env = ran(Agy())
    env.host.put(AGY, phase="unknown", owner="unknown", occupied=True)
    env.step(T0 + 5)                                      # unread: read again each pass
    env.host.put(AGY, phase="gone")                       # the host no longer holds it: a gone card, at a new version
    env.step(T0 + 10)
    assert env.events("seat.ended")[-1]["phase"] == "gone" and env.rings[-1]["kind"] == "gone"
    assert W.find(env.store, AGY) is None and env.state() == "ended"


def test_every_input_is_journalled_with_its_cause_and_no_receipt_or_state_is_read():
    env = ran(Agy())
    steer = {"v": 1, "kind": "steer", "sender": "cc-0d31524a-3332-475e-acb6-b14a610823a3", "sender_kind": "manager"}
    ask = {"v": 1, "kind": "question", "sender": "cc-e511720e-6061-4a1c-9ca4-36ed5cfc5369", "sender_kind": "worker"}
    env.host.take_input(AGY, "u2", steer, at=T0 + 1)
    env.host.take_input(AGY, "u3", ask, at=T0 + 2)
    env.step(T0 + 5)
    got = [(e["input"], e["cause"]) for e in env.events("steer.arrived") if e["session"] == AGY]
    assert got == [(MID, "resume"), ("u2", "manager"), ("u3", "ask")]
    assert set(env.host.calls) <= {"changes", "select", "inputs"}


def test_a_keeper_restart_resumes_from_the_stored_cursor_without_a_second_announcement():
    env = ran(Agy())
    env.meta = env.open()                                  # a new keeper process on the same store
    env.watches = W.Watches(env.store, None, env.meta)
    env.host.put(AGY, **SETTLED)
    env.socket(note(("## Result", marker())))
    env.step(T0 + 5)
    assert len([e for e in env.events("seat.started") if e["session"] == AGY]) == 1
    assert [r["kind"] for r in env.rings] == ["result"]


def test_workflowy_unreachable_at_the_decision_is_doubt_never_done():
    env = ran(Agy())
    env.host.put(AGY, **SETTLED)

    def down(*_a, **_k):
        raise ConnectionError("the daemon is down")
    env.records.socket = down
    env.step(T0 + 5)
    assert env.rings[-1]["kind"] == "unreadable" and "result" not in env.rings[-1]["changes"]


def test_a_program_worker_is_a_member_with_its_program_label():
    """Desk-221 (the Conductor's evidence addition): Program Core's member list (oc_meta.members → Meta's
    program(p).members, the per-program session list oc_telemetry would read instead of the host's agy tables) lists an
    agy- worker with its program, from the index and from a fresh read."""
    env = Agy()
    env.records.roots[PROG] = {"id": "root-1", "name": f"{PROG} ⚡ QUICK · demo", "note": "", "registry": [],
                               "children": []}
    launch(env.host, AGY, program=PROG)
    env.step(T0)
    view = env.meta.session(AGY)
    assert (view.program, view.place, view.backend) == (PROG, "PROGRAM", "antigravity")
    assert AGY in oc_meta.members([PROG], meta=env.meta)[0]
    assert AGY in env.meta.program(PROG, fresh=True).members
    assert [s.id for s in env.meta.socket(SOCK).sessions] == [AGY]


# ------------------------------------------------------------------ the rules, death, the inbox and the CLI

def test_backends_are_three_and_a_native_session_is_never_a_manager():
    assert [rules.backend_of(s) for s in (CC, "ses_abc123", AGY)] == ["claude", "opencode", "antigravity"]
    host = F.MemoryAntigravity()
    card = host.put(AGY, agent="manager", labels={"title": "Manager-Session-999"})
    session = rules.agy_session(card)
    assert session["backend"] == "antigravity" and session["model"]["providerID"] == "antigravity"
    assert not rules.is_manager(session)


def test_a_native_stop_is_never_rested_by_a_restart_and_never_read_as_opencode(monkeypatch):
    restart = {"cause": "a Claude host restart", "at": T0, "sessions": None}
    assert death.stop_cause(CC, T0 + 5, [restart]) == "a Claude host restart"     # unchanged for Claude
    assert death.stop_cause(AGY, T0 + 5, [restart]) is None
    assert death.native_restart(AGY, T0 + 5, [restart]) == "a Claude host restart"
    assert death.native_restart(AGY, T0 + 500, [restart]) is None
    import oc_client

    def refuse(*_a, **_k):
        raise AssertionError("an agy- id is never an OpenCode session")
    monkeypatch.setattr(oc_client, "oc_get", refuse)
    assert death.stalled(AGY, T0) is None


def _over(monkeypatch, host):
    monkeypatch.setattr(F, "HostAntigravity", lambda *a, _real=F.HostAntigravity, **k: _real(host))


def test_desk_189_a_programless_agy_session_is_a_session_the_inbox_describes(monkeypatch):
    """Desk-189's reproduction: `oc.sh inbox_agent watch agy-…` refused it as neither a session nor a program."""
    host = F.MemoryAntigravity()
    launch(host, AGY)
    _over(monkeypatch, host)
    assert inbox._is_session(AGY)
    found = inbox.describe_target(AGY)
    assert (found["target"], found["program"], found["socket"], found["conductor"], found["why"]) == \
        (AGY, None, SOCK, False, None)
    host.down = True                                       # the host down: watched as given, never raised
    down = inbox.describe_target(AGY)
    assert down["target"] == AGY and down["why"] and down["conductor"] is False


def test_last_words_are_the_attributed_result_or_the_hosts_reasons_never_a_wait(monkeypatch):
    import oc_seat
    import oc_socket_wait

    def refuse(*_a, **_k):
        raise AssertionError("never an oc_seat wait on an agy- id")
    monkeypatch.setattr(oc_seat, "wait_any", refuse)
    host = F.MemoryAntigravity()
    launch(host, AGY, **SETTLED)
    _over(monkeypatch, host)
    monkeypatch.setattr(oc_socket_wait, "read_socket", lambda handle: note(("## Result", marker())))
    code, out = inbox.last_words(AGY)
    assert code == 0 and "I did the work." in inbox._last_words(out)
    monkeypatch.setattr(oc_socket_wait, "read_socket", lambda handle: note())
    code, out = inbox.last_words(AGY)
    assert code == 4 and inbox._last_words(out) == "" and "without a current socket Result" in out
    host.put(AGY, phase="attention", reasons=["the provider refused"])
    code, out = inbox.last_words(AGY)
    assert code == 4 and "   - the provider refused" in out


def test_oc_meta_shows_three_backends_and_the_feed_decides_only_its_own_answers():
    from engine.meta.views import coverage_entry
    env = ran(Agy())
    text = oc_meta.show_session(env.meta.session(AGY))
    assert f"Session {AGY} (antigravity)" in text and "antigravity ok" in text
    assert not oc_meta._silent({"claude": coverage_entry("ok"),
                                "antigravity": coverage_entry("not_offered", why="host predates antigravity_feed")})
    assert oc_meta._silent({"claude": coverage_entry("ok"),
                            "antigravity": coverage_entry("silent", since=T0, why="SeatError")})


def test_read_result_attribution_is_the_one_attribution_rule():
    import oc_socket_wait
    text = note(("## Result", marker()))
    mark = oc_socket_wait.landed(text)
    assert mark is not None
    assert oc_agy.read_result_attribution(text, mark[1]) == {"execution_id": AGY, "message_uuid": MID}
    other = note(("## Result", marker(OTHER)))
    other_mark = oc_socket_wait.landed(other)
    assert oc_agy.read_result_attribution(other, other_mark[1]) == {"execution_id": OTHER, "message_uuid": MID}
    assert oc_socket_wait.landed(note()) is None


def test_neon_conductor_registry_row_is_recognized_by_acting_conductor_acting_row_and_inbox_watch(monkeypatch, tmp_path):
    """D2.2 regression: a Neon Conductor registry row (`execution: {backend: antigravity, id: agy-<uuid>}`) with
    `role: worker`, `labels.standing_role: conductor` and `labels.result_required: 'false'` (never keyed on `kind`) is
    recognised by `rules.acting_conductor`, `rules.acting_row` and `oc_inbox_agent.watch`, while legacy
    `opencode_session_id: agy-...` stays rejected (Piece A [ap:2Y33HX])."""
    from test_engine_seats import wired

    row = {"number": 1, "state": "active", "execution": {"backend": "antigravity", "id": AGY2}}
    root_note = (
        "```yaml\nprogram_interface:\n  seal: null\n  sessions:\n    - number: 1\n      state: active\n"
        f"      execution:\n        backend: antigravity\n        id: {AGY2}\n"
        "policy:\n  profile: quick\nquick_state:\n  state: running\n```\n"
    )
    conductor_labels = {
        "program": PROG, "program_core": "PROG01", "kind": "seat",
        "standing_role": "conductor", "result_required": "false", "registry_n": 1,
        "title": f"{PROG}-001 · Neon Conductor",
    }

    env = Agy()
    env.records.roots[PROG] = {"name": f"{PROG} ⚡ QUICK · Neon Conductor demo #prog-root", "note": root_note,
                               "id": "root-neon-cond", "registry": [row], "children": []}
    env.host.take_input(AGY2, MID, LAUNCH, at=T0 - 29)
    env.host.put(AGY2, role="worker", program=PROG, socket=None, labels=conductor_labels,
                 created=T0 - 30, recency=T0 - 29, phase="running")
    env.step(T0)

    # Indexed and fresh ProgramView both recognise the Neon Conductor row via acting_conductor and acting_row
    for view in (env.meta.program(PROG), env.meta.program(PROG, fresh=True)):
        cond, why = rules.acting_conductor(view)
        assert why == "" and cond == {"session": AGY2, "number": 1, "state": "busy"}
        found_row, row_why = rules.acting_row(view, [row])
        assert row_why == "" and found_row == row
    assert env.meta.session(AGY2).conductor == AGY2
    assert rules.is_conductor_session(rules.agy_session(env.host.cards[AGY2])) is True

    # Antigravity outage → UNKNOWN, never 'no live session'
    env.host.down = True
    env.step(T0 + 5)
    cond_down, why_down = rules.acting_conductor(env.meta.program(PROG))
    assert cond_down is None and why_down.startswith("UNKNOWN:") and "antigravity" in why_down
    row_down, row_why_down = rules.acting_row(env.meta.program(PROG), [row])
    assert row_down is None and row_why_down.startswith("UNKNOWN:")
    env.host.down = False
    env.step(T0 + 10)

    # Legacy opencode_session_id with agy- id is rejected (Piece A [ap:2Y33HX] contract)
    legacy_row = {"number": 1, "state": "active", "opencode_session_id": AGY2}
    legacy_env = Agy()
    legacy_env.records.roots[PROG] = {"name": f"{PROG} ⚡ QUICK · legacy #prog-root", "note": root_note,
                                      "id": "root-legacy", "registry": [legacy_row], "children": []}
    legacy_env.host.put(AGY2, role="worker", program=PROG, socket=None, labels=conductor_labels,
                        created=T0 - 30, recency=T0 - 29, phase="running")
    legacy_env.step(T0)
    assert rules.acting_conductor(legacy_env.meta.program(PROG))[0] is None
    assert "no registry row is bound" in rules.acting_conductor(legacy_env.meta.program(PROG))[1]
    assert rules.acting_row(legacy_env.meta.program(PROG), [legacy_row])[0] is None

    # oc_inbox_agent.describe_target & watch recognise standing_role='conductor' (keeping role='worker'), NOT kind
    _over(monkeypatch, env.host)
    seats_inst, _ = wired()
    monkeypatch.setattr(inbox, "seats", lambda: seats_inst)
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: env.meta)

    desc = inbox.describe_target(AGY2)
    assert (desc["target"], desc["program"], desc["socket"], desc["conductor"], desc["why"]) == \
        (AGY2, PROG, None, True, None)

    # Negative guards: kind='conductor' WITHOUT standing_role is NOT a Conductor; R10 fork_source='conductor' is NOT
    env.host.put(OTHER, role="worker", program=PROG, socket=SOCK,
                 labels={"program": PROG, "kind": "conductor", "result_required": "false"}, phase="running")
    assert inbox.describe_target(OTHER)["conductor"] is False
    assert rules.is_conductor_session(rules.agy_session(env.host.cards[OTHER])) is False
    env.host.put(OTHER, role="worker", program=PROG, socket=SOCK,
                 labels={"program": PROG, "standing_role": "conductor", "fork_source": "conductor"}, phase="running")
    assert inbox.describe_target(OTHER)["conductor"] is False
    assert rules.is_conductor_session(rules.agy_session(env.host.cards[OTHER])) is False

    # watch(agy-id) and watch([ap:PROG]) each register conductor=True on AGY2 (and reuse on the same store)
    by_sid = inbox.watch(AGY2, now=T0 + 15, state_dir=tmp_path)
    assert by_sid["registered"] is True and by_sid["already"] is False
    assert (by_sid["watch"]["target"], by_sid["watch"]["program"], by_sid["watch"]["conductor"]) == (AGY2, PROG, True)

    reused = inbox.watch(PROG, now=T0 + 16, state_dir=tmp_path)
    assert reused["registered"] is True and reused["already"] is True and reused["watch"]["target"] == AGY2

    seats_prog, _ = wired()
    monkeypatch.setattr(inbox, "seats", lambda: seats_prog)
    by_prog = inbox.watch(PROG, now=T0 + 16, state_dir=tmp_path)
    assert by_prog["registered"] is True and by_prog["already"] is False
    assert (by_prog["watch"]["key"], by_prog["watch"]["target"], by_prog["watch"]["program"],
            by_prog["watch"]["conductor"]) == ("PROG01", AGY2, PROG, True)

    # A watched Neon Conductor ending a turn cleanly (result_required='false', no worker socket) uses program records
    # and last_words does not fail on one-shot socket collection
    done_note = (
        "```yaml\nprogram_interface:\n  seal: null\n  sessions:\n    - number: 1\n      state: active\n"
        f"      execution:\n        backend: antigravity\n        id: {AGY2}\n"
        f"policy:\n  profile: quick\nquick_state:\n  state: done\n  result: \"{SOCK}\"\n```\n"
    )
    W.register(env.store, key="PROG01", target=AGY2, program=PROG, conductor=True, now=T0)
    env.records.roots[PROG]["note"] = done_note
    env.socket("## Result\nAll done.\n", SOCK)
    env.feeds["journal"].lines.append({"outcome": "accepted", "kind": "edit", "target": "root-neon-cond"})
    env.host.put(AGY2, **SETTLED)
    env.step(T0 + 20)
    env.step(T0 + 55)   # past HANDOVER_GRACE (30 s): decides the Neon Conductor's turn end from program records
    assert env.rings and (env.rings[-1]["kind"], env.rings[-1]["event"]) == ("result", "socket.landed")

    code, out = inbox.last_words(AGY2)
    assert code == 0 and f"{AGY2} done" in out and "result_required=false" not in out
