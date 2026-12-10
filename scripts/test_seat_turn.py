"""seat_turn.turn_end (R10 [ap:AFOLBN]): one answer to "how did this session's turn end?" for both backends, through
the two adapters, each backend faked at its edge (the OpenCode server's API, the Claude host's verbs); the callers
that used to answer it themselves, on the case each missed; the surface (one call, the readers private); and the
real keeper path (Meta.step, then Switchboard.step) through it. No live host, server or Workflowy is touched."""
import ast
import dataclasses
import io
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_ask
import oc_claude
import oc_claude_view
import oc_doorbells
import oc_seat
import seat_turn
from oc_client import OpenCodeError
from test_oc_seat_prepass import native, no_seal_reads  # noqa: F401 — the inert native OpenCode fixture, no seal reads

SCRIPTS = Path(__file__).resolve().parent
SES = "ses_dcf66a5a9ffeQSWKm9kCwfHjJm"
EID = "cc-c0dc0000-0000-4000-8000-000000000042"
INPUT_TOO_LARGE = {"type": "provider.invalid-request", "message": "gRPC error: [input_too_large] 501974 > 500000"}
PROMPT_TOO_LONG = {"subtype": "success", "is_error": True, "result": "Prompt is too long", "category": "context",
                   "handler": "continuation_needed", "terminal_error": True}
INTERRUPTED = {"subtype": "error_during_execution", "is_error": True, "terminal_reason": "aborted_streaming",
               "result": "", "category": "interrupted", "handler": "record_only", "terminal_error": True}
CLEAN = {"subtype": "success", "is_error": False, "result": "Leg 2 runs.", "terminal_error": False}


@pytest.fixture(autouse=True)
def no_live_host(tmp_path, monkeypatch):
    """A turn end given nothing connects: never to the live host."""
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(tmp_path / "no-host.sock"))


def run(fn, *args, **kw):
    out = io.StringIO()
    with redirect_stdout(out):
        result = fn(*args, **kw)
    return result, out.getvalue()


# ------------------------------------------------------------------------------- the OpenCode server, at its edge

def server(monkeypatch, messages, *, active=(), inbox=(), shells=(), fail=None, session=None, sid=SES):
    """Publish fixture card1 into Meta; native messages remain a separate terminal evidence read."""
    import time
    import oc_client
    from engine.meta import index
    from engine.meta.opencode import observe
    from engine.store import Store
    from test_turn_end_on_card import phase_card
    session = session or {"id": sid, "location": {"directory": "/work"}}
    phase = ("gone" if getattr(fail, "status", None) == 404 else "unknown") if fail else observe(
        session, active=sid in active, inbox=lambda: list(inbox), messages=lambda: list(messages),
        shells=lambda: [{"id": "sh_1"}] if shells else []).phase
    error = oc_seat._turn_error(messages) if phase == "done" else None
    card = phase_card("attention" if error else phase, "opencode", sid)
    if phase == "unknown":
        card["process"]["state"] = "unknown"
    if error:
        card["faults"] = [{"code": "terminal_error", "detail": error}]
    with Store.open() as store:
        index.ensure(store)
        with store.write("meta") as tx:
            index.put_sessions(tx, [{"id": sid, "backend": "opencode", "facts": {**session, "card1": card}}])
            index.set_cursor(tx, "opencode", 1, now=time.time())
    import oc_meta
    from engine.meta import Meta
    from engine.meta.feeds import MemoryOpenCode
    from engine.seats import Seats
    from fixtures.w1_fixtures import make_meta_store

    def _open_oc_meta(**_kw):
        oc_feed = MemoryOpenCode()
        if fail is not None:
            if getattr(fail, "status", None) != 404:
                def _boom(*_a, **_k):
                    raise fail
                oc_feed.session = _boom
                oc_feed.card = _boom
        else:
            oc_feed.write(dict(session))
            oc_feed.card = lambda _sid, **_k: dict(card)
        silent = ("opencode",) if (fail is not None and getattr(fail, "status", None) != 404) else ()
        rows = [] if getattr(fail, "status", None) == 404 else [
            {"id": sid, "backend": "opencode", "facts": {**session, "card1": card}}
        ]
        s = make_meta_store(sessions=rows, silent_feeds=silent, now=time.time())
        return Meta(s, Seats(s), feeds={"opencode": oc_feed}, clock=time.time)

    monkeypatch.setattr(oc_meta, "open_meta", _open_oc_meta)
    def get(path, timeout=60):
        if fail:
            raise fail
        if path == "/api/session/active":
            return {sid: {} for sid in active}
        if path.startswith("/api/session/"):
            return session
        if path == "/api/debug/location":
            return [{"directory": "/work"}]
        if path.startswith("/api/shell?"):
            return [{"id": "sh_1", "status": "running", "command": "bash oc.sh seat wait ses_W",
                     "metadata": {"sessionID": SES}}] if shells else []
        raise AssertionError(path)
    monkeypatch.setattr(oc_seat, "oc_get", get)
    monkeypatch.setattr(oc_seat, "oc_inbox", lambda sid: list(inbox))
    monkeypatch.setattr(oc_seat, "oc_messages", lambda sid: [dict(m) for m in messages])
    monkeypatch.setattr(oc_client, "oc_messages", lambda sid: [dict(m) for m in messages])


