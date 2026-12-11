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
    """Ensure mark_* and prog_* gates are open on the isolated room_app store."""
    MarkStore(rig.writer).admit_fresh(ts=T0)
    ProgRecords.ensure(rig.writer)
    ProgRecords(rig.writer).mark_migrated(at=T0)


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
