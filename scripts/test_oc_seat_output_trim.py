"""Focused output-trim tests for Wave 1 piece C1 (`seat info`, `seat wait`, `fork-self`, `seat --help`)."""
from __future__ import annotations

import io
from contextlib import nullcontext, redirect_stdout
from types import SimpleNamespace
from types import SimpleNamespace

import oc_agy
import oc_claude
import oc_seat
import seat_turn
from engine.seats import forks as fork_reports
from engine.store import Store
from seat_turn import TurnEnd
from test_turn_end_on_card import phase_card


EID_AGY = "agy-44444444-4444-4444-8444-444444444444"
EID_CC = "cc-11111111-1111-4111-8111-111111111111"


def commit_report(fork, receipt):
    """One committed seats_fork_reports row in the test's own engine store."""
    with Store.open() as store:
        return fork_reports.ForkReports(store).record(
            fork, manager_session_num=219, manager_session_id=EID_CC, fork_kind="quick_fork",
            route_kind="done", receipt_ap=receipt,
            programs=[{"disposition": "none", "program_ap": None, "note": "Answered directly."}])


MID = "66666666-6666-4666-8666-666666666666"


class FakeAgyHost:
    health = {
        "protocol_version": 1,
        "antigravity_interface": 1,
        "antigravity_operations": ["state", "card", "select", "changes", "turn_reply", "context"],
    }

    def __init__(self, record: dict, reply: dict | None = None):
        self.record = record
        self.reply = reply
        self.calls: list[tuple[str, dict]] = []

    def _stored_card(self):
        phase = self.record.get("phase", "done")
        card = phase_card(phase, "neon", self.record["execution_id"])
        card.update(generation=self.record.get("generation", 1), native_id=self.record.get("native_session_id"),
                    version=1)
        card["episode"]["input"] = self.record.get("last_input_uuid")
        if phase == "attention" and self.record.get("reasons"):
            card["episode"]["outcome"] = "succeeded"
            card["faults"] = [{"code": "delivery_incomplete", "detail": r} for r in self.record["reasons"]]
        return {**self.record, "card1": card, "version": 1, "card_version": 1}

    def call(self, method: str, **params):
        self.calls.append((method, dict(params)))
        assert method == "antigravity"
        op = params["operation"]
        if op == "card":
            return {"card": self._stored_card(), "store": "fixture", "version": 1,
                    "card_version": 1, "writer": {"tick_age_ms": 1}}
        if op == "select":
            return {"rows": [self.record], "has_more": False}
        if op == "receipt":
            return None
        if op == "changes":
            return {"rows": [self._stored_card()], "store": "fixture", "version": 1,
                    "has_more": False, "writer": {"tick_age_ms": 1}}
        if op == "state":
            return self.record
        if op == "turn_reply":
            return self.reply
        if op == "context":
            return self.record.get("context")
        if op == "delivery":
            return {"results": [], "has_more": False}
        raise AssertionError(f"unexpected op {op}")


