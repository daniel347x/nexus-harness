"""Regression tests for Manager App live-update followers and /api/opencode/activity.

Covers the c6563103 live-update outage causes:
1. ClaudeList._fill uses pane_room.DRAIN_PAGE (not 20) and refreshes running programs on cold fill.
2. ClaudeList.follow scopes per-session events to their session and program.changed to Room.programs(handles=...),
   never draining all sessions of a large program on per-session or summary events.
3. ClaudeList.follow applies p_items returned by drain_program_sessions directly without N+1 Room.session() loops.
4. ClaudeList.follow batches large (>8) coverage/session reconciliations through Room.sessions_by_id().
5. OpenCodePrograms.activity() and _room_envelopes() work cleanly without the retired _room_lock attribute or
   stray @staticmethod, preserving Room-unknown suppression and live projections.
6. OpenCodePrograms._follow_once ignores Claude/Neon-only per-session telemetry, updates running cores via
   Room.programs(handles=...) on program.changed without draining all OpenCode sessions, and uses DRAIN_PAGE.
7. SnapshotBuilder uses its Room.changes prog.* event witnesses to skip seal-ledger and seal-queue SQLite scans
   on idle laps while rebuilding immediately on prog.seal_request_changed and prog.sealed.
"""
import scratch_settings  # noqa: F401 -- isolate Library and engine store before pane imports

from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "transcription-pane")]

from engine.mark.store import MarkStore  # noqa: E402
from engine.meta import index  # noqa: E402
from engine.prog.store import ProgRecords  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.seats import tenures as seats_tenures  # noqa: E402
import oc_seal_ledger  # noqa: E402
import opencode_programs  # noqa: E402
import pane_program_cards  # noqa: E402
import pane_room  # noqa: E402
from seal_queue import SealQueue, SealScan  # noqa: E402
from test_w1e_guard7_and_cards import PROGRAM, T0, execution, room_app  # noqa: E402
from test_w1e_room_readers import claude_record, neon_record  # noqa: E402
from test_w1e2_unknown_outage import NativeSources, assert_activity_omits, native_row, reader_for  # noqa: E402
from universe import UniverseEvidence  # noqa: E402


def _migrate_rig(rig):
    """Ensure mark_*, prog_* and typed card gates are open on the isolated room_app store."""
    from engine.prog import cards as cards_mod
    from engine.prog import reports as reports_mod
    MarkStore(rig.writer).admit_fresh(ts=T0)
    ProgRecords.ensure(rig.writer)
    ProgRecords(rig.writer).mark_migrated(at=T0)
    cards_mod.CardsStore(rig.writer)
    reports_mod.ReportsStore(rig.writer)
    with rig.writer.write("prog") as tx:
        tx.execute("INSERT OR REPLACE INTO prog_cards_meta(key, value) VALUES ('migrated_at', ?)", (str(T0),))


def test_claude_list_fill_uses_drain_page_not_20(room_app):
    """Cold _fill must page with pane_room.DRAIN_PAGE (1 page per backend), never regress to page_size=20."""
    rig = room_app
    _migrate_rig(rig)
    rig.program("BIGPRG")
    cc_ids = [execution("claude", 100 + n) for n in range(30)]
    agy_ids = [execution("antigravity", 200 + n) for n in range(25)]
    for i, sid in enumerate(cc_ids):
        rig.session(sid, program="[ap:BIGPRG]", phase="running" if i == 0 else "done")
    for sid in agy_ids:
        rig.session(sid, program="[ap:BIGPRG]")

    facade, _ = rig.facade(
        [claude_record(sid, program="[ap:BIGPRG]") for sid in cc_ids[:2]],
        [neon_record(sid, program="[ap:BIGPRG]") for sid in agy_ids[:2]],
    )
    follower = facade.claude_list
    rig.clear_calls()
    follower.follow()

    assert follower.last_error is None
    assert "BIGPRG" in follower._running_program_cores
    cc_calls = [kw for _, kw, _ in rig.calls["sessions"] if kw.get("backend") == "claude"]
    agy_calls = [kw for _, kw, _ in rig.calls["sessions"] if kw.get("backend") == "antigravity"]
    assert len(cc_calls) == 1 and cc_calls[0]["limit"] == pane_room.DRAIN_PAGE
    assert len(agy_calls) == 1 and agy_calls[0]["limit"] == pane_room.DRAIN_PAGE
    assert set(cc_ids) <= set(follower.rows)
    assert set(agy_ids) <= set(follower.rows)


