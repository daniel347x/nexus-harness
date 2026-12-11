"""Targeted, offline checks for Stage 1 actuation; every subprocess is stubbed."""
from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

PROGRAM = "[ap:MDQ6N8]"
TARGET = "cc-d1aa6fac-cc25-4756-a8e5-a9afad09309b"
MID = "32b4aa8b-4092-442c-a02e-15671c96c0a9"


def module():
    # Import inside each test so the before-change run proves every case red,
    # rather than stopping at one collection error for the not-yet-built module.
    return importlib.import_module("allocator_actuation")


def decision(**extra):
    return {"action": "throttle", "lines": 2, "why": "Its third of ChatGPT's line carries two lines.", **extra}


def stub(monkeypatch, a, stdout="", stderr="", code=0, error=None):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        if error is not None:
            raise error
        return subprocess.CompletedProcess(command, code, stdout, stderr)

    monkeypatch.setattr(a.subprocess, "run", run)
    return calls


def transcript(footer, backend="claude", body="the allocator's message"):
    target = TARGET if backend == "claude" else "ses_target"
    return (
        f"STEER → live Conductor{'   [Claude Code]' if backend == 'claude' else ''}\n"
        f"  sid: {target}  status: mid-turn: working on its own turn\n"
        "  kind: worker on [ap:TL8SF1] writes · its own, not Dan's · --record\n"
        + "-" * 96 + "\n" + body + "\n" + "-" * 96 + "\n" + footer + "\n"
    )


@pytest.mark.parametrize("action,lines,expected", [
    ("start", None, "run"), ("throttle", 3, "run"), ("hold", 2, "run"),
    ("pause", None, "pause"), ("resume", None, "run"), ("stop", None, "stop"),
])
def test_every_action_uses_the_locked_wording(action, lines, expected):
    a = module()
    d = {"action": action, "why": "Dan's queue gives this program its turn."}
    if lines is not None:
        d["lines"] = lines
    text = a.format_steer({"program": PROGRAM, "name": "seat allocator"}, d)
    heading = {"run": "Run", "pause": "Pause", "halt": "Halt", "stop": "Stop"}[expected]
    assert text.startswith(f"🎛️ Allocator → {PROGRAM} · {heading}\n")
    assert "why: Dan's queue gives this program its turn." in text
    assert (f"lines: {lines}" in text) == (lines is not None)
    assert ("lines: held by Dan" in text) == (action == "hold")


def test_seat_fill_order_audit_and_detail_are_formatted_in_one_place():
    a = module()
    d = decision(seats={"implementers": [
        {"lines": 2, "seat": "gpt-6.1-sol-fast@xhigh"},
        {"lines": 1, "seat": "kimi-k3.1@max"},
    ]}, audit_level="standard", detail="Stage 1 actuation check from [ap:TL8SF1]")
    text = a.format_steer(PROGRAM, d)
    assert "seats: implementers gpt-6.1-sol-fast@xhigh ×2 then kimi-k3.1@max ×1" in text
    assert "audit standard from the next wave" in text
    assert "Stage 1 actuation check from [ap:TL8SF1]" in text
    assert " · lines 2 · " in text


def test_audit_only_change_applies_at_the_wave_boundary():
    a = module()
    text = a.format_steer(PROGRAM, {"action": "resume", "audit_level": "light", "why": "The wave is ready."})
    assert "audit light from the next wave" in text and " · lines " not in text


def test_fix20_legacy_formatter_delegates_to_the_locked_format(monkeypatch):
    import oc_allocator_loop as loop
    a = module()
    calls = []
    compose = loop.compose_steer
    def shared(change):
        calls.append(change)
        return compose(change)
    monkeypatch.setattr(loop, "compose_steer", shared)
    d = decision(action="hold", look="2026-11-17 06:00", audit_level="standard",
                 sensitive={"pieces": ["U07"], "ladders": {}, "audit_level": "thorough"})
    text = a.format_steer({"program": PROGRAM, "name": "seat allocator"}, d)
    assert len(calls) == 1
    # The change dictionary the one formatter received is the whole truth; the prose is display only.
    change = calls[0]
    assert change["verb"] == "run" and change["lines"] == 2 and change["held_by_dan"]
    assert change["sensitive"] == d["sensitive"]
    assert change["look"] == d["look"]
    assert "lines: 2" in text and "sensitive:" in text


