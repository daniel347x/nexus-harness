"""oc_ask (`oc.sh ask`), offline: a scripted Claude host record and receipts, OpenCode's calls patched. Covers the
tool mode's ask ([ap:GMOCN3] §9, contract [ap:547BDB] §4): a busy target refused before anything is sent on each
backend, with its ready-to-run --when-idle 300 retry, its Conductor's relay and its history; background tasks
askable; --when-idle sending the moment the turn closes; the only-if-idle Send on a host advertising it and the
ordinary Send behind the client-side gate on an older one; OpenCode's delivery "queue" under its own msg_ id, a lost
reply read back by that id; opened_turn kept in the ledger; the window rule (a notification is a step, the window
anchored at the question's own msg_, ended by the idle marker or the next prompt); the labels; the answer checker's
gate and five-minute rhythm on a fake clock, its indices assembled verbatim, an unreadable reply waiting; the context
guard's warning and refusal; the fixed wording. And, as before: a not-yet that re-waits on the same receipt without
resending, a Manager refused on both backends, the large-answer spill, resolving a socket and a program root, and the
💬 Q&A: the `📨 sent` line, written as waiting at send and filled in by whoever collects the answer, its homes (asker's
socket, a fork's Result, the target's socket, Working notes, the asking Manager's session Dock) and a Manager's
pointer."""
import asyncio
import io
import json
import shlex
from types import SimpleNamespace

import pytest

import oc_ask
import oc_backend
import oc_claude
import oc_claude_view
import oc_seat
import oc_steer
from test_oc_copies import copies, EID, SID
from test_oc_history import archive_env, isolated_settings, oc_error

IDLE = {"execution_id": "cc-1", "role": "worker", "owner": "host", "state": "ready", "generation": 1,
        "native_session_state": "idle", "socket": "[ap:SOCK1]", "agent": "quick-haiku55-high"}
MID_TURN = {**IDLE, "native_session_state": "running", "primary_turn_open": True}


def done(text):
    return {"status": "completed", "acknowledged": True, "completed": True, "results": [{"result": text}],
            "original": oc_ask.compose("what is 17 times 23?")}


REAL_FREEZE_RECORD = oc_steer.freeze_record


@pytest.fixture(autouse=True)
def frozen_records(monkeypatch):
    """MasterSpec §7.2: a recorded Q&A is frozen once answered; these tests' daemon freezes without a word."""
    frozen = []

    async def freeze_record(handle, *, by=None):
        frozen.append((handle, by))
        return None
    monkeypatch.setattr(oc_steer, "freeze_record", freeze_record)
    return frozen


@pytest.fixture
def claude(monkeypatch, tmp_path):
    env = SimpleNamespace(record=dict(IDLE), receipts={}, sent=[], recorded=[], transcript=[], edits=[], stamps=[],
                          asker={"conversation": None, "backend": None, "manager": None, "numbers": [], "kind": "unknown"},
                          states=[], busy=[], kwargs=[], pointers=[],
                          context={"ok": False, "reason": "no completed model call yet in this generation"})

    def call(method, **p):
        if method == "state":   # env.states: the answers before env.record (a turn that closes while --when-idle looks)
            return env.states.pop(0) if env.states else env.record
        if method == "get_context_usage":
            return env.context
        return env.receipts.get(p["message_uuid"])
    host = SimpleNamespace(health={"implemented": ["steer"], "escalations_at_send": "recorded"}, call=call)
    env.host = host

    def follow_up(eid, text, **k):
        if env.busy:   # a turn that began between the gate's look and the send: refused, nothing delivered
            raise env.busy.pop(0)
        env.sent.append(("follow_up", text))
        env.kwargs.append(k)
        return {"message_uuid": "m1", "resumed": False}

    def claude_send(host, eid, verdict, record, text, **k):
        if env.busy:
            raise env.busy.pop(0)
        env.sent.append(("claude_send", text))
        env.kwargs.append(k)
        return {"message_uuid": "m1"}
    monkeypatch.setattr(oc_claude, "connect", lambda **k: host)
    monkeypatch.setattr(oc_backend, "resolve_claude_id", lambda h, host, **k: h)
    monkeypatch.setattr(oc_claude, "follow_up", follow_up)
    monkeypatch.setattr(oc_steer, "claude_send", claude_send)
    monkeypatch.setattr(oc_claude, "steer", lambda host, eid, gen, text, **k: env.sent.append(("steer", text))
                        or {"message_uuid": "m2"})
    monkeypatch.setattr(oc_ask, "SPILL_DIR", tmp_path / "spill")
    monkeypatch.setattr(oc_claude, "context_of", lambda eid, host: {"line": "context: 9,000 / 1,000,000 (1%) · measured: x"})
    monkeypatch.setattr(oc_claude_view, "messages", lambda eid: env.transcript)
    monkeypatch.setattr(oc_ask, "_primary_manager_stamp", lambda: "250")
    monkeypatch.setattr(oc_ask, "asker", lambda: dict(env.asker))   # never this test run's own session
    monkeypatch.setattr(oc_ask, "POLL", 0.0)

    async def record(*a, **k):
        env.recorded.append({**k, "parent": a[0]})
        return f'{{"success": true, "ap_id": "QA{len(env.recorded):04d}"}}'
    monkeypatch.setattr(oc_steer, "record_steer", record)
    monkeypatch.setattr(oc_ask, "edit_note", lambda handle, note: env.edits.append((handle, note)))
    monkeypatch.setattr(oc_ask, "append_line", lambda handle, line: env.pointers.append((handle, line)))
    def _offline_resolve(handle: str):
        from engine.seats import ResolveStatus, address as addr_mod
        h = (handle or "").strip().strip("`'\"")
        if h.startswith(("cc-", "agy-", "ses_")):
            return addr_mod.Resolved(h, "session", target=h, status=ResolveStatus.LIVE,
                                     session=h, canonical=f"session:{h}")
        return oc_ask._resolve_full_real(h)

    if not hasattr(oc_ask, "_resolve_full_real"):
        oc_ask._resolve_full_real = oc_ask._resolve_full
    monkeypatch.setattr(oc_ask, "_resolve_full", _offline_resolve)
    monkeypatch.setenv("OC_ASK_DIR", str(tmp_path / "asks"))   # the ledger: never the real one
    env.question = tmp_path / "q.md"
    env.question.write_text("what is 17 times 23?", encoding="utf-8")
    return env


