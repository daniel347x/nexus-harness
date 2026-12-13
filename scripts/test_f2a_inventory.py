"""F2-A inventory parity: NOW, running, find and sessions take one Room answer, never a backend's busy list.

Every case builds a real engine index with the F1 fixture factories (``fixtures/w1_fixtures.py``) and reads the
producer's own answers through ``Room``: nothing here stubs the verdict it checks. The vector is one program with a
done session (never running), one with a running session (running), a silent backend (unknown, never stuck) and an
absent index (unknown, never idle or finished).
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from engine.meta import Meta, index
from engine.room import Room
from fixtures.w1_fixtures import T0, make_card1, make_meta_store
import oc_running
import oc_sessions
import oc_view_find as find
import oc_view_now as N

P = "[ap:TES001]"
DONE = "ses_f2adone0001"       # a done OpenCode session of P: resident or not, never working
LIVE = "ses_f2alive0001"       # a running OpenCode session of P: the one live member
QUIET = time.time() - 3600     # an hour quiet: past program_cards' ten-minute grace


class Cards:
    """ProgramCards' load() seam: the 📇 card store, unrelated to session truth."""

    def __init__(self, cards):
        self.cards = cards

    def load(self, core):
        return self.cards.get(core)


def card(*, result=None, owed=()):
    found = {"title": "Inventory fixture", "kind": "full", "purpose": {"at": 1, "by": "M", "text": "Purpose."},
             "owed": {"at": 2, "by": "C", "items": list(owed)}}
    if result:
        found["result"] = {"at": 2, "by": "C", "state": result, "text": "Result."}
    return found


def session(sid, program=P, *, updated=QUIET, parent=None, **md):
    """One native inventory row (OpenCode's API shape) naming its program."""
    return {"id": sid, "title": f"{program} fixture", "parentID": parent, "agent": None, "model": None,
            "metadata": {"program": program, **md},
            "time": {"created": int(updated * 1000) - 60_000, "updated": int(updated * 1000)}}


def room_with(*, cards=(), silent=(), programs=(P,)):
    """A Room over a real in-memory index holding these card/1 sessions and program rows."""
    rows = [{"id": c["id"], "program": c.get("identity", {}).get("program"),
             "facts": {"card1": c}, "created": QUIET - 60, "recency": QUIET, "updated_at": QUIET} for c in cards]
    store = make_meta_store(sessions=rows, programs=[{"handle": handle, "kind": "full"} for handle in programs],
                            silent_feeds=silent)
    return Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)


@pytest.fixture
def stores(monkeypatch):
    """The reads outside the engine store are not this file's subject: no stars, no seals, and a tiny Meta whose
    overview holds no program, so Program Core's pause read is answered locally instead of on the live estate."""
    import oc_meta
    import oc_pins
    import oc_seal_ledger
    monkeypatch.setattr(oc_pins.SessionPins, "all", lambda self: {})
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: {})
    empty = Meta(make_meta_store(), feeds={}, clock=lambda: T0)
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: empty)
    return monkeypatch


def inventory(sessions, status=None, *, cards=(), silent=(), programs=(P,), cut_ms=None):
    """A NOW window carrying the native rows and Room's own inventory, as window_inventory builds it."""
    room = room_with(cards=cards, silent=silent, programs=programs)
    return N.Window(sessions, status or {}, True, [], "database",
                    room=N.room_inventory(QUIET * 1000 if cut_ms is None else cut_ms, room=room))


def row_for(window, cards, handle=P):
    return next(r for r in N.program_rows(window, cards=cards, now_ms=QUIET * 1000) if r.handle == handle)


def test_a_done_session_never_reads_running_even_when_the_backend_calls_it_busy(stores):
    """C19: Room's answer decides. A natively busy status cannot make a done session work, and a resident process
    never asks for a turn."""
    done = make_card1(DONE, runtime="opencode", phase="done", program=P)
    window = inventory([session(DONE)], {DONE: "busy"}, cards=[done])
    row = row_for(window, Cards({"TES001": card(result="done")}))
    assert row.group == "finished" and row.busy == []
    assert N.session_status(window, DONE) == "idle"          # Room's token, not the native "busy"


def test_a_running_session_reads_running_from_room_alone(stores):
    live = make_card1(LIVE, runtime="opencode", phase="running", program=P)
    window = inventory([session(LIVE)], {}, cards=[live])
    row = row_for(window, Cards({"TES001": card()}))
    assert row.group == "running" and [s["id"] for s in row.busy] == [LIVE]
    assert N.session_status(window, LIVE) == "busy"


