"""Retained pure-unit tests for live D2 delta decision policy (oc_view_cache) and Boom-socket
exclusion (oc_view_story.without_answers).

Pre-D2 oc_view_run.owner / process_start / _save_run / ToolBuild / tool_observe tests are retired;
live SQLite Boom execution and fencing coverage lives in test_boom_execution.py,
test_engine_boom.py, test_w4c_boom_cli_lifecycle.py, and test_u9_c1b_boom_cut1_and_decoders.py.
"""
from __future__ import annotations

import copy

import pytest

import oc_view_cache as C
import oc_view_story as T

HOUR = C.HOUR
TOOLS = C.tool_numbers("30K")
CUT = {"nodes": {"00000001-0000-4000-8000-000000000000": {"fingerprint": "old", "incorporated": True}}}


# ----------------------------------------------------------------------------------------------- the decisions

@pytest.mark.parametrize("base, refresh, now, kind", [
    ({"sameWords": True, "usable": True, "at": 1000}, False, 1000 + HOUR - 1, None),          # row 1
    ({"sameWords": True, "usable": True, "at": 1000}, False, 1000 + HOUR, "delta"),           # row 2 (or 3)
    ({"sameWords": True, "usable": True, "at": 1000, "checkedAt": 5000}, False, 5000 + HOUR - 1, None),  # row 3's hour
    ({"sameWords": True, "usable": True, "at": 1000, "checkedAt": 5000}, False, 5000 + HOUR, "delta"),
    ({"sameWords": False, "usable": True, "at": 9999}, False, 10000, "delta"),                # row 4, whatever its age
    (None, False, 10000, "full"),                                                             # row 5
    ({"sameWords": True, "usable": False, "recordId": "r1", "swept": True}, False, 10000, "full"),  # a swept answer
    ({"sameWords": True, "usable": True, "at": 9999}, True, 10000, "full"),                   # row 6
])
def test_question_action_decides_the_rows(base, refresh, now, kind):
    decided = C.question_action(base, refresh=refresh, now=now)
    assert decided["kind"] == kind and decided["reason"]
    if base and base.get("checkedAt") and kind is None:
        assert decided["reason"].startswith("Nothing in the program's records has changed since this answer")


def entry_with(**kw):
    base = {"account": {"status": "ready", "text": "AN ANSWER.", "at": 1000}, "cut": copy.deepcopy(CUT),
            "deltaCount": 0, "lastFullAt": 1000, "build": {"tools": {"size": "30K", "budget": 30_000}}}
    return {**base, **kw}


@pytest.mark.parametrize("base, kw, reason", [
    (entry_with(), {"refresh": True}, "Explicit refresh"),
    ({}, {}, "aged out"),
    (entry_with(account={"status": "unavailable", "text": None}), {}, "failed"),
    (entry_with(account={"status": "ready", "text": "Partial answer — Important work remains unchecked.\n\nX", "at": 1}),
     {}, "partial"),
    (entry_with(cut={"nodes": {}}), {}, "fingerprints"),
    (entry_with(deltaCount=3), {}, "Three deltas"),
    (entry_with(), {"numbers": C.tool_numbers("large")}, "wider scope"),
    (entry_with(), {"numbers": TOOLS, "changes_tokens": TOOLS["ceiling"] + 1}, "over this size's ceiling"),
])
def test_question_full_reason_names_each_trigger(base, kw, reason):
    assert reason in C.question_full_reason(base, **kw)


def test_age_alone_never_forces_a_full_build():
    """No 24-hour rule for a question: a base whose last full build is a week old still takes a delta."""
    assert C.question_full_reason(entry_with(lastFullAt=1, deltaCount=2), numbers=TOOLS, changes_tokens=10) is None
    assert C.question_action({"sameWords": True, "usable": True, "at": 1}, now=30 * 86400)["kind"] == "delta"


def test_the_boom_s_own_sockets_are_never_program_records_but_their_q_and_as_stay():
    """E2's finding: a 🧰 Boom answer socket (its agent's brief) reached a delta's changes. The packet, its changes and
    the probe leave the boom's sockets out, as B1 leaves out 🧾 Answer nodes; the 💬 Q&As under one stay."""
    rows = [{"id": "root", "title": "⚡ QUICK PROGRAM · X"},
            {"id": "s1", "parent_id": "root", "title": "🧰 Boom answer · X"},
            {"id": "n1", "parent_id": "s1", "title": "🧰 Boom answer · finish the deliverable"},
            {"id": "q1", "parent_id": "s1", "title": "💬 Q&A · the Conductor's answer"},
            {"id": "s2", "parent_id": "root", "title": "🔬 Boom research · X"},
            {"id": "n2", "parent_id": "s2", "title": "🔬 Boom research · finish the deliverable"},
            {"id": "a1", "parent_id": "root", "title": "🧾 Answer · run · words"},
            {"id": "a2", "parent_id": "a1", "title": "under a kept answer"},
            {"id": "leg", "parent_id": "root", "title": "⚖️ RESULT · Leg 1"}]
    assert [row["id"] for row in T.without_answers(rows)] == ["root", "q1", "leg"]