def run(capsys, *argv):
    code = oc_ask.main([str(a) for a in argv])
    return code, capsys.readouterr().out


@pytest.mark.parametrize("backend", ["claude", "opencode"])
@pytest.mark.parametrize("role,expected", [("conductor", .70), ("primary", .65), ("worker", .65)])
def test_context_reading_uses_the_targets_role_on_both_backends(monkeypatch, backend, role, expected):
    import oc_seat
    session = {"metadata": {"kind": {"conductor": "conductor", "primary": "primary", "worker": "seat"}[role]}}
    if backend == "claude":
        report = {"ok": True, "occupancy_tokens": 660000, "window_tokens": 1000000,
                  "profile_role": role, "model": "claude-opus-5-5"}
        reading = oc_ask.context_reading(report=report)
    else:
        monkeypatch.setattr(oc_seat, "seat_context", lambda *a, **k: (660000, 1000000, .65))
        reading = oc_ask.context_reading(messages=[], model={"id": "claude-opus-5-5"}, session=session)
    assert reading["land_by"] == expected
    if role == "conductor":
        assert reading["handoff"] == .70
        oc_ask.context_guard("sid", reading)  # 66% is not past a Conductor's line
    else:
        assert reading["handoff"] == .60
        with pytest.raises(oc_ask.Refused):
            oc_ask.context_guard("sid", reading)


@pytest.mark.parametrize("target", [.40, .60, .75])
def test_question_guard_keeps_a_conductors_explicit_stamp(monkeypatch, target):
    import oc_seat
    report = {"ok": True, "occupancy_tokens": 650000, "window_tokens": 1000000,
              "role": "conductor", "model": "claude-opus-5-5",
              "target": {"fraction": target, "source": "launch context_target"}}
    native = oc_ask.context_reading(report=report)
    monkeypatch.setattr(oc_seat, "seat_context", lambda *a, **k: (650000, 1000000, .65))
    opened = oc_ask.context_reading(messages=[], model={"id": "claude-opus-5-5"},
                                  session={"metadata": {"kind": "conductor", "context_target": target}})
    for reading in (native, opened):
        assert reading["handoff"] == reading["land_by"] == target


def test_conductor_question_guard_keeps_groks_cut_window(monkeypatch):
    import oc_seat
    monkeypatch.setattr(oc_seat, "seat_context", lambda *a, **k: (400000, 500000, .90))
    reading = oc_ask.context_reading(messages=[], model={"id": "grok-4.7"},
                                   session={"metadata": {"kind": "conductor"}})
    assert reading == {"used": 400000, "window": 500000, "handoff": .90, "land_by": .90}