def turn(*, error=None, outcome=None, idle_error=None, assistant=True):
    """A session's messages at a turn end: an older clean turn, the newest input, its reply (with ``error``), the
    server's idle marker (``outcome``: failed on any error, else succeeded, unless given; ``idle_error`` its own)."""
    out = [{"id": "u1", "type": "user"}, {"id": "a1", "type": "assistant", "finish": "stop"},
           {"id": "i1", "type": "idle", "outcome": "succeeded"}, {"id": "u2", "type": "user"}]
    if assistant:
        out.append({"id": "a2", "type": "assistant", **({"finish": "error", "error": error} if error else {})})
    failed = error or idle_error
    out.append({"id": "i2", "type": "idle", "outcome": outcome or ("failed" if failed else "succeeded"),
                **({"error": idle_error} if idle_error else {})})
    return out


@pytest.mark.parametrize("kw, phase, live", [
    (dict(messages=turn(), active=[SES]), "running", True),
    # E7O4O0 §2.2/§2.5 (U05, Program Core's card writer): a pending input that no execution owns is waiting, and an
    # execution that left the active set with no closing idle marker is an episode whose close is unknown
    (dict(messages=turn(), inbox=[{"id": "q"}]), "waiting", True),
    (dict(messages=turn()[:-1]), "unknown", None),                            # newest message not the idle marker
    (dict(messages=turn(), shells=True), "waiting", True),                    # idle, its own background shell running
    (dict(messages=turn()), "done", False),
    (dict(messages=turn(), fail=OpenCodeError(404, "", "no such session")), "gone", False),
    (dict(messages=turn(), fail=ConnectionError("refused")), "unknown", None),
])
def test_opencode_phases_through_its_adapter(monkeypatch, kw, phase, live):
    server(monkeypatch, **kw)
    got = seat_turn.turn_end(SES)
    assert (got.phase, got.live, got.error) == (phase, live, None)
    assert not hasattr(got, "word")


@pytest.mark.parametrize("kw, category, text", [
    (dict(error=INPUT_TOO_LARGE), "failed", "provider.invalid-request: gRPC error: [input_too_large] 501974 > 500000"),
    (dict(idle_error={"message": "Prompt is too long"}, assistant=False), "failed", "error: Prompt is too long"),
    (dict(outcome="failed", assistant=False), "failed", "OpenCode reported that the turn failed"),
    (dict(error={"type": "aborted", "message": "stopped"}, outcome="interrupted"), "interrupted", "aborted: stopped"),
], ids=["on the assistant message (the live event)", "only on the idle marker", "only the marker's outcome failed",
        "interrupted by OpenCode"])
def test_an_opencode_turn_that_ended_on_an_error_is_attention(monkeypatch, kw, category, text):
    server(monkeypatch, turn(**kw))
    got = seat_turn.turn_end(SES)
    assert (got.phase, got.error) == ("attention", {"category": category, "text": text})
    import session_card
    assert got.reasons == tuple(session_card.phase_reasons(got.evidence["card"]))
    assert got.evidence["idle"]["id"] == "i2"


def test_an_interrupted_outcome_with_no_error_is_a_clean_end_and_supplied_card_is_reused(monkeypatch):
    server(monkeypatch, turn(outcome="interrupted"))
    assert seat_turn.turn_end(SES).phase == "done"                            # the error decides, never the outcome alone
    supplied = seat_turn.card(SES)
    assert seat_turn.turn_end(SES, record=supplied).phase == "done"


# ------------------------------------------------------------------------------- the Claude host, at its edge