def test_program_rows_takes_its_answer_from_room_program_data(stores):
    """Room.program(P)'s own turn_live, active_sessions and holder drive the row: a live member is running, and a
    program Room says has nothing working is finished even while the backend calls its done session busy."""
    live = make_card1(LIVE, runtime="opencode", phase="running", program=P)
    done = make_card1(DONE, runtime="opencode", phase="done", program=P)
    window = inventory([session(LIVE), session(DONE)], {DONE: "busy"}, cards=[live, done])
    row = row_for(window, Cards({"TES001": card()}))
    assert row.group == "running" and [s["id"] for s in row.busy] == [LIVE]
    only_done = inventory([session(DONE)], {DONE: "busy"}, cards=[done])
    finished = row_for(only_done, Cards({"TES001": card(result="done")}))
    assert finished.group == "finished" and finished.busy == []


def test_a_silent_feed_reads_unknown_and_never_stuck(stores):
    """C19 case 7: a silent backend leaves the program's answer unknown; a quiet program is not accused of being
    stuck, and the card's group is not 'needs_you'."""
    done = make_card1(DONE, runtime="opencode", phase="done", program=P)
    window = inventory([session(DONE)], {DONE: "busy"}, cards=[done], silent=("opencode",))
    row = row_for(window, Cards({"TES001": card()}))
    assert row.group == "running" and row.busy == []          # no evidence of work, none of death
    assert "stuck" not in row.reason


def test_without_a_room_answer_nothing_is_accused_or_finished(stores):
    """An unindexed estate (no Room answer) reads unknown: the program is not stuck and the native busy status is
    not a verdict; a done card's real verdict still shows."""
    window = N.Window([session(DONE)], {DONE: "busy"}, True, [], "database")     # no room evidence at all
    row = row_for(window, Cards({"TES001": card()}))
    assert row.group == "running" and "stuck" not in row.reason
    finished = row_for(window, Cards({"TES001": card(result="done")}))
    assert finished.group == "finished"


def test_program_index_judges_a_program_without_a_live_row_as_unknown(stores):
    """oc_view_find.program_index: no live row means unknown liveness, so a quiet card with no Result is never the old
    fabricated 'stuck'; the index's own four groups still show it as not needs-you."""
    entries = {e["core"]: e for e in find.program_index({}, {"TES001": card()}, {}, {})}
    assert entries["TES001"]["group"] == "finished" and "stuck" not in entries["TES001"]["reason"]
    halted = {e["core"]: e for e in find.program_index({}, {"TES001": card(result="halted")}, {}, {})}
    assert halted["TES001"]["group"] == "needs_you"


def test_session_status_is_unknown_when_room_cannot_read_the_source(stores):
    """A session Room cannot read is UNKNOWN, never idle; a Window built without Room's data answers UNKNOWN (there is
    no native fallback: absence from Room's running page is not proof of idle)."""
    done = make_card1(DONE, runtime="opencode", phase="done", program=P)
    room = room_with(cards=[done])
    room_answer = N.room_inventory(QUIET * 1000, room=room)
    window = N.Window([session(DONE)], {DONE: "busy"}, True, [], "database", room=room_answer)
    assert N.session_status(window, DONE) == "idle"           # Room's own token, not the native "busy"
    assert N.session_status(window, "ses_absent00001") is None  # Room holds no such session: UNKNOWN
    silent = N.Window([session(DONE)], {DONE: "busy"}, True, [], "database",
                      room=N.room_inventory(QUIET * 1000, room=room_with(cards=[done], silent=("opencode",))))
    assert N.session_status(silent, DONE) == "unknown"
    native = N.Window([session(DONE)], {DONE: "busy"}, True, [], "database",
                      source_status={"opencode": "ok", "claude": "ok", "antigravity": "ok"})
    assert N.session_status(native, DONE) is None             # no Room evidence: UNKNOWN, never the native status


def test_room_inventory_pages_running_sessions_and_window_tokens(stores):
    live = make_card1(LIVE, runtime="opencode", phase="running", program=P)
    done = make_card1(DONE, runtime="opencode", phase="done", program=P)
    answer = N.room_inventory(QUIET * 1000, room=room_with(cards=[live, done]))
    assert answer["ok"] is True
    assert set(answer["active"]) == {LIVE} and answer["tokens"] == {LIVE: "busy", DONE: "idle"}
    assert answer["coverage"]["opencode"] == "ok"


