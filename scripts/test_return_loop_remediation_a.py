"""U2 remediation, Leg A (WorkOrder [ap:6JAY76] W1–W3; contract [ap:YTGG90] §§2, 6.1, 6.2, 6.8, 6.10, 6.11, 7, 10.1;
U3 [ap:1AJIEE] §§6.4–6.5): the boundary tests that would have caught findings [ap:IQMLLR] F1, F2, F3, F5, F7, F9(a)
and [ap:JCT765] F1, F12, each finding's probe rebuilt here as its regression.

Every return is driven through the real Switchboard pass (``Switchboard.step``) and the real route child
(``return_lanes.route_action``) on the test's own store, and every turn end is read through the real native adapter,
patched only at its own transport: ``oc_seat._turn_end`` over an OpenCode server's message history (the awaited prompt
included), ``oc_claude._read_turn`` over a Claude host's record and receipt, ``oc_agy._turn_end`` over an Antigravity
host's record, receipt and committed reply. The fork lane's half drives the real ``ForkLane`` observation
(``FORK_WAIT`` unset, its ``seat wait`` subprocess stubbed). No live backend, store or Workflowy is touched.
"""
from __future__ import annotations

import hashlib
import io
from types import SimpleNamespace

import pytest

import conductor_bookkeeping
import conductor_fork_return
import oc_agy
import oc_claude
import oc_receipt
import oc_seat
import test_engine_switchboard as base
import test_switchboard_conductor_forks as fork_tests
from engine.switchboard import commitments, digest, owned_watches, return_actions, return_lanes, watches
from test_engine_switchboard import T0
from test_switchboard_conductor_forks import env  # noqa: F401 — the fork lane's board, for W3's fork half
from test_switchboard_return_lanes import (  # noqa: F401 — the fixtures (the autouse ones apply here too)
    _warm_row, arm_request, child_on_lanes_board, lanes_board, no_live_observation_file, no_live_return_evidence,
    route_child, run_child)

P, S, COND = base.P, base.S, base.COND
WORKER = "ses_worker"
PREPASS = "cc-b0000000-0000-4000-8000-0000000000bb"
AGY = "agy-11111111-2222-4333-8444-555555555555"
AGY_INPUT = "0e5c3a52-6a0d-4b8a-9d55-1f9e2d8c7a10"
DONE = "done [ap:RETURNED]"
PROMPT = f"Read [ap:WORK01] and build the parser. When the leg has landed, end your reply with exactly:\n{DONE}"
REAL_SEAT_RETURN_EVIDENCE = conductor_bookkeeping.seat_return_evidence     # U1's owner, before any fixture


# ---------------------------------------------------------------- the native transports, in their own shapes

class OpenCodeServer:
    """One OpenCode server as ``oc_seat.wait_phase`` reads it: the session record, the active map, the inbox and the
    message history in the server's own shapes — the awaited prompt's string text, the assistant's typed items, the
    closing idle marker with its outcome."""

    def __init__(self):
        self.history: dict = {}

    def get(self, path, timeout=None):
        if path == "/api/session/active":
            return {}
        return {"id": path.rsplit("/", 1)[-1], "time": {"created": 1}}

    def inbox(self, sid):
        return []

    def messages(self, sid, type=None):
        """A session with no turn end yet has taken its first input and is working on it (no idle marker)."""
        return list(self.history.get(sid) or [{"id": f"u-{sid}", "type": "user", "text": "its first input"}])

    def ends(self, sid, reply, *, prompt=PROMPT, outcome="succeeded"):
        self.history[sid] = [
            {"id": f"u-{sid}", "type": "user", "text": prompt},
            {"id": f"a-{sid}", "type": "assistant", "content": [{"type": "reasoning", "text": "thinking it over"},
                                                                 {"type": "text", "text": reply}]},
            {"id": f"idle-{sid}", "type": "idle", "outcome": outcome}]


class ClaudeHost:
    """The Claude host as ``oc_claude._read_turn`` reads it: ``state``, ``receipt`` and ``recoveries``."""

    def __init__(self):
        self.records: dict = {}
        self.receipts: dict = {}

    def call(self, operation, **kw):
        if operation == "state":
            return self.records.get(kw["execution_id"])
        if operation == "receipt":
            return self.receipts.get((kw["execution_id"], kw["message_uuid"]))
        if operation == "recoveries":
            return []
        raise AssertionError(f"no {operation} read is expected here")

    def ends(self, eid, reply, *, input_id="in-1", cursor=41, background=None):
        """The input's own user-origin result, and optionally a later background-task notification result."""
        self.records[eid] = {"execution_id": eid, "owner": "host", "state": "ready", "generation": 1,
                             "last_input_uuid": input_id, "native_session_state": "idle"}
        results = [{"origin": "user", "subtype": "success", "is_error": False, "result": reply, "cursor": cursor}]
        if background:
            results.append({"origin": {"kind": "task-notification"}, "subtype": "success", "is_error": False,
                            "result": background, "cursor": cursor + 1})
        self.receipts[(eid, input_id)] = {"message_uuid": input_id, "completed": True, "status": "completed",
                                          "results": results}


