"""Targeted summary_wire JSON provenance tests (pre-D2 oc_meta/oc_seal_ledger world tests retired;
Room-only NOW/Boom coverage lives in test_oc_view_room_only.py, test_no_cli_lock_or_poll_deadlines_9b.py,
test_u9_c1b_boom_cut1_and_decoders.py, test_boom_execution.py, test_oc_view_summary.py, and test_oc_view_answer.py)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_view_summary as S


def test_a_tool_answer_s_json_carries_its_provenance_beside_the_frozen_fields():
    """Specification [ap:GMOCN3] §2.4: mode and build.request tools, build.route and build.tools, the gatherer's job,
    asks and hand-off on investigator, answerer beside it, thread.offered and thread.selectedBy; the sealed boom's
    projection gains nothing."""
    answerer = {"agent": "quick-opus55-xhigh", "model": "claude-opus-5-5", "effort": "xhigh", "sessionId": "cc-answer",
                "socket": "[ap:ANSWR1]", "toolCalls": 9, "asks": 2, "messages": 3, "completionTurn": False,
                "seconds": 660, "usage": {"input": 2_000_000, "cacheRead": 0, "cacheWrite": 0, "output": 9_000}}
    investigator = {"agent": "quick-grok47sub-xhigh", "model": "xai/grok-4.7", "effort": "xhigh", "job": "select",
                    "asks": 3, "handoffTokens": 120_000}
    tools = {"size": "large", "budget": 250_000, "selection": 200_000, "ceiling": 375_000, "handoff": 118_000}
    result = {"status": "ready", "text": "THE ANSWER.", "at": 1_800_000_000, "cached": True, "model": "claude-opus-5-5",
              "effort": "xhigh", "seconds": 660, "usage": {"input_tokens": 2_000_000}, "error": None, "mode": "tools",
              "answerer": answerer, "investigator": investigator,
              "build": {"route": "gathered", "request": "tools", "tools": tools, "answerer": answerer,
                        "investigator": investigator},
              "thread": {"attached": [{"key": "k2", "hint": "Then?", "at": 1_799_990_000}], "dropped": [],
                         "offered": [{"n": 1, "key": "k1", "question": "First?", "at": 1_799_980_000, "characters": 12},
                                     {"n": 2, "key": "k2", "question": "Then?", "at": 1_799_990_000, "characters": 34}],
                         "selectedBy": "gatherer"},
              "update": {"runId": "r" * 32, "mode": "tools", "state": "summarizing", "kind": "full",
                         "markers": ["[ap:WAITAP]"]}, "_json": True}
    wire = S.summary_wire(result)
    assert (wire["mode"], wire["build"]["request"], wire["build"]["route"]) == ("tools", "tools", "gathered")
    assert wire["build"]["tools"] == tools and wire["build"]["answerer"] == answerer
    assert wire["investigator"] == investigator and wire["answerer"] == answerer
    assert set(wire["answerer"]) == {"agent", "model", "effort", "sessionId", "socket", "toolCalls", "asks", "messages",
                                     "completionTurn", "seconds", "usage"}
    assert wire["thread"]["selectedBy"] == "gatherer" and wire["thread"]["offered"] == [
        {"n": 1, "key": "k1", "question": "First?", "answeredAt": 1_799_980_000_000, "characters": 12},
        {"n": 2, "key": "k2", "question": "Then?", "answeredAt": 1_799_990_000_000, "characters": 34}]
    assert wire["thread"]["attached"] == [{"key": "k2", "question": "Then?", "answeredAt": 1_799_990_000_000}]
    assert wire["update"]["state"] == "summarizing" and wire["update"]["result"] is None  # JSON never names a marker
    sealed = S.summary_wire({**result, "mode": "summary", "answerer": None, "build": {"route": "direct"},
                             "thread": {"attached": [], "dropped": []}})
    assert "answerer" not in sealed and set(sealed["thread"]) == {"attached", "dropped"}