def _agy_record(*, phase="attention", reasons=None, complete=False, req_inc=True):
    return {
        "execution_id": EID_AGY,
        "native_session_id": "55555555-5555-4555-8555-555555555555",
        "generation": 2,
        "socket": "[ap:SOCK1]",
        "program": "[ap:PROG1]",
        "cwd": "/retained/workspace",
        "labels": {"title": "[ap:PROG1]-001 · Worker task"},
        "choices": {
            "requested_model": "gemini-4-neon",
            "requested_effort": "xhigh",
            "applied_model": "gemini-4-neon",
            "applied_effort": "xhigh",
        },
        "first_launched_at": 1796645000.0,
        "last_input_at": 1796645100.0,
        "last_input_uuid": MID,
        "pending_message_uuids": [],
        "phase": phase,
        "reasons": reasons if reasons is not None else [
            "historical delivery retained; a later native checkpoint changed current residency",
            "historical delivery retained; a later native checkpoint changed current residency",
            "native checkpoint changed inline result residency",
            "native checkpoint changed inline result residency",
            "native checkpoint changed inline result residency",
            "native checkpoint changed inline result residency",
        ],
        "owner": "owned",
        "durability": "verified",
        "own_turn": "idle",
        "tasks": {"coverage": "complete", "items": []},
        "wake_pending": False,
        "fully_idle": True,
        "active_response": None,
        "usage": {"invocation": {"step_index": 42}, "as_of": 1796645400.0},
        "context": {
            "ok": True,
            "occupancy": 120000,
            "planning_reference": {"tokens": 498303},
            "advisory": {"fraction_used": 120000 / 498303, "target_fraction": 0.90},
        },
        "delivery": {
            "complete": complete,
            "required_incomplete": req_inc,
            "total_results": 6,
            "incomplete_result_ids": [f"result-{i}" for i in range(6)] if req_inc else [],
            "states": {"compacted": 6} if req_inc else {"delivered": 6},
            "observation_pending": False,
        },
    }


def test_seat_info_neon_dedupes_reasons_omits_diagnostics_and_supports_tail(monkeypatch):
    rec = _agy_record()
    host = FakeAgyHost(rec, reply={"completed": True, "text": "PREFIX " + "Final Neon answer."})
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: host)
    monkeypatch.setattr(seat_turn, "_host_client", lambda: host)
    import oc_meta
    from engine.room import Room
    room = SimpleNamespace(
        session=lambda sid, **kwargs: {"ok": True, "data": {
            "id": sid, "backend": "antigravity", "state": "open", "phase": rec["phase"],
            "context": rec["context"]}},
        store=SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(oc_meta, "open_room", lambda: nullcontext(room))
    monkeypatch.setattr(Room, "open", lambda: room)

    buf = io.StringIO()
    with redirect_stdout(buf):
        assert oc_seat.main(["info", EID_AGY]) == 0
    out = buf.getvalue()
    assert "historical delivery retained; a later native checkpoint changed current residency (×2)" in out
    assert "native checkpoint changed inline result residency (×4)" in out
    assert out.count("native checkpoint changed inline result residency") == 1
    assert "--- diagnostics ---" not in out
    assert "🛎️" not in out
    assert "choices:" not in out and "hook_coverage:" not in out
    assert "socket=[ap:SOCK1]" in out and "model=gemini-4-neon · xhigh" in out
    assert "120,000 / 498,303" in out
    assert "⚠️ delivery: incomplete (6/6: compacted=6) · --diagnostics" in out
    assert "Final Neon answer." not in out
    assert [p["operation"] for _, p in host.calls] == ["card", "select", "receipt"]

    # --tail N fetches committed turn_reply for Neon (fixes audit §5 / D6)
    host.calls.clear()
    buf2 = io.StringIO()
    with redirect_stdout(buf2):
        assert oc_seat.main(["info", EID_AGY, "--tail", "18"]) == 0
    out2 = buf2.getvalue()
    assert "---\nFinal Neon answer." in out2
    assert "PREFIX" not in out2
    assert [p["operation"] for _, p in host.calls] == ["card", "select", "receipt", "turn_reply"]

    # --diagnostics includes raw host records
    host.calls.clear()
    buf3 = io.StringIO()
    with redirect_stdout(buf3):
        assert oc_seat.main(["info", EID_AGY, "--diagnostics"]) == 0
    out3 = buf3.getvalue()
    assert "--- diagnostics ---" in out3 and "choices:" in out3 and "delivery:" in out3


def test_seat_info_neon_healthy_running_omits_doorbell_and_delivery_warning(monkeypatch):
    rec = _agy_record(phase="running", reasons=[], complete=True, req_inc=False)
    rec["pending_message_uuids"] = [MID]
    rec["tasks"] = {"coverage": "complete", "items": [{"id": "t1", "state": "running"}]}
    host = FakeAgyHost(rec, reply={"completed": False, "text": None})
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: host)
    monkeypatch.setattr(seat_turn, "_host_client", lambda: host)

    buf = io.StringIO()
    with redirect_stdout(buf):
        assert oc_seat.main(["info", EID_AGY]) == 0
    out = buf.getvalue()
    assert "🛎️" not in out
    assert "delivery:" not in out
    assert "work: 1 running task(s) · 1 pending input(s)" in out