class AgyHost:
    """The Antigravity host as ``oc_agy`` reads it: ``state``, ``receipt`` and the committed ``turn_reply``."""

    def __init__(self, *, operations=("turn_reply",)):
        self.health = {"antigravity_interface": True, "antigravity_operations": list(operations)}
        self.records: dict = {}
        self.receipts: dict = {}
        self.replies: dict = {}

    def call(self, backend, *, operation, **kw):
        assert backend == "antigravity"
        eid = kw.get("execution_id")
        if operation == "state":
            return self.records.get(eid)
        if operation == "receipt":
            return self.receipts.get((eid, kw["message_uuid"]))
        if operation == "turn_reply":
            return self.replies.get((eid, kw.get("message_uuid")))
        raise AssertionError(f"no {operation} read is expected here")

    def ends(self, eid, steps, *, input_id=AGY_INPUT, generation=3, cursor=71, last_words="…a streamed tail chunk",
             completed=True):
        self.records[eid] = {"execution_id": eid, "phase": "done", "owner": "owned", "generation": generation,
                             "last_input_uuid": input_id, "last_rpc_cursor": cursor, "last_words": last_words}
        self.receipts[(eid, input_id)] = {"message_uuid": input_id, "generation": generation, "responded": completed,
                                          "completed": completed, "response_at": T0 + 50}
        self.replies[(eid, input_id)] = {
            "execution_id": eid, "generation": generation, "message_uuid": input_id, "completed": completed,
            "text": "\n".join(t for s in steps for t in s) if completed else None,
            "steps": [{"step_index": 5 + i, "cursor": cursor - len(steps) + 1 + i, "texts": list(s)}
                      for i, s in enumerate(steps)] if completed else []}


@pytest.fixture()
def opencode(monkeypatch):
    server = OpenCodeServer()
    monkeypatch.setattr(oc_seat, "oc_get", server.get)
    monkeypatch.setattr(oc_seat, "oc_inbox", server.inbox)
    monkeypatch.setattr(oc_seat, "oc_messages", server.messages)
    monkeypatch.setattr(return_lanes, "TURN_END", None)          # the real seat_turn.turn_end and its adapters
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})   # plain lane 2
    return server


@pytest.fixture()
def claude(monkeypatch):
    host = ClaudeHost()
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)
    monkeypatch.setattr(return_lanes, "TURN_END", None)
    return host


@pytest.fixture()
def agy(monkeypatch):
    host = AgyHost()
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: host)
    monkeypatch.setattr(return_lanes, "TURN_END", None)
    return host


# ---------------------------------------------------------------- helpers over the real pass and route child

def start_rule(rule_id, socket, *, after="job:main", equals=DONE, command="seat.quick", argv=None):
    return {"id": rule_id, "after": after, "when": {"source": "native_last_line", "equals": equals},
            "action": {"kind": "start", "socket": socket,
                       "start": {"command": command, "argv": argv or ["--agent", "quick-opus55-max", "--socket",
                                                                      "$socket", "--program", "$program",
                                                                      "--no-wait"]}}}


def target(session, *, job="main", socket=S, input_id=None):
    t = {"job": job, "label": f"job:{job}", "kind": "seat", "socket": socket, "session": session, "max_s": 3000}
    if input_id:
        t["input_id"] = input_id
    return t


def arm(sb, operation, rules, *, targets=None, waits=None, program=P, now=T0):
    return sb.returns.arm(arm_request(program=program, operation=operation,
                                      input_sha256=hashlib.sha256(operation.encode()).hexdigest(),
                                      targets=targets or [target(WORKER)],
                                      then={"schema_version": 1, "waits": waits or [], "rules": rules}),
                          by=COND, now=now)


def returns(sb, store, spawns, session, *, subject=None, at, program=P):
    """One completion through the real pass, then every route child that pass claimed, in process. → (what the
    children said, every spawn since)."""
    before = len(spawns)
    base.ended(store, session, program=program, subject=subject, at=at)
    sb.step(at + 1)
    said = [route_child(store, return_actions._row(store, s["id"], by_id=True), now=at + 2)
            for s in list(spawns[before:]) if s["kind"] == "route_return"]
    return said, spawns[before:]


def of_kind(store, spawned, kind):
    return [return_actions._row(store, s["id"], by_id=True) for s in spawned if s["kind"] == kind]


def watch(store, wid):
    return watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (wid,))[0])


