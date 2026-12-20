"""Targeted summary_wire JSON provenance tests (pre-D2 oc_meta/oc_seal_ledger world tests retired;
Room-only NOW/Boom coverage lives in test_oc_view_room_only.py, test_no_cli_lock_or_poll_deadlines_9b.py,
test_u9_c1b_boom_cut1_and_decoders.py, test_boom_execution.py, test_oc_view_summary.py, and test_oc_view_answer.py)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_view_summary as S


def test_a_tool_answer_s_json_carries_its_provenance_beside_the_frozen_fields():
    """The retained answerer and frozen JSON fields survive without cut pipeline projections."""
    answerer = {"agent": "quick-opus55-xhigh", "model": "claude-opus-5-5", "effort": "xhigh", "sessionId": "cc-answer",
                "socket": "[ap:ANSWR1]", "toolCalls": 9, "asks": 2, "messages": 3, "completionTurn": False,
                "seconds": 660, "usage": {"input": 2_000_000, "cacheRead": 0, "cacheWrite": 0, "output": 9_000}}
    tools = {"size": "large", "budget": 250_000, "selection": 200_000, "ceiling": 375_000}
    result = {"status": "ready", "text": "THE ANSWER.", "at": 1_800_000_000, "cached": True, "model": "claude-opus-5-5",
              "effort": "xhigh", "seconds": 660, "usage": {"input_tokens": 2_000_000}, "error": None, "mode": "tools",
              "answerer": answerer,
              "build": {"route": "direct", "request": "tools", "tools": tools, "answerer": answerer},
              "update": {"runId": "r" * 32, "mode": "tools", "state": "summarizing", "kind": "full",
                         "markers": ["[ap:WAITAP]"]}, "_json": True}
    wire = S.summary_wire(result)
    assert (wire["mode"], wire["build"]["request"], wire["build"]["route"]) == ("tools", "tools", "direct")
    assert wire["build"]["tools"] == tools and wire["build"]["answerer"] == answerer
    assert wire["answerer"] == answerer and "investigator" not in wire and "thread" not in wire
    assert set(wire["answerer"]) == {"agent", "model", "effort", "sessionId", "socket", "toolCalls", "asks", "messages",
                                     "completionTurn", "seconds", "usage"}
    assert wire["update"]["state"] == "summarizing" and wire["update"]["result"] is None  # JSON never names a marker
    sealed = S.summary_wire({**result, "mode": "summary", "answerer": None, "build": {"route": "direct"}})
    assert "answerer" not in sealed and "thread" not in sealed