def test_seat_info_claude_omits_doorbell_labels_quota_and_same_default_login(monkeypatch):
    acct = {"label": "personal", "identity": "2d6902ef1234", "epoch": 19}
    rec = {
        "execution_id": EID_CC,
        "role": "worker",
        "agent": "quick-opus55-xhigh",
        "requested_model": "claude-opus-5-5",
        "requested_effort": "xhigh",
        "actual_model": "claude-opus-5-5",
        "actual_effort": "xhigh",
        "program": "[ap:PROG1]",
        "socket": "[ap:SOCK1]",
        "generation": 1,
        "state": "ready",
        "owner": "host",
        "first_launched_at": 1796645000.0,
        "last_input_at": 1796645100.0,
        "last_input_uuid": MID,
        "pending_message_uuids": [MID],
        "native_session_state": "running",
        "account": acct,
        "labels": {"title": "Test Claude worker", "kind": "seat", "prompt_sha256": "deadbeef"},
    }
    turn = TurnEnd("running", reasons=("native turn running",), evidence={"record": rec, "recovery": None, "receipt": None}, owner="host")
    fake_host = SimpleNamespace(call=lambda *a, **kw: {})
    monkeypatch.setattr(oc_claude, "selected_account", lambda: dict(acct))
    monkeypatch.setattr(oc_claude, "context_report", lambda *a, **kw: {
        "ok": True, "occupancy_tokens": 50000, "window_tokens": 1_000_000, "fraction_used": 0.05,
        "target": {"fraction": 0.65, "source": "profile land_by", "crossed": False}, "label": "measured",
    })
    monkeypatch.setattr(oc_claude, "_quota", lambda *a, **kw: "🔋 Max quota: 50%")

    lines: list[str] = []
    oc_claude.info(EID_CC, host=fake_host, turn=turn, out=lines.append)
    text = "\n".join(lines)
    assert "🛎️" not in text
    assert "--- diagnostics ---" not in text
    assert "labels:" not in text
    assert "prompt_sha256" not in text
    assert "🔋" not in text
    assert "process login: personal" in text
    assert "default for new work:" not in text

    diag_lines: list[str] = []
    oc_claude.info(EID_CC, host=fake_host, turn=turn, out=diag_lines.append, diagnostics=True)
    diag = "\n".join(diag_lines)
    assert "--- diagnostics ---" in diag and "labels:" in diag and "🔋 Max quota: 50%" in diag


def test_seat_info_opencode_concise_default_and_tail_opt_in(monkeypatch):
    import seat_turn
    session = {
        "id": "ses_trim1",
        "title": "Test OC worker",
        "parentID": None,
        "model": {"providerID": "openai", "id": "gpt-6.1-sol"},
        "metadata": {"kind": "seat", "socket": "[ap:SOCK1]"},
        "time": {"created": 1796645000000, "updated": 1796645200000},
    }
    msgs = [
        {"type": "assistant",
         "tokens": {"input": 1000, "output": 200, "cache": {"read": 20000, "write": 0}},
         "time": {"completed": 1796645200000},
         "content": [{"type": "text", "text": "OpenCode final reply words."}]},
        {"type": "idle", "outcome": "succeeded"},
    ]
    turn = TurnEnd("done", reasons=(), evidence={"session": session, "messages": msgs})
    monkeypatch.setattr(oc_seat, "proxy_retry_state", lambda sid: None)
    monkeypatch.setattr(seat_turn, "read_state", lambda sid: ("ses_trim1", "opencode", turn))

    buf = io.StringIO()
    with redirect_stdout(buf):
        assert oc_seat.main(["info", "ses_trim1"]) == 0
    out = buf.getvalue()
    assert "--- diagnostics ---" not in out
    assert "🛎️" not in out
    assert "socket=[ap:SOCK1]" in out and "context=21,200" in out
    assert "OpenCode final reply words." not in out

    buf2 = io.StringIO()
    with redirect_stdout(buf2):
        assert oc_seat.main(["info", "ses_trim1", "--tail", "500"]) == 0
    assert "---\nOpenCode final reply words." in buf2.getvalue()


