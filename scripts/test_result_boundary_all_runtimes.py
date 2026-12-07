"""P3 [ap:Y1I5DT] E1.3: a result boundary on every runtime. ``oc_landing.result_boundary`` is the one definition
(NP4: ``oc_agy.result_boundary`` is gone), unchanged in shape and text; a Claude or an OpenCode start that names a
socket stamps it on the input it sends, exactly as Neon's starts do, with the input id chosen before the send (Claude's
recorded UUID; OpenCode's minted ``msg_`` id), and keeps it with the first-input record."""
from pathlib import Path

import oc_agy
import oc_landing
import oc_seat
from engine.meta import rules
from test_oc_seat_first_input import (CLAUDE_AGENT, OPENCODE_AGENT, PROGRAM, SOCKET, host, record_of,  # noqa: F401
                                      wire)


def named(rec) -> dict | None:
    """What Program Core reads from a socket whose Result carries the boundary's line (rules.landing_attribution)."""
    return rules.landing_attribution("## Result\n" + rec["result_boundary"]["marker"] + "\n\nThe work.\n")


def test_claude_start_stamps_boundary(host):
    eid = oc_seat.start_quick(agent=CLAUDE_AGENT, socket=SOCKET, program=PROGRAM)
    rec = record_of(eid)
    assert rec["result_boundary"] == oc_landing.result_boundary(eid, SOCKET, rec["message_id"])
    assert rec["result_boundary"]["marker"] in rec["text"]              # the input it sends asks for the line
    assert host.sent == [rec["text"]] and list(host.receipts) == [rec["message_id"]]   # sent under the recorded uuid
    assert named(rec) == {"execution_id": eid, "message_uuid": rec["message_id"]}


def test_opencode_start_stamps_minted_msg_id(wire):
    sid = oc_seat.start_quick(agent=OPENCODE_AGENT, socket=SOCKET, program=PROGRAM)
    rec = record_of(sid)
    assert rec["message_id"].startswith("msg_")                         # oc_client.new_message_id, before the send
    assert rec["result_boundary"] == oc_landing.result_boundary(sid, SOCKET, rec["message_id"])
    assert rec["result_boundary"]["marker"] in rec["text"]
    prompts = [body for method, route, body in wire.calls if route == f"/api/session/{sid}/prompt"]
    assert prompts == [{"text": rec["text"], "metadata": {"stamp": rec["stamp"]}, "id": rec["message_id"]}]
    assert named(rec) == {"execution_id": sid, "message_uuid": rec["message_id"]}


def test_neon_unchanged():
    eid, mid = "agy-11111111-2222-4333-8444-555555555555", "66666666-7777-4888-9999-000000000000"
    assert oc_landing.result_boundary(eid, "[ap:SOCK01]", mid) == {
        "execution_id": eid, "socket": "[ap:SOCK01]", "message_uuid": mid,
        "marker": f"Result execution: {eid} · first input {mid}"}          # the shape and the text, unchanged
    assert not hasattr(oc_agy, "result_boundary")                      # NP4: one definition
    source = (Path(oc_agy.__file__).read_text(encoding="utf-8"))
    assert "def result_boundary" not in source
    assert rules.landing_attribution("## Result\n" + oc_landing.result_boundary(eid, "[ap:SOCK01]", mid)["marker"]
                                     + "\n") == {"execution_id": eid, "message_uuid": mid}