def test_claude_list_follow_per_session_and_program_changed_never_drain_program_sessions(room_app):
    """Per-session events reconcile only their session; program.changed refreshes running cores via Room.programs."""
    rig = room_app
    _migrate_rig(rig)
    rig.program("BIGPRG")
    cc_ids = [execution("claude", 300 + n) for n in range(18)]
    for i, sid in enumerate(cc_ids):
        rig.session(sid, program="[ap:BIGPRG]", phase="running" if i == 0 else "done")
    oc_sid = execution("opencode", 350)
    rig.session(oc_sid, program="[ap:BIGPRG]")

    facade, _ = rig.facade([claude_record(cc_ids[0], program="[ap:BIGPRG]")])
    follower = facade.claude_list
    follower.follow()
    assert follower.last_error is None
    assert "BIGPRG" in follower._running_program_cores

    # 1. Per-session Claude + OpenCode events carrying program='[ap:BIGPRG]' must NOT drain all 18 sessions.
    rig.session(cc_ids[0], program="[ap:BIGPRG]", phase="waiting")
    with rig.writer.write("meta") as tx:
        tx.event("session.context", at=T0 + 1, program="[ap:BIGPRG]", session=cc_ids[0])
        tx.event("session.changed", at=T0 + 1, program="[ap:BIGPRG]", session=cc_ids[0])
        tx.event("session.context", at=T0 + 1, program="[ap:BIGPRG]", session=oc_sid)
        tx.event("seat.ended", at=T0 + 1, program="[ap:BIGPRG]", session=oc_sid)
    rig.clear_calls()
    follower.follow()
    assert follower.last_error is None
    assert rig.calls["program"] == [], f"per-session events drained program sessions: {rig.calls['program']}"
    queried = [args[0] for args, kw, _ in rig.calls["session"] if kw.get("index_only")]
    assert queried == [cc_ids[0]], f"expected only the named session, got {queried}"

    # 2. program.changed updates _running_program_cores via Room.programs(handles=...) with ZERO session drains.
    rig.session(cc_ids[0], program="[ap:BIGPRG]", phase="done")
    rig.program("BIGPRG", paused=True)
    with rig.writer.write("meta") as tx:
        tx.event("program.changed", at=T0 + 2, program="[ap:BIGPRG]")
    rig.clear_calls()
    follower.follow()
    assert follower.last_error is None
    assert rig.calls["program"] == [], "program.changed must not drain program sessions"
    assert rig.calls["session"] == [], "program.changed must not query individual sessions"
    assert any(kw.get("handles") == ["[ap:BIGPRG]"] for _, kw, _ in rig.calls["programs"])
    assert "BIGPRG" not in follower._running_program_cores


def test_claude_list_follow_structural_program_event_reuses_drained_items_without_n_plus_1(room_app):
    """A tenure/leg event drains the program once with DRAIN_PAGE and reuses p_items without per-session Room.session."""
    rig = room_app
    _migrate_rig(rig)
    rig.program("BIGPRG")
    cc_ids = [execution("claude", 400 + n) for n in range(15)]
    for sid in cc_ids:
        rig.session(sid, program="[ap:BIGPRG]")
    facade, _ = rig.facade([claude_record(cc_ids[0], program="[ap:BIGPRG]")])
    follower = facade.claude_list
    follower.follow()
    assert follower.last_error is None

    # Update one member and emit a structural tenure.changed event for BIGPRG.
    rig.session(cc_ids[3], program="[ap:BIGPRG]", phase="running")
    seats_tenures.ensure(rig.writer)
    with rig.writer.write("seats") as tx:
        tx.event("tenure.changed", at=T0 + 5, program="[ap:BIGPRG]")
    rig.clear_calls()
    follower.follow()

    assert follower.last_error is None
    prog_calls = [kw for args, kw, _ in rig.calls["program"] if args == ("[ap:BIGPRG]",)]
    assert len(prog_calls) == 1 and prog_calls[0]["limit"] == pane_room.DRAIN_PAGE
    assert rig.calls["session"] == [], (
        f"drained program members were re-queried one by one via Room.session: {rig.calls['session']}")
    assert follower._room_items[cc_ids[3]]["phase"] == "running"