class Host:
    """The host's verbs: ``state`` (or an exception), ``receipt`` by input (a dict, None, or an exception),
    ``recoveries``; every call recorded."""

    def __init__(self, record=None, receipts=None, recoveries=(), state_error=None):
        self.record, self.receipts, self.recoveries, self.state_error = record, receipts or {}, list(recoveries), state_error
        self.calls = []
        self.version = 1

    def call(self, method, **params):
        self.calls.append(method)
        if method == "session":
            from test_oc_claude import fixture_claude_row
            if self.state_error and getattr(self.state_error, "code", None) != "execution_not_found":
                raise self.state_error
            row = self.record
            if self.state_error or row is None:
                return {"row": None, "store": "fixture", "version": self.version, "writer": {"tick_age_ms": 1}}
            receipt = self.receipts.get(row.get("last_input_uuid"))
            recovery = next((r for r in self.recoveries if r.get("recovery_id") == row.get("pending_recovery")), None)
            if params.get("fields") == "card":
                raw = None if isinstance(receipt, Exception) else receipt
                row = fixture_claude_row(row, receipt=raw, recovery=recovery, version=self.version)
            elif isinstance(receipt, Exception):
                raise receipt
            return {"row": row, "store": "fixture", "version": self.version, "writer": {"tick_age_ms": 1},
                    "last_receipt": receipt, "recovery": recovery}
        if method == "changes":
            self.version += 1
            answer = self.call("session", id=params["ids"][0], fields="card")
            return {**answer, "rows": [answer["row"]] if answer["row"] else [], "has_more": False}
        if method == "state":
            if self.state_error:
                raise self.state_error
            return dict(self.record)
        if method == "receipt":
            found = self.receipts.get(params["message_uuid"])
            if isinstance(found, Exception):
                raise found
            return found
        if method == "recoveries":
            return self.recoveries
        raise AssertionError(method)


def record(**kw):
    return {"execution_id": EID, "owner": "host", "state": "ready", "generation": 3, "last_input_uuid": "u2",
            "native_session_state": "idle", "native_state_required": True, **kw}


def receipt(*results, mid="u2", **kw):
    return {"message_uuid": mid, "completed": True, "status": "completed", "results": [dict(r) for r in results], **kw}


@pytest.mark.parametrize("host, phase, live", [
    (Host(record(state="initializing")), "starting", True),
    (Host(record(native_session_state="running", pending_message_uuids=["u2"])), "running", True),
    (Host(record(background_tasks={"b1": {}})), "waiting", True),
    (Host(record(native_wake_pending=True, native_session_state="idle")), "waiting", True),
    (Host(record(pending_recovery="r1"), recoveries=[{"recovery_id": "r1", "status": "scheduled", "reason": "crash"}]),
     "recovering", True),
    (Host(record(), {"u2": receipt(CLEAN)}), "done", False),
    (Host(record(pending_escalations=["i1"]), {"u2": receipt(CLEAN)}), "attention", False),
    (Host(record(archived={"at": 1}), {"u2": receipt(CLEAN)}), "gone", False),
    (Host(state_error=oc_claude.SeatError("unknown exact execution ID", code="execution_not_found")), "gone", False),
    (Host(state_error=ConnectionError("no host")), "unknown", None),
    (Host(record(owner="unknown", state="ownership_unknown")), "unknown", None),
], ids=["starting", "running", "waiting", "wake_pending", "recovering", "done", "attention", "archived", "unknown id",
        "unreachable", "ownership unknown"])
def test_claude_phases_through_its_adapter(host, phase, live):
    got = seat_turn.turn_end(EID, host=host)
    assert (got.phase, got.live, got.error) == (phase, live, None)
    assert not hasattr(got, "word")


@pytest.mark.parametrize("host, category, reasons", [
    (Host(record(), {"u2": receipt(PROMPT_TOO_LONG)}), "context",
     ["its turn ended on an error (context): Prompt is too long"]),
    (Host(record(last_result_cursor="h:90", last_synthetic_result={**PROMPT_TOO_LONG, "cursor": "h:90"}),
          {"u2": receipt(CLEAN)}), "context", ["its turn ended on an error (context): Prompt is too long"]),
    (Host(record(pending_escalations=["i1"]), {"u2": receipt(PROMPT_TOO_LONG)}), "context",
     ["1 pending escalation(s) awaiting a disposition (a follow-up is still accepted and records them on its receipt)",
      "its turn ended on an error (context): Prompt is too long"]),
    (Host(record(), {"u2": receipt(INTERRUPTED)}), "interrupted",
     ["its turn ended on an error (interrupted · aborted_streaming)"]),
], ids=["on the receipt", "on a wake-up turn", "with a host escalation", "an authorized interrupt"])
def test_a_claude_turn_that_ended_on_an_error_is_attention(host, category, reasons):
    import session_card
    got = seat_turn.turn_end(EID, host=host)
    assert (got.phase, got.error["category"]) == ("attention", category)
    assert got.reasons == tuple(session_card.phase_reasons(got.evidence["card"]))