def opencode_queue(monkeypatch, claude, history, statuses=None, session=None):
    """An OpenCode target: `history(mid)` builds its history around the question's own msg_ id (the one ask chose);
    `statuses` are /api/session/active's answers in turn (then idle); every prompt is kept in claude.prompts."""
    claude.prompts, claude.mid = [], None
    looks = list(statuses or [])
    monkeypatch.setattr(oc_ask, "oc_session", lambda sid: session or {
        "id": sid, "agent": "quick-ds41go-flash", "title": "probe", "metadata": {"kind": "seat", "socket": "[ap:SOCK2]"}})
    monkeypatch.setattr(oc_ask, "oc_status", lambda: (True, looks.pop(0) if looks else {}))

    def prompt(sid, text, delivery, id=None, metadata=None):
        claude.prompts.append({"delivery": delivery, "id": id, "metadata": metadata, "text": text})
        claude.mid = id
        return 200, {"id": id}
    monkeypatch.setattr(oc_ask, "oc_prompt", prompt)
    monkeypatch.setattr(oc_ask, "confirm_prompt", lambda sid, mid: ("pending", "pending"))
    monkeypatch.setattr(oc_ask, "oc_recent_messages", lambda sid, n: list(reversed(history(claude.mid))))


def tool_part():
    return {"type": "tool", "name": "Bash", "state": {"status": "completed"}}


def test_a_large_answer_spills_to_a_file_and_prints_its_start(tmp_path, monkeypatch):
    monkeypatch.setattr(oc_ask, "SPILL_DIR", tmp_path)
    text, lines = "FIRST LINE\n" + "x" * 50_000, []
    path = oc_ask.print_answer(text, "cc-12345678-aaaa", out=lines.append)
    assert lines[0] == text[:oc_ask.SPILL_HEAD] and path in lines[1] and "characters in all" in lines[1]
    assert open(path, encoding="utf-8").read() == text + "\n"
    assert oc_ask.print_answer("short", "cc-1", out=lines.append) is None and lines[-1] == "short"


def test_resolves_a_socket_to_its_newest_session_and_a_program_root_to_its_conductor(monkeypatch):
    from engine.meta import Meta
    from engine.meta.feeds import (
        HostAntigravity, MemoryAntigravity, MemoryClaude, MemoryHistory, MemoryJournal, MemoryOpenCode, MemoryRecords,
    )
    from engine.seats import Seats, tenures as seated
    from engine.store import Store
    from fixtures.w1_fixtures import put_tenures

    COND = "ses_cond"
    NEW = "cc-new00000-0000-4000-8000-000000000002"
    OLD = "cc-old00000-0000-4000-8000-000000000001"
    store = Store.memory()
    seats = Seats(store)
    seated.ensure(store)
    with store.write("seats") as tx:   # seats_tenures is the authority; the root note's sessions list only mirrors it
        put_tenures(tx, "[ap:PROG1]", [{"number": 3, "session": COND}])
    claude = MemoryClaude()
    opencode = MemoryOpenCode()
    records = MemoryRecords()
    records.roots["[ap:PROG1]"] = {
        "name": "Prog 1", "note": "", "id": "u-p1",
        # the bounded human mirror seats_tenures rewrites after its commit; never read as authority
        "registry": [{"number": 3, "opencode_session_id": COND, "state": "running"}],
    }
    opencode.sessions[COND] = {"id": COND, "title": "Cond", "time": {"created": 100_000, "updated": 100_000},
                               "metadata": {"program": "[ap:PROG1]", "kind": "conductor"}}
    opencode.sessions["ses_x"] = {"id": "ses_x", "title": "Solo", "time": {"created": 150_000, "updated": 150_000}}
    claude.put({"id": OLD, "role": "worker", "socket": "[ap:SOCK1]", "program": "[ap:PROG1]",
                "created": 100.0, "recency": 100.0, "archived": False, "owner": "host",
                "state": "ready", "native_session_state": "idle", "labels": {"title": "old"}})
    claude.put({"id": NEW, "role": "worker", "socket": "[ap:SOCK1]", "program": "[ap:PROG1]",
                "created": 200.0, "recency": 200.0, "archived": False, "owner": "host",
                "state": "ready", "native_session_state": "idle", "labels": {"title": "new"}})
    feeds = {
        "claude": claude, "opencode": opencode,
        "antigravity": HostAntigravity(MemoryAntigravity(feed=True)),
        "journal": MemoryJournal(), "records": records, "history": MemoryHistory(),
    }
    meta = Meta(store, seats, feeds=feeds, clock=lambda: 500.0)
    meta.step(500.0)
    monkeypatch.setattr(oc_ask, "_open_resolver", lambda: (seats, meta, lambda: None))

    sid_s, _how_s, sock_s, prog_s = oc_ask.resolve("[ap:SOCK1]")
    assert (sid_s, sock_s, prog_s) == (NEW, "[ap:SOCK1]", "[ap:PROG1]")
    sid_p, _how_p, sock_p, prog_p = oc_ask.resolve("[ap:PROG1]")
    assert (sid_p, sock_p, prog_p) == (COND, None, "[ap:PROG1]")
    assert oc_ask.resolve("ses_x")[0] == "ses_x"
    with pytest.raises(oc_ask.Refused):
        oc_ask.resolve("[ap:NOTHING]")


# ------------------------------------------------------------------------------------ who asks, and where it is kept

import oc_managers  # noqa: E402