def test_lines_and_audit_keep_their_own_boundaries():
    a = module()
    text = a.format_steer(PROGRAM, decision(audit_level="standard"))
    assert " · lines 2 · " in text
    assert "audit standard from the next wave" in text


@pytest.mark.parametrize("bad", [
    {"action": "kill", "why": "Not a steer action."},
    {"action": "halt", "why": "Not one of the legacy adapter actions."},
    {"action": "throttle", "lines": -1, "why": "Malformed lines."},
    {"action": "hold", "lines": True, "why": "Malformed lines."},
    {"action": "resume"},
])
def test_malformed_decisions_fail_before_any_subprocess(monkeypatch, bad):
    a = module()
    calls = stub(monkeypatch, a)
    with pytest.raises((ValueError, KeyError)):
        a.send_steer(PROGRAM, bad)
    assert calls == []


@pytest.mark.parametrize("test,record", [(True, True), (False, True), (True, False), (False, False)])
def test_send_uses_stdin_one_launcher_call_and_the_test_marker_first(monkeypatch, test, record):
    a = module()
    footer = f"✅ delivered: Claude received message {MID} (mid-turn)"
    calls = stub(monkeypatch, a, transcript(footer))
    d = decision()
    result = a.send_steer(PROGRAM, d, test=test, record=record)
    assert len(calls) == 1
    command, kwargs = calls[0]
    assert command == ["bash", "scripts/oc.sh", "steer", PROGRAM, "--allocator", "--asks", "--file", "-"] + (
        ["--record"] if record else [])
    assert kwargs["cwd"] == str(Path(a.__file__).resolve().parents[1])
    assert kwargs["timeout"] > 120
    assert kwargs["check"] is False
    assert kwargs["input"] == result["message"]
    assert result["message"].startswith("TEST: no action needed\n") == test
    assert "test" not in d
    assert result["delivery_state"] == "delivered"
    assert result["target"] == TARGET
    assert result["message_id"] == MID
    assert result["sent_at"].endswith("Z")
    assert result["started_at"] <= result["finished_at"]
    assert "submission" in result["sent_at_basis"]
    assert not any(flag in command for flag in ("--rules", "--force", "--sid", "--queue"))


@pytest.mark.parametrize("footer,code,state,mid,record_state", [
    (f"⏳ queued: Claude Code holds message {MID} for its next tool step\n"
     f"✅ delivered: Claude received message {MID} (mid-turn)", 0, "delivered", MID, "not requested"),
    (f"✅ acknowledged: Claude echoed message {MID}; it is reading it now", 0, "acknowledged", MID, "not requested"),
    (f"⏳ queued: Claude Code holds message {MID} for its next tool step\n"
     f"⏳ queued, not yet delivered: it lands when the current command finishes (receipt {MID}; never resent)",
     0, "queued", MID, "not requested"),
    (f"⚠️ accepted and durable on the host (message {MID}) but not yet acknowledged by Claude; it was NOT resent",
     0, "accepted", MID, "not requested"),
    (f"❌ the steer's outcome is unknown (IPC reply lost; message {MID}). It was NOT repeated.\n"
     "NOT confirmed. Inspect before retrying; do not send twice blindly.", 1, "unknown", MID, "not requested"),
    (f"⏳ queued: Claude Code holds message {MID} for its next tool step\n"
     f"❌ steer {MID} became uncertain before delivery; it was NOT resent", 1, "unknown", MID, "not requested"),
    (f"⏳ queued: Claude Code holds message {MID} for its next tool step\n"
     f"❌ steer {MID} was dropped from Claude's queue before the model saw it; it was NOT resent",
     1, "unknown", MID, "not requested"),
    ("NOT SENT: starting. Re-run with --queue.", 1, "not sent", None, "not requested"),
    ("⏳ STILL MID-TURN after 3000s: NOTHING SENT.", 2, "not sent", None, "not requested"),
    ("unrecognized output", 0, "unknown", None, "not requested"),
])
def test_claude_receipts_are_facts_not_resend_instructions(monkeypatch, footer, code, state, mid, record_state):
    a = module()
    calls = stub(monkeypatch, a, transcript(footer), code=code)
    result = a.send_steer(PROGRAM, decision(), record=False)
    assert len(calls) == 1
    assert result["delivery_state"] == state
    assert result["message_id"] == mid
    assert result["record_state"] == record_state
    assert result["exit_code"] == code
    assert result["receipt_lines"] == footer.splitlines()
    assert result["gate"] == "mid-turn: working on its own turn"