def receipt_output(session, socket):
    """The launcher's own stdout: some text, then its Contract C receipt line naming the started session."""
    buf = io.StringIO()
    oc_receipt.emit_receipt("ok", stream=buf, flush_stderr=False, session=session, socket=socket,
                            agent="quick-opus55-max")
    return "started\n" + buf.getvalue()


def start_once(store, child, session, socket, *, now):
    ran: list = []
    run_child(store, child, runner=lambda argv, env: ran.append((argv, env)) or (0, receipt_output(session, socket)),
              sessions_on=lambda s: [], now=now)
    return ran


def prepared(notes, *sockets):
    for socket in sockets:
        notes[socket] = "session_role: IMPLEMENTER\nThe prepared job, already written."


# ================================================================ W1 · a lane-1 rule acts only for its own target

def test_w1_two_ordered_start_rules_act_only_on_their_own_clean_matching_end(lanes_board, child_on_lanes_board,
                                                                              opencode):
    """[ap:IQMLLR] F1's probe: two ordered start rules on one job (GO → the adjudicator, AMEND → the repair) and a
    later rule that also matches GO. A crash whose last line says GO, and a reply no rule names, start nothing: the
    raw seat-end pass never fires a return_start, and lane 2 names why. A GO reply starts exactly the first matching
    rule's job, once, and the episode's ledger names the other match."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    ADJ, REP, LATE = "[ap:ADJ001]", "[ap:REP001]", "[ap:LATE01]"
    prepared(notes, ADJ, REP, LATE)
    rules = [start_rule("on GO the adjudicator", ADJ, equals="GO"),
             start_rule("on AMEND the repair", REP, equals="AMEND"),
             start_rule("GO, a later rule", LATE, equals="GO")]

    # a crash: the reply's last line is GO, but the turn ended on an error
    cids = arm(sb, "op-crash", rules)["commitments"]
    assert len(cids) == 3 and {commitments.get(store, c)["after"] for c in cids} == {WORKER}
    opencode.ends(WORKER, "GO", outcome="failed")
    base.ended(store, WORKER, subject="WORK01", at=T0 + 60)
    sb.step(T0 + 61)
    assert [s["kind"] for s in spawns] == ["route_return"]           # F1: the raw pass fires no return_start
    assert all(commitments.get(store, c)["state"] == "armed" for c in cids)
    route_child(store, return_actions._row(store, spawns[0]["id"], by_id=True), now=T0 + 62)
    assert [s["kind"] for s in spawns] == ["route_return"] and runs == []
    (to, text), = adapter.sent
    assert to == COND and "no rule matched" in text and "ended in attention" in text

    # a reply no rule names: lane 2 names the value read; the arrangement is joined, nothing starts
    adapter.sent.clear()
    assert arm(sb, "op-partial", rules, now=T0 + 100)["commitments"] == cids
    opencode.ends(WORKER, "PARTIAL: two of three pieces landed")
    _, new = returns(sb, store, spawns, WORKER, subject="WORK01", at=T0 + 160)
    assert [s["kind"] for s in new] == ["route_return"] and runs == []
    (to, text), = adapter.sent
    assert "no rule matched: native_last_line is 'PARTIAL: two of three pieces landed'" in text
    assert all(commitments.get(store, c)["state"] == "armed" for c in cids)

    # GO: the first matching rule's job alone, once; the ledger names the later match
    adapter.sent.clear()
    got = arm(sb, "op-go", rules, now=T0 + 200)
    opencode.ends(WORKER, "All three pieces landed.\nGO")
    _, new = returns(sb, store, spawns, WORKER, subject="WORK01", at=T0 + 260)
    child, = of_kind(store, new, "run_return_start")
    assert child["commitment"] == cids[0]
    assert watch(store, got["watches"][0])["episode"]["matched_ids"] == ["on GO the adjudicator", "GO, a later rule"]
    ran = start_once(store, child, "ses_adj", ADJ, now=T0 + 262)
    assert len(ran) == 1 and ran[0][0][:5] == ["quick", "--agent", "quick-opus55-max", "--socket", ADJ]
    sb.step(T0 + 263)                                                 # the settlement: its hand-off, once
    assert [commitments.get(store, c)["state"] for c in cids] == ["fired", "armed", "armed"]
    assert adapter.sent == []                                         # lane 1 woke nobody

    # the same worker ending again: nothing more starts (the watch is settled; no raw firing)
    before = len(spawns)
    base.ended(store, WORKER, subject="WORK01", at=T0 + 300)
    sb.step(T0 + 301)
    assert [s for s in spawns[before:] if s["kind"] == "run_return_start"] == []
    assert [commitments.get(store, c)["state"] for c in cids] == ["fired", "armed", "armed"]


def test_w1_a_fanout_return_fires_only_its_own_jobs_rules(lanes_board, child_on_lanes_board, opencode):
    """[ap:IQMLLR] F7(a)'s probe: a fan-out (a, b) with per-job rules. a's return never fires b's start nor the rule
    authored for b alone; b's own return fires its own, with its own ledger."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    NA, NB = "[ap:NEXTA1]", "[ap:NEXTB1]"
    prepared(notes, NA, NB)
    rules = [start_rule("a's next", NA, after="job:a", equals="DONE"),
             start_rule("b's next", NB, after="job:b", equals="DONE"),
             {"id": "only-for-b", "after": "job:b", "when": {"source": "native_last_line", "equals": "DONE"},
              "action": {"kind": "none"}}]
    got = arm(sb, "op-fan", rules, targets=[target("ses_a", job="a", socket="[ap:JOBA01]"),
                                            target("ses_b", job="b", socket="[ap:JOBB01]")])
    ca, cb = got["commitments"]
    assert (commitments.get(store, ca)["after"], commitments.get(store, cb)["after"]) == ("ses_a", "ses_b")
    wa, wb = got["watches"]

    opencode.ends("ses_a", "DONE")
    _, new = returns(sb, store, spawns, "ses_a", subject="JOBA01", at=T0 + 60)
    child, = of_kind(store, new, "run_return_start")
    assert child["commitment"] == ca and commitments.get(store, cb)["state"] == "armed"
    assert watch(store, wa)["episode"]["matched_ids"] == ["a's next"]
    assert not [d for d in digest.queued(store, P) if "only-for-b" in d["text"]]
    assert watch(store, wb)["state"] == "open" and not watch(store, wb).get("episode")

    opencode.ends("ses_b", "DONE")
    _, new = returns(sb, store, spawns, "ses_b", subject="JOBB01", at=T0 + 90)
    child, = of_kind(store, new, "run_return_start")
    assert child["commitment"] == cb
    assert watch(store, wb)["episode"]["matched_ids"] == ["b's next", "only-for-b"]
    assert adapter.sent == []