def test_claude_list_follow_large_coverage_recovery_batches_via_sessions_by_id(room_app, monkeypatch):
    """Recovering >8 held sessions after a backend silence uses one batched Room.sessions_by_id, not N Room.session."""
    rig = room_app
    _migrate_rig(rig)
    rig.program("BIGPRG")
    cc_ids = [execution("claude", 500 + n) for n in range(12)]
    for sid in cc_ids:
        rig.session(sid, program="[ap:BIGPRG]", phase="done")
    facade, _ = rig.facade([claude_record(sid, program="[ap:BIGPRG]") for sid in cc_ids])
    follower = facade.claude_list
    follower.follow()
    assert follower.last_error is None

    batch_calls = []
    real_batch = Room.sessions_by_id
    monkeypatch.setattr(
        Room, "sessions_by_id",
        lambda self, ids: (batch_calls.append(list(ids)), real_batch(self, ids))[1],
    )

    with rig.writer.write("meta") as tx:
        index.set_silent(tx, "claude", "fixture outage", now=T0 + 10)
    rig.clear_calls()
    batch_calls.clear()
    follower.follow()
    assert all(follower.rows[sid]["_room_state"] == "unknown" for sid in cc_ids)
    assert len(batch_calls) == 1 and set(batch_calls[0]) == set(cc_ids)
    assert rig.calls["session"] == []

    with rig.writer.write("meta") as tx:
        index.set_cursor(tx, "claude", "0", now=T0 + 20)
    rig.clear_calls()
    batch_calls.clear()
    follower.follow()
    assert follower.last_error is None
    assert all(follower.rows[sid]["_room_state"] == "open" for sid in cc_ids)
    assert len(batch_calls) == 1 and set(batch_calls[0]) == set(cc_ids)
    assert rig.calls["session"] == []


def test_opencode_activity_overlay_and_room_envelopes_without_room_lock(room_app):
    """/api/opencode/activity works without retired _room_lock and _room_envelopes returns live Room projections."""
    rig = room_app
    _migrate_rig(rig)
    rig.program()
    known, native_only = execution("opencode", 600), execution("opencode", 601)
    rig.session(known, phase="running")
    source = NativeSources([native_row(sid, core="PROG01") for sid in (known, native_only)],
                           active=[known, native_only], shell_ids=[native_only])
    reader = reader_for(rig, source)

    assert not hasattr(reader, "_room_lock")
    envelopes = reader._room_envelopes([known, native_only])
    assert known in envelopes and envelopes[known]["state"] == "open"
    assert native_only not in envelopes

    act = reader.activity()
    assert act["status"] == "complete"
    assert known in act["active"]
    assert_activity_omits(act, native_only)
    assert act["projections"][known]["phase"] == "running"
    assert act["projections"][known]["turn_live"] is True


def test_opencode_activity_reuses_follower_room_map_instead_of_requerying_all_cached_ids(room_app, monkeypatch):
    """1 s activity reads must query Room.sessions_by_id only for active/shell ids, never thousands of idle cached ids."""
    rig = room_app
    _migrate_rig(rig)
    rig.program("BIGPRG")
    active_sid = execution("opencode", 650)
    idle_sids = [execution("opencode", 651 + n) for n in range(15)]
    rig.session(active_sid, program="[ap:BIGPRG]", phase="running")
    for sid in idle_sids:
        rig.session(sid, program="[ap:BIGPRG]", phase="done")

    source = NativeSources([native_row(sid, core="BIGPRG") for sid in (active_sid, *idle_sids)],
                           active=[active_sid])
    reader = reader_for(rig, source)
    reader._follow_once()
    assert len(reader._room_by_id) == 16

    queried_batches = []
    real_batch = Room.sessions_by_id
    monkeypatch.setattr(
        Room, "sessions_by_id",
        lambda self, ids: (queried_batches.append(list(ids)), real_batch(self, ids))[1],
    )
    act = reader.activity()
    assert act["status"] == "complete"
    assert queried_batches == [[active_sid]], (
        f"activity() must only query active/shell ids from Room, not all cached ids: {queried_batches}")
    assert set(act["projections"]) == {active_sid, *idle_sids}
    assert act["projections"][active_sid]["phase"] == "running"
    assert act["projections"][idle_sids[0]]["phase"] == "done"