@pytest.mark.parametrize("footer,state,code", [
    ("POST /api/session/ses_target…/prompt (steer) → 200  msg_proof\n"
     "✅ delivered: msg_proof is in the session's history", "delivered", 0),
    ("POST /api/session/ses_target…/prompt (steer) → 200  msg_proof\n"
     "✅ pending: msg_proof is pending in the session's inbox (taken at its next step boundary)", "pending", 0),
    ("POST /api/session/ses_target…/prompt (steer) → 200  msg_proof\n"
     "❌ NOT confirmed: msg_proof is in neither the session's history nor its inbox", "unknown", 1),
])
def test_opencode_receipts_keep_the_exact_msg_id(monkeypatch, footer, state, code):
    a = module()
    calls = stub(monkeypatch, a, transcript(footer, "opencode"), code=code)
    result = a.send_steer(PROGRAM, decision(), record=False)
    assert len(calls) == 1
    assert result["backend"] == "opencode"
    assert result["target"] == "ses_target"
    assert result["message_id"] == "msg_proof"
    assert result["delivery_state"] == state


@pytest.mark.parametrize("queued", [False, True])
def test_record_failure_never_changes_a_known_delivery_or_resends(monkeypatch, queued):
    a = module()
    receipt = (f"⏳ queued: Claude Code holds message {MID} for its next tool step" if queued else
               f"✅ delivered: Claude received message {MID} (mid-turn)")
    footer = receipt + "\n❌ --record failed: lost capture reply (the steer WAS delivered; reconcile the record, do not resend the steer)"
    calls = stub(monkeypatch, a, transcript(footer), code=1)
    result = a.send_steer(PROGRAM, decision())
    assert len(calls) == 1
    assert result["delivery_state"] == ("queued" if queued else "delivered")
    assert result["record_state"] == "failed"
    assert result["error"]


def test_record_handle_and_exact_labelled_message_are_returned(monkeypatch):
    a = module()
    body = "Seat allocator writes: TEST: no action needed\nAllocator line\n\n(from Seat allocator, not Dan)"
    footer = (f"✅ delivered: Claude received message {MID} (mid-turn)\n"
              "📨 recorded under 📁 Working notes abcdef12 of [ap:MDQ6N8] as #prog-steer--expand → [ap:RECORD]")
    stub(monkeypatch, a, transcript(footer, body=body))
    result = a.send_steer(PROGRAM, decision(), test=True)
    assert result["record_handle"] == "[ap:RECORD]"
    assert result["record_state"] == "recorded"
    assert result["labelled_message"] == body


def test_captured_live_claude_acknowledgement(monkeypatch):
    """Receipt captured from the one permitted live check on 2026-11-16."""
    a = module()
    captured = """STEER → [ap:MDQ6N8]-001 · PROGRAM · 🎛️ Seat allocator   [Claude Code]
  sid: cc-d1aa6fac-cc25-4756-a8e5-a9afad09309b  status: its own turn is closed, waiting in the background on 5 task(s): it reads the message now, and its background waits keep running
------------------------------------------------------------------------------------------------
worker on [ap:TL8SF1] writes: TEST: no action needed
------------------------------------------------------------------------------------------------
✅ acknowledged: Claude echoed message 3ab3ed28-8cd5-46c0-8841-61f256d71ed3; it is reading it now
📨 recorded under 📁 Working notes cd4740b5 of [ap:MDQ6N8] as #prog-steer--expand → [ap:FL24NV]
"""
    calls = stub(monkeypatch, a, captured)
    result = a.send_steer(PROGRAM, decision(), test=True)
    assert len(calls) == 1
    assert result["delivery_state"] == "acknowledged"
    assert result["message_id"] == "3ab3ed28-8cd5-46c0-8841-61f256d71ed3"
    assert result["record_handle"] == "[ap:FL24NV]"
    assert result["error"] is None


