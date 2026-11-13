"""oc_ask (`oc.sh ask`), offline: a scripted Claude host record and receipts, OpenCode's calls patched. Covers the waiter
rule (own turn → every reply text of that turn, the receipt's result last, on both backends; mid-turn → the first reply
after delivered_at, not the turn's job-end result; OpenCode mid-turn → the first completed assistant message with text
after the question's msg_, fused with the job's end), a
not-yet that re-waits on the same receipt without resending, a Manager refused on both backends, the large-answer
spill, resolving a socket and a program root, and the 💬 Q&A: the `📨 sent` line, written as waiting at send and filled
in by whoever collects the answer, its homes (asker's socket, a fork's Result, the target's socket, Working notes, the
asking Manager's session Dock) and a Manager's pointer."""
import asyncio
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


@pytest.fixture
def claude(monkeypatch, tmp_path):
    env = SimpleNamespace(record=dict(IDLE), receipts={}, sent=[], recorded=[], transcript=[], edits=[], stamps=[],
                          asker={"conversation": None, "backend": None, "manager": None, "numbers": [], "kind": "unknown"})
    host = SimpleNamespace(health={"implemented": ["steer"], "escalations_at_send": "recorded"},
                           call=lambda method, **p: env.record if method == "state" else env.receipts.get(p["message_uuid"]))
    monkeypatch.setattr(oc_claude, "connect", lambda **k: host)
    monkeypatch.setattr(oc_backend, "resolve_claude_id", lambda h, host, **k: h)
    monkeypatch.setattr(oc_claude, "follow_up", lambda eid, text, **k: env.sent.append(("follow_up", text))
                        or {"message_uuid": "m1", "resumed": False})
    monkeypatch.setattr(oc_claude, "steer", lambda host, eid, gen, text, **k: env.sent.append(("steer", text))
                        or {"message_uuid": "m2"})
    monkeypatch.setattr(oc_claude, "context_of", lambda eid, host: {"line": "context: 9,000 / 1,000,000 (1%) · measured: x"})
    monkeypatch.setattr(oc_claude_view, "messages", lambda eid: env.transcript)
    monkeypatch.setattr(oc_ask, "load_config", lambda: {"manager_session": "250"})
    monkeypatch.setattr(oc_ask, "asker", lambda: dict(env.asker))   # never this test run's own session
    monkeypatch.setattr(oc_ask, "POLL", 0.0)

    async def record(*a, **k):
        env.recorded.append({**k, "parent": a[0]})
        return f'{{"success": true, "ap_id": "QA{len(env.recorded):04d}"}}'
    monkeypatch.setattr(oc_steer, "record_steer", record)
    monkeypatch.setattr(oc_ask, "edit_note", lambda handle, note: env.edits.append((handle, note)))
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
    assert code == 0 and "17 × 23 = 391." in out and "was idle" in out and "context: 9,000" in out
    assert [kind for kind, _ in claude.sent] == ["follow_up"]
    assert claude.sent[0][1].startswith("Dan's question (relayed by Manager-Session-250). A question only:")
    lines = out.splitlines()   # sent → its one line first: the receipt and the exact re-attach command
    assert lines[0] == f"📨 sent to cc-1 · was idle · receipt m1 · re-attach: {oc_ask.OC_ASK} cc-1 --wait-on m1 --max 540"
    pending = claude.recorded[0]   # the Q&A is written at send, waiting, then filled in with the answer
    assert len(claude.recorded) == 1 and pending["worker_socket"] == "[ap:SOCK1]" and pending["name"].startswith("💬 Q&A · ")
    assert "⏳ waiting for the answer" in pending["body"] and "--wait-on m1" in pending["body"]
    assert "17 × 23 = 391." not in pending["body"]
    handle, body = claude.edits[-1]
    assert handle == "[ap:QA0001]" and "17 × 23 = 391." in body and "[ap:QA0001]" in out
    assert next(line for line in lines if line.startswith("💬 cc-1")).endswith(' · live') and ' · live · ' in body