def test_opencode_follower_ignores_claude_telemetry_and_program_changed_without_full_drain(room_app, monkeypatch):
    """Claude/Neon per-session telemetry and program.changed never trigger full 5,000-row OpenCode drains."""
    rig = room_app
    _migrate_rig(rig)
    rig.program("BIGPRG")
    oc_sid = execution("opencode", 700)
    cc_sid = execution("claude", 701)
    agy_sid = execution("antigravity", 702)
    rig.session(oc_sid, program="[ap:BIGPRG]", phase="done")
    rig.session(cc_sid, program="[ap:BIGPRG]", phase="running")
    rig.session(agy_sid, program="[ap:BIGPRG]", phase="running")

    source = NativeSources([native_row(oc_sid, core="BIGPRG")])
    reader = reader_for(rig, source)

    drains = []
    real_drain = pane_room.drain_sessions
    monkeypatch.setattr(
        pane_room, "drain_sessions",
        lambda *a, **kw: (drains.append(dict(kw)), real_drain(*a, **kw))[1],
    )

    reader._follow_once()
    assert len(drains) == 1 and drains[0]["page_size"] == pane_room.DRAIN_PAGE
    assert reader.cached is not None and reader.cached[1]["status"] == "complete"
    assert reader.cached[1]["observation"]["status"] == "current"
    assert "BIGPRG" in reader._running_cores

    # Emit Claude/Neon telemetry and program.changed -> ZERO drain_sessions calls, cursor & running_cores advance.
    rig.session(cc_sid, program="[ap:BIGPRG]", phase="done")
    rig.session(agy_sid, program="[ap:BIGPRG]", phase="done")
    rig.program("BIGPRG", paused=True)
    with rig.writer.write("meta") as tx:
        tx.event("session.context", at=T0 + 5, program="[ap:BIGPRG]", session=cc_sid)
        tx.event("session.changed", at=T0 + 5, program="[ap:BIGPRG]", session=cc_sid)
        tx.event("session.context", at=T0 + 5, program="[ap:BIGPRG]", session=agy_sid)
        tx.event("program.changed", at=T0 + 6, program="[ap:BIGPRG]")
    cursor_before = reader._room_cursor
    drains.clear()
    reader._follow_once()
    assert drains == [], f"Claude/Neon telemetry or program.changed triggered full OpenCode drain: {drains}"
    assert reader._room_cursor > cursor_before
    assert "BIGPRG" not in reader._running_cores

    # Real OpenCode session event still drains exactly once.
    with rig.writer.write("meta") as tx:
        tx.event("session.changed", at=T0 + 7, program="[ap:BIGPRG]", session=oc_sid)
    reader._follow_once()
    assert len(drains) == 1


def test_snapshot_builder_idle_lap_skips_seal_sql_reads_and_rebuilds_on_seal_events(room_app):
    """SnapshotBuilder gates seal_block and ledger reads on Room prog.* events, zero SQLite scans on idle laps."""
    rig = room_app
    _migrate_rig(rig)
    rig.program("PROG01")

    queue = SealQueue()
    scan = SealScan(runner=lambda *a: (0, "", ""), delay=3600)
    evidence = UniverseEvidence(settings=rig.settings, pins=rig.pins)  # default oc_seal_ledger.read
    owner = SimpleNamespace(seal_queue=queue, seal_scan=scan)
    with pane_program_cards._seal_cache_lock:
        pane_program_cards._seal_cache["mark"] = pane_program_cards._UNMARKED

    builder = pane_program_cards.SnapshotBuilder(
        rig.cards, rig.pins, evidence, interval=3600,
        seals=lambda: pane_program_cards.seal_block(owner),
    ).start()
    try:
        builder.refresh(wait=True)
        rev0 = builder.read()["revision"]

        # Idle laps must make ZERO calls to oc_seal_ledger.latest, evidence.ledger, queue.status, or snapshot.
        idle_calls = []
        orig_latest, orig_ev_ledger, orig_q, orig_snap = (
            oc_seal_ledger.latest, evidence.ledger, queue.status, pane_program_cards.snapshot)
        with patch.object(oc_seal_ledger, "latest", side_effect=lambda *a, **k: (idle_calls.append("latest"), orig_latest(*a, **k))[1]), \
                patch.object(evidence, "ledger", side_effect=lambda *a, **k: (idle_calls.append("ledger"), orig_ev_ledger(*a, **k))[1]), \
                patch.object(queue, "status", side_effect=lambda *a, **k: (idle_calls.append("queue"), orig_q(*a, **k))[1]), \
                patch.object(pane_program_cards, "snapshot", side_effect=lambda *a, **k: (idle_calls.append("snapshot"), orig_snap(*a, **k))[1]):
            for _ in range(5):
                builder.refresh(wait=True)
        assert idle_calls == [], f"idle laps ran unexpected SQL/rebuild reads: {idle_calls}"
        assert builder.read()["revision"] == rev0

        # A prog.seal_request_changed event invalidates seal_block (queue.status + seals latest) without touching ledger.
        q_calls = []
        with patch.object(queue, "status", side_effect=lambda: (q_calls.append(1), orig_q())[1]):
            with rig.writer.write("prog") as tx:
                tx.event("prog.seal_request_changed", at=T0 + 10)
            builder.refresh(wait=True)
        assert len(q_calls) == 1

        # A prog.sealed event invalidates BOTH seal_block and evidence.ledger().
        q_sealed_calls, read_calls = [], []
        with patch.object(queue, "status", side_effect=lambda: (q_sealed_calls.append(1), orig_q())[1]), \
                patch.object(evidence, "ledger", side_effect=lambda *a, **k: (read_calls.append(1), orig_ev_ledger(*a, **k))[1]):
            with rig.writer.write("prog") as tx:
                tx.event("prog.sealed", at=T0 + 11, program="[ap:PROG01]")
            builder.refresh(wait=True)
        assert len(q_sealed_calls) == 1 and len(read_calls) == 1
    finally:
        builder.close()