@pytest.mark.parametrize("header,footer,backend,target,state,mid,rec_handle", [
    (f"STEER → {PROGRAM}-001 ({TARGET}) · Seat allocator writes · its own, not Dan's",
     f"✅ acknowledged: Claude echoed message {MID}; it is reading it now\n"
     f"📨 recorded under 📁 Working notes cd4740b5 of {PROGRAM} → [ap:FL24NV]",
     "claude", TARGET, "acknowledged", MID, "[ap:FL24NV]"),
    (f"STEER → {PROGRAM}-004 (ses_target) · Seat allocator writes · its own, not Dan's",
     "✅ delivered: msg_proof is in the session's history\n"
     f"📨 recorded under {PROGRAM} → [ap:OCREC1]",
     "opencode", "ses_target", "delivered", "msg_proof", "[ap:OCREC1]"),
    (f"STEER → {PROGRAM}-002 (agy-0c6c2fad-ae62-409c-a687-0fd4f5221d77) · Seat allocator writes · its own, not Dan's",
     f"✅ accepted and durable on the host (message {MID}, state accepted); Antigravity is reading it now\n"
     f"📨 recorded under {PROGRAM} → [ap:AGYRC1]",
     "antigravity", "agy-0c6c2fad-ae62-409c-a687-0fd4f5221d77", "accepted", MID, "[ap:AGYRC1]"),
    (f"STEER → {PROGRAM}-002 (agy-0c6c2fad-ae62-409c-a687-0fd4f5221d77) · Seat allocator writes · its own, not Dan's",
     f"✅ consumed: Antigravity received message {MID}",
     "antigravity", "agy-0c6c2fad-ae62-409c-a687-0fd4f5221d77", "delivered", MID, None),
])
def test_compact_steer_receipt_parses_without_bars_or_echo(monkeypatch, header, footer, backend, target, state, mid,
                                                           rec_handle):
    a = module()
    stub(monkeypatch, a, header + "\n" + footer + "\n")
    result = a.send_steer(PROGRAM, decision(), record=rec_handle is not None)
    assert result["backend"] == backend
    assert result["target"] == target
    assert result["delivery_state"] == state
    assert result["message_id"] == mid
    assert result["record_handle"] == rec_handle
    assert result["labelled_message"] is None
    assert result["error"] is None


@pytest.mark.parametrize("missing", ["target", "message id", "record handle"])
def test_parse_failure_reports_the_problem_without_resending(monkeypatch, missing):
    a = module()
    footer = f"✅ delivered: Claude received message {MID} (mid-turn)"
    if missing == "record handle":
        footer += "\n📨 recorded under Working notes as #prog-steer--expand"
    out = transcript(footer)
    if missing == "target":
        out = out.replace(f"sid: {TARGET}", "target no longer printed here")
    if missing == "message id":
        out = out.replace(MID, "no longer printed here")
    calls = stub(monkeypatch, a, out)
    result = a.send_steer(PROGRAM, decision(), record=missing == "record handle")
    assert len(calls) == 1
    assert result["delivery_state"] == "delivered"
    assert result["error"]


def test_receipt_like_input_prose_is_not_delivery_evidence(monkeypatch):
    a = module()
    out = transcript("unrecognized output", body=f"✅ delivered: Claude received message {MID} (mid-turn)")
    calls = stub(monkeypatch, a, out)
    result = a.send_steer(PROGRAM, decision(), record=False)
    assert len(calls) == 1
    assert result["delivery_state"] == "unknown"
    assert result["message_id"] is None