def test_seat_wait_opencode_caps_turns_to_last_three_and_all_shows_every_turn(monkeypatch):
    turns = [
        {"type": "assistant", "cost": 0.001,
         "tokens": {"input": 100, "output": 20, "cache": {"read": 1000 * (i + 1), "write": 0}},
         "time": {"created": 1000 + i, "completed": 1001 + i},
         "content": [{"type": "text", "text": f"turn {i} reply"}]}
        for i in range(10)
    ]
    msgs = turns + [{"type": "idle", "outcome": "succeeded"}]
    session = {"id": "ses_w1", "metadata": {"kind": "seat"}, "time": {"created": 500}}
    monkeypatch.setattr(oc_seat, "proxy_retry_state", lambda sid: None)
    card = phase_card("done", "opencode", "ses_w1")
    monkeypatch.setattr(seat_turn, "follow", lambda sid, *, deadline: iter([card]))
    monkeypatch.setattr(seat_turn, "turn_end", lambda sid, **kw: TurnEnd(
        "done", reasons=(), evidence={"session": session, "messages": msgs, "card": card}))
    monkeypatch.setattr(oc_seat, "oc_request", lambda m, p, *a: (200, session))

    buf = io.StringIO()
    with redirect_stdout(buf):
        assert oc_seat.do_wait("ses_w1", 5) == 0
    out = buf.getvalue()
    assert "10 turn(s)" in out
    assert "turn  7:" in out and "turn  8:" in out and "turn  9:" in out
    assert "turn  0:" not in out and "turn  6:" not in out
    assert "+7 more turns · --all" in out
    assert "---\nturn 9 reply" in out

    buf_all = io.StringIO()
    with redirect_stdout(buf_all):
        assert oc_seat.do_wait("ses_w1", 5, all_turns=True) == 0
    out_all = buf_all.getvalue()
    assert "turn  0:" in out_all and "turn  9:" in out_all and "+7 more turns" not in out_all


def test_seat_wait_neon_dedupes_attention_and_wait_turn_done_omits_settlement():
    rec = _agy_record(phase="attention")
    host = FakeAgyHost(rec)
    out: list[str] = []
    assert oc_agy.wait(EID_AGY, host=host, out=out.append, max_s=0) == 4
    text = "\n".join(out)
    assert "historical delivery retained; a later native checkpoint changed current residency (×2)" in text
    assert "native checkpoint changed inline result residency (×4)" in text
    assert "more reasons omitted" not in text
    assert "native settlement:" not in text
    assert f"inspect: oc.sh seat info {EID_AGY} --diagnostics" in text

    done_rec = _agy_record(phase="done", reasons=[], complete=True, req_inc=False)
    host2 = FakeAgyHost(done_rec, reply={"completed": True, "text": "Fork done report."})
    out2: list[str] = []
    collected: list[str] = []
    assert oc_agy.wait_turn(EID_AGY, host=host2, out=out2.append, max_s=0, result_text=collected) == 0
    assert out2 == [f"· {EID_AGY} turn ended", "Fork done report."]
    assert collected == ["Fork done report."]