def test_mid_turn_answer_is_the_first_reply_after_delivery_not_the_job_end(claude, capsys):
    claude.record = dict(MID_TURN)
    claude.receipts["m2"] = {"kind": "steer", "status": "completed", "delivered": True, "delivered_at": 1000.0,
                             "completed": True, "results": [{"result": "8498461a JOB DONE"}]}
    say = lambda ms, text: {"type": "assistant", "time": {"created": ms}, "content": [{"type": "text", "text": text}]}
    claude.transcript = [say(995_000, "Running the first command."),
                         say(1_003_000, "19 × 21 = 399.\n\nNext step, the second command:"),
                         say(1_005_000, "8498461a JOB DONE")]
    code, out = run(capsys, "cc-1", "--file", claude.question, "--no-record")
    assert code == 0 and [kind for kind, _ in claude.sent] == ["steer"]
    assert "19 × 21 = 399." in out and "JOB DONE" not in out and "Running the first" not in out
    assert "was mid-turn" in out and not claude.recorded


def test_not_yet_rewaits_on_the_same_receipt_and_never_resends(claude, capsys):
    claude.receipts["m1"] = {"status": "acknowledged", "acknowledged": True, "completed": False, "results": []}
    code, out = run(capsys, "cc-1", "--file", claude.question, "--max", 0)
    assert code == 2 and "--wait-on m1" in out and len(claude.sent) == 1
    assert "Its 💬 Q&A [ap:QA0001] waits for the answer." in out and not claude.edits
    claude.receipts["m1"] = done("17 × 23 = 391.")
    code, out = run(capsys, "cc-1", "--wait-on", "m1", "--max", 0)
    assert code == 0 and "17 × 23 = 391." in out and len(claude.sent) == 1   # the question was sent once only
    assert "📨" not in out and len(claude.recorded) == 1   # a re-wait sends nothing and fills the same Q&A in
    handle, body = claude.edits[-1]   # the question read back off the receipt, without the fixed wording
    assert handle == "[ap:QA0001]" and "Q&A recorded under [ap:SOCK1] → [ap:QA0001]" in out
    assert "was idle" in body   # the state at send, kept in the ledger
    assert "**Question:**\n\nwhat is 17 times 23?\n\n**Answer:**" in body and "Dan's question" not in body


def test_a_manager_is_refused_on_both_backends(claude, capsys, monkeypatch):
    claude.record = {**IDLE, "role": "Manager"}
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 4 and "Manager conversation" in out and not claude.sent
    monkeypatch.setattr(oc_ask, "oc_session", lambda sid: {"id": sid, "agent": "manager", "metadata": None})
    monkeypatch.setattr(oc_ask, "oc_prompt", lambda *a, **k: pytest.fail("a Manager must never be sent anything"))
    code, out = run(capsys, "ses_m", "--file", claude.question)
    assert code == 4 and "Manager conversation" in out


def test_opencode_answer_is_the_first_finished_reply_after_the_question_even_fused(claude, capsys, monkeypatch):
    say = lambda mid, text, **t: {"id": mid, "type": "assistant", "content": [{"type": "text", "text": text}],
                                  "time": {"created": 1, **t}, "tokens": {"input": 10, "cache": {"read": 31_000, "write": 0}}}
    # Final text = its model output has finished (`streamed`), not the step's `completed`, which waits on its command.
    history = [say("msg_a", "Earlier work.", completed=2), {"id": "msg_Q", "type": "user", "text": "q"},
               say("msg_b", "17 × 23 ="), say("msg_c", "17 × 23 = 391.\n\nJOB DONE", streamed=2)]
    monkeypatch.setattr(oc_ask, "oc_session", lambda sid: {"id": sid, "agent": "quick-ds41-flash", "title": "probe",
                                                           "metadata": {"kind": "seat", "socket": "[ap:SOCK2]"}})
    monkeypatch.setattr(oc_ask, "oc_status", lambda: (True, {"ses_w": "busy"}))
    monkeypatch.setattr(oc_ask, "oc_prompt", lambda sid, text, delivery, metadata=None: claude.sent.append(
        ("prompt", delivery)) or claude.stamps.append(metadata["stamp"]) or (200, {"id": "msg_Q"}))
    monkeypatch.setattr(oc_ask, "confirm_prompt", lambda sid, mid: ("pending", "pending"))
    monkeypatch.setattr(oc_ask, "oc_recent_messages", lambda sid, n: list(reversed(history)))
    code, out = run(capsys, "ses_w", "--file", claude.question)
    assert code == 0 and claude.sent == [("prompt", "steer")]
    assert "17 × 23 = 391.\n\nJOB DONE" in out and "Earlier work." not in out and "context 31,010 tokens" in out
    assert claude.recorded[0]["worker_socket"] == "[ap:SOCK2]"


