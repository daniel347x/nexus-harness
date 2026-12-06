"""U4: pin today's return identity seam, not the proposed lifecycle card.

Contract: [ap:E7O4O0] rev 1.1, sections 8.1 U4 and 3.3. Section 3.3's later
build must deliberately replace the asserted Neon failure with native evidence.
All runtime and Workflowy reads below are local fixtures; no session is started.
"""
from unittest.mock import Mock

import pytest

import conductor_bookkeeping as bookkeeping
from engine.switchboard import return_lanes
import oc_claude
import oc_client
import oc_seat
from seat_turn import TurnEnd


@pytest.mark.parametrize("backend", ["claude", "opencode", "antigravity"])
def test_u4_snapshot_identity_through_return_consumers(monkeypatch, backend):
    session = {
        "claude": "cc-11111111-1111-4111-8111-111111111111",
        "opencode": "ses_lifecycle_u4",
        "antigravity": "agy-22222222-2222-4222-8222-222222222222",
    }[backend]
    record = {
        "last_input_uuid": "input-u4", "last_activity_at": 1_796_571_000,
        "generation": 3, "last_rpc_cursor": 71,
    }
    result = {"cursor": "fixture-store:41", "text": "The turn ended."}
    messages = [
        {"id": "older-user", "type": "user", "time": {"created": 1000}},
        {"id": "input-u4", "type": "user", "time": {"created": 2000}},
        {"id": "assistant-u4", "type": "assistant",
         "time": {"created": 3000, "completed": 4000}},
        {"id": "idle-u4", "type": "idle", "time": {"created": 5000}},
        # _snapshot must use the newest user BEFORE the closing idle marker.
        {"id": "later-user", "type": "user", "time": {"created": 6000}},
    ]
    evidence = ({"messages": messages, "idle": messages[3]} if backend == "opencode"
                else {"record": record, "result": result} if backend == "claude"
                else {"record": record})
    read_turn = Mock(return_value=TurnEnd("done", evidence=evidence))
    monkeypatch.setattr(return_lanes, "TURN_END", read_turn)
    monkeypatch.setattr(return_lanes, "NOTE_READER", Mock(return_value=""))

    # Exercise the REAL U1 evidence owner too. Neon currently falls into its
    # OpenCode branch; the stub records that misrouting without calling a server.
    claude_status = Mock(return_value={"phase": "done", "record": record, "last_result": result})
    wait_phase = Mock(return_value=(
        ("done", messages[:4], "Typed idle marker") if backend == "opencode"
        else ("gone", [], "No such OpenCode session")
    ))
    get_session = Mock(return_value={"time": {"created": 500}})
    monkeypatch.setattr(oc_claude, "status", claude_status)
    monkeypatch.setattr(oc_seat, "wait_phase", wait_phase)
    monkeypatch.setattr(oc_client, "oc_get", get_session)

    watch = {"program": "[ap:RE7EUZ]", "target": session,
             "return_target": {"kind": "seat", "session": session,
                               "socket": "[ap:FIXTURE]", "input_id": "input-u4"}}
    snapshot = return_lanes._snapshot(None, watch, now=1_796_571_100)
    read_turn.assert_called_once_with(session)
    expected_identity = {
        "claude": {"kind": "seat", "backend": "claude", "input": "input-u4",
                   "cursor": "fixture-store:41"},
        "opencode": {"kind": "seat", "backend": "opencode", "idle": "idle-u4",
                     "last_user": "input-u4"},
        "antigravity": {"kind": "seat", "backend": "antigravity", "input": "input-u4",
                        "generation": 3, "cursor": 71},
    }[backend]
    assert snapshot["identity"] == expected_identity
    assert snapshot["native"]["phase"] == "ended"

    awaited = return_lanes._awaited_input(watch, snapshot)
    witness = return_lanes._completion_witness(snapshot)
    established = return_lanes._establish_return_id(
        None, watch, {}, snapshot, now=1_796_571_100)
    if backend == "antigravity":
        # Section 3.3's build (U2 remediation W3): the Antigravity branch reads the same
        # input, generation and cursor the snapshot holds, so the awaited input, the
        # completion witness and U1's return id are all established, never misrouted.
        import oc_agy
        assert awaited is True
        assert witness == expected_identity
        wait_phase.assert_not_called()
        get_session.assert_not_called()
        claude_status.assert_not_called()
        receipt = {"message_uuid": "input-u4", "generation": 3, "responded": True,
                   "response_at": 1_796_571_050}
        monkeypatch.setattr(oc_agy, "_turn_end", Mock(return_value=TurnEnd(
            "done", evidence={"record": record, "receipt": receipt})))
        claim = bookkeeping.seat_return_evidence(session, program=watch["program"])
        assert (claim["completion_input_id"], claim["completion_generation"],
                claim["completion_cursor"]) == ("input-u4", 3, 71)
        established = return_lanes._establish_return_id(None, watch, {}, snapshot, now=1_796_571_100)
        assert established == {"return_id": claim["return_id"],
                               "owner_returned_at": claim["returned_at"]}
        assert "return_id_why" not in established
    else:
        assert awaited is True
        assert witness == expected_identity
        claim = bookkeeping.seat_return_evidence(session, program=watch["program"])
        assert established == {"return_id": claim["return_id"],
                               "owner_returned_at": claim["returned_at"]}
        assert "return_id_why" not in established