def test_read_only_mark_readers_and_item_stars_never_open_rw_or_scan_captured_blobs(room_app, monkeypatch):
    """All read-only mark readers use Store.reader() (zero Store.open()), and ItemStars._index skips captured blobs."""
    from bookmarks import Bookmarks
    from claude_launch import SessionNames
    from engine.store import Store
    from item_stars import ItemStars
    import mark_document
    import marks as marks_mod
    from oc_pins import SessionPins
    from round_reads import RoundReads
    from session_notes import SessionNotes
    from showcase import Showcase
    from view_roots import ViewRoots

    rig = room_app
    _migrate_rig(rig)
    sid = execution("claude", 801)
    item_key = f"item:claude:{sid}@msg_1"
    # Seed one item star with a large captured body, plus one name/showcase/bookmark/note/read/view.
    items = ItemStars(clock=lambda: T0)
    items.star(item_key, lambda: ({"kind": "message", "role": "assistant", "time": T0, "excerpt": "hi"},
                                  {"schemaVersion": 1, "key": item_key, "text": "X" * 50000}))
    SessionNames().set(sid[3:], "Manager-Session-801", manager_session="801")
    Showcase(clock=lambda: T0).set("program:PROG01", True)
    Bookmarks(clock=lambda: T0).set("program:PROG01", True)
    SessionNotes(clock=lambda: T0).save_note(f"session:claude:{sid}", {"text": "note", "base": ""})
    RoundReads(clock=lambda: T0).write(f"claude:{sid}", {item_key: True})
    ViewRoots(clock=lambda: T0).apply({"schemaVersion": 1, "op": "visit", "root_kind": "node",
                                       "root_ref": "[ap:PROG01]", "render_spec": {"node": "[ap:PROG01]"}})

    # Now forbid Store.open completely for every read-only operation.
    def forbid_rw(*args, **kwargs):
        raise AssertionError("read-only mark path must never call Store.open()")

    monkeypatch.setattr(Store, "open", classmethod(forbid_rw))
    list_notes_captured_flags = []
    real_list_notes = MarkStore.list_notes

    def spy_list_notes(self, *args, **kwargs):
        list_notes_captured_flags.append(kwargs.get("include_captured", True))
        return real_list_notes(self, *args, **kwargs)

    monkeypatch.setattr(MarkStore, "list_notes", spy_list_notes)

    assert SessionNames().all()[sid[3:]] == "Manager-Session-801"
    assert "program:PROG01" in Showcase(clock=lambda: T0).all()
    assert Showcase(clock=lambda: T0).snapshot(rev=Showcase(clock=lambda: T0).snapshot()["revision"])["unchanged"] is True
    assert "program:PROG01" in Bookmarks(clock=lambda: T0).all()
    assert SessionNotes(clock=lambda: T0).all()[f"session:claude:{sid}"]["note"] == "note"
    assert RoundReads(clock=lambda: T0).read(f"claude:{sid}")["reads"][item_key]["read"] is True
    rev_vr, listed_vr = ViewRoots(clock=lambda: T0).read(snapshot=True)
    assert listed_vr["roots"] and ViewRoots(clock=lambda: T0).read(snapshot=True, rev=rev_vr) == (rev_vr, None)
    assert mark_document.MarkDocument("model-choices", "model-choices", clock=lambda: T0).read()["kind"] == "model-choices"
    stars_kind = marks_mod.StarsKind(SessionPins())
    stars_reply = stars_kind.read(None, None)
    assert stars_kind.read(None, stars_reply["revision"])["unchanged"] is True
    rev_is, stars_map, _, _, _ = items.page()
    assert item_key in stars_map
    assert list_notes_captured_flags and list_notes_captured_flags[-1] is False
    # Exact body() still returns the full captured payload read-only.
    assert len(items.body(item_key)["text"]) == 50000


