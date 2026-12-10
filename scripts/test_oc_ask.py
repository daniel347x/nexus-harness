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


def test_the_answered_qa_is_frozen_after_its_fill_and_never_at_send(monkeypatch, frozen_records):
    monkeypatch.setattr(oc_ask, "edit_note", lambda handle, note: None)
    monkeypatch.setattr(oc_ask, "capture", lambda parent, sid, name, body: "[ap:QA0002]")
    monkeypatch.setattr(oc_ask, "ledger_save", lambda entry: None)
    monkeypatch.setattr(oc_ask, "qa_home", lambda *a, **k: ("[ap:SOCK01]", "[ap:SOCK01]"))
    entry = oc_ask.open_qa("cc-x", "m1", "what is 17 times 23?", "idle", None, "[ap:SOCK01]", None, None, "rewait", "x")
    assert entry["qa"] == "[ap:QA0002]" and frozen_records == []
    kept = oc_ask.record_qa("[ap:SOCK01]", "cc-x", "what is 17 times 23?", "391", "idle", "3s", qa="[ap:QA0002]")
    assert kept == "💬 Q&A [ap:SOCK01] → [ap:QA0002]"
    assert frozen_records == [("[ap:QA0002]", "oc.sh ask")]
    kept = oc_ask.record_qa("[ap:SOCK01]", "cc-x", "what is 17 times 23?", "391", "idle", "3s")
    assert kept == "💬 Q&A [ap:SOCK01] → [ap:QA0002]" and len(frozen_records) == 2


def test_a_daemon_without_node_freeze_keeps_the_answered_qa_and_says_so(monkeypatch):
    monkeypatch.setattr(oc_steer, "freeze_record", REAL_FREEZE_RECORD)
    monkeypatch.setattr(oc_ask, "edit_note", lambda handle, note: None)
    calls = []

    class Daemon:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def call(self, family, verb, params):
            calls.append((family, verb, params))
            return json.dumps({"success": False, "operation": None, "error": {
                "code": "unknown_operation", "message": "Unknown node operation 'freeze'.",
                "describe_hint": {"tool": "node", "verb": "describe", "detail": "index"}}})
    monkeypatch.setattr(oc_steer, "Workflowy", Daemon)
    kept = oc_ask.record_qa("[ap:SOCK01]", "cc-x", "what is 17 times 23?", "391", "idle", "3s", qa="[ap:QA0002]")
    assert kept == ("💬 Q&A [ap:SOCK01] → [ap:QA0002] "
                    "(not frozen: the daemon has no node.freeze yet)")
    assert calls == [("node", "freeze", {"handles": ["[ap:QA0002]"], "basis": "write_once",
                                         "basis_ref": "[ap:QA0002]", "by": "oc.sh ask"})]
    assert oc_ask.recorded_handle(kept) == "[ap:QA0002]"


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


def test_own_turn_answer_is_the_receipt_result_and_is_recorded(claude, capsys):
    claude.receipts["m1"] = done("17 × 23 = 391.")
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 0 and "17 × 23 = 391." in out and "(idle)" in out and "ctx 1%" in out
    assert [kind for kind, _ in claude.sent] == ["follow_up"]
    assert claude.sent[0][1].startswith("Dan's question (relayed by Manager-Session-250). A question only:")
    lines = out.splitlines()   # sent → compact line first, no long re-attach path echoed on happy path
    assert lines[0] == "📨 sent → cc-1 (idle) · receipt m1"
    assert "re-attach:" not in out and oc_ask.OC_ASK not in out
    pending = claude.recorded[0]   # the Q&A is written at send, waiting, then filled in with the answer
    assert len(claude.recorded) == 1 and pending["worker_socket"] == "[ap:SOCK1]" and pending["name"].startswith("💬 Q&A · ")
    assert "⏳ waiting for the answer" in pending["body"] and "--wait-on m1" in pending["body"]
    assert "17 × 23 = 391." not in pending["body"]
    handle, body = claude.edits[-1]
    assert handle == "[ap:QA0001]" and "17 × 23 = 391." in body and "[ap:QA0001]" in out
    assert next(line for line in lines if line.startswith("💬 ")).endswith("· live)") and " · live · " in body
    assert lines[-1] == "── 💬 Q&A [ap:SOCK1] → [ap:QA0001]"


def test_a_busy_claude_target_is_refused_before_anything_is_sent_with_its_three_ways_forward(claude, capsys,
                                                                                            monkeypatch, tmp_path):
    """Never into a turn in progress: no steer, no follow-up, no Q&A; the retry line is the asker's command with
    --when-idle 300, complete (a heredoc question saved and read back by --file) and ready to run."""
    claude.record = {**MID_TURN, "program": "[ap:PROG1]"}
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO("what is 17 times 23?".encode())))   # a heredoc
    code, out = run(capsys, "cc-1", "--max", 540)
    lines = out.splitlines()
    assert code == 4 and not claude.sent and not claude.recorded and not claude.edits
    assert lines[0] == "⛔ REFUSED: cc-1 is in the middle of a turn. Nothing sent."
    retry, relay, history = lines[1:4]
    assert "--when-idle 300" in retry and retry.split("ready to run: ", 1)[1].startswith(oc_ask.OC_ASK + " cc-1 ")
    assert f'{oc_ask.OC_ASK} "[ap:PROG1]" --max 540 --when-idle 300' in relay and "naming cc-1" in relay
    assert history.endswith("peek --sid cc-1 --index")
    argv = shlex.split(retry.split("ready to run: ", 1)[1])[3:]   # after `bash …/oc.sh ask`
    assert argv[argv.index("--file") + 1].startswith(str(tmp_path / "spill"))
    claude.record = dict(IDLE)                                     # its turn has closed: the line runs as it is
    claude.receipts["m1"] = done("17 × 23 = 391.")
    code, out = run(capsys, *argv)
    assert code == 0 and "17 × 23 = 391." in out and [kind for kind, _ in claude.sent] == ["follow_up"]
    assert claude.sent[0][1].endswith("\n\nwhat is 17 times 23?")