WORKER = oc_managers.identity_of({"conversation": "cc-0a0b0c0d-1111", "backend": "claude", "manager": False,
                                  "numbers": []}, {"role": "worker", "program": "[ap:PROG1]", "socket": "[ap:ASKER1]"})


def test_both_heads_carry_the_fixed_wording_and_read_back_whole():
    dan, mine = oc_ask.compose("what is 17 times 23?"), oc_ask.compose("what is 17 times 23?", WORKER)
    assert dan.startswith("Dan's question (relayed by Manager-Session-") or dan.startswith("Dan's question (relayed by the")
    assert mine.startswith("Question from worker on [ap:ASKER1] (not Dan). A question only: answer it here")
    assert oc_ask.ANSWER == (   # [ap:GMOCN3] Appendix C.1, verbatim
        "A question only: answer it here, in chat, in a few sentences or more if the question needs them, not in an "
        "Anchor Point. It is meant to reach you when you are not busy. If it reaches you in the middle of making tool "
        "calls, answer it in your very first reply after it, then carry on with the work you were doing. It changes "
        "nothing in your job.")
    for message in (dan, mine):
        assert message.split("\n\n")[0].endswith(oc_ask.ANSWER)
        assert oc_ask.question_of(message) == "what is 17 times 23?"
    assert oc_ask.question_of("Question from nobody, really") == "Question from nobody, really"


def test_a_conductor_asking_its_own_worker_still_files_under_that_workers_socket(monkeypatch):
    who = {"kind": "conductor", "conversation": "ses_conductor", "program": "[ap:PROG1]", "socket": None}
    assert oc_ask.qa_home(who, "[ap:WORKER]", "[ap:PROG1]") == ("[ap:WORKER]", "[ap:WORKER]")


# ------------------------------------------------------------------- the Q&A at send: stopped waiters, Docks, forks

class FakeWorkflowy:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


@pytest.fixture
def docks(monkeypatch):
    """The Manager-Session Docks the cache shows: 250 (the config's, the newest) and 248; the lookups made."""
    calls = []

    async def receipt_dock(wf, session, deliberate):
        calls.append((session, deliberate))
        return {"250": "dock-250", "248": "dock-248"}.get(session) if deliberate or session == "250" else None
    monkeypatch.setattr(oc_seat, "receipt_dock", receipt_dock)
    monkeypatch.setattr(oc_ask, "Workflowy", FakeWorkflowy)
    monkeypatch.setattr(oc_ask, "WorkflowyHTTP", FakeWorkflowy)
    return calls


MANAGER = oc_managers.identity_of({"conversation": "cc-mgr00001-0000", "backend": "claude", "manager": False,
                                   "numbers": []}, {"role": "Manager"})


def fork_of(session, result=None):
    labels = {"kind": "fork", "fork_source": "manager", "manager_session": session, **({"result": result} if result else {})}
    return oc_managers.identity_of({"conversation": "cc-fork0001-0000", "backend": "claude", "manager": False,
                                    "numbers": []}, {"role": "worker", "labels": labels})


def test_a_waiter_stopped_after_the_send_leaves_its_waiting_qa_and_the_rewait_fills_it(claude, capsys, monkeypatch):
    def stopped(*a, **k):
        raise KeyboardInterrupt   # the background waiter is stopped (curation, a handoff) before any answer
    with monkeypatch.context() as m:
        m.setattr(oc_ask, "wait_claude", stopped)
        with pytest.raises(KeyboardInterrupt):
            oc_ask.main(["cc-1", "--file", str(claude.question)])
    out = capsys.readouterr().out
    assert out.startswith("📨 sent → cc-1 (idle) · receipt m1")
    assert len(claude.recorded) == 1 and "⏳" in claude.recorded[0]["body"] and not claude.edits
    claude.asker = dict(WORKER)   # collected later by someone else: the Q&A keeps its asker and its home
    claude.receipts["m1"] = done("391.")
    code, out = run(capsys, "cc-1", "--wait-on", "m1", "--max", 0)
    assert code == 0 and len(claude.recorded) == 1 and claude.edits[-1][0] == "[ap:QA0001]"
    assert "💬 Q&A [ap:SOCK1] → [ap:QA0001]" in out and "by worker" not in claude.edits[-1][1]
    code, out = run(capsys, "cc-1", "--wait-on", "m1", "--max", 0)   # collected again: reported, never rewritten
    assert code == 0 and len(claude.edits) == 1 and "💬 Q&A [ap:SOCK1] → [ap:QA0001]" in out


def test_a_manager_asking_a_socketless_session_files_it_in_its_session_dock(claude, capsys, docks):
    claude.asker = dict(MANAGER)
    claude.record = {**IDLE, "socket": None}   # a fork, or any other session with no socket
    claude.receipts["m1"] = done("391.")
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 0 and [r["parent"] for r in claude.recorded] == ["dock-250"]   # no pointer: it is in the Dock
    assert docks == [("250", False)] and "💬 Q&A Manager-Session-250's Dock → [ap:QA0001]" in out