def test_a_large_answer_spills_to_a_file_and_prints_its_start(tmp_path, monkeypatch):
    monkeypatch.setattr(oc_ask, "SPILL_DIR", tmp_path)
    text, lines = "FIRST LINE\n" + "x" * 50_000, []
    path = oc_ask.print_answer(text, "cc-12345678-aaaa", out=lines.append)
    assert lines[0] == text[:oc_ask.SPILL_HEAD] and path in lines[1] and "characters in all" in lines[1]
    assert open(path, encoding="utf-8").read() == text + "\n"
    assert oc_ask.print_answer("short", "cc-1", out=lines.append) is None and lines[-1] == "short"


def test_resolves_a_socket_to_its_newest_session_and_a_program_root_to_its_conductor(monkeypatch):
    monkeypatch.setattr(oc_ask, "oc_status", lambda: (True, {}))
    monkeypatch.setattr(oc_ask, "oc_sessions", lambda: [])
    rows = {"[ap:SOCK1]": [(2, "cc-new", "idle", "worker", ""), (1, "cc-old", "idle", "worker", "")]}
    monkeypatch.setattr(oc_seat, "socket_rows", lambda socket, sessions, ok, status: rows.get(socket, []))

    async def conductor(program):
        return ("ses_cond", 3) if program == "[ap:PROG1]" else None
    monkeypatch.setattr(oc_ask, "current_conductor", conductor)
    assert oc_ask.resolve("[ap:SOCK1]") == ("cc-new", "the newest of 2 session(s) on [ap:SOCK1]", "[ap:SOCK1]", None)
    assert oc_ask.resolve("[ap:PROG1]") == ("ses_cond", "the current Conductor of [ap:PROG1] (registry row -003)", None,
                                            "[ap:PROG1]")
    assert oc_ask.resolve("ses_x") == ("ses_x", "", None, None)
    with pytest.raises(oc_ask.Refused):
        oc_ask.resolve("[ap:NOTHING]")
    assert asyncio.run(conductor("[ap:NOTHING]")) is None


# ------------------------------------------------------------------------------------ who asks, and where it is kept

import oc_managers  # noqa: E402

WORKER = oc_managers.identity_of({"conversation": "cc-0a0b0c0d-1111", "backend": "claude", "manager": False,
                                  "numbers": []}, {"role": "worker", "program": "[ap:PROG1]", "socket": "[ap:ASKER1]"})


def test_both_heads_ask_for_the_answer_first_and_read_back_whole():
    dan, mine = oc_ask.compose("what is 17 times 23?"), oc_ask.compose("what is 17 times 23?", WORKER)
    assert dan.startswith("Dan's question (relayed by Manager-Session-") or dan.startswith("Dan's question (relayed by the")
    assert mine.startswith("Question from worker on [ap:ASKER1] (not Dan). A question only: answer it here")
    for message in (dan, mine):
        assert "Put your whole answer in your first reply text" in message.split("\n\n")[0]
        assert oc_ask.question_of(message) == "what is 17 times 23?"
    assert oc_ask.question_of("Question from nobody, really") == "Question from nobody, really"


