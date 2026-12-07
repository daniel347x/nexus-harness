"""U1 of [ap:E7O4O0] rev 1.1, section 8.1: today's three deciding adapters.

Section 2.4 proposes one card and one phase function; these are deliberately not
that proposed vocabulary. In particular, section 2.2 separates a closed turn
from a live process, archive from absence, and Neon phase from writer release.
Every runtime boundary below is an in-memory double. Nothing connects live.
Section 2.1 now separates running (an open own turn) from waiting (no open turn,
but work pending). Idle is a work fact independent of process residence: both
resident and positively closed idle fixtures still read done in today's code.
U05 ([ap:DJYJQ4]) flipped the OpenCode archive row on purpose: OpenCode's phase
is now Program Core's card writer's one decision (section 2.5, item 10 of 2.3),
and archive is a fact beside it, never absence.
"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

import oc_agy
import oc_claude
import oc_seat
from claude_headless.antigravity import work_status
from engine import switchboard
from oc_client import OpenCodeError
from seat_turn import TurnEnd


AGY = "agy-00000000-0000-4000-8000-000000000001"
CC = "cc-00000000-0000-4000-8000-000000000002"
OC = "ses_lifecycle_fixture"
MID = "00000000-0000-4000-8000-000000000003"
WITNESS = {"pid": 424242, "start_ticks": 12345, "boot_id": "fixture boot"}
RUN_DIR = "/fixture/generation-1"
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
         "opencode": ("running", "running", True)}, id="running with an open own turn"),
    pytest.param(
        {}, {}, {},
        {"neon": ("done", "done", False), "claude": ("done", "done", False),
         "opencode": ("done", "done", False)}, id="idle work with resident native owners"),
    pytest.param(
        {"tasks": {"coverage": "complete", "items": [{"id": "task one"}]}, "fully_idle": False},
        {"background_tasks": {"task one": {"status": "running"}}}, {"shell": True},
        {"neon": ("waiting", "waiting", True), "claude": ("running", "waiting", True),
         "opencode": ("waiting", "waiting", True)}, id="waiting with no open own turn"),
    pytest.param(
        {"owner": "unknown"}, {"owner": "unknown", "state": "ownership_unknown"}, {"unreachable": True},
        {"neon": ("unknown", "unknown", None), "claude": ("unknown", "unknown", None),
         "opencode": ("unknown", "unknown", None)}, id="ownership or transport unknown"),
    pytest.param(
        {"own_turn": "running", "fully_idle": False},
        {"native_session_state": "running", "archived": True}, {"active": True, "archived": True},
        {"neon": ("running", "running", True), "claude": ("running", "gone", False),
         "opencode": ("running", "running", True)}, id="archived and active OpenCode session"),
    pytest.param(
        {"owner": "gone"}, {"owner": "gone"}, {"deleted": True},
        {"neon": ("done", "done", False), "claude": ("done", "done", False),
         "opencode": ("gone", "gone", False), "neon_occupied": True},
        id="idle work with unproved Neon process absence"),
    pytest.param(
        {"owner": "gone", "owner_evidence": {
            "process_witness": WITNESS, "generation": 1, "run_dir": RUN_DIR,
            "process_checked": True, "process_absent": True, "lock_held": False}},
        {"owner": "gone"}, {},
        {"neon": ("done", "done", False), "claude": ("done", "done", False),
         "opencode": ("done", "done", False), "neon_occupied": False},
        id="idle work with closed native owners and no OpenCode process"),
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
        "process_witness": deepcopy(WITNESS), "run_dir": RUN_DIR,
        "final_response": {"stopReason": "end_turn"}, **deepcopy(neon),
    }
    # P2 H2.1-wire: the phase now comes from card/1, never the deleted Neon oracle.
    status = work_status(record, deepcopy(DELIVERY))
    phase, attention = status['phase'], status['delivery_attention']
    turn = oc_agy._turn_end(AGY, record={**record, "phase": phase, "delivery_attention": attention})
    assert (phase, turn.phase, turn.live) == expected["neon"]
    assert attention is False
    if record["tasks"]["items"]:
        # Rev 1.1 section 2.1: waiting is not running; the own episode is closed.
        assert record["own_turn"] == "idle" and turn.phase == "waiting"
    # Section 2.2: a historical done verdict is not positive process absence.
    if record["owner"] == "gone":
        assert oc_agy.socket_occupied(record) is expected["neon_occupied"]
        if expected["neon_occupied"]:
            assert "owner_evidence" not in record

    record = {
        "execution_id": CC, "generation": 1, "owner": "host", "state": "ready",
        "last_input_uuid": MID, "native_session_state": "idle", "native_state_required": True,
        "process_witness": deepcopy(WITNESS),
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
    if claude.get("owner") == "gone":
        # Rev 1.1: closed is compatible with idle work and a resumable conversation.
        assert turn.owner == "gone" and turn.resumable is True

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
        # Section 2.3, item 10: the archive stays a fact on the session the observation returns; its execution runs.
        assert observed["time"]["archived"] == 2
        assert get("/api/session/active")[OC] == {"type": "running"}