def test_an_unreadable_receipt_keeps_card_phase_and_no_receipt_lets_the_card_decide():
    unreadable = Host(record(), {"u2": ConnectionError("the host is restarting")})
    got = seat_turn.turn_end(EID, host=unreadable)
    # P3 section 4.1 and Conductor -003: phase stays on the card; collection failure is separate.
    assert (got.phase, got.error) == ("done", None)
    assert "unavailable" in got.evidence
    assert seat_turn.turn_end(EID, host=Host(record(), {"u2": None})).phase == "done"


def test_what_a_caller_holds_is_not_read_again():
    from test_turn_end_on_card import phase_card
    quiet = Host(record())
    seen_fields = []
    real_call = quiet.call
    def spy(method, **params):
        seen_fields.append((method, params.get("fields")))
        return real_call(method, **params)
    quiet.call = spy
    held = seat_turn.turn_end(EID, record=phase_card("waiting", "claude", EID))         # a held card/1: card not reread
    asked = seat_turn.turn_end(EID, record=phase_card("done", "claude", EID), host=quiet)
    assert (held.phase, asked.phase, seen_fields) == ("waiting", "done", [("session", "record")])
    question = receipt(PROMPT_TOO_LONG, mid="q1")                                        # an input's own turn
    got = seat_turn.turn_end(EID, receipt=question)
    assert (got.phase, got.error["category"]) == ("attention", "context")
    assert seat_turn.turn_end(EID, receipt=receipt(CLEAN, mid="q1")).phase == "done"
    assert seat_turn.turn_end(EID, receipt={"message_uuid": "q1", "status": "accepted", "results": []}).phase == "running"
    assert seat_turn.turn_end(EID, receipt={"message_uuid": "q1", "status": "withheld", "results": []}).phase == "attention"


def test_the_shape_is_one_frozen_answer():
    got = seat_turn.TurnEnd("waiting", None, ("x",), owner="owned", delivery_attention=True)
    with pytest.raises(dataclasses.FrozenInstanceError):
        got.phase = "done"
    assert not hasattr(got, "word")
    assert (got.live, got.owner, got.resumable, got.delivery_attention) == (True, "owned", False, True)
    assert seat_turn.TurnEnd("done").live is False and seat_turn.TurnEnd("unknown").live is None
    assert set(seat_turn.PHASES) == {"starting", "running", "waiting", "recovering", "done", "attention", "gone",
                                     "unknown"}


# ------------------------------------------------------------------------------- the callers, on the case each missed

def test_oc_seat_wait_reads_an_error_turn_as_attention_and_names_it(monkeypatch):
    messages = turn(error=INPUT_TOO_LARGE)
    server(monkeypatch, messages)
    monkeypatch.setattr(oc_seat.time, "sleep", lambda s: None)
    monkeypatch.setattr(oc_seat, "proxy_retry_state", lambda sid: None)
    monkeypatch.setattr(oc_seat, "oc_request", lambda method, path, *a: (200, {"id": SES, "metadata": {"kind": "seat"},
                                                                               "time": {"created": 0}}))
    monkeypatch.setattr(oc_seat, "split_session_turns", lambda s, msgs: ([], []))
    code, out = run(oc_seat.do_wait, SES, 5)
    assert code == 4 and f"❌ {SES} idle on provider.invalid-request: gRPC error" in out and f"⚠️  {SES} idle" in out


def test_oc_seat_info_and_the_fork_base_read_the_idle_markers_own_error(native, monkeypatch):
    from test_oc_seat_prepass import BASE, fork_args
    native.messages[BASE][-1] = {"type": "idle", "outcome": "failed", "error": {"message": "Prompt is too long"}}
    server(monkeypatch, native.messages[BASE], session=native.sessions[BASE], sid=BASE)
    _, out = run(oc_seat.cmd_info, SimpleNamespace(sid=BASE, tail=100))
    assert "❌ last turn ended on error: Prompt is too long" in out
    with pytest.raises(SystemExit, match="is attention, not completed"):
        run(oc_seat.cmd_fork, fork_args())                                   # was forked: the error went unread