def test_a_workers_question_is_labelled_as_its_own_and_kept_under_its_socket(claude, capsys):
    claude.asker = dict(WORKER)
    claude.receipts["m1"] = done("Yes: take reading B.")
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 0 and claude.sent[0][1].startswith("Question from worker on [ap:ASKER1] (not Dan).")
    kept = claude.recorded[0]
    assert kept["worker_socket"] == "[ap:ASKER1]" and "by worker on [ap:ASKER1]" in kept["body"]
    assert "Q&A recorded under [ap:ASKER1] (the asker's socket)" in out


def test_a_question_to_a_program_root_with_no_socket_is_kept_in_its_working_notes(claude, capsys, monkeypatch):
    monkeypatch.setattr(oc_ask, "resolve", lambda h: ("cc-1", "the current Conductor of [ap:PROG1]", None, "[ap:PROG1]"))
    claude.record = {**IDLE, "socket": None, "role": "conductor"}
    claude.receipts["m1"] = done("Reading B.")

    async def home(program):
        return "wn-uuid", f"📁 Working notes of {program}"
    monkeypatch.setattr(oc_steer, "program_record_home", home)
    code, out = run(capsys, "[ap:PROG1]", "--file", claude.question)
    assert code == 0 and claude.recorded[0]["worker_socket"] == "wn-uuid"
    assert "Q&A recorded under 📁 Working notes of [ap:PROG1] → [ap:QA0001]" in out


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
    assert out.splitlines()[0].endswith(" · History's reduced copy (trimmed 2026-10-01)")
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
    assert out.startswith("📨 sent to cc-1 · was idle · receipt m1 · re-attach: ") and "--wait-on m1" in out
    assert len(claude.recorded) == 1 and "⏳" in claude.recorded[0]["body"] and not claude.edits
    claude.asker = dict(WORKER)   # collected later by someone else: the Q&A keeps its asker and its home
    claude.receipts["m1"] = done("391.")
    code, out = run(capsys, "cc-1", "--wait-on", "m1", "--max", 0)
    assert code == 0 and len(claude.recorded) == 1 and claude.edits[-1][0] == "[ap:QA0001]"
    assert "Q&A recorded under [ap:SOCK1] → [ap:QA0001]" in out and "by worker" not in claude.edits[-1][1]
    code, out = run(capsys, "cc-1", "--wait-on", "m1", "--max", 0)   # collected again: reported, never rewritten
    assert code == 0 and len(claude.edits) == 1 and "Q&A recorded under [ap:SOCK1] → [ap:QA0001]" in out


def test_a_manager_asking_a_socketless_session_files_it_in_its_session_dock(claude, capsys, docks):
    claude.asker = dict(MANAGER)
    claude.record = {**IDLE, "socket": None}   # a fork, or any other session with no socket
    claude.receipts["m1"] = done("391.")
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 0 and [r["parent"] for r in claude.recorded] == ["dock-250"]   # no pointer: it is in the Dock
    assert docks == [("250", False)] and "Q&A recorded under Manager-Session-250's Dock → [ap:QA0001]" in out


def test_no_certain_session_dock_still_answers_and_records_nothing(claude, capsys, docks, monkeypatch):
    claude.asker = dict(MANAGER)
    claude.record = {**IDLE, "socket": None}
    claude.receipts["m1"] = done("391.")
    monkeypatch.setattr(oc_ask, "load_config", lambda: {"manager_session": "249"})   # stale: not the newest Dock
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 0 and "391." in out and not claude.recorded
    assert "Q&A not recorded (no socket, and no certain Manager-Session-249 Dock)" in out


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
    assert "Q&A recorded under [ap:RES001] (the asking fork's result)" in out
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
    claude.asker, claude.recorded = dict(WORKER), []   # not a Manager: no pointer
    run(capsys, "cc-1", "--file", claude.question)
    assert [r["parent"] for r in claude.recorded] == ["[ap:ASKER1]"]