def test_compact_quota_line_and_claude_start_filter():
    raw = (
        "🔋 Max quota: weekly 73.0% (resets ?) · account personal (login 2d6902ef, epoch 19) · "
        "api/oauth/usage · Claude Code login · as of 06:46 · native overage rejected · native as of 06:47"
    )
    assert oc_seat._compact_quota_line(raw) == "🔋 Max quota: weekly 73.0% · account personal"

    with_reset = (
        "🔋 Max quota: weekly 67.0% (resets 16:00) · account personal (login 2d6902ef, epoch 19) · "
        "annual native frame · as of 05:49 · native overage unknown · native as of 05:49"
    )
    assert oc_seat._compact_quota_line(with_reset) == "🔋 Max quota: weekly 67.0% (resets 16:00) · account personal"

    exhausted = (
        "🔋 Max quota: weekly 100.0% (resets 16:00) · account personal (login 2d6902ef, epoch 19) · "
        "api/oauth/usage · as of 06:46 · native overage allowed · native as of 06:47 · provider rejected this window"
    )
    assert oc_seat._compact_quota_line(exhausted) == (
        "🔋 Max quota: weekly 100.0% (resets 16:00) · account personal · "
        "native overage allowed · provider rejected this window"
    )

    unknown = "🔋 Max quota: unknown (no rate-limit frame for this account on the host yet) · account personal (login 2d6902ef, epoch 19)"
    assert oc_seat._compact_quota_line(unknown) == "🔋 Max quota: unknown · account personal"

    buf = io.StringIO()
    with redirect_stdout(buf):
        emit = oc_seat._claude_start_out(fork=True)
        emit(raw)
        emit("🔑 fork login: personal · parent: weekly usage is 73%, reading 1 min old · on its annual token, as the parent runs")
        emit("🔑 fork login: work · explicit: --login work")
        emit("🔑 fork login: personal · parent: weekly usage is 73% · the parent's login, labelled old at its launch")
        emit("⚠️  fork notice fix off: Claude Code 2.1 failed its check")
    lines = buf.getvalue().splitlines()
    assert lines == [
        "🔋 Max quota: weekly 73.0% · account personal",
        "🔑 fork login: work · explicit: --login work",
        "🔑 fork login: personal · parent: weekly usage is 73% · the parent's login, labelled old at its launch",
        "⚠️  fork notice fix off: Claude Code 2.1 failed its check",
    ]


def test_actionable_posture_lines_prints_zero_on_open_and_one_on_warning():
    assert oc_seat._actionable_posture_lines(["🎛️ posture 03:34 UTC · worker grok on line"]) == []
    hot = [
        "🎛️ posture 14:35 UTC · worker claude hot",
        "⚠️🎛️ the worker's subscription family claude reads HOT on the allocator's posture: no open seat found.",
    ]
    assert oc_seat._actionable_posture_lines(hot) == [hot[1]]
    closed_unreadable = [
        "🎛️ posture unreadable (no reading within 25 s): seats not checked.",
        "⚠️🎛️ the worker's subscription family claude is CLOSED for this program.",
    ]
    assert oc_seat._actionable_posture_lines(closed_unreadable) == [closed_unreadable[1]]
    unreadable_only = ["🎛️ posture unreadable (no reading within 25 s): seats not checked."]
    assert oc_seat._actionable_posture_lines(unreadable_only) == unreadable_only