def test_w1_wait_and_rule_targets_fire_on_their_own_return(lanes_board, child_on_lanes_board, opencode):
    """[ap:IQMLLR] F7(b) and F5(b)'s probes: a ``then.waits`` entry is a watched target of its own — its rule fires on
    its own return, never on the job's — and a rule authored ``after: rule:ID`` is armed on the worker that start
    produced, on its native session, and fires on that worker's return."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    W_NEXT, R1, R2 = "[ap:WNEXT1]", "[ap:RULE01]", "[ap:RULE02]"
    prepared(notes, W_NEXT, R1, R2)

    # wait:KEY — the carried still-running target is watched, its start committed on its own session
    got = arm(sb, "op-wait", [start_rule("after the carried wait", W_NEXT, after="wait:prev", equals="DONE")],
              waits=[{"key": "prev", "target": {"kind": "seat", "session": "ses_prev"}}])
    cid, = got["commitments"]
    assert commitments.get(store, cid)["after"] == "ses_prev"
    carried, = [w for w in watches.live(store) if w.get("target") == "ses_prev"]
    assert list(carried["return_arms"]) == ["op-wait:wait:prev"]
    opencode.ends(WORKER, "DONE")                                     # the job's own return names no rule
    _, new = returns(sb, store, spawns, WORKER, subject="WORK01", at=T0 + 60)
    assert of_kind(store, new, "run_return_start") == [] and len(adapter.sent) == 1
    opencode.ends("ses_prev", "DONE")
    _, new = returns(sb, store, spawns, "ses_prev", at=T0 + 90)
    child, = of_kind(store, new, "run_return_start")
    assert child["commitment"] == cid

    # rule:ID — r2 waits for the worker r1 starts; it is armed there once that start is established
    got = arm(sb, "op-chain", [start_rule("r1", R1, equals="DONE"),
                               start_rule("r2", R2, after="rule:r1", equals="DONE")], now=T0 + 100)
    c1, = got["commitments"]                                          # r2 has no target before r1's worker exists
    opencode.ends(WORKER, "DONE")
    _, new = returns(sb, store, spawns, WORKER, subject="WORK01", at=T0 + 160)
    child, = of_kind(store, new, "run_return_start")
    assert child["commitment"] == c1
    start_once(store, child, "ses_r1", R1, now=T0 + 162)
    sb.step(T0 + 163)                                                 # r1's hand-off: its worker's watch and r2
    started, = [w for w in watches.live(store) if w.get("target") == "ses_r1"]
    assert started["return_target"]["session"] == "ses_r1" and "op-chain:rule:r1" in started["return_arms"]
    c2 = started["return_arms"]["op-chain:rule:r1"]["commitments"]["r2"]
    assert commitments.get(store, c2)["state"] == "armed" and commitments.get(store, c2)["after"] == "ses_r1"
    opencode.ends("ses_r1", "DONE")
    _, new = returns(sb, store, spawns, "ses_r1", subject="RULE01", at=T0 + 200)
    child, = of_kind(store, new, "run_return_start")
    assert child["commitment"] == c2


def test_w1_the_docs_prepass_example_arms_and_starts_on_the_prepass_id(lanes_board, child_on_lanes_board, claude,
                                                                       monkeypatch):
    """[ap:IQMLLR] F5(a)'s probe: the ``use-prepass-fork`` example of docs/conductor-return-loop.md, exactly as
    written, arms (``$event_session`` bound at arming to the pre-pass's established session) and, when the pre-pass's
    Claude reply ends with its completion line, starts the prepared fork with the pre-pass id as ``--base``."""
    from test_return_loop_contract_docs import LOOP, _example
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})
    then = _example(LOOP.read_text(encoding="utf-8"), "use-prepass-fork")["then"]
    rule, = then["rules"]
    socket = rule["action"]["socket"]
    prepared(notes, socket)
    got = sb.returns.arm(arm_request(operation="op-prepass", input_sha256="9" * 64,
                                     targets=[target(PREPASS, job="prepass", socket="[ap:PREPASS]")], then=then),
                         by=COND, now=T0)
    cid, = got["commitments"]
    command = commitments.get(store, cid)["command"]
    assert command[command.index("--base") + 1] == PREPASS and "--self" not in command

    claude.ends(PREPASS, "The pre-pass read every source.\ndone [ap:PREPASS]")
    _, new = returns(sb, store, spawns, PREPASS, subject="PREPASS", at=T0 + 60)
    child, = of_kind(store, new, "run_return_start")
    ran = start_once(store, child, "cc-c1000000-0000-4000-8000-0000000000c1", socket, now=T0 + 62)
    (argv, env_), = ran
    assert argv[0] == "fork" and argv[argv.index("--base") + 1] == PREPASS and env_ == {
        "OC_SB_COMMITMENT": commitments.get(store, cid)["label"]}
    assert adapter.sent == []


def test_w1_a_matched_start_settles_its_source_watch_and_releases_its_claim(lanes_board, child_on_lanes_board,
                                                                             opencode):
    """[ap:IQMLLR] F9(a)'s probe: after a matched start the returned worker's watch closes through the closure rule
    (``_finish_delivery``), its base's wait claim is released and the Conductor is no longer counted as waiting on
    it; the started worker's watch opens on its native session."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    # This fixture's scripted Meta is a readable indexed program, not a cold-source reader.
    from engine.meta import index
    index.ensure(store)
    with store.write("meta") as tx:
        index.put_program(tx, {"handle": P, "conductor": COND})
    NEXT = "[ap:NEXT01]"
    prepared(notes, NEXT)
    wid, = arm(sb, "op-settle", [start_rule("next", NEXT)])["watches"]
    assert f"watch:{wid}" in _warm_row(COND)["waits"]
    assert owned_watches(COND, store=store, meta=meta) == 1
    opencode.ends(WORKER, DONE)
    _, new = returns(sb, store, spawns, WORKER, subject="WORK01", at=T0 + 60)
    child, = of_kind(store, new, "run_return_start")
    settled = watch(store, wid)
    assert settled["state"] == "closed" and settled["episode"]["state"] == "fired" \
        and settled["episode"]["handled_at"] == T0 + 62
    assert f"watch:{wid}" not in _warm_row(COND).get("waits", {})
    assert owned_watches(COND, store=store, meta=meta) == 0
    start_once(store, child, "ses_next", NEXT, now=T0 + 63)
    sb.step(T0 + 64)
    successor, = [w for w in watches.live(store) if w.get("rule") == return_lanes.RETURN_WATCH_RULE]
    assert successor["target"] == "ses_next" and successor["return_target"]["socket"] == NEXT


# ================================================================ W2 · off and mirror hold on the return path

def test_w2_off_holds_on_the_return_path_and_on_again_replays_nothing(lanes_board, child_on_lanes_board, opencode):
    """[ap:IQMLLR] F2's probe: an adopted program switched off after arming. Its workers' ends start no PAGE and no
    commitment and wake nobody; each return's factual line is queued for the Conductor's next message; the rows still
    armed stay armed. Switched on again, nothing replays; a matched start suspended while off fires once on
    ``confirm``, under the engine's own semantics; the queued lines ride the next delivery."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    NEXT, LATER = "[ap:NEXT02]", "[ap:LATER1]"
    prepared(notes, NEXT, LATER)
    page_rule = {"id": "page it", "after": "job:main", "when": {"source": "native_last_line", "equals": DONE},
                 "action": {"kind": "page", "page": "[ap:NPAGE1]"}}
    c_start, = arm(sb, "op-off-start", [start_rule("start it", NEXT)],
                   targets=[target("ses_one", socket="[ap:ONE001]")])["commitments"]
    arm(sb, "op-off-page", [page_rule], targets=[target("ses_two", socket="[ap:TWO001]")])
    arm(sb, "op-off-lane2", [], targets=[target("ses_three", socket="[ap:THREE1]")])
    still = arm(sb, "op-off-still", [start_rule("still armed", LATER)],
                targets=[target("ses_four", socket="[ap:FOUR01]")])
    sb.off(by="dan", why="maintenance", program=P, now=T0 + 10)

    for n, session in enumerate(("ses_one", "ses_two", "ses_three")):
        opencode.ends(session, DONE)
        returns(sb, store, spawns, session, at=T0 + 60 + 10 * n)
    assert adapter.sent == []                                          # no Door send while off
    assert not [s for s in spawns if s["kind"] in ("run_page", "run_return_start")]
    assert commitments.get(store, c_start)["state"] == "suspended"
    lines = [d["text"] for d in digest.queued(store, P)]
    assert len([t for t in lines if "The Switchboard is off" in t]) == 2   # the PAGE's and the no-rule return's
    assert any("start it" in t or commitments.get(store, c_start)["label"] in t for t in lines)
    assert [w["state"] for w in watches.live(store) if w["id"] in still["watches"]] == ["open"]
    assert commitments.get(store, still["commitments"][0])["state"] == "armed"
    would = {r["kind"] for r in store.read("SELECT kind FROM sb_actions WHERE would=1")}
    assert {"run_page", "wake"} <= would

    # on again: nothing replays — no child, no send, no second line
    sb.on(by="dan", why="back", program=P, now=T0 + 200)
    queued = len(digest.queued(store, P))
    sb.step(T0 + 201)
    sb.step(T0 + 211)
    assert adapter.sent == [] and not [s for s in spawns if s["kind"] in ("run_page", "run_return_start")]
    assert len(digest.queued(store, P)) == queued

    # confirm: the start matched while off fires once now, through its own checks
    sb.confirm(c_start, by=COND, now=T0 + 220)
    sb.step(T0 + 221)
    sb.step(T0 + 222)
    assert [r["commitment"] for r in of_kind(store, spawns, "run_return_start")] == [c_start]

    # the next return reaches the Conductor with the lines queued while off riding it
    opencode.ends("ses_four", "an outcome no rule names")
    returns(sb, store, spawns, "ses_four", at=T0 + 260)
    (to, text), = adapter.sent
    assert to == COND and "The Switchboard is off" in text


def test_w2_a_mirrored_return_watch_keeps_only_its_would_record(lanes_board, child_on_lanes_board, opencode):
    """[ap:IQMLLR] F2's second probe: a program not opted in (stage 1) arms a mirror-mode watch; its worker's end
    claims no episode and spawns no route child — one ``would`` record, no send, no line, the commitment armed."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    Q = "[ap:PROG02]"
    NEXT = "[ap:NEXT03]"
    prepared(notes, NEXT)
    got = arm(sb, "op-mirror", [start_rule("next", NEXT)], targets=[target("ses_mirror", socket="[ap:MIRR01]")],
              program=Q)
    w = watch(store, got["watches"][0])
    assert w["mode"] == "mirror"
    opencode.ends("ses_mirror", DONE)
    _, new = returns(sb, store, spawns, "ses_mirror", subject="MIRR01", at=T0 + 60, program=Q)
    assert new == []                                                   # no route child, no start child
    rows = store.read("SELECT * FROM sb_actions WHERE kind='route_return'")
    assert len(rows) == 1 and rows[0]["would"] == 1
    assert not (watch(store, w["id"]).get("episode") or {}).get("route_action")
    assert adapter.sent == [] and digest.queued(store, Q) == []
    assert commitments.get(store, got["commitments"][0])["state"] == "armed"


# ================================================================ W3 · the real final reply on every backend

def test_w3_opencode_native_last_line_is_the_reply_never_the_prompt(lanes_board, child_on_lanes_board, opencode):
    """[ap:IQMLLR] F3's OpenCode probe: the awaited prompt itself ends with the completion line; a reply that does not
    is no match (lane 2 names the reply's line), and a reply that does is the match."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    rule = {"id": "record it", "after": "job:main", "when": {"source": "native_last_line", "equals": DONE},
            "action": {"kind": "none"}}
    opencode.ends(WORKER, "Still building: two pieces left.")
    turn = oc_seat._turn_end(WORKER)
    assert return_lanes._final_messages(turn, WORKER) == ["Still building: two pieces left."]
    arm(sb, "op-oc-1", [rule])
    returns(sb, store, spawns, WORKER, subject="WORK01", at=T0 + 60)
    (_, text), = adapter.sent
    assert "no rule matched: native_last_line is 'Still building: two pieces left.'" in text

    opencode.ends(WORKER, f"All three pieces landed.\n{DONE}")
    got = arm(sb, "op-oc-2", [rule], now=T0 + 100)
    said, _ = returns(sb, store, spawns, WORKER, subject="WORK01", at=T0 + 160)
    assert "record it" in said[0] and len(adapter.sent) == 1
    snapshot = watch(store, got["watches"][0])["episode"]["snapshot"]
    assert snapshot["native"]["messages"] == [f"All three pieces landed.\n{DONE}"]
    assert snapshot["identity"] == {"kind": "seat", "backend": "opencode", "idle": f"idle-{WORKER}",
                                    "last_user": f"u-{WORKER}"}


def test_w3_claude_native_last_line_is_the_inputs_own_result(lanes_board, child_on_lanes_board, claude, monkeypatch):
    """[ap:IQMLLR] F3's Claude probe: the reply is the awaited input's own user-origin result (``result.result``),
    never a later background-task notification; a doorbell turn's reply is its wake result."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})
    worker = "cc-d1000000-0000-4000-8000-0000000000d1"
    claude.ends(worker, f"Built and tested.\n{DONE}", background="a background check is still running")
    turn = oc_claude._read_turn(worker, host=claude)
    assert return_lanes._final_messages(turn, worker) == [f"Built and tested.\n{DONE}"]
    got = arm(sb, "op-cc", [{"id": "record it", "after": "job:main",
                             "when": {"source": "native_last_line", "equals": DONE}, "action": {"kind": "none"}}],
              targets=[target(worker, input_id="in-1")])
    said, _ = returns(sb, store, spawns, worker, subject="WORK01", at=T0 + 60)
    assert "record it" in said[0] and adapter.sent == []
    snapshot = watch(store, got["watches"][0])["episode"]["snapshot"]
    assert snapshot["identity"] == {"kind": "seat", "backend": "claude", "input": "in-1", "cursor": 41}

    # a background-task wake-up turn (a doorbell turn, on no receipt): its own wake result is the reply
    record = {**claude.records[worker], "last_result_cursor": 77,
              "last_synthetic_result": {"cursor": 77, "subtype": "success", "is_error": False,
                                        "result": "Collected the returns.\nCONDUCTOR PAGE · [ap:DOORPG]"}}
    turn = oc_claude._read_turn(worker, record=record)
    assert return_lanes._final_messages(turn, worker)[-1].endswith("CONDUCTOR PAGE · [ap:DOORPG]")


def test_w3_antigravity_reply_witness_and_return_id(lanes_board, child_on_lanes_board, agy, monkeypatch):
    """[ap:IQMLLR] F3's Antigravity probe and the session-lifecycle program's ask: the reply is the host's committed
    ``turn_reply`` for the awaited input (never the record's streamed tail), and the route child establishes the
    awaited input, the completion witness and U1's return id from the input, generation and RPC cursor
    (``seat_return_evidence``'s Antigravity branch, U1's real owner)."""
    sb, store, meta, seats, adapter, notes, runs, spawns = lanes_board
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "off"})
    monkeypatch.setattr(conductor_bookkeeping, "seat_return_evidence", REAL_SEAT_RETURN_EVIDENCE)
    agy.ends(AGY, [["Reading the sources."], ["All pieces landed.", DONE]])
    got = arm(sb, "op-agy", [{"id": "record it", "after": "job:main",
                              "when": {"source": "native_last_line", "equals": DONE}, "action": {"kind": "none"}}],
              targets=[target(AGY, input_id=AGY_INPUT)])
    said, _ = returns(sb, store, spawns, AGY, subject="WORK01", at=T0 + 60)
    assert "record it" in said[0] and adapter.sent == []
    episode = watch(store, got["watches"][0])["episode"]
    snapshot = episode["snapshot"]
    assert snapshot["native"]["messages"][-1] == f"All pieces landed.\n{DONE}"
    assert snapshot["identity"] == {"kind": "seat", "backend": "antigravity", "input": AGY_INPUT, "generation": 3,
                                    "cursor": 71}
    claim = REAL_SEAT_RETURN_EVIDENCE(AGY, program=P)
    assert episode["return_id"] == claim["return_id"] and episode["owner_returned_at"] == claim["returned_at"]
    assert "return_id_why" not in episode

    # an input the host has not completed is no reply; a host with no reply owner falls back to the recorded words
    agy.ends(AGY, [["half"]], completed=False)
    turn = oc_agy._turn_end(AGY)
    assert return_lanes._final_messages(turn, AGY) == []
    agy.health["antigravity_operations"] = []
    assert return_lanes._final_messages(turn, AGY) == ["…a streamed tail chunk"]