def test_oc_claude_wait_and_status_read_an_unescalated_error_as_attention(tmp_path):
    from test_oc_claude import Clock, FakeHost, done_receipt, eid_of, live, nosleep
    host = FakeHost(tmp_path, live())
    eid = eid_of()
    done_receipt(host, eid, text="Prompt is too long", is_error=True, terminal_error=True, category="context",
                 handler="continuation_needed")
    lines = []
    assert oc_claude.wait(eid, host=host, out=lines.append, sleep=nosleep, clock=Clock()) == 4   # was 0, "done"
    assert "NEEDS ATTENTION" in lines[0] and "Prompt is too long" in "\n".join(lines)
    s = oc_claude.status(eid, host=host)
    assert s["phase"] == "attention" and s["last_result"]["result"] == "Prompt is too long"
    def restarting(**p):    # the host answers its record, never the receipt: how the turn ended is unknown
        raise oc_claude.SeatError("❌ Claude host receipt: restarting", 5)
    done_receipt(host, eid, text="A clean completed reply.")
    host.m_receipt = restarting
    assert seat_turn.turn_end(eid, host=host).phase == "done"
    lines = []
    assert oc_claude.wait(eid, host=host, out=lines.append, max_s=3, sleep=nosleep, clock=Clock()) == 5   # collection UNKNOWN
    assert "reply was not collected" in lines[-1]


def test_oc_ask_reads_the_questions_own_turn_through_the_one_call():
    host = SimpleNamespace(call=lambda method, **p: receipt(PROMPT_TOO_LONG, mid="m1"))
    got = oc_ask.wait_claude(host, EID, "m1", deadline=0.0, clock=lambda: 0.0, sleep=lambda s: None,
                             read_messages=lambda: [])
    assert got == ("attention", "its turn ended on an error (context): Prompt is too long")


def test_the_doorbells_and_the_view_read_a_held_record_as_before(tmp_path, monkeypatch):
    from test_oc_claude import FakeHost
    from test_oc_doorbells import FORK, M, scopes
    from test_oc_doorbells import record as bell_record
    r = bell_record(FORK, "worker", forked_from=M, labels={"kind": "fork"}, background_tasks={"b1": {}})
    rows = [record(execution_id=EID, background_tasks={"b1": {}}), record(execution_id=EID[:-1] + "3", archived={"at": 1}),
            record(execution_id=EID[:-1] + "4", pending_escalations=["i1"])]
    reader = FakeHost(tmp_path, r, *rows)
    monkeypatch.setattr(seat_turn, "_host_client", lambda: reader)
    import oc_meta
    from engine.meta import Meta
    from engine.seats import Seats
    from fixtures.w1_fixtures import T0, make_card1, make_meta_store

    def open_meta(**kwargs):
        store = make_meta_store(sessions=[make_card1(FORK, phase="waiting")])
        return Meta(store, Seats(store), feeds={}, clock=lambda: T0)

    monkeypatch.setattr(oc_meta, "open_meta", open_meta)
    ss = oc_doorbells.sessions_from([r], [])
    found = oc_doorbells.started_sessions(ss, [M], set(), {FORK}, set())
    assert "· waiting" in oc_doorbells.render([M], scopes(bell_record()), [], found, ss, [], 165)   # P22: waiting preserved
    listed = oc_claude_view.inventory(SimpleNamespace(call=lambda method, **p: rows))
    notes = {s["id"]: oc_claude_view.phase_note(s) for s in listed["sessions"]}
    assert listed["status"] == {EID: "bg-wait"} and notes[EID[:-1] + "3"] == ""              # gone is quiet
    assert notes[EID[:-1] + "4"].startswith("⚠ needs attention")


# ------------------------------------------------------------------------------- the surface: one call, readers private

READERS = {"_seat_phase", "_seat_phase_typed", "_last_result", "_wake_result", "_turn_error", "_read_turn", "_turn_end",
           "_input_turn", "_last_api_error", "_error_words"}
ADAPTERS = {"oc_seat.py", "oc_claude.py", "seat_turn.py"}
NAMED = {("claude_catalog_compare.py", "_seat_phase_typed")}   # the Catalog's fault column against its one rule (reason there)


def test_one_public_call_and_the_readers_private_to_their_adapter():
    for gone in ("seat_phase", "_seat_phase", "last_result", "wake_result", "turn_error"):
        assert not hasattr(oc_claude, gone), gone
    assert not hasattr(oc_seat, "last_api_error")
    assert not hasattr(oc_seat, "wait_phase") and callable(oc_seat.outcome_of)
    found = []
    for path in sorted(SCRIPTS.rglob("*.py")):
        if path.name in ADAPTERS or path.name.startswith("test_") or "claude_headless" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            name = (node.attr if isinstance(node, ast.Attribute) else node.name if isinstance(node, ast.alias)
                    else None)
            if name in READERS and (path.name, name) not in NAMED:
                found.append(f"{path.relative_to(SCRIPTS)}:{node.lineno} {name}")
    assert found == []


