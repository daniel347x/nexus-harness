"""U1 of [ap:E7O4O0] rev 1, section 8.1: today's three deciding adapters.

Section 2.4 proposes one card and one phase function; these are deliberately not
that proposed vocabulary. In particular, section 2.2 separates a closed turn
from a live process, archive from absence, and Neon phase from writer release.
Every runtime boundary below is an in-memory double. Nothing connects live.
"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

import oc_agy
import oc_claude
import oc_seat
from claude_headless.antigravity import _phase_with_flags
from engine import switchboard
from oc_client import OpenCodeError
from seat_turn import TurnEnd


AGY = "agy-00000000-0000-4000-8000-000000000001"
CC = "cc-00000000-0000-4000-8000-000000000002"
OC = "ses_lifecycle_fixture"
MID = "00000000-0000-4000-8000-000000000003"
DELIVERY = {"results": [], "complete": True, "required_incomplete": False,
            "observation_pending": False}

# One fact table, with native spellings and explicit expected answers per runtime.
# Each expected tuple is (decision phase, public phase, public live).
# Claude's first half says running for background work; _read_turn adds waiting.
FACTS = [
    pytest.param(
        {"own_turn": "running", "fully_idle": False},
        {"native_session_state": "running"}, {"active": True},
        {"neon": ("running", "running", True), "claude": ("running", "running", True),
         "opencode": ("running", "running", True)}, id="open turn"),
    pytest.param(
        {}, {}, {},
        {"neon": ("done", "done", False), "claude": ("done", "done", False),
         "opencode": ("done", "done", False)}, id="closed turn with live owner"),
    pytest.param(
        {"tasks": {"coverage": "complete", "items": [{"id": "task one"}]}, "fully_idle": False},
        {"background_tasks": {"task one": {"status": "running"}}}, {"shell": True},
        {"neon": ("waiting", "waiting", True), "claude": ("running", "waiting", True),
         "opencode": ("waiting", "waiting", True)}, id="closed turn with background work"),
    pytest.param(
        {"owner": "unknown"}, {"owner": "unknown", "state": "ownership_unknown"}, {"unreachable": True},
        {"neon": ("unknown", "unknown", None), "claude": ("unknown", "unknown", None),
         "opencode": ("unknown", "unknown", None)}, id="ownership or transport unknown"),
    pytest.param(
        {"own_turn": "running", "fully_idle": False},
        {"native_session_state": "running", "archived": True}, {"active": True, "archived": True},
        {"neon": ("running", "running", True), "claude": ("running", "gone", False),
         "opencode": ("gone", "gone", False)}, id="archived and active OpenCode session"),
    pytest.param(
        {"owner": "gone"}, {"owner": "gone"}, {"deleted": True},
        {"neon": ("done", "done", False), "claude": ("done", "done", False),
         "opencode": ("gone", "gone", False)}, id="gone owner without positive Neon absence"),
]


@pytest.mark.parametrize("neon,claude,opencode,expected", FACTS)
def test_u1_native_phase_table(monkeypatch, neon, claude, opencode, expected):
    monkeypatch.setattr(oc_claude, "_owned_watches", lambda _: 0)
    monkeypatch.setattr(switchboard, "owned_watches", lambda _: 0)

    record = {
        "execution_id": AGY, "generation": 1, "owner": "owned", "durability": "verified",
        "state": "ready", "setup_complete": True, "choices": {"verified": True},
        "own_turn": "idle", "active_response": None, "pending_inputs": [],
        "pending_message_uuids": [], "tasks": {"coverage": "complete", "items": []},
        "fully_idle": True, "wake_pending": False, "last_input_uuid": MID,
        "final_response": {"stopReason": "end_turn"}, **deepcopy(neon),
    }
    phase, attention = _phase_with_flags(record, deepcopy(DELIVERY))
    turn = oc_agy._turn_end(AGY, record={**record, "phase": phase, "delivery_attention": attention})
    assert (phase, turn.phase, turn.live) == expected["neon"]
    assert attention is False
    # Section 2.2: a historical done verdict is not positive process absence.
    if record["owner"] == "gone":
        assert "owner_evidence" not in record
        assert oc_agy.socket_occupied(record) is True

    record = {
        "execution_id": CC, "generation": 1, "owner": "host", "state": "ready",
        "last_input_uuid": MID, "native_session_state": "idle", "native_state_required": True,
        "pending_message_uuids": [], "background_tasks": {}, **deepcopy(claude),
    }
    receipt = {"message_uuid": MID, "completed": True, "results": []}
    calls = []

    def call(method, **params):
        calls.append((method, params))
        if method == "state":
            return deepcopy(record)
        if method == "receipt":
            assert params["message_uuid"] == MID
            return deepcopy(receipt)
        if method == "undelivered":
            return []
        raise AssertionError((method, params))

    phase = oc_claude._seat_phase_typed(record, receipt=receipt)[0]
    turn = oc_claude._read_turn(CC, host=SimpleNamespace(call=call))
    assert (phase, turn.phase, turn.live) == expected["claude"]
    assert calls[0][0] == "state"
    if not claude and not neon:
        assert turn.owner == "host" and turn.resumable is False
        assert record["native_session_state"] == "idle"  # the live owner did not exit

    session = {"id": OC, "location": {"directory": "/fixture/work"},
               "outcome": "succeeded", "time": {"created": 1,
               **({"archived": 2} if opencode.get("archived") else {})}}
    messages = [{"id": "msg_input", "type": "user"},
                {"id": "msg_idle", "type": "idle", "outcome": "succeeded"}]
    calls = []

    def get(path, **kwargs):
        calls.append(path)
        if opencode.get("unreachable"):
            raise ConnectionError("The fixture server is unavailable")
        if path == f"/api/session/{OC}":
            if opencode.get("deleted"):
                raise OpenCodeError(404, "SessionNotFoundError", "No fixture session")
            return deepcopy(session)
        if path == "/api/session/active":
            return {OC: {"type": "running"}} if opencode.get("active") else {}
        if path == "/api/debug/location":
            return [{"directory": "/fixture/work"}]
        if path.startswith("/api/shell?"):
            return ([{"id": "sh_fixture", "status": "running", "command": "sleep 60",
                      "metadata": {"sessionID": OC}}] if opencode.get("shell") else [])
        raise AssertionError(path)

    monkeypatch.setattr(oc_seat, "oc_get", get)
    monkeypatch.setattr(oc_seat, "oc_inbox", lambda _: [])
    monkeypatch.setattr(oc_seat, "oc_messages", lambda _: deepcopy(messages))
    phase, _, _, observed = oc_seat.wait_phase(OC)
    # TurnEnd.live means live work, not whether the shared OpenCode service exists.
    assert (phase, phase, TurnEnd(phase).live) == expected["opencode"]
    if opencode.get("archived"):
        # Section 2.3, text path 10: archive currently masks positive active evidence.
        assert observed["time"]["archived"] == 2
        assert get("/api/session/active")[OC] == {"type": "running"}