def test_no_certain_session_dock_still_answers_and_records_nothing(claude, capsys, docks, monkeypatch):
    claude.asker = dict(MANAGER)
    claude.record = {**IDLE, "socket": None}
    claude.receipts["m1"] = done("391.")
    monkeypatch.setattr(oc_ask, "_primary_manager_stamp", lambda: "249")   # stale: not the newest Dock
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 0 and "391." in out and not claude.recorded
    assert "no Q&A (no socket, and no certain Manager-Session-249 Dock)" in out


def test_a_fork_files_its_question_in_its_own_result_else_its_managers_dock(claude, capsys, docks):
    claude.asker = fork_of("248", "[ap:RES001]")
    assert claude.asker["result"] == "[ap:RES001]"
    opencode = oc_managers.identity_of({"conversation": "ses_f", "backend": "opencode", "manager": False, "numbers": []},
                                       {"id": "ses_f", "metadata": {"kind": "fork", "fork_source": "manager",
                                                                    "manager_session": "248", "result": "RES002"}})
    assert opencode["result"] == "[ap:RES002]" and fork_of("248")["result"] is None
    claude.receipts["m1"] = done("391.")
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 0 and claude.recorded[0]["parent"] == "[ap:RES001]" and not docks
    assert "💬 Q&A [ap:RES001] (fork's result)" in out
    claude.asker, claude.record, claude.recorded = fork_of("248"), {**IDLE, "socket": None}, []
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 0 and claude.recorded[0]["parent"] == "dock-248" and docks == [("248", True)]


def test_a_manager_asking_inside_a_program_gets_a_pointer_in_its_session_dock(claude, capsys, docks):
    claude.asker = dict(MANAGER)
    claude.record = {**IDLE, "socket": "[ap:QR0POH]", "program": "[ap:U3GPQ3]"}
    claude.receipts["m1"] = done("391.")
    code, out = run(capsys, "cc-1", "--file", claude.question)
    qa, pointer = claude.recorded
    assert code == 0 and qa["parent"] == "[ap:QR0POH]" and pointer["parent"] == "dock-250"
    assert pointer["name"].startswith("💬 Q&A pointer · ") and "[ap:QA0001]" in pointer["body"]
    assert "[ap:U3GPQ3]" in pointer["body"] and len(pointer["body"].splitlines()) == 1
    assert "→ [ap:QA0001] · pointer [ap:QA0002] in Manager-Session-250's Dock" in out
    claude.asker, claude.recorded = dict(WORKER), []   # another program's worker: no Dock pointer; it is outside
    run(capsys, "cc-1", "--file", claude.question)
    assert [r["parent"] for r in claude.recorded] == ["[ap:QR0POH]"]
    assert claude.pointers == [("[ap:ASKER1]", '💬 Q&A [ap:QA0001] · asked [ap:U3GPQ3] · "what is 17 times 23?"')]


def test_no_record_writes_nothing_at_send(claude, capsys, docks):
    claude.asker = dict(MANAGER)
    claude.record = {**IDLE, "program": "[ap:U3GPQ3]"}
    claude.receipts["m1"] = done("391.")
    code, out = run(capsys, "cc-1", "--file", claude.question, "--no-record")
    assert code == 0 and out.startswith("📨 sent → cc-1") and out.splitlines()[-1] == "── no Q&A (--no-record)"
    assert not claude.recorded and not claude.edits and not docks and oc_ask.ledger_read("cc-1", "m1") is None



# ------------------------------------------------- an asker outside the program it asks ([ap:NO3P6I] §2.8, F2)

def conductor_of(monkeypatch, program="[ap:PROG1]"):
    """`oc.sh ask "[ap:PROG1]"` resolves to its Conductor cc-1 (no socket); its 📁 Working notes are wn-uuid."""
    monkeypatch.setattr(oc_ask, "resolve", lambda h: ("cc-1", f"the current Conductor of {program}", None, program))

    async def home(asked):
        return "wn-uuid", f"📁 Working notes of {asked}"
    monkeypatch.setattr(oc_steer, "program_record_home", home)


# ------------------------------------------------------------------ an own-turn answer: every reply text of that turn

def say_with_tool(ms, text, mid="r"):
    return {"id": mid, "type": "assistant", "time": {"created": ms},
            "content": [{"type": "text", "text": text}, {"type": "tool", "name": "Bash", "state": {"status": "completed"}}]}