# ------------------------------------------------------------------------------- the real path, through the one call

def test_the_live_event_rings_through_a_real_keeper_and_the_one_call(monkeypatch):
    """[ap:RVDI86]: Meta.step and Switchboard.step with the fix's live event ([ap:FEJ9TL]-004, input_too_large) give
    the fix's ring (seat.failed, the batch, nobody waiting). P3 E2.1: the turn end comes from the session's card/1 (the
    one call is now phase(card) through rules' table), so Meta never calls seat_turn.turn_end."""
    import test_engine_keeper as K
    from engine.meta.feeds import ServerOpenCode
    from test_oc_claude import fixture_claude_row
    from test_turn_end_on_card import phase_card
    asked = []
    real = seat_turn.turn_end
    monkeypatch.setattr(seat_turn, "turn_end", lambda sid, **kw: asked.append(sid) or real(sid, **kw))
    # Pre-E2.1 branch shim: while Meta still calls feeds.*.phase, supply the stored card1 seams without editing E2.1 files.
    if hasattr(ServerOpenCode, "phase"):
        real_scripted = K.scripted_host
        def card_scripted(rec, receipts=None):
            sh = real_scripted(rec, receipts)
            orig = sh.host._call
            def call(verb, **kw):
                if verb == "session":
                    full = {**rec, "execution_id": rec.get("execution_id") or kw["id"]}
                    mid = full.get("last_input_uuid")
                    rcpt = (receipts or {}).get(mid)
                    row = fixture_claude_row(full, receipt=rcpt, version=1) if kw.get("fields") == "card" else full
                    return {"row": row, "store": "fixture", "version": 1, "writer": {"tick_age_ms": 1},
                            "last_receipt": rcpt, "recovery": None}
                return orig(verb, **kw)
            sh.host._call = call
            return sh
        monkeypatch.setattr(K, "scripted_host", card_scripted)
    for target, ends in ((K.OC, K.transcript(K.T0, K.INPUT_TOO_LARGE)),
                         (K.COND, {"record": K.ENDED_ON_U2, "card": {"phase": "failed", "error": "Prompt is too long"}})):
        asked.clear()
        if hasattr(ServerOpenCode, "phase") and target == K.OC:
            err = oc_seat._turn_error(ends)
            oc_card = phase_card("attention" if err else "done", "opencode", K.OC)
            if err:
                oc_card["faults"] = [{"code": "terminal_error", "detail": err}]
            monkeypatch.setattr(ServerOpenCode, "card", lambda self, sid, _c=oc_card: _c, raising=False)
            seat_turn._fresh_cards.clear()
        s, rings = K.a_conductor_after_a_peers_message(monkeypatch, K.T0, target=target, ends=ends)
        ended, verdicts = K.told(s)
        assert [p for p, _ in ended] == ["failed"] and verdicts == [("seat.failed", "peer", "batch")]
        assert [(r["kind"], r["event"], r["class"]) for r in rings] == [("failed", "seat.failed", "batch")]
        assert asked == []                                    # P3 E2.1: no turn end read of Meta's own


# ------------------------------------------------------------------------------- P22: read_state, seat state CLI, single-read info, fail-closed shells