@pytest.mark.parametrize("partial,state", [
    ("", "unknown"),
    (f"✅ delivered: Claude received message {MID} (mid-turn)", "delivered"),
])
def test_subprocess_timeout_retains_partial_receipts_without_resend(monkeypatch, partial, state):
    a = module()
    out = transcript(partial).encode()
    calls = stub(monkeypatch, a, error=subprocess.TimeoutExpired(["bash"], 300, output=out, stderr=b"observer timed out"))
    result = a.send_steer(PROGRAM, decision(), record=False)
    assert len(calls) == 1
    assert result["delivery_state"] == state
    assert result["timed_out"] is True
    assert result["exit_code"] is None
    assert result["stdout"] == out.decode()
    assert "timed out" in result["error"]


def test_failed_process_start_is_reported_without_retry(monkeypatch):
    a = module()
    calls = stub(monkeypatch, a, error=OSError("launcher unavailable"))
    result = a.send_steer(PROGRAM, decision())
    assert len(calls) == 1
    assert result["delivery_state"] == "not sent"
    assert "launcher unavailable" in result["error"]


def row(sid, role, pool="chatgpt:personal", program=PROGRAM, **extra):
    return {"sid": sid, "program": program, "owner_kind": "program", "role": role, "pool": pool, **extra}


def envelope(rows, **extra):
    return {"schemaVersion": 1, "mode": "running", "asOf": 123456, "status": "ok",
            "notes": [], "sessions": rows, "error": None, **extra}


def test_lines_exclude_support_seats_and_count_every_fanout_member(monkeypatch):
    a = module()
    rows = [
        row("c", "conductor", "claude:work", seat_role="Conductor"),
        row("i1", "quick-worker"),
        row("i2", "seat", seat_role="implementer"),
        row("i3", "fork", seat_role="implementer"),
        row("a", "quick-worker", "claude:work", seat_role="prompt author"),
        row("f", "seat", "claude:work", seat_role="findings auditor"),
        row("d", "seat", "claude:work", seat_role="adjudicator"),
        row("h", "quick-helper", "go"),
        row("other", "quick-worker", program="[ap:OTHER1]"),
    ]
    calls = stub(monkeypatch, a, json.dumps(envelope(rows)))
    result = a.count_lines("MDQ6N8")
    assert calls[0][0] == ["bash", "scripts/oc.sh", "view", "--running", "--json", "--no-workflowy"]
    assert result["program"] == PROGRAM
    assert result["lines"] == 3
    assert result["seat_count"] == 8
    assert result["primary_seats"] == ["i1", "i2", "i3"]
    assert result["by_pool"]["chatgpt:personal"] == {"seats": 3, "primary_seats": 3}
    assert result["by_pool"]["claude:work"] == {"seats": 4, "primary_seats": 0}
    assert result["by_role"]["implementer"] == {"seats": 2, "primary_seats": 2}
    assert "primary seats" in result["basis"]
    assert result["exact"] is False
    assert any("piece" in reason for reason in result["missing"])
    assert len(calls) == 1


@pytest.mark.parametrize("role", [
    "Conductor", "prompt author", "spec author", "planner", "consolidator",
    "findings auditor", "focused auditor", "adjudicator", "helper", "quick-helper", "RECON",
])
def test_support_alone_never_creates_a_primary_line(monkeypatch, role):
    a = module()
    stub(monkeypatch, a, json.dumps(envelope([row("s", "quick-worker", seat_role=role)])))
    result = a.count_lines(PROGRAM)
    assert result["lines"] == 0
    assert result["support_seats"] == ["s"]


def test_unknown_roles_and_pools_are_visible_not_guessed(monkeypatch):
    a = module()
    stub(monkeypatch, a, json.dumps(envelope([row("s", "seat", pool=None)], status="partial", notes=["Claude host unavailable"])))
    result = a.count_lines(PROGRAM)
    assert result["lines"] == 0
    assert result["unclassified_seats"] == ["s"]
    assert result["by_pool"]["unknown"] == {"seats": 1, "primary_seats": 0}
    assert result["status"] == "partial"
    assert result["notes"] == ["Claude host unavailable"]