def test_own_turn_text_after_the_next_prompt_is_never_part_of_the_answer():
    messages = [{"id": "q", "type": "user", "text": "q"}, say_with_tool(1, "A."),
                {"id": "q2", "type": "user", "text": "the next prompt"}, say_with_tool(3, "Not the answer.")]
    assert oc_ask.turn_texts(messages, "q") == ["A."] and oc_ask.turn_texts(messages, "absent") == []
    assert oc_ask.turn_answer(lambda: messages, "q", "A.") == "A."
    assert oc_ask.turn_answer(lambda: (_ for _ in ()).throw(OSError("gone")), "q", "Final.") == "Final."


def test_a_notification_inside_the_window_is_a_step_never_a_boundary():
    """The chained ask (§8.3): the Conductor's own background wait fires inside the turn that is answering."""
    messages = [{"id": "q", "type": "user", "text": "q"}, say_with_tool(1, "Pausing the worker; asking it now."),
                {"id": "n1", "type": "synthetic", "text": "task-notification: the wait on the worker ended"},
                say_with_tool(3, "The worker says: reading B, because the audit said so."),
                {"id": "q2", "type": "user", "text": "the next prompt"}, say_with_tool(5, "Not the answer.")]
    assert oc_ask.turn_texts(messages, "q") == ["Pausing the worker; asking it now.",
                                                "The worker says: reading B, because the audit said so."]
    steps, seen = oc_ask.window_steps(oc_ask.window_of(messages, "q"))
    assert seen and [s["kind"] for s in steps] == ["reply", "tool", "notification", "reply", "tool"]
    assert [s["index"] for s in steps if s["kind"] == "reply"] == [0, 1]
    assert oc_ask.cut_window([say_with_tool(1, "A."), {"type": "idle"}, say_with_tool(2, "wake")])[1] == "idle"


def test_the_labels_one_function_for_ask_and_the_answering_adapter():
    assert oc_ask.combined(["  only "]) == "only" and oc_ask.combined(["", " "]) == ""
    assert oc_ask.combined(["one", "", "two"]) == "*assistant message 0*\n\none\n\n*assistant message final*\n\ntwo"
    assert oc_ask.combined(["a", "b", "c"]) == ("*assistant message 0*\n\na\n\n*assistant message 1*\n\nb\n\n"
                                                "*assistant message final*\n\nc")


def opencode_idle(monkeypatch, claude, history, status=None):
    monkeypatch.setattr(oc_ask, "oc_session", lambda sid: {"id": sid, "agent": "quick-ds41-flash", "title": "probe",
                                                           "metadata": {"kind": "seat", "socket": "[ap:SOCK2]"}})
    monkeypatch.setattr(oc_ask, "oc_status", lambda: (True, dict(status or {})))
    monkeypatch.setattr(oc_ask, "oc_prompt", lambda sid, text, delivery, id=None, metadata=None: claude.sent.append(
        ("prompt", delivery)) or claude.stamps.append(metadata["stamp"]) or (200, {"id": "msg_Q"}))
    monkeypatch.setattr(oc_ask, "confirm_prompt", lambda sid, mid: ("pending", "pending"))
    monkeypatch.setattr(oc_ask, "oc_recent_messages", lambda sid, n: list(reversed(history)))


def oc_say(mid, text, **t):
    return {"id": mid, "type": "assistant", "content": [{"type": "text", "text": text}],
            "time": {"created": 1, **t}, "tokens": {"input": 10, "cache": {"read": 31_000, "write": 0}}}


# ------------------------------------------------------------------- the answer checker, on a fake clock ([ap:GMOCN3] §9.4)

class FakeClock:
    """The wait's monotonic clock and the wall clock the checker's timer reads (the ledger's sent_at), together."""

    def __init__(self):
        self.now = 0.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def wall(self):
        return 1_800_000_000.0 + self.now


OPEN = {"status": "acknowledged", "acknowledged": True, "completed": False, "results": []}   # its turn still runs


def checking(clock, replies, *, receipt=None, transcript=None, deadline=1000.0, sent_ago=0.0):
    """Wait on one open question with --check-answer; `replies` are the checker model's texts in turn."""
    calls = []

    def write(system, prompt, model, effort, limit):
        calls.append({"at": clock.now, "system": system, "prompt": prompt, "model": model, "effort": effort,
                      "limit": limit})
        return {"text": replies.pop(0) if replies else '{"verdict": "waiting"}'}
    transcript = transcript or [{"id": "m1", "type": "user"}, say_with_tool(1, "Here is the answer: 391.", "r1"),
                                {"id": "n1", "type": "synthetic", "text": "task-notification: a wait ended"},
                                say_with_tool(2, "Now back to my job.", "r2")]
    check = {"question": "what is 17 times 23?", "model": "claude-haiku-5-5", "effort": "xhigh",
             "sent_at": clock.wall() - sent_ago, "later": "LATER-WAIT-ON", "write": write}
    host = SimpleNamespace(call=lambda method, **p: receipt or OPEN)
    got = oc_ask.wait_claude(host, "cc-1", "m1", deadline=deadline, clock=clock.clock, sleep=clock.sleep,
                             read_messages=lambda: transcript, check=check, wall=clock.wall)
    return got, calls