def test_seal_queue_idle_recover_and_next_never_open_rw_store(room_app, monkeypatch):
    """Idle SealQueue.recover() and _next()/run_one() stay strictly read-only on Store.reader()."""
    from engine.store import Store

    rig = room_app
    _migrate_rig(rig)
    queue = SealQueue(clock=lambda: T0)

    def forbid_rw(*args, **kwargs):
        raise AssertionError("idle SealQueue must never open Store.open() or BEGIN IMMEDIATE")

    monkeypatch.setattr(Store, "open", classmethod(forbid_rw))
    assert queue.recover() is True
    assert queue._recovered is True
    assert queue._next() is None
    assert queue.run_one() is None


def test_snapshot_builder_closes_room_after_each_lap_leaving_zero_engine_fds(room_app):
    """SnapshotBuilder._programs closes its Room reader every lap so idle App holds zero engine.sqlite3 FDs."""
    import glob
    import os

    rig = room_app
    _migrate_rig(rig)
    rig.program("PROG01")
    rig.writer.close()  # close the fixture's own writer so we measure only SnapshotBuilder's FDs

    def open_engine_fds():
        found = []
        for link in glob.glob("/proc/self/fd/*"):
            try:
                target = os.readlink(link)
            except OSError:
                continue
            if str(rig.path.name) in target and str(rig.path.parent) in target:
                found.append(target)
        return found

    evidence = UniverseEvidence(settings=rig.settings, pins=rig.pins)
    builder = pane_program_cards.SnapshotBuilder(rig.cards, rig.pins, evidence, interval=3600).start()
    try:
        builder.refresh(wait=True)
        assert builder._room is None
        assert open_engine_fds() == [], f"SnapshotBuilder left engine.sqlite3 FDs open at idle: {open_engine_fds()}"
        builder.refresh(wait=True)
        assert open_engine_fds() == []
    finally:
        builder.close()


def test_claude_list_follow_uses_o1_coverage_and_throttles_persistent_unknown_rows(room_app, monkeypatch):
    """Idle ClaudeList.follow avoids tenures_by_program on coverage checks and throttles persistent unknown rows."""
    rig = room_app
    _migrate_rig(rig)
    rig.program("BIGPRG")
    ok_sid = execution("claude", 810)
    unk_sid = execution("antigravity", 811)
    rig.session(ok_sid, program="[ap:BIGPRG]", phase="done")
    rig.session(unk_sid, program="[ap:BIGPRG]", phase="unknown")

    facade, _ = rig.facade([claude_record(ok_sid, program="[ap:BIGPRG]")],
                           [neon_record(unk_sid, program="[ap:BIGPRG]")])
    follower = facade.claude_list
    follower.follow()
    assert follower.rows[unk_sid]["_room_state"] == "unknown"

    tenure_scans = []
    real_tenures = index.tenures_by_program
    monkeypatch.setattr(index, "tenures_by_program",
                        lambda *a, **kw: (tenure_scans.append(1), real_tenures(*a, **kw))[1])

    # First idle lap probes the unknown row once and stamps _unknown_checked_at; coverage check does zero tenure scans.
    rig.clear_calls()
    tenure_scans.clear()
    follower.follow()
    assert len([a for a, kw, _ in rig.calls["session"] if a == (unk_sid,)]) == 1
    assert any(kw.get("running") is True and kw.get("state") == "ended" and kw.get("limit") == 1
               for _, kw, _ in rig.calls["sessions"])
    assert tenure_scans == [], f"idle coverage check scanned tenures_by_program: {tenure_scans}"

    # Next idle lap 1 s later must NOT re-probe the persistently-unknown row on healthy coverage.
    rig.now += 1
    rig.clear_calls()
    tenure_scans.clear()
    follower.follow()
    assert rig.calls["session"] == [], f"persistently-unknown row re-probed every second: {rig.calls['session']}"
    assert tenure_scans == []