def test_no_record_writes_nothing_at_send(claude, capsys, docks):
    claude.asker = dict(MANAGER)
    claude.record = {**IDLE, "program": "[ap:U3GPQ3]"}
    claude.receipts["m1"] = done("391.")
    code, out = run(capsys, "cc-1", "--file", claude.question, "--no-record")
    assert code == 0 and out.startswith("📨 sent") and out.splitlines()[0].endswith("--no-record")
    assert not claude.recorded and not claude.edits and not docks and oc_ask.ledger_read("cc-1", "m1") is None


def test_no_reply_marks_the_waiting_qa(claude, capsys):
    claude.receipts["m1"] = {"status": "cancelled", "acknowledged": True, "completed": False, "results": []}
    code, out = run(capsys, "cc-1", "--file", claude.question)
    assert code == 4 and "Its 💬 Q&A [ap:QA0001] says so." in out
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
    assert out.index("*Written along the way:*") < out.index("17 × 23 = 391") < out.index("*Final reply:*") \
        < out.index("Checked: all good.")
    assert "Earlier job text" not in out and "thinking, never" not in out
    handle, body = claude.edits[-1]   # the Q&A carries the whole turn too
    assert handle == "[ap:QA0001]" and "17 × 23 = 391, because" in body and "*Final reply:*" in body


def test_own_turn_answer_is_the_result_alone_when_it_is_the_only_text_or_the_transcript_trails(claude, capsys):
    claude.receipts["m1"] = done("17 × 23 = 391.")
    claude.transcript = [{"id": "m1", "type": "user", "text": "q"},
                         {"id": "r1", "type": "assistant", "time": {"created": 2},
                          "content": [{"type": "text", "text": "17 × 23 = 391."}]}]
    code, out = run(capsys, "cc-1", "--file", claude.question, "--no-record")
    assert code == 0 and "17 × 23 = 391." in out and "Final reply" not in out
    claude.transcript = [{"id": "m1", "type": "user", "text": "q"}, say_with_tool(2, "Looking it up first.")]
    code, out = run(capsys, "cc-1", "--file", claude.question, "--no-record")   # the result not written there yet
    assert code == 0 and out.index("Looking it up first.") < out.index("*Final reply:*") < out.index("17 × 23 = 391.")


def test_own_turn_text_after_the_next_prompt_is_never_part_of_the_answer():
    messages = [{"id": "q", "type": "user", "text": "q"}, say_with_tool(1, "A."),
                {"id": "q2", "type": "user", "text": "the next prompt"}, say_with_tool(3, "Not the answer.")]
    assert oc_ask.turn_texts(messages, "q") == ["A."] and oc_ask.turn_texts(messages, "absent") == []
    assert oc_ask.turn_answer(lambda: messages, "q", "A.") == "A."
    assert oc_ask.turn_answer(lambda: (_ for _ in ()).throw(OSError("gone")), "q", "Final.") == "Final."
    assert oc_ask.combined(["  one ", "", "two"]).startswith("*Written along the way:*\n\none\n\n---")


def opencode_idle(monkeypatch, claude, history, status=None):
    monkeypatch.setattr(oc_ask, "oc_session", lambda sid: {"id": sid, "agent": "quick-ds41-flash", "title": "probe",
                                                           "metadata": {"kind": "seat", "socket": "[ap:SOCK2]"}})
    monkeypatch.setattr(oc_ask, "oc_status", lambda: (True, dict(status or {})))
    monkeypatch.setattr(oc_ask, "oc_prompt", lambda sid, text, delivery, metadata=None: claude.sent.append(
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
    assert code == 0 and "was idle" in out and "Earlier work." not in out
    assert out.index("17 × 23 = 391, worked out in full.") < out.index("*Final reply:*") < out.index("Done.")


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
