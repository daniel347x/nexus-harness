"""E2's preserved CF-08 acceptance: the session decider reaches session.closed unchanged."""
from __future__ import annotations

from test_engine_meta import C1, T0, build, card


def test_session_close_reaches_session_closed_unchanged():
    meta, feeds, _ = build()
    feeds["claude"].put(card(C1, owner="host"))
    assert meta.step(T0)["errors"] == []
    by = {"kind": "session", "ref": C1, "attested": True}
    feeds["claude"].put(card(C1, owner="gone", decider=by, recency=T0 + 1))
    assert meta.step(T0 + 1)["errors"] == []
    [event] = [event for event in meta.changes(0).events if event.kind == "session.closed"]
    assert event.facts["decider"] == by
