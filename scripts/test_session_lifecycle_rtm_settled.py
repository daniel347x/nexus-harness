"""R4 of [ap:XO8SQZ]: the three-runtime settled gate, not a close or a timer.

[ap:E7O4O0] sections 4.1–4.2 require positive empty work before the settled
clock can run. These are supplied native fact levels, not a claim that every
real script emits those levels. T3's U5 execution/delivery fixtures are reused.
"""
from copy import deepcopy

import pytest

import oc_agy
import oc_claude
import oc_seat
from claude_headless import collection
from claude_headless.antigravity import idle_blocker, work_status
from engine import switchboard
from test_agy_feed import delivery, execution
from test_session_lifecycle_phases import CC, MID, OC


WAIT = "bash scripts/oc_seat.sh wait ses_fixture_child --max 3000"

# name, Neon facts, Claude facts, native shells, inbox, close-settled, phases
# Neon facts copy the relevant T3 U5 rows; its file is deliberately untouched.
ROWS = [
    pytest.param(
        {"tasks": {"coverage": "complete", "items": [{"id": "fixture task"}]}, "fully_idle": False},
        {"background_tasks": {"fixture task": {"status": "running"}}},
        [{"id": "sh_task", "status": "running", "command": "sleep 600", "metadata": {"sessionID": OC}}],
        [], False, ("waiting", "waiting", "waiting"), id="background task running"),
    pytest.param(
        {"wake_pending": True}, {"native_wake_pending": True}, [],
        [{"id": "msg_wake", "type": "synthetic", "payload": {"text": "Background command finished"}}],
        False, ("waiting", "waiting", "waiting"), id="task ended and wake not consumed"),
    pytest.param(
        {}, {}, [], [], True, ("done", "done", "done"), id="wake consumed and episode closed"),
    pytest.param(
        {"tasks": {"coverage": "complete", "items": [{"id": "script wait", "command": WAIT}]},
         "fully_idle": False},
        {"background_tasks": {"script wait": {"status": "running", "command": WAIT}}},
        [{"id": "sh_wait", "status": "running", "command": WAIT, "metadata": {"sessionID": OC}}],
        [], False, ("waiting", "waiting", "waiting"), id="registered script background wait"),
]


@pytest.mark.parametrize("neon_facts,claude_facts,shells,inbox,settled,phases", ROWS)
def test_three_runtime_settled_table(monkeypatch, neon_facts, claude_facts, shells, inbox, settled, phases):
    monkeypatch.setattr(oc_claude, "_owned_watches", lambda _: 0)
    monkeypatch.setattr(switchboard, "owned_watches", lambda _: 0)
    neon = execution(
        schedule_scan={'requests': {}, 'prefix_through': -1, 'live_from': 0},
        schedule_denied=[],
        **deepcopy(neon_facts))
    report = delivery()
    record = {
        "execution_id": CC, "generation": 1, "owner": "host", "state": "ready",
        "last_input_uuid": MID, "native_state_required": True, "native_session_state": "idle",
        "primary_turn_cursor": 1, "native_state_push_cursor": 1,
        "background_level_known": True, "background_tasks": {}, "pending_message_uuids": [],
        "launch": {"collector_envelope": {"eligible": True}},
        "native_effective_settings_generation": 1,
        "native_effective_settings": {
            "autoCompactEnabled": False, "idleCompaction": False, "autoMemoryEnabled": False,
            "fastMode": False, "hooks": {}, "env": {
                "DISABLE_CRON": "1", "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1"}},
        **deepcopy(claude_facts),
    }
    before = deepcopy((neon, report, record, shells, inbox))
    # This is the pure predicate collect_session actually calls, with the
    # native envelope checked separately so a capability refusal cannot mask it.
    assert collection.rules.collection_refusal(record) is None
    blockers = collection.settlement_blockers(record, require_native=True)
    assert (not blockers) is settled
    claude_phase = oc_claude._read_turn(CC, record=record).phase

    send = idle_blocker(neon)
    close = idle_blocker(neon, include_tasks=True)
    assert (close is None) is settled
    assert (not oc_agy.socket_occupied(neon)) is settled
    neon_phase = work_status(neon, report)['phase']  # P2 H2.1-wire: the one card/1 phase function
    assert (neon_phase == "done") is settled
    # T3's honest distinction: a registered background task admits Send but
    # refuses close. A pending wake blocks both; settled work admits both.
    assert (send is None) is not bool(neon_facts.get("wake_pending"))

    messages = [{"id": "msg_input", "type": "user"},
                {"id": "msg_idle", "type": "idle", "outcome": "succeeded"}]
    reads = []

    def get(path, **kwargs):
        reads.append(path)
        if path == f"/api/session/{OC}":
            return {"id": OC, "location": {"directory": "/fixture/work"}}
        if path == "/api/session/active":
            return {}
        if path == "/api/debug/location":
            return [{"directory": "/fixture/work"}]
        if path.startswith("/api/shell?"):
            return deepcopy(shells)
        raise AssertionError(path)

    monkeypatch.setattr(oc_seat, "oc_get", get)
    monkeypatch.setattr(oc_seat, "oc_inbox", lambda _: deepcopy(inbox))
    monkeypatch.setattr(oc_seat, "oc_messages", lambda _: deepcopy(messages))
    opencode_phase = oc_seat.wait_phase(OC)[0]
    assert (opencode_phase == "done") is settled
    assert (neon_phase, claude_phase, opencode_phase) == phases
    if shells:
        assert any(path.startswith("/api/shell?") for path in reads)
    # Section 2.2, flipped on purpose by U05 ([ap:DJYJQ4]): a nonempty OpenCode
    # inbox with no owned execution reads waiting (no longer inferred running).
    if inbox:
        assert opencode_phase == "waiting" and not settled
    assert (neon, report, record, shells, inbox) == before
