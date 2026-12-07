"""Focused output-trim tests for Wave 1 piece C1 (`seat info`, `seat wait`, `fork-self`, `seat --help`)."""
from __future__ import annotations

import io
from contextlib import redirect_stdout
from types import SimpleNamespace

import oc_agy
import oc_claude
import oc_seat
from seat_turn import TurnEnd


EID_AGY = "agy-44444444-4444-4444-8444-444444444444"
EID_CC = "cc-11111111-1111-4111-8111-111111111111"
MID = "66666666-6666-4666-8666-666666666666"


class FakeAgyHost:
    health = {
        "protocol_version": 1,
        "antigravity_interface": 1,
        "antigravity_operations": ["state", "turn_reply", "context"],
    }

    def __init__(self, record: dict, reply: dict | None = None):
        self.record = record
        self.reply = reply
        self.calls: list[tuple[str, dict]] = []

    def call(self, method: str, **params):
        self.calls.append((method, dict(params)))
        assert method == "antigravity"
        op = params["operation"]
        if op == "state":
            return self.record
        if op == "turn_reply":
            return self.reply
        if op == "context":
            return self.record.get("context")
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
    assert [p["operation"] for _, p in host.calls] == ["state"]

    # --tail N fetches committed turn_reply for Neon (fixes audit §5 / D6)
    host.calls.clear()
    buf2 = io.StringIO()
    with redirect_stdout(buf2):
        assert oc_seat.main(["info", EID_AGY, "--tail", "18"]) == 0
    out2 = buf2.getvalue()
    assert "---\nFinal Neon answer." in out2
    assert "PREFIX" not in out2
    assert [p["operation"] for _, p in host.calls] == ["state", "turn_reply"]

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
    monkeypatch.setattr(oc_seat.time, "sleep", lambda s: None)
    monkeypatch.setattr(oc_seat, "proxy_retry_state", lambda sid: None)
    monkeypatch.setattr(oc_seat, "wait_phase", lambda sid: ("done", msgs, "", session))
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