def test_p22_seat_state_cli_handle_resolution_and_json_contract(monkeypatch, capsys):
    import json
    import oc_agy
    import oc_backend
    import oc_common

    # Exact missing ses_ -> gone (exit 0) WITHOUT calling oc_sessions() full-list endpoint
    monkeypatch.setattr(oc_common, "oc_sessions", lambda: pytest.fail("seat state must never list all OpenCode sessions"))
    monkeypatch.setattr(oc_seat, "oc_sessions", lambda: pytest.fail("seat state must never list all OpenCode sessions"))
    server(monkeypatch, [], fail=OpenCodeError(404, "SessionNotFoundError", "gone"))
    assert oc_seat.main(["state", SES, "--json"]) == 0
    lines = [l for l in capsys.readouterr().out.splitlines() if l.strip()]
    assert len(lines) == 1                                    # single seat-state/1 JSON line; ZERO Contract C receipt
    data = json.loads(lines[0])
    assert set(data) == {"schema", "session", "backend", "phase", "live", "owner", "resumable", "delivery_attention",
                         "error", "reasons"}
    assert (data["schema"], data["session"], data["backend"], data["phase"], data["live"], data["error"]) == (
        "seat-state/1", SES, "opencode", "gone", False, None)

    # Unreachable OpenCode -> unknown (exit 5)
    server(monkeypatch, [], fail=ConnectionError("refused"))
    assert oc_seat.main(["state", SES, "--json"]) == 5
    data_unk = json.loads(capsys.readouterr().out.strip())
    assert (data_unk["phase"], data_unk["live"]) == ("unknown", None)

    # Malformed handles -> HandleError exit 1 with unified {"category", "text"} error
    for bad, want_backend in (("agy-short", "antigravity"), ("cc-1234", "claude"), ("   ", "opencode")):
        assert oc_seat.main(["state", bad, "--json"]) == 1
        err_doc = json.loads(capsys.readouterr().out.strip())
        assert err_doc["schema"] == "seat-state/1" and err_doc["backend"] == want_backend
        assert err_doc["error"]["category"] == "invalid_handle" and err_doc["error"]["text"]

    # Ambiguous cc- and agy- prefixes -> exit 1 with {"category": "ambiguous_handle", "text": ...}
    cc_a, cc_b = "cc-11111111-1111-4111-8111-111111111111", "cc-11111111-2222-4222-8222-222222222222"
    cc_rows = [{"execution_id": cc_a, "native_uuid": cc_a[3:]},
               {"execution_id": cc_b, "native_uuid": cc_b[3:]}]
    monkeypatch.setattr(oc_backend, "connect", lambda **kw: SimpleNamespace(
        health={}, call=lambda m, **p: cc_rows))
    assert oc_seat.main(["state", "cc-11111111", "--json"]) == 1
    amb_cc = json.loads(capsys.readouterr().out.strip())
    assert amb_cc["error"]["category"] == "ambiguous_handle" and cc_a in amb_cc["error"]["text"]

    agy_a, agy_b = "agy-22222222-1111-4111-8111-111111111111", "agy-22222222-2222-4222-8222-222222222222"
    def ambiguous_agy(method, **params):
        assert method == "antigravity" and params == {"operation": "resolve", "prefix": "22222222"}
        raise oc_backend.SeatError(f"The prefix is ambiguous: {agy_a}, {agy_b}", code="prefix_ambiguous")

    monkeypatch.setattr(oc_agy, "connect", lambda **kw: SimpleNamespace(
        call=ambiguous_agy))
    assert oc_seat.main(["state", "agy-22222222", "--json"]) == 1
    amb_agy = json.loads(capsys.readouterr().out.strip())
    assert amb_agy["error"]["category"] == "ambiguous_handle" and agy_a in amb_agy["error"]["text"]

    def missing_agy(method, **params):
        assert method == "antigravity" and params == {"operation": "resolve", "prefix": "33333333"}
        raise oc_backend.SeatError("No execution matches this prefix", code="prefix_not_found")

    monkeypatch.setattr(oc_agy, "connect", lambda **kw: SimpleNamespace(call=missing_agy))
    assert oc_seat.main(["state", "agy-33333333", "--json"]) == 0
    missing_prefix = json.loads(capsys.readouterr().out.strip())
    assert missing_prefix["phase"] == "gone" and missing_prefix["error"] is None


def test_p22_opencode_fail_closed_shells_0msg_grace_archived_and_do_wait_honesty(monkeypatch):
    import time

    # own_shells exception -> fail-closed unknown (NEVER done), exit 5 on seat state
    server(monkeypatch, turn(), fail=ConnectionError("shell registry unavailable"))
    got = seat_turn.turn_end(SES)
    assert got.phase == "unknown"

    # Archived session -> a fact beside its phase, never gone (E7O4O0 §2.3 item 10, U05): settled here, so done
    server(monkeypatch, turn(), session={"id": SES, "time": {"created": 1000, "archived": 2000}})
    got = seat_turn.turn_end(SES)
    assert got.phase == "done" and got.evidence["session"]["time"]["archived"] == 2000

    # 0-message never-ignited: within UNSENT_GRACE -> starting; past UNSENT_GRACE -> attention
    now_ms = int(time.time() * 1000)
    server(monkeypatch, [], session={"id": SES, "time": {"created": now_ms - 5000}})
    assert seat_turn.turn_end(SES).phase == "starting"
    server(monkeypatch, [], session={"id": SES, "time": {
        "created": now_ms - int((oc_seat.UNSENT_GRACE + 30) * 1000)}})
    stale = seat_turn.turn_end(SES)
    assert stale.phase == "attention"

    # do_wait timeout on waiting prints "still waiting" honestly (not "still running")
    monkeypatch.setattr(oc_seat.time, "sleep", lambda s: None)
    monkeypatch.setattr(oc_seat, "proxy_retry_state", lambda sid: None)
    server(monkeypatch, turn(), shells=True)
    code, out = run(oc_seat.do_wait, SES, 0)
    assert code == 2 and f"still waiting" in out and "still running" not in out