def test_the_checker_looks_first_at_five_minutes_and_takes_exactly_the_replies_it_names():
    clock = FakeClock()
    (verdict, text), calls = checking(clock, ['{"verdict": "answered", "messages": [0]}'])
    assert verdict == "answered" and [c["at"] for c in calls] == [300.0]
    assert text == ("Here is the answer: 391.\n\n*the agent was still working when this was taken; its later "
                    "messages: `LATER-WAIT-ON`*")
    call = calls[0]
    assert call["system"] == oc_ask.CHECK_SYSTEM and (call["model"], call["effort"]) == ("claude-haiku-5-5", "xhigh")
    assert call["prompt"].startswith("An agent was asked the question below; since then a notification of other work "
                                     "has arrived. Its replies since the question follow, numbered")
    assert ("### The question\nwhat is 17 times 23?\n\n### Reply 0\nHere is the answer: 391.\n\n[tool call]\n\n"
            "[notification: task-notification: a wait ended]\n\n### Reply 1\nNow back to my job.\n\n[tool call]"
            ) in call["prompt"]
    assert '`{"verdict": "waiting"}` or `{"verdict": "answered", "messages": [the numbers, in order]}`' in call["prompt"]


def test_the_checker_keeps_its_five_minute_rhythm_and_waits_on_an_unreadable_reply():
    clock = FakeClock()
    (verdict, text), calls = checking(clock, ['{"verdict": "waiting"}', "I think it has answered.",
                                              '{"verdict": "answered", "messages": [7]}',
                                              '{"verdict": "answered", "messages": [1, 0]}'], deadline=2000.0)
    assert [c["at"] for c in calls] == [300.0, 600.0, 900.0, 1200.0] and verdict == "answered"
    assert text.startswith("*assistant message 0*\n\nHere is the answer: 391.\n\n*assistant message final*\n\n"
                           "Now back to my job.\n\n*the agent was still working")   # in order, relabelled, verbatim


def test_the_checker_never_looks_at_a_question_that_opened_its_own_turn_unless_a_notification_came():
    quiet = [{"id": "m1", "type": "user"}, say_with_tool(1, "Still looking.", "r1")]
    clock = FakeClock()
    (verdict, _), calls = checking(clock, ['{"verdict": "answered", "messages": [0]}'], transcript=quiet,
                                   receipt={**OPEN, "opened_turn": True})
    assert verdict == "not yet" and calls == []                       # it ends when its turn ends
    clock = FakeClock()
    (verdict, _), calls = checking(clock, ['{"verdict": "answered", "messages": [0]}'],
                                   receipt={**OPEN, "opened_turn": True})
    assert verdict == "answered" and [c["at"] for c in calls] == [300.0]   # the notification term ([ap:FQ7MAY])
    clock = FakeClock()
    (verdict, _), calls = checking(clock, ['{"verdict": "answered", "messages": [0]}'], transcript=quiet,
                                   receipt={**OPEN, "opened_turn": False})
    assert verdict == "answered" and "it reached the agent in the middle of other work." in calls[0]["prompt"]
    assert oc_ask.checker_gate(True, False) is False and oc_ask.checker_gate(None, False) is True


def test_a_rewait_keeps_the_rhythm_from_the_ledgers_sent_at_and_an_unreadable_history_waits():
    clock = FakeClock()
    _, calls = checking(clock, [], sent_ago=700.0, deadline=500.0)
    assert [c["at"] for c in calls] == [0.0, 200.0]                    # overdue at once (600 s), then at 900 s
    clock = FakeClock()
    assert oc_ask.checked_answer({"sent_at": clock.wall() - 400, "question": "q", "model": "m", "effort": "xhigh",
                                  "later": "x"}, lambda: (_ for _ in ()).throw(OSError("gone")), None,
                                 wall=clock.wall) is None
    assert oc_ask.checked_answer(None, lambda: [], None) is None


# ------------------------------------------------------------------ U06-L2 · unified resolver, Case 1, --wait-on, --when-idle