def test_the_retry_line_gives_its_300_s_wait_a_max_with_room_for_the_answer(claude, capsys):
    """--when-idle waits within --max (piece 13's D3, [ap:H2DCKG]): a busy refusal of a short --max retries with --max
    raised to 540, and its text states that real bound; a longer --max is kept."""
    claude.record = dict(MID_TURN)
    for given, kept in ((120, "540"), (3000, "3000")):
        code, out = run(capsys, "cc-1", "--max", given, "--file", claude.question)
        retry = out.splitlines()[1]
        assert code == 4 and not claude.sent and not claude.recorded
        assert retry.startswith(f"   wait for its turn to end (up to 300 s, then the answer, {kept} s in all), "
                                "ready to run: ")
        argv = shlex.split(retry.split("ready to run: ", 1)[1])[3:]   # after `bash …/oc.sh ask`
        assert argv[argv.index("--max") + 1] == kept and argv[argv.index("--when-idle") + 1] == "300"


def test_a_program_conductor_asked_through_its_root_names_no_relay(claude, capsys, monkeypatch):
    monkeypatch.setattr(oc_ask, "resolve", lambda h: ("cc-1", "the current Conductor of [ap:PROG1]", None, "[ap:PROG1]"))
    claude.record = {**MID_TURN, "role": "conductor", "program": "[ap:PROG1]"}
    code, out = run(capsys, "[ap:PROG1]", "--file", claude.question)
    assert code == 4 and "no one relays for it" in out and not claude.sent
    assert f"--file {claude.question} --when-idle 300" in out   # a --file question keeps its own file