# ---------------------------------------------------------------- W3's fork half: the fork's own last reply

@pytest.fixture()
def real_fork_observation(env, monkeypatch):
    """The fork lane's real observation: no FORK_WAIT seam, its bounded ``seat wait`` subprocess stubbed, the turn
    read through U2's reader; ``_find_page``'s search must never be needed."""
    F = env.F
    waited: list = []
    monkeypatch.setattr(F, "FORK_WAIT", None)
    monkeypatch.setattr(F, "subprocess", SimpleNamespace(run=lambda argv, **kw: waited.append(argv)))
    monkeypatch.setattr(F, "FIND_PAGE", lambda *a: pytest.fail("a completed fork needed _find_page"))
    monkeypatch.setattr(return_lanes, "TURN_END", None)
    return waited


def _fork_action(env):
    env.policy = {}                                                    # adopted, the dial absent: heavy
    said, rid = fork_tests.qualify(env, "ses_w1")
    assert "owned by action" in said
    row, = fork_tests.fork_rows(env)
    return row, rid


def test_w3_a_completed_claude_fork_reaches_its_page_without_find_page(env, real_fork_observation, monkeypatch):
    """[ap:JCT765] F1's Claude probe: the fork's own last reply (its input's ``result.result``) carries the CONDUCTOR
    PAGE line; the lane reaches phase ``page`` and carries the page out once."""
    host = ClaudeHost()
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)
    row, rid = _fork_action(env)
    fork_tests.run_child(env, row["id"])                               # launched; the host has no turn yet
    fork = env.native.launched[-1]["id"]
    env.notes["[ap:FPAGE1]"] = fork_tests.fork_page(row["id"], returns=[rid])
    host.ends(fork, "The leg is accepted.\n\nCONDUCTOR PAGE · [ap:FPAGE1]")
    fork_tests.run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "done" and env.ops == ["[ap:FPAGE1]"]
    assert done["evidence"]["attempts"][0]["outcome"] != "failed" and real_fork_observation