def test_opencode_follower_ignores_claude_seat_events_and_trims_large_activity_projections(room_app, monkeypatch):
    """Claude/Neon seat.started/ended/leg/conductor events skip drains; >200-row activity trims historical idle projections."""
    rig = room_app
    _migrate_rig(rig)
    rig.program("OCPRG1")
    rig.program("CCONLY")
    live_sid = execution("opencode", 820)
    idle_sids = [execution("opencode", 821 + n) for n in range(210)]
    cc_sid = execution("claude", 900)
    agy_sid = execution("antigravity", 901)
    rig.session(live_sid, program="[ap:OCPRG1]", phase="running")
    for sid in idle_sids:
        rig.session(sid, program="[ap:OCPRG1]", phase="done")
    rig.session(cc_sid, program="[ap:CCONLY]", phase="running")
    rig.session(agy_sid, program="[ap:CCONLY]", phase="running")

    source = NativeSources([native_row(sid, core="OCPRG1") for sid in (live_sid, *idle_sids)], active=[live_sid])
    reader = reader_for(rig, source)

    drains = []
    real_drain = pane_room.drain_sessions
    monkeypatch.setattr(pane_room, "drain_sessions",
                        lambda *a, **kw: (drains.append(dict(kw)), real_drain(*a, **kw))[1])

    rig.clear_calls()
    reader._follow_once()
    assert len(drains) == 1
    # Cold _read_snapshot must NOT call drain_program_sessions on Claude/Neon-only running program CCONLY.
    assert not any(args == ("[ap:CCONLY]",) for args, _, _ in rig.calls["program"])

    # Emit Claude/Neon seat.started, seat.ended, leg.changed, conductor.seated -> ZERO full drains.
    with rig.writer.write("meta") as tx:
        tx.event("seat.started", at=T0 + 5, program="[ap:CCONLY]", session=cc_sid)
        tx.event("seat.ended", at=T0 + 5, program="[ap:CCONLY]", session=cc_sid)
        tx.event("leg.changed", at=T0 + 5, program="[ap:CCONLY]", session=agy_sid)
        tx.event("conductor.seated", at=T0 + 5, program="[ap:CCONLY]", session=agy_sid)
    drains.clear()
    reader._follow_once()
    assert drains == [], f"Claude/Neon seat/leg/conductor events triggered full OpenCode drain: {drains}"

    # Large inventory (>200 sessions): activity() projects live_sid and omits the 210 historical idle sessions.
    act = reader.activity()
    assert act["status"] == "complete"
    assert live_sid in act["projections"] and act["projections"][live_sid]["phase"] == "running"
    assert len(act["projections"]) < 20, f"activity projections not trimmed: {len(act['projections'])}"

    # When live_sid finishes, it stays in recent_live so its idle transition still reaches the sidebar.
    rig.session(live_sid, program="[ap:OCPRG1]", phase="done")
    reader.request = NativeSources([native_row(sid, core="OCPRG1") for sid in (live_sid, *idle_sids)], active=[])
    rig.now += 2
    reader.activity()  # triggers synchronous _activity_refresh in test rig
    act2 = reader.activity()
    assert live_sid in act2["projections"] and act2["projections"][live_sid]["phase"] == "done"
    assert act2["projections"][live_sid]["turn_live"] is False


def test_program_cards_progress_is_one_batched_typed_read(room_app, monkeypatch):
    """pane_program_cards.progress opens at most one Store.reader() across many cores, not one per core."""
    from engine.prog.cards import CardsStore
    from engine.store import Store

    rig = room_app
    _migrate_rig(rig)
    cores = [f"PRG00{i}" for i in range(6)]
    writer = CardsStore(rig.writer)
    for core in cores:
        writer.upsert_card(f"[ap:{core}]", kind="full", purpose_text="Work",
                           progress_text=f"line {core}", updated_at=1.0)
    opens = []
    real_reader = Store.reader
    monkeypatch.setattr(Store, "reader", classmethod(lambda cls, *a, **kw: (opens.append(1), real_reader(*a, **kw))[1]))

    reply = pane_program_cards.progress(rig.cards, cores)
    assert len(reply["progress"]) == 6
    assert all(reply["progress"][core]["text"] == f"line {core}" for core in cores)
    assert len(opens) <= 1, f"progress opened Store.reader() {len(opens)} times for 6 cores"