def test_fork_wait_strips_wait_chatter_but_keeps_report_warnings_and_non_done_details(monkeypatch):
    import engine.switchboard
    monkeypatch.setattr(engine.switchboard, "waiting", lambda _: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda *_: ([], None))

    report = (
        "[ap:RCPT01]\n"
        "ROUTE: PROCEED\n"
        "Summary paragraph.\n"
        "---\n"
        "Programs:\n"
        "- none · Answered directly."
    )

    def fake_claude_wait(sid, max_s, superseded=None, tail=None, result_text=None):
        print(f"⚙️  {sid} running: accepted input awaiting its result; native turn running")
        print(f"· {sid} turn ended · worker · fork · ⚡ quick · — (claude-opus-5-5 · xhigh)")
        print("   🍴 forked from cc-mgr · first-turn cache HIT: read 354.3 KT of the base's 354.3 KT (100%), wrote 17.9 KT · warm: no extra cost")
        print("---")
        print(report)
        result_text.append(report)
        return 0

    monkeypatch.setattr(oc_seat, "wait_any", fake_claude_wait)
    commit_report(EID_CC, "[ap:RCPT01]")
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = oc_seat.fork_wait(EID_CC, doorbell="auto", max_s=60, caller=None)
    assert code == 0 and code.headline == "🍴 fork done: [ap:RCPT01]"
    out = buf.getvalue()
    assert "⚙️" not in out and "turn ended" not in out and "first-turn cache HIT" not in out
    assert report in out  # including the internal "---" horizontal rule inside the report!

    # Cache MISS and ⚠️ warnings are preserved
    def fake_wait_with_miss(sid, max_s, superseded=None, tail=None, result_text=None):
        print(f"⚙️  {sid} running: native turn running")
        print("   🍴 forked from cc-mgr · first-turn cache MISS: wrote 300.0 KT")
        print("   ⚠️  fork notice: false tasks stopped notice")
        print("---")
        print(report)
        result_text.append(report)
        return 0

    monkeypatch.setattr(oc_seat, "wait_any", fake_wait_with_miss)
    buf_warn = io.StringIO()
    with redirect_stdout(buf_warn):
        assert oc_seat.fork_wait(EID_CC, doorbell="auto", max_s=60, caller=None) == 0
    warn_out = buf_warn.getvalue()
    assert "first-turn cache MISS" in warn_out and "⚠️  fork notice" in warn_out
    assert "⚙️" not in warn_out

    # Non-done exits (attention / running) keep full diagnostics unchanged
    def fake_attention(sid, max_s, superseded=None, tail=None, result_text=None):
        print(f"⚠️  {sid} NEEDS ATTENTION · worker")
        print("   - native turn failed")
        return 4

    monkeypatch.setattr(oc_seat, "wait_any", fake_attention)
    buf_attn = io.StringIO()
    with redirect_stdout(buf_attn):
        assert oc_seat.fork_wait(EID_CC, doorbell="auto", max_s=60, caller=None) == 4
    assert "NEEDS ATTENTION" in buf_attn.getvalue() and "native turn failed" in buf_attn.getvalue()


def test_fork_wait_strips_neon_turn_ended_chatter(monkeypatch):
    import engine.switchboard
    monkeypatch.setattr(engine.switchboard, "waiting", lambda _: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda *_: ([], None))

    report = "[ap:NEON01]\nROUTE: PROCEED\nPrograms:\n- none · Direct Neon fork."

    def fake_agy_wait_turn(eid, **kw):
        print(f"· {eid} turn ended")
        print(report)
        kw["result_text"].append(report)
        return 0

    monkeypatch.setattr(oc_agy, "wait_turn", fake_agy_wait_turn)
    commit_report(EID_AGY, "[ap:NEON01]")
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = oc_seat.fork_wait(EID_AGY, doorbell="auto", max_s=60, caller=None)
    assert code == 0 and code.headline == "🍴 fork done: [ap:NEON01]"
    out = buf.getvalue()
    assert "turn ended" not in out and report in out