@pytest.mark.parametrize("stdout,code", [
    ("not JSON", 0),
    (json.dumps(envelope([], status="error", error="active list unavailable")), 2),
    (json.dumps({"status": "ok"}), 0),
    (json.dumps(envelope([])), 2),
])
def test_unreadable_running_envelope_never_claims_zero_lines(monkeypatch, stdout, code):
    a = module()
    stub(monkeypatch, a, stdout, code=code)
    result = a.count_lines(PROGRAM)
    assert result["lines"] is None
    assert result["seat_count"] is None
    assert result["status"] == "error"
    assert result["error"]


@pytest.mark.parametrize("stdout,stderr,code,state", [
    ("LAUNCH · [ap:MDQ6N8]-002\n  agent: conductor   model: openai/sol   variant=xhigh\n"
     "registry row to reserve (node.edit on the root note):\n- number: 2\n"
     "ignition (fixed sentence):\n  Read the Conductor page.\n"
     "title: '[ap:MDQ6N8]-002'\nnote edit: append after the sessions block\n"
     "DRY RUN — nothing written to Workflowy, no session created, nothing sent.\n"
     '{"receipt":1,"outcome":"dry_run","session":null,"socket":null,"agent":"conductor","root":"[ap:MDQ6N8]","row":2,"allocation":null,"ignited":false,"bound":false,"predecessor":null,"report":null,"tools":null,"checks_failed":null,"error":null}',
     "", 0, "dry run"),
    ("❌ registry row -001 session ses_live is still BUSY\n"
     '{"receipt":1,"outcome":"failed","session":null,"socket":null,"agent":"conductor","root":"[ap:MDQ6N8]","row":null,"allocation":null,"ignited":false,"bound":false,"predecessor":null,"report":null,"tools":null,"checks_failed":null,"error":{"code":"busy","message":"busy"}}',
     "no second active conductor while the first may still be running — nothing written", 1, "refused"),
    ("", "one of --seeded | --resume | --self-resume is required", 1, "refused"),
    ("DRY RUN — prose without receipt must not decide dry run", "", 0, "unknown"),
])
def test_start_is_always_the_launchers_literal_dry_run(monkeypatch, stdout, stderr, code, state):
    a = module()
    calls = stub(monkeypatch, a, stdout, stderr, code)
    result = a.dry_run_start(PROGRAM)
    assert calls[0][0] == ["bash", "scripts/oc.sh", "launch", PROGRAM, "--dry-run", "--json"]
    assert len(calls) == 1
    assert result["state"] == state
    assert result["stdout"] == stdout and result["stderr"] == stderr
    assert result["exit_code"] == code
    assert result["dry_run"] is True
    if state == "dry run":
        assert result["would_do"]["registry_row"] == "- number: 2"
        assert result["would_do"]["ignition"] == "Read the Conductor page."
        assert "model: openai/sol" in result["would_do"]["model"]
        assert result["would_do"]["title"] == "'[ap:MDQ6N8]-002'"


@pytest.mark.parametrize("verb", ["lines", "start", "steer"])
def test_allocator_main_wiring_dispatches_only_to_its_handler(monkeypatch, tmp_path, capsys, verb):
    a = module()
    al = importlib.import_module("oc_allocator")
    functions = {"lines": "count_lines", "start": "dry_run_start", "steer": "send_steer"}
    seen = []

    def handler(*args, **kwargs):
        seen.append((args, kwargs))
        return {"status": "ok", "exit_code": 0, "operation": verb}

    monkeypatch.setattr(a, functions[verb], handler)
    argv = ["actuate", verb, PROGRAM]
    if verb == "steer":
        path = tmp_path / "decision.json"
        path.write_text(json.dumps(decision()), encoding="utf-8")
        argv += ["--decision", str(path), "--test"]
    assert al.main(argv) == 0
    assert json.loads(capsys.readouterr().out)["operation"] == verb
    assert len(seen) == 1
    if verb == "steer":
        assert seen[0][1] == {"test": True}