def test_long_when_idle_deferral_preserves_requested_wait_and_states_actual_wait(claude, capsys, monkeypatch):
    """A caller who asked for --when-idle 1800 --max 3000 is not misled into thinking --when-idle is capped at 300 s."""
    monkeypatch.setattr(oc_ask, "resolve", lambda h: ("cc-1", "the current Conductor of [ap:PROG1]", None, "[ap:PROG1]"))
    claude.asker.update(kind="manager", label="Manager-Session-381")
    claude.record = {**MID_TURN, "role": "conductor", "program": "[ap:PROG1]"}
    now = [1000.0]
    monkeypatch.setattr(oc_ask.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(oc_ask.time, "sleep", lambda _s: now.__setitem__(0, now[0] + 1801.0))
    orig_send = oc_ask.send_claude
    monkeypatch.setattr(oc_ask, "send_claude",
                        lambda *a, **k: orig_send(*a, **{**k, "clock": lambda: now[0],
                                                         "sleep": lambda _s: now.__setitem__(0, now[0] + 1801.0)}))
    code, out = run(capsys, "[ap:PROG1]", "--max", 3000, "--when-idle", 1800, "--file", claude.question)
    lines = out.splitlines()
    assert code == 0 and not claude.sent
    assert lines[0] == "⏳ question deferred: cc-1 is in the middle of a turn. Nothing sent."
    assert lines[1].startswith("   wait for its turn to end (up to 1800 s, then the answer, 3000 s in all), ready to run: ")
    argv = shlex.split(lines[1].split("ready to run: ", 1)[1])[3:]
    assert argv[argv.index("--max") + 1] == "3000" and argv[argv.index("--when-idle") + 1] == "1800"
    assert "already waited 1800 s of --when-idle; there is no 300 s cap" in out
    assert 'steer "[ap:PROG1]" --asks --file F' in out


def test_background_tasks_are_askable_and_the_only_if_idle_send_goes_only_to_a_host_that_has_it(claude, capsys):
    """Its own turn closed while a background wait runs (a Conductor in its wait): asked now, through claude_send."""
    claude.record = {**IDLE, "native_session_state": "running", "primary_turn_open": False,
                     "background_tasks": {"wait": {"task_id": "wait"}}, "background_unsettled": True}
    claude.receipts["m1"] = done("Reading B.")
    code, out = run(capsys, "cc-1", "--file", claude.question, "--no-record")
    assert code == 0 and [kind for kind, _ in claude.sent] == ["claude_send"] and "(waiting in background)" in out
    assert "only_if_idle" not in claude.kwargs[0]                 # an older host: the ordinary Send, behind the gate
    claude.host.health["send_only_if_idle"] = 1
    code, out = run(capsys, "cc-1", "--file", claude.question, "--no-record")
    assert code == 0 and claude.kwargs[1]["only_if_idle"] is True
    claude.record = dict(IDLE)                                     # idle: oc_claude.follow_up, only-if-idle too
    code, out = run(capsys, "cc-1", "--file", claude.question, "--no-record")
    assert code == 0 and claude.sent[-1][0] == "follow_up" and claude.kwargs[2]["only_if_idle"] is True


def test_when_idle_sends_the_moment_the_turn_closes_and_gives_up_after_its_seconds(claude, capsys):
    claude.states = [dict(MID_TURN), dict(MID_TURN)]   # two looks mid-turn, then idle
    claude.receipts["m1"] = done("391.")
    code, out = run(capsys, "cc-1", "--file", claude.question, "--when-idle", 30, "--no-record")
    assert code == 0 and [kind for kind, _ in claude.sent] == ["follow_up"] and "s of --when-idle)" in out
    claude.record = dict(MID_TURN)                      # it never closes: refused once the seconds are spent
    code, out = run(capsys, "cc-1", "--file", claude.question, "--when-idle", 0.05, "--no-record")
    assert code == 4 and "is in the middle of a turn. Nothing sent." in out and len(claude.sent) == 1


def test_a_turn_that_begins_between_the_look_and_the_send_is_busy_never_sent_twice(claude, capsys):
    claude.host.health["send_only_if_idle"] = 1
    claude.busy = [oc_backend.SeatBusy("❌ Claude host send: SendBusy: busy: wake_due: a background task ended",
                                       "wake_due")]
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 4 and not claude.sent and "is in the middle of a turn. Nothing sent." in out
    claude.busy = [oc_backend.SeatBusy("❌ Claude host send: SendBusy: busy: own_turn: working", "own_turn")]
    claude.receipts["m1"] = done("391.")
    code, out = run(capsys, "cc-1", "--file", claude.question, "--when-idle", 30, "--no-record")
    assert code == 0 and [kind for kind, _ in claude.sent] == ["follow_up"]   # looked again, then sent once


def test_the_ledger_keeps_opened_turn_when_idle_and_check(claude, capsys):
    claude.host.health["send_only_if_idle"] = 1
    claude.receipts["m1"] = {**done("391."), "only_if_idle": True, "priority": "later", "opened_turn": True}
    code, out = run(capsys, "cc-1", "--file", claude.question, "--when-idle", 300, "--check-answer")
    entry = oc_ask.ledger_entry("cc-1", "m1")
    assert code == 0 and entry["opened_turn"] is True and entry["whenIdle"] == 300
    assert entry["check"] == {"model": "claude-haiku-5-5", "effort": "xhigh"}
    assert "--wait-on m1 --max 540 --check-answer" in claude.recorded[0]["body"]
    claude.receipts["m1"] = done("391.")                # an older host's receipt never carries it: null
    run(capsys, "cc-1", "--file", claude.question, "--no-record")
    assert oc_ask.ledger_entry("cc-1", "m1")["opened_turn"] is None and oc_ask.ledger_read("cc-1", "m1") is None


@pytest.mark.parametrize("model", ["gpt-6.1", "openai/gpt-6.1:high", "claude-haiku-5-5:turbo"])
def test_a_check_model_that_is_not_claude_refuses_with_exit_4(claude, capsys, model):
    code, out = run(capsys, "cc-1", "--file", claude.question, "--check-answer", "--check-model", model)
    assert code == 4 and "the answer checker runs on Max only" in out and not claude.sent


def test_the_context_guard_warns_at_handoff_and_refuses_at_land_by_unless_forced(claude, capsys):
    report = lambda used: {"ok": True, "occupancy_tokens": used, "window_tokens": 1_000_000,
                           "profile": {"handoff": 0.6, "land_by": 0.65}, "model": "claude-opus-5-5"}
    claude.receipts["m1"] = done("391.")
    claude.context = report(620_000)
    code, out = run(capsys, "cc-1", "--file", claude.question, "--no-record")
    assert code == 0 and "⚠️ cc-1 is at 62% of its window" in out and "handoff line (60%): asking anyway" in out
    claude.context = report(700_000)
    code, out = run(capsys, "cc-1", "--file", claude.question, "--no-record")
    assert code == 4 and len(claude.sent) == 1
    assert out.splitlines()[0] == "⛔ REFUSED: cc-1 is at 70% of its window, past its land-by line (65%). Nothing sent."
    assert "begin a new quick worker" in out and "oc.sh peek --sid cc-1 --index" in out
    code, out = run(capsys, "cc-1", "--file", claude.question, "--no-record", "--force-context")
    assert code == 0 and len(claude.sent) == 2 and "--force-context asks it anyway" in out
    claude.context = {"ok": False, "reason": "no completed model call yet"}   # unknown: never a refusal
    assert run(capsys, "cc-1", "--file", claude.question, "--no-record")[0] == 0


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


def test_not_yet_rewaits_on_the_same_receipt_and_never_resends(claude, capsys):
    claude.receipts["m1"] = {"status": "acknowledged", "acknowledged": True, "completed": False, "results": []}
    code, out = run(capsys, "cc-1", "--file", claude.question, "--max", 0)
    assert code == 2 and "--wait-on m1" in out and len(claude.sent) == 1
    assert out.count("--wait-on m1") == 1   # re-wait command printed once (in the 🛎️ wake line), never repeated 4×
    assert "💬 Q&A [ap:QA0001] waiting" in out and not claude.edits
    claude.receipts["m1"] = done("17 × 23 = 391.")
    code, out = run(capsys, "cc-1", "--wait-on", "m1", "--max", 0)
    assert code == 0 and "17 × 23 = 391." in out and len(claude.sent) == 1   # the question was sent once only
    assert "📨" not in out and len(claude.recorded) == 1   # a re-wait sends nothing and fills the same Q&A in
    handle, body = claude.edits[-1]   # the question read back off the receipt, without the fixed wording
    assert handle == "[ap:QA0001]" and "💬 Q&A [ap:SOCK1] → [ap:QA0001]" in out and "receipt m1" in out
    assert "was idle" in body   # the state at send, kept in the ledger
    assert "**Question:**\n\nwhat is 17 times 23?\n\n**Answer:**" in body and "Dan's question" not in body


@pytest.mark.parametrize("kind,fork,expected", [("manager", False, 0), ("conductor", False, 2),
                                              ("worker", False, 2), ("manager", True, 2), ("unknown", False, 2)])
def test_only_a_manager_gets_clean_not_yet_notifications_on_the_same_receipt(claude, capsys, kind, fork, expected):
    claude.asker.update(kind=kind, fork=fork, label="The asking session")
    claude.receipts["m1"] = {"status": "acknowledged", "acknowledged": True, "completed": False, "results": []}
    code, out = run(capsys, "cc-1", "--file", claude.question, "--max", 0, "--no-record")
    assert code == expected and len(claude.sent) == 1 and out.startswith("📨 sent → ")
    code, out = run(capsys, "cc-1", "--wait-on", "m1", "--max", 0, "--no-record")
    assert code == expected and len(claude.sent) == 1 and out.startswith("⏳ answer still running")
    assert "--wait-on m1" in out and "failed" not in out and "failure" not in out


@pytest.mark.parametrize("kind,expected", [("manager", 0), ("worker", 4), ("conductor", 4), ("unknown", 4)])
def test_only_a_managers_typed_mid_turn_deferral_is_clean(claude, capsys, kind, expected):
    claude.asker.update(kind=kind, label="The asking session")
    claude.record = dict(MID_TURN)
    code, out = run(capsys, "cc-1", "--file", claude.question, "--max", 0)
    assert code == expected and not claude.sent and not claude.recorded
    assert "--when-idle 300" in out and "Nothing sent." in out
    if kind == "manager":
        assert out.startswith("⏳ question deferred:") and "REFUSED" not in out


@pytest.mark.parametrize("verdict,expected", [("attention", 4), ("unknown", 5)])
def test_manager_answer_errors_are_not_cleaned_up(claude, capsys, monkeypatch, verdict, expected):
    claude.asker.update(kind="manager")
    monkeypatch.setattr(oc_ask, "wait_claude", lambda *a, **k: (verdict, "The answer cannot be collected."))
    assert run(capsys, "cc-1", "--file", claude.question, "--no-record")[0] == expected


def test_manager_context_and_target_refusals_stay_non_zero(claude, capsys, monkeypatch):
    claude.asker.update(kind="manager")
    monkeypatch.setattr(oc_ask, "context_guard", lambda *a, **k: (_ for _ in ()).throw(oc_ask.Refused("Context is full.")))
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 4 and out.startswith("⛔ REFUSED: Context is full.") and not claude.sent


def test_a_manager_is_refused_on_both_backends(claude, capsys, monkeypatch):
    claude.record = {**IDLE, "role": "Manager"}
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 4 and "Manager conversation" in out and not claude.sent
    monkeypatch.setattr(oc_ask, "oc_session", lambda sid: {"id": sid, "agent": "manager", "metadata": None})
    monkeypatch.setattr(oc_ask, "oc_prompt", lambda *a, **k: pytest.fail("a Manager must never be sent anything"))
    code, out = run(capsys, "ses_m", "--file", claude.question)
    assert code == 4 and "Manager conversation" in out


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


def test_opencode_queues_under_its_own_id_and_its_window_runs_from_the_question_to_the_idle_marker(claude, capsys,
                                                                                                  monkeypatch):
    """Contract §0: the window starts at the question's own msg_, never the send time (the running turn's final
    reply, written after the send, is that turn's); a notification inside it is a step; the idle marker ends it."""
    def history(mid):
        looked = oc_say("msg_b", "Looking it up.", streamed=3, completed=4)
        looked["content"].append(tool_part())
        return [oc_say("msg_a", "The running turn's own final reply.", completed=2), {"id": mid, "type": "user"},
                looked, {"id": "msg_n", "type": "synthetic", "text": "<shell state=completed> its wait ended"},
                oc_say("msg_c", "17 × 23 = 391.", streamed=5, completed=6), {"id": "msg_i", "type": "idle"},
                {"id": "msg_w", "type": "synthetic", "text": "a later wake"}, oc_say("msg_d", "Back to the job.")]
    opencode_queue(monkeypatch, claude, history)
    code, out = run(capsys, "ses_w", "--file", claude.question)
    sent = claude.prompts[0]
    assert code == 0 and len(claude.prompts) == 1 and sent["delivery"] == "queue" and sent["id"].startswith("msg_")
    assert sent["metadata"]["stamp"]["kind"] == "question" and "(idle)" in out
    assert "*assistant message 0*\n\nLooking it up.\n\n*assistant message final*\n\n17 × 23 = 391." in out
    assert "The running turn's own" not in out and "Back to the job." not in out and "ctx 31k" in out
    assert claude.recorded[0]["worker_socket"] == "[ap:SOCK2]" and oc_ask.ledger_entry("ses_w", sent["id"])[
        "opened_turn"] is True


def test_a_busy_opencode_target_is_refused_and_when_idle_waits_for_its_turn_to_close(claude, capsys, monkeypatch):
    history = lambda mid: [{"id": mid, "type": "user"}, oc_say("msg_b", "391.", completed=2), {"id": "i", "type": "idle"}]
    opencode_queue(monkeypatch, claude, history, statuses=[{"ses_w": "busy"}],
                   session={"id": "ses_w", "metadata": {"kind": "worker", "program": "[ap:PROG2]"}})
    code, out = run(capsys, "ses_w", "--file", claude.question)
    assert code == 4 and not claude.prompts
    assert out.splitlines()[0] == "⛔ REFUSED: ses_w is in the middle of a turn. Nothing sent."
    assert "--when-idle 300" in out and '"[ap:PROG2]" --max 540' in out and "peek --sid ses_w --index" in out
    opencode_queue(monkeypatch, claude, history, statuses=[{"ses_w": "busy"}, {"ses_w": "busy"}])
    code, out = run(capsys, "ses_w", "--file", claude.question, "--when-idle", 30, "--no-record")
    assert code == 0 and len(claude.prompts) == 1 and "s of --when-idle)" in out and "391." in out


@pytest.mark.parametrize("where,code", [("pending", 0), ("missing", 5)])
def test_a_lost_opencode_reply_is_read_back_by_its_own_id_and_never_resent(claude, capsys, monkeypatch, where, code):
    history = lambda mid: [{"id": mid, "type": "user"}, oc_say("msg_b", "391.", completed=2), {"id": "i", "type": "idle"}]
    opencode_queue(monkeypatch, claude, history)
    calls, looked = [], []

    def lost(sid, text, delivery, id=None, metadata=None):
        calls.append(id)
        claude.mid = id
        raise ConnectionResetError("the reply was lost")
    monkeypatch.setattr(oc_ask, "oc_prompt", lost)
    monkeypatch.setattr(oc_ask, "prompt_evidence", lambda sid, mid: looked.append(mid) or (where, None))
    got, out = run(capsys, "ses_w", "--file", claude.question, "--no-record")
    assert got == code and len(calls) == 1 and looked[0] == calls[0]
    assert ("391." in out) if code == 0 else ("NOT resent" in out and "📨" not in out)


def test_the_opencode_context_guard_reads_its_last_completed_reply(claude, capsys, monkeypatch):
    big = {**oc_say("msg_a", "Earlier.", completed=2), "tokens": {"input": 10, "cache": {"read": 700_000, "write": 0}}}
    opencode_queue(monkeypatch, claude, lambda mid: [big], session={
        "id": "ses_w", "model": {"providerID": "deepseek", "id": "deepseek-v4.1"}, "metadata": {"kind": "seat"}})
    monkeypatch.setattr(oc_seat, "catalog_window", lambda provider, model: 1_000_000)
    code, out = run(capsys, "ses_w", "--file", claude.question)
    assert code == 4 and not claude.prompts and "ses_w is at 70% of its window, past its land-by line (65%)" in out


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


def test_a_workers_question_is_labelled_as_its_own_and_kept_under_its_socket(claude, capsys):
    claude.asker = dict(WORKER)
    claude.receipts["m1"] = done("Yes: take reading B.")
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 0 and claude.sent[0][1].startswith("Question from worker on [ap:ASKER1] (not Dan).")
    kept = claude.recorded[0]
    assert kept["worker_socket"] == "[ap:ASKER1]" and "by worker on [ap:ASKER1]" in kept["body"]
    assert "💬 Q&A [ap:ASKER1] (asker's socket)" in out


def test_a_question_to_a_program_root_with_no_socket_is_kept_in_its_working_notes(claude, capsys, monkeypatch):
    monkeypatch.setattr(oc_ask, "resolve", lambda h: ("cc-1", "the current Conductor of [ap:PROG1]", None, "[ap:PROG1]"))
    claude.record = {**IDLE, "socket": None, "role": "conductor"}
    claude.receipts["m1"] = done("Reading B.")

    async def home(program):
        return "wn-uuid", f"📁 Working notes of {program}"
    monkeypatch.setattr(oc_steer, "program_record_home", home)
    code, out = run(capsys, "[ap:PROG1]", "--file", claude.question)
    assert code == 0 and claude.recorded[0]["worker_socket"] == "wn-uuid"
    assert "💬 Q&A 📁 Working notes of [ap:PROG1] → [ap:QA0001]" in out


@pytest.mark.parametrize("kind", ["conductor", "session"])
@pytest.mark.parametrize("home_handle", ["working-notes-uuid", "[ap:PROG1]"])
def test_a_conductor_or_its_fork_asking_the_launcher_keeps_qa_in_its_own_program(
        claude, capsys, monkeypatch, kind, home_handle):
    claude.asker = {"kind": kind, "conversation": "ses_conductor", "program": "[ap:PROG1]", "socket": None,
                    "result": None, "label": "Conductor -001 of [ap:PROG1]"}
    claude.record = {**IDLE, "role": "worker", "socket": None, "program": None,
                     "labels": {"kind": "fork", "fork_source": "manager"}}
    claude.receipts["m1"] = done("Dan asked to see the shape first.")
    homes = []

    async def home(program):
        homes.append(program)
        return home_handle, home_handle

    monkeypatch.setattr(oc_steer, "program_record_home", home)
    monkeypatch.setattr(oc_ask, "manager_dock", lambda *a: pytest.fail("the asker's program is its Q&A home"))
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 0 and homes == ["[ap:PROG1]"]
    assert claude.recorded[0]["worker_socket"] == home_handle
    assert f"💬 Q&A {home_handle} → [ap:QA0001]" in out
    assert not claude.pointers


def test_a_conductor_asking_its_own_worker_still_files_under_that_workers_socket(monkeypatch):
    who = {"kind": "conductor", "conversation": "ses_conductor", "program": "[ap:PROG1]", "socket": None}
    assert oc_ask.qa_home(who, "[ap:WORKER]", "[ap:PROG1]") == ("[ap:WORKER]", "[ap:WORKER]")


def test_a_manager_refusal_names_the_steer_that_asks_one(claude, capsys):
    claude.record = {**IDLE, "role": "Manager"}
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 4 and "oc.sh steer --manager --asks" in out and not claude.sent


@pytest.mark.parametrize('backend', ['claude', 'opencode'])
def test_t10_gone_live_target_is_refused_before_any_send(copies, claude, capsys, monkeypatch, backend):
    def forbidden(*args, **kwargs):
        pytest.fail('a gone conversation must not be sent, resumed or restored')
    for module, name in ((oc_claude, 'follow_up'), (oc_claude, 'steer'), (oc_steer, 'claude_send'),
                         (oc_ask, 'oc_prompt')):
        monkeypatch.setattr(module, name, forbidden)
    claude.record = {**IDLE, 'execution_id': EID, 'archived': {'at': 1790858096789}}
    monkeypatch.setattr(oc_ask, 'oc_session', lambda sid: (_ for _ in ()).throw(oc_error(404)))
    code, out = run(capsys, EID if backend == 'claude' else SID, '--file', claude.question)
    assert code == 4 and 'is no longer live: trimmed on 2026-10-01' in out
    assert "History's reduced copy remains; full original: none" in out and 'Nothing sent' in out
    assert 'oc.sh peek --sid' in out and not claude.sent


@pytest.mark.parametrize('backend,mid,expected', [('claude', 'input-3', 'second block'),
                                                ('opencode', 'ask-1', 'answer from History')])
def test_t10_rewait_after_trim_finds_native_id_and_records_the_copy(copies, claude, capsys, monkeypatch,
                                                                  backend, mid, expected):
    claude.record = {**IDLE, 'execution_id': EID, 'archived': {'at': 1790858096789}}
    claude.asker = {**WORKER, 'socket': '[ap:ASKER1]'}
    monkeypatch.setattr(oc_ask, 'oc_session', lambda sid: (_ for _ in ()).throw(oc_error(404)))
    code, out = run(capsys, EID if backend == 'claude' else SID, '--wait-on', mid, '--max', 0)
    assert code == 0 and expected in out and not claude.sent
    assert out.splitlines()[0].endswith("· History's reduced copy (trimmed 2026-10-01))")
    kept = claude.recorded[0]
    assert kept['worker_socket'] == '[ap:ASKER1]' and "History's reduced copy (trimmed 2026-10-01)" in kept['body']
    assert '**Question:**' in kept['body'] and 'uniquely' in kept['body']


@pytest.mark.parametrize('mid', ['missing-id', 'notice-1'])
def test_t10_history_question_missing_or_no_reply_needs_attention(copies, claude, capsys, monkeypatch, mid):
    monkeypatch.setattr(oc_ask, 'oc_session', lambda sid: (_ for _ in ()).throw(oc_error(404)))
    code, out = run(capsys, SID, '--wait-on', mid, '--max', 0)
    assert code == 4 and 'NEEDS ATTENTION' in out and "History's reduced copy" in out
    assert f'oc.sh peek --sid {SID} --index' in out and not claude.sent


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


def test_a_forks_question_to_a_program_is_kept_in_that_program_with_one_pointer_in_its_result(claude, capsys,
                                                                                             monkeypatch):
    conductor_of(monkeypatch)
    claude.asker = fork_of("248", "[ap:RES001]")
    claude.record = {**IDLE, "socket": None, "role": "conductor", "program": "[ap:PROG1]"}
    claude.receipts["m1"] = done("TAKE")
    code, out = run(capsys, "[ap:PROG1]", "--file", claude.question)
    assert code == 0 and [r["parent"] for r in claude.recorded] == ["wn-uuid"]   # in the program, not the Result
    assert claude.pointers == [("[ap:RES001]", '💬 Q&A [ap:QA0001] · asked [ap:PROG1] · "what is 17 times 23?"')]
    footer = out.splitlines()[-1]   # the handle the fork's TAKE line cites, where it can copy it
    assert footer.endswith("💬 Q&A 📁 Working notes of [ap:PROG1] → [ap:QA0001] · pointer in [ap:RES001]")
    code, out = run(capsys, "cc-1", "--wait-on", "m1", "--max", 0)   # collected again later: no second pointer
    assert code == 0 and len(claude.pointers) == 1 and "· pointer in [ap:RES001]" in out


def test_a_worker_asking_another_programs_worker_files_it_under_that_workers_socket(claude, capsys):
    claude.asker = dict(WORKER)   # a worker of [ap:PROG1]
    claude.record = {**IDLE, "socket": "[ap:OTHER1]", "program": "[ap:PROG2]"}
    claude.receipts["m1"] = done("Reading B.")
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 0 and [r["parent"] for r in claude.recorded] == ["[ap:OTHER1]"]
    assert claude.pointers == [("[ap:ASKER1]", '💬 Q&A [ap:QA0001] · asked [ap:PROG2] · "what is 17 times 23?"')]
    assert "💬 Q&A [ap:OTHER1] (asked socket in [ap:PROG2]) → [ap:QA0001]" in out


def test_inside_its_own_program_a_helpers_lead_and_no_record_are_as_before(claude, capsys, monkeypatch):
    claude.receipts["m1"] = done("Reading B.")
    claude.asker = dict(WORKER)   # a worker asking its own program's Conductor: under its own socket, no pointer
    claude.record = {**IDLE, "socket": None, "role": "conductor", "program": "[ap:prog1]"}
    run(capsys, "cc-1", "--file", claude.question)
    assert [r["parent"] for r in claude.recorded] == ["[ap:ASKER1]"] and not claude.pointers
    helper = oc_managers.identity_of({"conversation": "cc-help0001-0000", "backend": "claude", "manager": False,
                                      "numbers": []}, {"role": "helper", "parent": "cc-1", "socket": "[ap:HELP01]"})
    claude.asker, claude.recorded = helper, []   # a helper asking its lead by id: as before, though it has no program
    claude.record = {**IDLE, "program": "[ap:PROG1]"}
    run(capsys, "cc-1", "--file", claude.question)
    assert [r["parent"] for r in claude.recorded] == ["[ap:HELP01]"] and not claude.pointers
    claude.asker, claude.recorded = fork_of("248", "[ap:RES001]"), []   # --no-record: nothing, no pointer
    code, out = run(capsys, "cc-1", "--file", claude.question, "--no-record")
    assert code == 0 and not claude.recorded and not claude.pointers and "no Q&A (--no-record)" in out


def test_a_failed_pointer_warns_once_and_never_fails_the_ask(claude, capsys, monkeypatch):
    conductor_of(monkeypatch)
    claude.asker = fork_of("248", "[ap:RES001]")
    claude.record = {**IDLE, "socket": None, "role": "conductor", "program": "[ap:PROG1]"}
    claude.receipts["m1"] = done("391.")

    def broken(handle, line):
        raise RuntimeError("concurrent_edit_detected")
    monkeypatch.setattr(oc_ask, "append_line", broken)
    code, out = run(capsys, "[ap:PROG1]", "--file", claude.question)
    assert code == 0 and "391." in out and out.count("⚠️") == 1
    assert "⚠️ the 💬 Q&A pointer line could not be appended to [ap:RES001] (concurrent_edit_detected)" in out
    assert out.splitlines()[-1].endswith("→ [ap:QA0001]")


def test_a_qa_recorded_only_when_the_answer_lands_gets_its_pointer_then(claude, capsys, monkeypatch):
    conductor_of(monkeypatch)
    claude.asker = fork_of("248", "[ap:RES001]")
    claude.record = {**IDLE, "socket": None, "role": "conductor", "program": "[ap:PROG1]"}
    claude.receipts["m1"] = done("391.")
    real = oc_ask.capture
    calls = []

    def flaky(parent, sid, name, body):   # the send's capture fails; the answer's succeeds
        calls.append(parent)
        if len(calls) == 1:
            raise RuntimeError("daemon busy")
        return real(parent, sid, name, body)
    monkeypatch.setattr(oc_ask, "capture", flaky)
    code, out = run(capsys, "[ap:PROG1]", "--file", claude.question)
    assert code == 0 and calls == ["wn-uuid", "wn-uuid"]
    assert claude.pointers == [("[ap:RES001]", '💬 Q&A [ap:QA0001] · asked [ap:PROG1] · "what is 17 times 23?"')]
    assert out.splitlines()[-1].endswith("→ [ap:QA0001] · pointer in [ap:RES001]")


def test_no_reply_marks_the_waiting_qa(claude, capsys):
    claude.receipts["m1"] = {"status": "cancelled", "acknowledged": True, "completed": False, "results": []}
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 4 and "💬 Q&A [ap:QA0001] updated" in out
    handle, body = claude.edits[-1]
    assert handle == "[ap:QA0001]" and "⚠️ No answer: the question's receipt is cancelled" in body


# ------------------------------------------------------------------ an own-turn answer: every reply text of that turn

def say_with_tool(ms, text, mid="r"):
    return {"id": mid, "type": "assistant", "time": {"created": ms},
            "content": [{"type": "text", "text": text}, {"type": "tool", "name": "Bash", "state": {"status": "completed"}}]}


def test_own_turn_answer_keeps_a_long_reply_written_beside_a_tool_call_then_the_short_final(claude, capsys):
    """Dan's case: the meaningful reply sits beside a last check's tool call; the turn's result is one closing line."""
    claude.receipts["m1"] = done("Checked: all good.")
    claude.transcript = [{"id": "m0", "type": "user", "text": "an earlier job"},
                         say_with_tool(10, "Earlier job text, before the question.", "r0"),
                         {"id": "m1", "type": "user", "text": oc_ask.compose("what is 17 times 23?")},
                         {"id": "r1", "type": "assistant", "time": {"created": 20},
                          "content": [{"type": "reasoning", "text": "thinking, never part of the answer"}]},
                         say_with_tool(21, "## The answer\n\n17 × 23 = 391, because 17 × 20 + 17 × 3.", "r2"),
                         {"id": "r3", "type": "assistant", "time": {"created": 22},
                          "content": [{"type": "text", "text": "Checked: all good."}]}]
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 0 and "17 × 23 = 391, because" in out and "Checked: all good." in out
    assert out.index("*assistant message 0*") < out.index("17 × 23 = 391") < out.index("*assistant message final*") \
        < out.index("Checked: all good.")
    assert "Earlier job text" not in out and "thinking, never" not in out
    handle, body = claude.edits[-1]   # the Q&A carries the whole turn too
    assert handle == "[ap:QA0001]" and "17 × 23 = 391, because" in body and "*assistant message final*" in body


def test_own_turn_answer_is_the_result_alone_when_it_is_the_only_text_or_the_transcript_trails(claude, capsys):
    claude.receipts["m1"] = done("17 × 23 = 391.")
    claude.transcript = [{"id": "m1", "type": "user", "text": "q"},
                         {"id": "r1", "type": "assistant", "time": {"created": 2},
                          "content": [{"type": "text", "text": "17 × 23 = 391."}]}]
    code, out = run(capsys, "cc-1", "--file", claude.question, "--no-record")
    assert code == 0 and "17 × 23 = 391." in out and "assistant message" not in out
    claude.transcript = [{"id": "m1", "type": "user", "text": "q"}, say_with_tool(2, "Looking it up first.")]
    code, out = run(capsys, "cc-1", "--file", claude.question, "--no-record")   # the result not written there yet
    assert code == 0 and out.index("Looking it up first.") < out.index("*assistant message final*") \
        < out.index("17 × 23 = 391.")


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


def test_opencode_own_turn_answer_is_every_reply_once_the_turn_closes(claude, capsys, monkeypatch):
    history = [oc_say("msg_a", "Earlier work.", completed=2), {"id": "msg_Q", "type": "user", "text": "q"},
               oc_say("msg_b", "17 × 23 = 391, worked out in full.", streamed=2, completed=3),
               oc_say("msg_c", "Done.", streamed=4, completed=5), {"id": "msg_i", "type": "idle"}]
    opencode_idle(monkeypatch, claude, history)   # idle at send: the question starts its own turn
    code, out = run(capsys, "ses_w", "--file", claude.question)
    assert code == 0 and "(idle)" in out and "Earlier work." not in out and claude.sent == [("prompt", "queue")]
    assert out.index("17 × 23 = 391, worked out in full.") < out.index("*assistant message final*") < out.index("Done.")


def test_opencode_own_turn_still_replying_at_the_deadline_is_not_yet(claude, capsys, monkeypatch):
    history = [{"id": "msg_Q", "type": "user", "text": "q"}, oc_say("msg_b", "Part of it.", streamed=2)]
    opencode_idle(monkeypatch, claude, history)
    looks = iter([(True, {})])   # idle at send; from then on its turn on the question is still running
    monkeypatch.setattr(oc_ask, "oc_status", lambda: next(looks, (True, {"ses_w": "busy"})))
    code, out = run(capsys, "ses_w", "--file", claude.question, "--max", 0, "--no-record")
    assert code == 2 and "replying; its turn on the question is still running" in out


def test_opencode_own_turn_stops_at_the_next_prompt(claude, capsys, monkeypatch):
    history = [{"id": "msg_Q", "type": "user", "text": "q"}, oc_say("msg_b", "The answer.", streamed=2),
               {"id": "msg_N", "type": "user", "text": "the next prompt"}, oc_say("msg_c", "Next job.", streamed=4)]
    opencode_idle(monkeypatch, claude, history)
    code, out = run(capsys, "ses_w", "--file", claude.question, "--no-record")
    assert code == 0 and "The answer." in out and "Next job." not in out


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


def test_u06_wait_on_bypasses_resolve_for_retired_receipt_owner(claude, capsys, monkeypatch):
    """C16: --wait-on checks BEFORE resolve(a.target) so re-attaching a retired/ended receipt owner never redirects."""
    RETIRED = "cc-0b902e77-1111-4000-8000-000000000127"
    claude.record = {**IDLE, "execution_id": RETIRED}
    claude.receipts["m-wait-1"] = done("Answer from the retired owner's receipt.")

    def must_not_call_resolve(handle):
        raise AssertionError(f"--wait-on MUST NOT call resolve({handle!r})!")

    monkeypatch.setattr(oc_ask, "resolve", must_not_call_resolve)
    monkeypatch.setattr(oc_ask, "_resolve_full", must_not_call_resolve)
    code, out = run(capsys, RETIRED, "--wait-on", "m-wait-1", "--no-record")
    assert code == 0
    assert "Answer from the retired owner's receipt." in out


def test_u06_when_idle_revalidates_before_send_and_follows_handover(claude, capsys, monkeypatch):
    """During --when-idle wait on a logical address, handover switches target before native Send (never hits retired)."""
    from engine.seats import ResolveStatus, address as addr_mod

    OLD = "cc-11111111-1111-4000-8000-000000000001"
    NEW = "cc-22222222-2222-4000-8000-000000000002"
    state_by_id = {
        OLD: {**MID_TURN, "execution_id": OLD, "program": "[ap:PROG1]", "role": "conductor"},
        NEW: {**IDLE, "execution_id": NEW, "program": "[ap:PROG1]", "role": "conductor"},
    }
    sent_to = []
    calls = {"n": 0}

    def resolve_full(handle):
        calls["n"] += 1
        if calls["n"] == 1:
            return addr_mod.Resolved(handle, "program", target="[ap:PROG1]", status=ResolveStatus.LIVE,
                                     session=OLD, canonical="program:[ap:PROG1]", program="[ap:PROG1]")
        # On lap 2 / pre-admission revalidation: OLD retired, NEW is now live Conductor!
        state_by_id[OLD] = {**IDLE, "execution_id": OLD, "program": "[ap:PROG1]", "role": "conductor"}
        return addr_mod.Resolved(handle, "program", target="[ap:PROG1]", status=ResolveStatus.LIVE,
                                 session=NEW, canonical="program:[ap:PROG1]", program="[ap:PROG1]",
                                 redirect_note=f"handover to {NEW}")

    def call(method, **p):
        if method == "state":
            return state_by_id[p["execution_id"]]
        if method == "get_context_usage":
            return claude.context
        return claude.receipts.get(p["message_uuid"])

    claude.host.call = call
    claude.receipts["m-new"] = done("Answered by NEW Conductor.")

    def follow_up(eid, text, **k):
        sent_to.append(eid)
        return {"message_uuid": "m-new", "resumed": False}

    monkeypatch.setattr(oc_claude, "follow_up", follow_up)
    monkeypatch.setattr(oc_ask, "_resolve_full", resolve_full)

    code, out = run(capsys, "program:[ap:PROG1]", "--file", claude.question, "--when-idle", "30", "--no-record")
    assert code == 0
    assert sent_to == [NEW]
    assert "Answered by NEW Conductor." in out