def test_start_quick_and_dispatch_warn_only_on_unacknowledged_delivery(monkeypatch):
    # Neon quick worker warns only when receipt_state is not accepted/consumed
    monkeypatch.setattr(oc_seat, "guard_socket", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "SocketRunNumber", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "socket_title", lambda *a, **k: "Task")
    monkeypatch.setattr(oc_seat, "conductor_of", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "seat_number", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "manager_session", lambda: "376")
    monkeypatch.setattr(oc_seat, "record_first_input", lambda sid, b, text, stamp, **k: {
        "text": text, "stamp": stamp, "message_id": k["message_id"], "result_boundary": k["result_boundary"],
    })
    monkeypatch.setattr(oc_seat, "send_stamp_for", lambda *a, **k: {"kind": "launch"})
    monkeypatch.setattr(oc_seat, "launch_stamp_for", lambda **k: {"row": "IMPL.primary"})
    monkeypatch.setattr(oc_seat.oc_agy, "new_execution_id", lambda: EID_AGY)
    monkeypatch.setattr(oc_seat.oc_agy, "connect", lambda **k: object())
    monkeypatch.setattr(oc_seat.oc_agy, "call", lambda h, op, **k: {"execution_id": EID_AGY})
    monkeypatch.setattr(oc_seat.oc_agy, "wait_ready", lambda h, eid: {"generation": 1})
    monkeypatch.setattr(oc_seat.oc_backend, "composition_warnings", lambda *a, **k: None)
    import claude_headless.antigravity as agy_mod
    monkeypatch.setattr(agy_mod, "compose_quick_worker_prompt", lambda *a, **k: {"text": "prompt", "kind": "test"})

    monkeypatch.setattr(oc_seat.oc_agy, "deliver", lambda *a, **k: {"status": "accepted"})
    buf_ok = io.StringIO()
    with redirect_stdout(buf_ok):
        assert oc_seat.start_quick_agy(agent="quick-neon-xhigh", socket="[ap:S1]", program="[ap:P1]") == EID_AGY
    assert buf_ok.getvalue().splitlines() == [
        f"⚡ QUICK WORKER {EID_AGY} · quick-neon-xhigh (gemini-4-neon · xhigh · Antigravity) · socket [ap:S1]"
    ]

    monkeypatch.setattr(oc_seat.oc_agy, "deliver", lambda *a, **k: {"status": "uncertain"})
    buf_unc = io.StringIO()
    with redirect_stdout(buf_unc):
        assert oc_seat.start_quick_agy(agent="quick-neon-xhigh", socket="[ap:S1]", program="[ap:P1]") == EID_AGY
    lines_unc = buf_unc.getvalue().splitlines()
    assert len(lines_unc) == 2 and "⚠️ first message " in lines_unc[1] and "uncertain" in lines_unc[1]