def test_overlay_activity_unknown_batches_multiple_candidates_via_sessions_by_id(room_app, monkeypatch):
    """_overlay_activity_unknown uses one batched sessions_by_id read for multiple active ids and fails closed."""
    rig = room_app
    _migrate_rig(rig)
    rig.program(PROGRAM)
    running = [execution("opencode", 800 + i) for i in range(3)]
    unknown_sid = execution("opencode", 810)
    unindexed_sid = execution("opencode", 811)
    for sid in running:
        rig.session(sid, program=PROGRAM, phase="running")
    rig.session(unknown_sid, program=PROGRAM, card=False)
    all_ids = running + [unknown_sid, unindexed_sid]
    source = NativeSources(
        [native_row(sid, core="PROG01") for sid in all_ids],
        active=all_ids,
        shell_ids=[unindexed_sid],
    )
    reader = reader_for(rig, source)
    raw = {
        "schemaVersion": 1,
        "backend": "opencode",
        "status": "complete",
        "observedAt": T0,
        "active": list(all_ids),
        "sessions": [{"id": sid, "toolStatus": "complete", "runningCalls": []} for sid in all_ids],
    }
    batch_calls = []
    real_batch = pane_room.Room.sessions_by_id
    monkeypatch.setattr(
        pane_room.Room,
        "sessions_by_id",
        lambda self, ids: (batch_calls.append(list(ids)), real_batch(self, ids))[1],
    )
    rig.clear_calls()
    filtered = reader._overlay_activity_unknown(raw)
    assert set(filtered["active"]) == set(running)
    assert {r["id"] for r in filtered["sessions"]} == set(running)
    assert rig.calls["session"] == [], f"expected zero serial room.session() calls, got {len(rig.calls['session'])}"
    assert len(batch_calls) == 1 and set(batch_calls[0]) == set(all_ids)

    # Fail closed if the batched Room read raises.
    monkeypatch.setattr(pane_room.Room, "sessions_by_id", lambda self, ids: (_ for _ in ()).throw(OSError("boom")))
    failed = reader._overlay_activity_unknown(raw)
    assert failed["active"] == [] and failed["sessions"] == []


def test_pane_room_and_mark_reads_serialize_concurrent_sqlite_access(room_app, monkeypatch, tmp_path):
    """open_room, open_marks(read_only=True), and SerializedConnection serialize concurrent reads on SQLITE_READ_LOCK."""
    import sqlite3
    import threading
    import time
    import mark_document
    from engine.mark import MarkStore

    rig = room_app
    _migrate_rig(rig)
    rig.program(PROGRAM)
    sid = execution("opencode", 820)
    rig.session(sid, program=PROGRAM, phase="running")

    # Prepare a tiny standalone SQLite file for SerializedConnection alongside engine.sqlite3.
    aux_db = tmp_path / "aux.sqlite3"
    with sqlite3.connect(aux_db) as db:
        db.execute("CREATE TABLE t (k TEXT)")
        db.execute("INSERT INTO t VALUES ('v')")
        db.commit()

    active = 0
    max_active = 0
    guard = threading.Lock()

    def track(fn):
        def wrapped(*args, **kwargs):
            nonlocal active, max_active
            with guard:
                active += 1
                if active > max_active:
                    max_active = active
            try:
                time.sleep(0.015)
                return fn(*args, **kwargs)
            finally:
                with guard:
                    active -= 1
        return wrapped

    real_session = pane_room.Room.session
    real_rev = MarkStore.revision
    monkeypatch.setattr(pane_room.Room, "session", track(real_session))
    monkeypatch.setattr(MarkStore, "revision", track(real_rev))

    barrier = threading.Barrier(2)
    errors = []

    def do_room():
        try:
            barrier.wait(5)
            rm = pane_room.open_room()
            try:
                ans = rm.session(sid, index_only=True)
                assert ans.get("ok") and ans["data"]["id"] == sid
            finally:
                pane_room.close_room(rm)
        except Exception as exc:
            errors.append(exc)

    def do_marks():
        try:
            barrier.wait(5)
            with mark_document.open_marks(read_only=True) as marks:
                assert marks.revision("stars") is not None
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=fn) for fn in (do_room, do_marks)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert errors == [], f"unexpected thread errors: {errors}"
    assert max_active == 1, f"expected serialized SQLite reads (max_active=1), observed {max_active}"

    # Also verify SerializedConnection blocks on SQLITE_READ_LOCK while another thread holds it.
    conn = sqlite3.connect(
        aux_db.as_uri() + "?mode=ro",
        uri=True,
        check_same_thread=False,
        factory=pane_room.SerializedConnection,
    )
    try:
        conn.row_factory = sqlite3.Row
        fetched = threading.Event()
        conn_result = []

        def fetch_worker():
            rows = conn.execute("SELECT k FROM t").fetchall()
            conn_result.append([r["k"] for r in rows])
            fetched.set()

        with pane_room.SQLITE_READ_LOCK:
            t = threading.Thread(target=fetch_worker)
            t.start()
            assert not fetched.wait(0.05), "SerializedConnection fetched while SQLITE_READ_LOCK was held"
        assert fetched.wait(5.0), "SerializedConnection did not finish after SQLITE_READ_LOCK released"
        t.join(5)
        assert conn_result == [["v"]]
    finally:
        conn.close()
