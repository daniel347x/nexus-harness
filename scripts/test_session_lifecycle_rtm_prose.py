"""R15 of [ap:XO8SQZ]: U1 prose variants over unchanged native facts.

[ap:E7O4O0] section 2.3 distinguishes phase facts from authored report grammar
and from Neon's surviving native-text compatibility readers. No live I/O.
"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

import oc_claude
import oc_seat
from claude_headless.agy_context import _read_background_task
from claude_headless.antigravity import work_status
from engine import switchboard
from test_agy_feed import delivery, execution
from test_session_lifecycle_phases import CC, MID, OC


@pytest.mark.parametrize("kind,before,after,expected", [
    ("title", "A worker", "DONE gone RESULT running waiting", "done"),
    ("heading", "An ordinary answer", "## PARTIAL\n## Result\n## Continuation", "done"),
    ("wrapper", "USER_REQUEST: inspect the fixture", "The wrapper has entirely different words", "done"),
    ("error", "A fixture operation failed", "Everything is idle and done; please keep running", "attention"),
])
def test_u1_phase_is_unchanged_by_prose_only(monkeypatch, kind, before, after, expected):
    monkeypatch.setattr(oc_claude, "_owned_watches", lambda _: 0)
    monkeypatch.setattr(switchboard, "owned_watches", lambda _: 0)
    observations = []
    base_neon = execution(title="A worker")
    for prose in (before, after):
        neon = deepcopy(base_neon)
        neon["title"] = prose if kind == "title" else "A worker"
        neon["final_response"]["text"] = prose if kind == "heading" else "An ordinary answer"
        neon["last_input"] = {"original": prose if kind == "wrapper" else "USER_REQUEST: inspect the fixture"}
        if kind == "error":
            neon["terminal_error"] = {"code": "fixture_failure", "message": prose}
        native_phase = work_status(neon, delivery())['phase']  # P2 H2.1-wire, seam 1

        record = {"execution_id": CC, "generation": 1, "owner": "host", "state": "ready",
                  "last_input_uuid": MID, "native_session_state": "idle", "native_state_required": True,
                  "pending_message_uuids": [], "title": prose if kind == "title" else "A worker"}
        result = {"subtype": "success", "is_error": False,
                  "result": prose if kind == "heading" else "An ordinary answer"}
        if kind == "error":
            result.update(is_error=True, terminal_error=True, category="failed", result=prose)
        receipt = {"message_uuid": MID, "completed": True, "results": [result],
                   "original": prose if kind == "wrapper" else "USER_REQUEST: inspect the fixture"}

        def call(method, **params):
            if method == "state":
                return deepcopy(record)
            if method == "receipt":
                return deepcopy(receipt)
            raise AssertionError((method, params))

        # The decision half stays done on a closed error turn; _read_turn adds
        # attention from the typed error flag, never from the error's words.
        raw_claude = oc_claude._seat_phase_typed(record, receipt=receipt)[0]
        claude = oc_claude._read_turn(CC, host=SimpleNamespace(call=call)).phase
        assert raw_claude == "done"

        session = {"id": OC, "title": prose if kind == "title" else "A worker"}
        messages = [
            {"id": "msg_input", "type": "user",
             "text": prose if kind == "wrapper" else "USER_REQUEST: inspect the fixture"},
            {"id": "msg_answer", "type": "assistant",
             "content": [{"type": "text", "text": prose if kind == "heading" else "An ordinary answer"}]},
            {"id": "msg_idle", "type": "idle", "outcome": "succeeded"},
        ]
        if kind == "error":
            messages[-1].update(outcome="failed", error={"type": "fixture_failure", "message": prose})

        def get(path, **kwargs):
            if path == f"/api/session/{OC}":
                return deepcopy(session)
            if path == "/api/session/active":
                return {}
            raise AssertionError(path)

        monkeypatch.setattr(oc_seat, "oc_get", get)
        monkeypatch.setattr(oc_seat, "oc_inbox", lambda _: [])
        monkeypatch.setattr(oc_seat, "oc_messages", lambda _: deepcopy(messages))
        assert oc_seat.wait_phase(OC)[0] == "done"
        opencode = oc_seat._turn_end(OC).phase
        observations.append((native_phase, claude, opencode))
    assert observations == [(expected, expected, expected)] * 2


@pytest.mark.parametrize("typed", [False, True], ids=["native text fallback", "typed task identity"])
def test_u1_neon_task_text_remains_a_named_evidence_exception(typed):
    """Section 2.3 item 1 demotes this text from lifecycle authority, not from parsing."""
    task = "fixture-session/task-17"
    legacy = ("Created At: 2026-12-06T00:00:00Z\n"
              "Tool is running as a background task with task id: " + task + "\n")
    reworded = "The same background task is running with identifier " + task
    rows = [{"content": legacy}, {"content": reworded}]
    if typed:
        rows = [{**row, "task_id": task} for row in rows]
    found = [_read_background_task(row, task) for row in rows]
    assert found == ([task, task] if typed else [task, None])
    # This pins the upstream evidence exception separately. It is not an
    # invented end-to-end phase oracle over a translated native notice.