def test_u06_l5_seat_info_agy_tail_a3_wake_fallback_and_unavailable(monkeypatch):
    """U06-L5 Surface 5 + A3: info --tail handles wake-up prose after end_step (never duplicating end_step and
    stopping at intervening USER_EXPLICIT), backward-paged fallback across >50 GENERIC rows when end_step is None /
    mid-turn / last_input_uuid is None, and honest (tail unavailable: ...) instead of silent swallow."""
    from oc_backend import SeatError

    def _row(seq, step, ntype, nsrc, text="", *, status="DONE", gen=1):
        return {"seq": seq, "uuid": f"u{seq}", "generation": gen, "native_session_id": "n1",
                "step_index": step, "native_type": ntype, "native_source": nsrc,
                "native_status": status, "text": text, "calls": []}

    class TailHost(FakeAgyHost):
        def __init__(self, record, reply, rows, *, fail_error=None):
            super().__init__(record, reply=reply)
            self.rows = rows
            self.fail_error = fail_error

        def call(self, method: str, **params):
            op = params["operation"]
            if op in ("turn_reply", "events") and self.fail_error is not None:
                raise self.fail_error
            if op == "events":
                off, lim = params["offset"], params["limit"]
                part = self.rows[off:off + min(lim, 20)]
                more = off + len(part) < len(self.rows)
                return {"execution_id": EID_AGY, "epoch": "ep1", "store": "s", "generation": 1,
                        "offset": off, "total": len(self.rows), "has_more": more,
                        "next_offset": off + len(part) if more else None, "rows": part}
            return super().call(method, **params)

    # 1. Completed turn_reply + background-task wake-up prose after end_step
    rec = _agy_record()
    rows_wake = [
        _row(0, 1, "USER_INPUT", "USER_EXPLICIT", "Go"),
        _row(1, 2, "PLANNER_RESPONSE", "MODEL", "Main turn done."),
        _row(2, 3, "SYSTEM_MESSAGE", "SYSTEM", "Task finished"),
        _row(3, 4, "PLANNER_RESPONSE", "MODEL", "Wake-up final word."),
    ]
    host1 = TailHost(rec, {"completed": True, "generation": 1, "end_step": 2, "text": "Main turn done."}, rows_wake)
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: host1)
    monkeypatch.setattr(seat_turn, "_host_client", lambda: host1)
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert oc_seat.main(["info", EID_AGY, "--tail", "300"]) == 0
    out1 = buf.getvalue()
    assert "Main turn done." in out1
    assert "after a background-task wake-up (its last word):" in out1
    assert "Wake-up final word." in out1
    assert out1.count("Main turn done.") == 1

    # 2. Tool-only completed turn (end_step is None, text == '') behind 60 GENERIC rows -> walks back to prose
    rows_burst = [_row(0, 0, "USER_INPUT", "USER_EXPLICIT", "Go"),
                  _row(1, 1, "PLANNER_RESPONSE", "MODEL", "Earlier committed reply before 60 tools.")] + [
        _row(2 + i, 2 + i, "GENERIC", "MODEL", "") for i in range(60)
    ]
    host2 = TailHost(rec, {"completed": True, "generation": 1, "end_step": None, "text": ""}, rows_burst)
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: host2)
    monkeypatch.setattr(seat_turn, "_host_client", lambda: host2)
    buf2 = io.StringIO()
    with redirect_stdout(buf2):
        assert oc_seat.main(["info", EID_AGY, "--tail", "300"]) == 0
    out2 = buf2.getvalue()
    assert "last turn had no prose reply; previous committed reply:" in out2
    assert "Earlier committed reply before 60 tools." in out2

    # 3. Mid-turn (completed=False) falls back to latest committed prose
    host3 = TailHost(rec, {"completed": False, "generation": 1, "end_step": None, "text": None}, rows_burst)
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: host3)
    monkeypatch.setattr(seat_turn, "_host_client", lambda: host3)
    buf3 = io.StringIO()
    with redirect_stdout(buf3):
        assert oc_seat.main(["info", EID_AGY, "--tail", "300"]) == 0
    out3 = buf3.getvalue()
    assert "current turn in progress; latest committed reply:" in out3
    assert "Earlier committed reply before 60 tools." in out3

    # 4. No last_input_uuid & zero prose rows -> reaches lo == 0 and reports honestly
    rec_no_mid = {**_agy_record(), "last_input_uuid": None}
    host4 = TailHost(rec_no_mid, None, [_row(0, 0, "GENERIC", "MODEL", "")])
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: host4)
    monkeypatch.setattr(seat_turn, "_host_client", lambda: host4)
    buf4 = io.StringIO()
    with redirect_stdout(buf4):
        assert oc_seat.main(["info", EID_AGY, "--tail", "300"]) == 0
    assert "no committed prose reply in session" in buf4.getvalue()

    # 5. Forgotten / order_pending -> honest (tail unavailable: ...) instead of silent swallow
    for err, expected in (
        (SeatError("forgotten", code="event_not_retained"), "(tail unavailable: conversation was forgotten)"),
        (SeatError("building", code="order_pending"), "(tail unavailable: order_pending)"),
    ):
        host_err = TailHost(rec, None, [], fail_error=err)
        monkeypatch.setattr(oc_agy, "connect", lambda **kw: host_err)
        monkeypatch.setattr(seat_turn, "_host_client", lambda: host_err)
        buf_e = io.StringIO()
        with redirect_stdout(buf_e):
            assert oc_seat.main(["info", EID_AGY, "--tail", "300"]) == 0
        assert expected in buf_e.getvalue()