def test_p22_cmd_info_single_read_on_claude_and_opencode_running_evidence(monkeypatch, capsys):
    # Claude cmd_info calls the central verdict exactly once.
    calls = []
    real_read = seat_turn.turn_end
    fake_host = Host(record(native_wake_pending=True, native_session_state="idle"), {"u2": receipt(CLEAN)})
    import oc_meta
    from engine.meta import Meta
    from engine.meta.feeds import MemoryClaude
    from engine.seats import Seats
    from fixtures.w1_fixtures import T0, make_card1, make_meta_store

    def _open_claude_meta(**_kw):
        c1 = make_card1(EID, phase="waiting", updated_at=T0)
        cc_feed = MemoryClaude()
        cc_feed.put({**record(native_wake_pending=True, native_session_state="idle"), "id": EID, "card1": c1})
        cc_feed.records[EID] = {"phase": "waiting"}
        s = make_meta_store(sessions=[{"id": EID, "backend": "claude", "facts": {"card1": c1}}], now=T0)
        return Meta(s, Seats(s), feeds={"claude": cc_feed}, clock=lambda: T0)

    monkeypatch.setattr(oc_meta, "open_meta", _open_claude_meta)
    monkeypatch.setattr(oc_claude, "connect", lambda **kw: fake_host)
    monkeypatch.setattr(seat_turn, "_host_client", lambda: fake_host)
    monkeypatch.setattr(oc_claude, "_quota", lambda *a, **kw: "🔋 Max quota: unknown")
    monkeypatch.setattr(oc_claude, "context_report", lambda *a, **kw: {"ok": False, "reason": "fixture"})
    monkeypatch.setattr(seat_turn, "turn_end", lambda eid, **kw: calls.append(eid) or real_read(eid, **{**kw, "host": fake_host}))
    assert oc_seat.main(["info", EID]) == 0
    out = capsys.readouterr().out
    assert calls == [EID]
    assert out.splitlines()[0].startswith(f"⏳ {EID} · waiting · live · claude")

    # OpenCode running populates evidence['session'] without fetching messages in wait_phase
    server(monkeypatch, turn(), active=[SES])
    got = seat_turn.turn_end(SES)
    assert got.phase == "running" and got.evidence["session"]["id"] == SES and got.evidence["messages"] is None


# ---------------------------------------------------------------- the return lanes' one ended/live/unknown vocabulary

def test_ended_class_is_the_one_return_vocabulary_with_no_dead_failed_phase():
    assert [seat_turn.ended_class(phase) for phase in ("done", "attention", "gone")] == ["ended"] * 3
    assert [seat_turn.ended_class(phase) for phase in seat_turn.LIVE_PHASES] == ["live"] * len(seat_turn.LIVE_PHASES)
    assert seat_turn.ended_class("unknown") == "unknown"
    assert seat_turn.ended_class("failed") == "unknown"      # no separate failed phase exists to classify
    assert seat_turn.ended_class(None) is None


def test_return_phase_reads_the_session_card_assessment():
    import session_card
    from test_turn_end_on_card import phase_card
    for phase in ("done", "attention", "gone"):
        assert seat_turn.return_phase(session_card.assess(phase_card(phase))) == "ended"
    for phase in ("starting", "running", "waiting", "recovering"):
        assert seat_turn.return_phase(session_card.assess(phase_card(phase))) == "live"
    assert seat_turn.return_phase(session_card.assess(phase_card("unknown"))) == "unknown"
    assert seat_turn.return_phase(session_card.assess(None)) == "unknown"


def test_state_line_prints_settled_only_for_the_strict_settlement_verdict():
    from test_seat_turn_card import CC
    from test_turn_end_on_card import phase_card
    settled = seat_turn._card_turn(phase_card("done", "claude", CC))
    assert "· done · settled ·" in seat_turn.format_state_line(CC, "claude", settled)
    advisory = phase_card("done")
    advisory["work"]["advisories"] = ["background_level_unknown"]
    unset = seat_turn._card_turn(advisory)
    line = seat_turn.format_state_line(SES, "opencode", unset)
    assert "· done ·" in line and "settled" not in line          # not live is not an excuse to say settled
    waiting = seat_turn._card_turn(phase_card("waiting"))
    assert "· waiting · live ·" in seat_turn.format_state_line(SES, "opencode", waiting)