def test_w3_a_completed_opencode_fork_reaches_its_page_and_never_its_prompts_placeholder(env, real_fork_observation,
                                                                                         monkeypatch):
    """[ap:JCT765] F1's OpenCode probe: the fork's first message is the real return prompt, whose transport line
    reads ``CONDUCTOR PAGE · [ap:PAGE]``. The fork's reply carries its page: the lane reaches phase ``page`` from the
    reply. A reply without the line is a failed attempt — the prompt's placeholder is never taken as a page."""
    F = env.F
    server = OpenCodeServer()
    monkeypatch.setattr(oc_seat, "oc_get", server.get)
    monkeypatch.setattr(oc_seat, "oc_inbox", server.inbox)
    monkeypatch.setattr(oc_seat, "oc_messages", server.messages)

    def launch(action_id):                                             # the OpenCode door: an ses_ fork
        got = env.native.launch(action_id)
        sid = got["execution_id"].replace("cc-fork-", "ses_fork_")
        env.native.launched[-1]["id"] = sid
        return {**got, "execution_id": sid}
    monkeypatch.setattr(F, "LAUNCH", launch)

    def prompt(row, rid, sid):
        return conductor_fork_return.conductor_fork_return_prompt(
            sid=sid, base=fork_tests.BASE, n=3, program=fork_tests.P,
            record={"returns": [rid], "action": str(row["id"]), "attempt": 1, "packet": "the stored packet"},
            runtime="opencode")

    row, rid = _fork_action(env)
    fork_tests.run_child(env, row["id"])
    fork = env.native.launched[-1]["id"]
    assert "CONDUCTOR PAGE · [ap:PAGE]" in prompt(row, rid, fork)
    env.notes["[ap:FPAGE2]"] = fork_tests.fork_page(row["id"], returns=[rid])
    server.ends(fork, "The leg is accepted.\n\nCONDUCTOR PAGE · [ap:FPAGE2]", prompt=prompt(row, rid, fork))
    fork_tests.run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "done" and env.ops == ["[ap:FPAGE2]"]

    # a reply with no transport line: a failed attempt, never the prompt's [ap:PAGE]
    monkeypatch.setattr(F, "FIND_PAGE", lambda *a: None)
    lane = F.ForkLane(env.sb)
    seen = lane._observe(fork)
    assert F.PAGE_LINE.findall(seen["final"]) == ["[ap:FPAGE2]"]
    server.ends(fork, "I could not finish the page.", prompt=prompt(row, rid, fork))
    seen = lane._observe(fork)
    assert seen == {"phase": "ended", "final": "I could not finish the page."}
    assert F.PAGE_LINE.findall(seen["final"]) == []