def test_cli_accepts_a_decision_on_stdin(monkeypatch, capsys):
    a = module()
    al = importlib.import_module("oc_allocator")
    import io
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(decision())))
    monkeypatch.setattr(a, "send_steer", lambda program, d, **kw: {"exit_code": 0, "message": a.format_steer(program, d)})
    assert al.main(["actuate", "steer", PROGRAM, "--decision", "-"]) == 0
    assert json.loads(capsys.readouterr().out)["message"].startswith("🎛️ ALLOCATOR")


def test_a_delivered_steer_writes_the_policy_once(monkeypatch):
    a = module()
    import oc_allocator_loop as loop
    stub(monkeypatch, a, transcript(f"✅ delivered: Claude received message {MID} (mid-turn)"))
    seen = []
    monkeypatch.setattr(loop, "write_policy",
                        lambda handle, change, **kwargs: seen.append((handle, change, kwargs)) or {"program": handle})
    result = a.send_steer(PROGRAM, decision(seats={"implementers": [
        {"seat": "gpt-6.1-sol@xhigh", "lines": 2}]}), record=False)
    assert result["policy_state"] == "written" and result["policy"] == {"program": PROGRAM}
    assert len(seen) == 1 and seen[0][0] == PROGRAM
    assert seen[0][1]["line_summary"] == result["message"]
    assert seen[0][1]["seats"] == {"implementers": [{"agent": "gpt-6.1-sol@xhigh", "lines": 2}]}
    assert seen[0][2] == {"source": "allocator_seat", "updated_by": "allocator_seat"}
    assert result["error"] is None


@pytest.mark.parametrize("test,footer,state", [
    (True, f"✅ delivered: Claude received message {MID} (mid-turn)", "not requested"),
    (False, "NOT SENT: starting. Re-run with --queue.", "not written"),
    (False, "❌ the steer's outcome is unknown (IPC reply lost; message %s). It was NOT repeated." % MID, "not written"),
])
def test_a_test_marker_or_an_unconfirmed_steer_writes_no_policy(monkeypatch, test, footer, state):
    a = module()
    import oc_allocator_loop as loop
    stub(monkeypatch, a, transcript(footer), code=1 if state != "not requested" else 0)
    seen = []
    monkeypatch.setattr(loop, "write_policy", lambda *args, **kwargs: seen.append(args) or None)
    result = a.send_steer(PROGRAM, decision(), test=test, record=False)
    assert result["policy_state"] == state and result["policy"] is None
    assert seen == []


def test_a_refused_policy_write_is_reported_after_the_send_and_never_resent(monkeypatch):
    a = module()
    import oc_allocator_loop as loop
    calls = stub(monkeypatch, a, transcript(f"✅ delivered: Claude received message {MID} (mid-turn)"))

    def refuse(*args, **kwargs):
        raise ValueError("the allocator policy store refused the change")

    monkeypatch.setattr(loop, "write_policy", refuse)
    result = a.send_steer(PROGRAM, decision(), record=False)
    assert len(calls) == 1
    assert result["delivery_state"] == "delivered"
    assert result["policy_state"] == "failed"
    assert "do not resend" in result["error"] and "refused the change" in result["error"]


def test_the_policy_row_lands_in_the_engine_store(monkeypatch):
    a = module()
    stub(monkeypatch, a, transcript(f"✅ delivered: Claude received message {MID} (mid-turn)"))
    result = a.send_steer(PROGRAM, decision(), test=False, record=False)
    from engine.alloc import read_policy
    from engine.store import Store
    store = Store.open()
    try:
        row = read_policy(store, PROGRAM)
    finally:
        store.close()
    assert row["lines_cap"] == 2 and row["state"] == "active"
    assert (row["source"], row["updated_by"]) == ("allocator_seat", "allocator_seat")
    assert row["line_summary"] == result["message"]
    assert result["policy_state"] == "written" and result["policy"]["version"] == 1
