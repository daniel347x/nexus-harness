"""§3.3's coarse lifecycle facts ([ap:E7O4O0], U05 Job 2): a process closed with its proof, a conversation captured, a
conversation forgotten, each close and forget with its typed decider (``holds.decider``, never prose). Through the real
Meta on in-memory adapters; the inbox never shows them (``test_engine_meta``'s inbox-log test)."""
from __future__ import annotations

import pytest

from engine.meta import _close_fact, _closed
from engine.meta.feeds import MemoryHistory
from test_engine_meta import C1, P, T0, W1, build, card

SID = "ses_facts001"


def facts(meta, kind):
    return [e for e in meta.changes().events if e.kind == kind]


def tracked():
    meta, f, clock = build(snapshot=lambda: ("fixture", []))
    meta.feeds["history"] = f["history"] = MemoryHistory()    # Meta holds its own copy of the feeds
    f["claude"].put(card(C1, title="the Conductor", busy=True))
    assert meta.step(T0)["errors"] == []
    f["claude"].put(card(W1, socket="[ap:SOCK01]", parent=C1, busy=True, created=T0 + 1, owner="host",
                         state="ready"))
    f["claude"].phase = lambda sid: ("done", [])
    assert meta.step(T0 + 5)["errors"] == []
    return meta, f


# every decider carries attested (P3 [ap:Y1I5DT] §4.4, E1.1): a card decider without it reads false
@pytest.mark.parametrize("closed,decider", [
    ({"close_reason": "collected", "exit_code": 0},
     {"kind": "collector", "ref": "close_reason:collected", "attested": False}),
    ({"exit_code": 0}, {"kind": "unknown", "ref": None, "attested": False}),
    ({"decider": {"kind": "watch_seat", "ref": "[ap:WATCH1]"}},
     {"kind": "watch_seat", "ref": "[ap:WATCH1]", "attested": False}),
    ({"decider": {"kind": "session", "ref": W1, "attested": True}},
     {"kind": "session", "ref": W1, "attested": True}),                                       # carried unchanged
    ({"decider": {"kind": "because it looked idle", "ref": None}},
     {"kind": "unknown", "ref": None, "attested": False}),                                   # never prose
])
def test_a_claude_process_closed_is_recorded_once_with_its_proof_and_decider(closed, decider):
    meta, f = tracked()
    f["claude"].put({**f["claude"].session(W1), "busy": False, "owner": "gone", "state": "exited", **closed})
    assert meta.step(T0 + 10)["errors"] == []
    assert meta.step(T0 + 15)["errors"] == []                       # still closed: never recorded twice
    [fact] = facts(meta, "session.closed")
    assert (fact.session, fact.program, fact.facts["backend"], fact.facts["decider"]) == (W1, P, "claude", decider)
    assert fact.facts["proof"]["owner"] == "gone" and fact.facts["proof"]["state"] == "exited"


def test_a_neon_close_needs_its_absence_proved_and_opencode_has_no_process():
    gone = {"backend": "antigravity", "facts": {"owner": "gone", "occupied": True, "generation": 1}}
    assert not _closed(gone)                                          # absence not proved: not closed yet
    proved = {**gone, "facts": {**gone["facts"], "occupied": False}}
    assert _closed(proved) and _close_fact(proved) == {
        "proof": {"owner": "gone", "occupied": False, "generation": 1, "agy_version": None},
        "decider": {"kind": "unknown", "ref": None, "attested": False}}
    assert not _closed({"backend": "opencode", "facts": {"owner": "gone"}})


def test_history_records_captures_and_forgets_past_its_cursor_with_the_history_decider():
    meta, f = tracked()
    assert meta.housekeeping(T0 + 20)["errors"] == []                # the first read records its cursor only
    archive = f["history"].archive
    archive[W1] = {"id": W1, "backend": "claude", "program_core": "PROG01", "archived_at": (T0 + 30) * 1000,
                   "pruned_at": None, "archive_version": 2}
    archive[SID] = {"id": SID, "backend": "opencode", "program_core": None, "archived_at": (T0 + 10) * 1000,
                    "pruned_at": (T0 + 40) * 1000, "archive_version": 1}
    archive["ses_old00001"] = {"id": "ses_old00001", "backend": "opencode", "program_core": "PROG01",
                               "archived_at": (T0 + 5) * 1000, "pruned_at": None}       # before the cursor: not news
    assert meta.housekeeping(T0 + 50)["errors"] == []
    assert meta.housekeeping(T0 + 60)["errors"] == []                # nothing new: nothing recorded again
    [captured] = facts(meta, "session.captured")
    assert (captured.session, captured.program, captured.at) == (W1, P, T0 + 30)
    [forgotten] = facts(meta, "session.forgotten")
    assert (forgotten.session, forgotten.at, forgotten.facts["decider"]) == (
        SID, T0 + 40, {"kind": "history", "ref": f"pruned_at:{int((T0 + 40) * 1000)}", "attested": False})


def test_a_session_gone_outside_history_is_forgotten_with_its_decider_unknown_and_never_twice():
    meta, f = tracked()
    session = {"id": SID, "title": "a worker", "metadata": {"program": P, "kind": "seat"},
               "time": {"created": T0 * 1000, "updated": T0 * 1000}}
    pruned = dict(session, id="ses_facts002")
    for s in (session, pruned):
        f["opencode"].write(s)
        f["opencode"].busy.add(s["id"])
    assert meta.step(T0 + 10)["errors"] == []
    f["history"].archive["ses_facts002"] = {"id": "ses_facts002", "pruned_at": (T0 + 12) * 1000}
    for s in (session, pruned):                                       # both deleted while they ran
        del f["opencode"].sessions[s["id"]]
        f["opencode"].busy.discard(s["id"])
    assert meta.step(T0 + 15)["errors"] == []
    assert {e.session for e in facts(meta, "seat.ended")} >= {SID, "ses_facts002"}
    [forgotten] = facts(meta, "session.forgotten")                    # History's own prune is recorded from History
    assert (forgotten.session, forgotten.facts["decider"]) == (SID, {"kind": "unknown", "ref": None,
                                                                     "attested": False})