def test_u06_case1_retired_allocator_redirects_via_seats_resolve(monkeypatch):
    """Case 1 ([ap:KHPR2J]): asking retired Allocator-127 redirects visibly to current Allocator-128."""
    from engine.meta import Meta
    from engine.meta.feeds import (
        HostAntigravity, MemoryAntigravity, MemoryClaude, MemoryHistory, MemoryJournal, MemoryOpenCode, MemoryRecords,
    )
    from engine.seats import Seats
    from engine.store import Store

    OLD = "cc-0b902e77-1111-4000-8000-000000000127"
    CUR = "cc-0b902e77-2222-4000-8000-000000000128"
    store = Store.memory()
    seats = Seats(store)
    seats.hand_over("allocator", to=OLD, page="[ap:ALL127]", now=1000.0, tell=False)
    seats.hand_over("allocator", to=CUR, page="[ap:ALL128]", now=2000.0, tell=False)
    feeds = {
        "claude": MemoryClaude(), "opencode": MemoryOpenCode(),
        "antigravity": HostAntigravity(MemoryAntigravity(feed=True)),
        "journal": MemoryJournal(), "records": MemoryRecords(), "history": MemoryHistory(),
    }
    meta = Meta(store, seats, feeds=feeds, clock=lambda: 2000.0)
    monkeypatch.setattr(oc_ask, "_open_resolver", lambda: (seats, meta, lambda: None))

    sid, how, sock, prog = oc_ask.resolve(OLD)
    # Pre-fix oc_ask.resolve returned OLD verbatim without consulting Seats!
    assert sid == CUR
    assert "Allocator-127" in how or "Allocator-128" in how or "allocator" in how


def test_wo12_opencode_own_turn_reply_settles_on_completed_assistant_without_idle_marker(tmp_path, monkeypatch):
    """WO-12: a completed last assistant reply with an idle status settles on the second consecutive look, and a busy
    status resets the count."""
    import test_w2b_steer_ask_dr015 as acc

    with acc.cli_world(tmp_path, monkeypatch) as w:
        oc_sid = "ses_wo12opencode01"
        q = w.mail.send(key="wo12-ask", kind="ask", sender=f"socket:{acc.SOCKET}",
                        recipient=f"session:{oc_sid}", body="What should happen next?",
                        authority="worker", sender_actor="worker", sender_class="worker",
                        author_kind="agent_steer")
        w.mail.settle(q["id"], attempt_id=None, state="delivered", delivered_to=oc_sid,
                      native_message_id="msg_wo12_native")
        reply = {"id": "msg_wo12_answer", "type": "assistant", "time": {"completed": acc.T0},
                 "content": [{"type": "text", "text": "Carry on."}]}
        monkeypatch.setattr(oc_ask, "_OC_IDLE_SEEN", {})
        monkeypatch.setattr(oc_ask, "oc_status", lambda: (True, {}))
        monkeypatch.setattr(oc_ask, "opencode_after", lambda sid, mid: ([reply], [reply]))
        cur = dict(w.store.read("SELECT * FROM msg_messages WHERE id=?", (q["id"],))[0])
        assert oc_ask._own_turn_reply(w.store, cur, q["id"]) is None
        assert oc_ask._own_turn_reply(w.store, cur, q["id"]) == (oc_sid, "Carry on.")
        monkeypatch.setattr(oc_ask, "oc_status", lambda: (True, {oc_sid: "running"}))
        assert oc_ask._own_turn_reply(w.store, cur, q["id"]) is None
        monkeypatch.setattr(oc_ask, "oc_status", lambda: (True, {}))
        assert oc_ask._own_turn_reply(w.store, cur, q["id"]) is None
        assert oc_ask._own_turn_reply(w.store, cur, q["id"]) == (oc_sid, "Carry on.")


def test_wo13_wait_on_recovers_qa_record_from_msg_records_and_fills_record(tmp_path, monkeypatch):
    """WO-13: --wait-on M-<n> reads its qa record back from msg_records and fills that waiting node with the stored
    question and the answer."""
    import conductor_fence
    import test_w2b_steer_ask_dr015 as acc

    with acc.cli_world(tmp_path, monkeypatch) as w:
        msg = w.mail.send(key="wo13-ask", kind="ask", sender=f"socket:{acc.SOCKET}",
                          recipient="role:primary", body="What should happen next?",
                          authority="worker", sender_actor="worker", sender_class="worker",
                          author_kind="agent_steer",
                          records=({"role": "qa", "parent_uuid": "wo13-parent", "node_uuid": "wo13-node",
                                    "node_ap": "[ap:WO13QA]"},))
        w.mail.answer(msg["id"], body="Continue the review.", sender="role:primary",
                      authority="manager", sender_actor="manager", sender_class="standing_role",
                      author_kind="agent_steer")
        monkeypatch.setattr(conductor_fence, "require_conductor_hold", lambda *a, **k: None)
        seen = []
        monkeypatch.setattr(oc_ask, "record_qa", lambda *a, **k: seen.append((a, k)) or "")
        args = SimpleNamespace(target="role:primary", wait_on=f"M-{msg['id']}", no_record=False,
                               when=None, when_idle=0, max=0.0)
        assert oc_ask.ask(args, asking={"kind": "worker", "conversation": acc.WORKER}) == 0
        assert seen, "the waiting Q&A record must be filled from the recovered msg_records row"
        positional, keywords = seen[-1]
        assert keywords.get("qa") == "[ap:WO13QA]"
        assert positional[0] == "wo13-parent" and positional[2] == "What should happen next?"
