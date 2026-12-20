"""Retained exclusion of Boom sockets and saved answers from program evidence."""
from __future__ import annotations

import oc_view_story as T

def test_the_boom_s_own_sockets_are_never_program_records_but_their_q_and_as_stay():
    """The packet excludes Boom briefs and saved answer nodes; recorded Q&As remain evidence."""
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