def test_room_inventory_is_explicit_unknown_without_the_index(stores):
    from engine.store import Store
    empty = Room.over(Store.memory(), meta=Meta(Store.memory(), feeds={}, clock=lambda: T0))
    answer = N.room_inventory(room=empty)
    assert answer["ok"] is False and answer["active"] == {} and answer["notes"]


def test_collect_running_takes_room_membership_not_the_native_active_list(stores, monkeypatch):
    """view --running: Room's running page names the live sessions; no native active list or inventory is read."""
    from engine.room import Room
    live = make_card1(LIVE, runtime="opencode", phase="running", program=P)
    room = room_with(cards=[live])
    monkeypatch.setattr(Room, "open", classmethod(lambda cls, path=None: room))
    monkeypatch.setattr(oc_running, "proxy_states", lambda: {})
    for module, name in (("oc_client", "oc_get"), ("oc_client", "oc_list"), ("oc_client", "oc_running_shells"),
                         ("oc_claude_view", "inventory"), ("oc_view_now", "db_sessions"),
                         ("oc_view_now", "agy_inventory"), ("oc_view_now", "room_inventory")):
        monkeypatch.setattr(f"{module}.{name}",
                            lambda *a, **k: (_ for _ in ()).throw(AssertionError("a native reader was called")))
    data = asyncio.run(oc_running.collect_running(no_workflowy=True))
    assert set(data["active"]) == {LIVE}
    assert LIVE in {s["id"] for s in data["sessions"]}        # the canonical live row is the inventory row
    assert data["exit"] == 0


def test_collect_running_reports_unknown_instead_of_zero_running(stores, monkeypatch):
    from engine.room import Room
    from engine.store import StoreError

    def unavailable(cls, path=None):
        raise StoreError("no engine store at fixture")

    monkeypatch.setattr(Room, "open", classmethod(unavailable))
    monkeypatch.setattr(oc_running, "proxy_states", lambda: {})
    data = asyncio.run(oc_running.collect_running(no_workflowy=True))
    assert "error" in data and "UNKNOWN" in data["error"]
    assert data.get("empty") is not True
    # A Room answer that refuses its own coverage is the same explicit UNKNOWN, never zero running.
    live = make_card1(LIVE, runtime="opencode", phase="running", program=P)
    room = room_with(cards=[live])
    monkeypatch.setattr(room, "sessions", lambda **kwargs: {
        "ok": False, "error": {"code": "unknown_coverage", "message": "index absent"}, "items": []})
    monkeypatch.setattr(Room, "open", classmethod(lambda cls, path=None: room))
    data = asyncio.run(oc_running.collect_running(no_workflowy=True))
    assert "error" in data and "UNKNOWN" in data["error"] and "index absent" in data["error"]
    assert data.get("empty") is not True


def test_ask_meta_takes_room_program_inventory(stores):
    """oc_sessions: Room's program inventory names the snapshot's programs, its program answer the holder, its own
    session listing the members and tenures, and Room.session each session's reading."""
    live = make_card1(LIVE, runtime="opencode", phase="running", program=P)
    store = make_meta_store(sessions=[{"id": LIVE, "program": P, "facts": {"card1": live},
                                       "created": QUIET - 60, "recency": QUIET, "updated_at": QUIET}],
                            programs=[{"handle": P, "kind": "full"}])
    room = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)
    coverage, views, states = oc_sessions._ask_meta(room, [LIVE], [])
    assert P in views and views[P][0]["members"] == [LIVE]
    assert states[LIVE] == "busy"
    assert isinstance(coverage, dict) and coverage.get("opencode", {}).get("state") == "ok"
    # a program a session names but Room does not hold is still asked, honestly (no invented membership)
    empty = make_meta_store()
    room = Room.over(empty, meta=Meta(empty, feeds={}, clock=lambda: T0), clock=lambda: T0)
    coverage, views, states = oc_sessions._ask_meta(room, [], ["[ap:MISSIN]"])
    assert "[ap:MISSIN]" in views and not (views["[ap:MISSIN]"][0]["members"] if views["[ap:MISSIN]"][0] else ())


def test_static_the_private_inventory_helpers_are_gone():
    root = Path(__file__).resolve().parent
    view_now = (root / "oc_view_now.py").read_text()
    view_find = (root / "oc_view_find.py").read_text()
    assert "_superseded_socket_workers" not in view_now
    assert "def _agy_index_status" not in view_now          # the split collapsed into one token projection
    assert "return _agy_card_status(value)" in view_now
    assert "live=False" not in view_find
    assert "Room" in view_now and "room_inventory" in view_now
