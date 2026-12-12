"""W4-E Chain 1 r1 acceptance: the five blocking closure findings (WO-1 .. WO-5) on the W4-E contract.

Contract: WorkOrder [ap:6X82SM] (WO-1..WO-5) + Adjudicator Report [ap:TSLLXF] + UnitSpec · W4-E rev 2 LOCKED
[ap:HO3JKL] (+ §5.4 WO-2 addendum, Option A).

Non-immutable: this file reuses the pinned W4-E fixture owners (`W4EWorld`, the App follower helpers and the
cards/pins/evidence stand-ins) and edits none of the five acceptance files.

What it pins:

- WO-1: an idle Room-mode App's HTTP `programs()` reads never flip `refreshing` or force a follower drain on
  `CACHE_SECONDS` / `universe_idle_scan_minutes`; one real session event still drains exactly once.
- WO-2: a standalone Claude Manager's turn start reaches `ClaudeList` through the record-only `session.changed`
  event (and a new input through `steer.arrived`), with zero churn across 20 idle heartbeats.
- WO-3: deleted summary rows and a truncated-empty `engine_events` journal self-heal with the cursor retained,
  and `Room.programs` keeps answering truthfully from its read-only recovery paths.
- WO-4: Room's encoded `prog_migration_pending` gate propagates out of `SnapshotBuilder`, `room_programs` and
  `_room_pauses` as `ProgNotMigrated`, never as an empty cache.
- WO-5: an established Room loss keeps `_room_seen`, publishes `roomDegraded` and spawns no legacy native refresh,
  then recovers cleanly when the Room returns.
"""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _folder in (ROOT / "scripts", ROOT / "transcription-pane", ROOT / "transcription-pane" / "tests"):
    if str(_folder) not in sys.path:
        sys.path.insert(0, str(_folder))

from engine.meta import index  # noqa: E402
from fixtures.w1_fixtures import T0  # noqa: E402
from test_engine_program_summaries import (  # noqa: E402  (the pinned W4-E world and read-only trace owner)
    W4EWorld, assert_read_only, summary_rows, traced)
from test_w4e_opencode_claude_followers import (  # noqa: E402  (the pinned App follower fixtures)
    OC_SESSION, PROGRAM, _DrainSpy, _claude_follower, _offline_request, _scratch_settings, _session_row,
    _universe, _wait_for, _world)

STANDALONE_MANAGER = "cc-33333333-3333-4333-8333-333333333333"


def _head(world):
    return int(world.store.read("SELECT COALESCE(MAX(id), 0) AS id FROM engine_events")[0]["id"] or 0)


def _kinds_since(world, since):
    import engine.room as room_module

    answer = world.room.changes(since=since, kinds=room_module.SESSION_EVENT_KINDS)
    assert answer["ok"], answer
    return [item["kind"] for item in answer["items"]]


def _manager_card(**fields):
    """A standalone Claude Manager card: root, agent manager, kind manager, no program/socket stamp."""
    return {"id": STANDALONE_MANAGER, "role": "Manager",
            "labels": {"kind": "manager", "title": "Standalone Manager"},
            "busy": False, "state": "ready", "created": T0 - 1000, "recency": T0 - 1000, **fields}


def test_wo1_idle_http_programs_reads_do_not_force_opencode_drains(tmp_path, monkeypatch):
    """WO-1: HTTP reads in Room mode are pure cached projections; only real follower events drain."""
    import opencode_programs
    from opencode_programs import OpenCodePrograms

    settings = _scratch_settings(tmp_path, monkeypatch)
    world = _world(tmp_path, monkeypatch,
                   [_session_row(OC_SESSION, backend="opencode", kind="worker", role="worker")])
    try:
        drains = _DrainSpy(monkeypatch)
        reader = OpenCodePrograms(
            request=_offline_request([{"id": OC_SESSION, "title": "WO-1 fixture",
                                       "time": {"created": int((T0 - 60) * 1000),
                                                "updated": int((T0 - 30) * 1000)},
                                       "metadata": {"program": PROGRAM, "kind": "worker"}}]),
            clock=world.clock, universe_state=_universe(settings))
        reader.start()
        try:
            cold = reader.programs("all")
            assert cold.get("status") == "complete", cold
            assert [row["id"] for row in cold.get("sessions") or []] == [OC_SESSION]
            assert len(drains.of("drain_sessions")) == 1, (
                "WO-1: a cold Room start is ONE coalesced drain, got "
                f"{len(drains.of('drain_sessions'))}")
            assert reader._room_seen is True
            assert reader._follower_force.is_set() is False
            _wait_for(lambda: reader.refreshing is False,
                      message="WO-1: the cold follower lap never settled")
            assert reader.refreshing is False
            # Stop the background lap clock so the idle-read assertions are exact: our own laps are the only ones.
            reader.close()

            watch = len(drains.of("drain_sessions"))
            for delay in (opencode_programs.CACHE_SECONDS + 1,
                          settings.universe_idle_scan_minutes * 60 + 5):
                world.clock.now += delay
                for _ in range(2):
                    world.beat()
                    assert reader.programs("all").get("status") == "complete"
                    assert reader.programs("week").get("status") == "complete"
                    assert reader.refreshing is False, (
                        "WO-1: an idle Room-mode HTTP read flipped refreshing")
                    reader._follow_once()          # one idle follower lap: cursor only, no drain
            assert len(drains.of("drain_sessions")) == watch, (
                "WO-1: idle HTTP programs() reads forced OpenCode drains: "
                f"{len(drains.of('drain_sessions'))} vs {watch}")
            assert reader._follower_force.is_set() is False, (
                "WO-1: an idle Room-mode HTTP read must never force the follower")
            assert reader.refreshing is False, (
                "WO-1: an idle Room-mode HTTP read must never flip refreshing")

            # ...while a real session event still coalesces exactly ONE drain.
            world.event("leg.changed", program=PROGRAM, session=OC_SESSION)
            reader._follow_once()
            assert len(drains.of("drain_sessions")) == watch + 1, (
                f"WO-1: one session event drained {len(drains.of('drain_sessions')) - watch} times, not once")
            reader._follow_once()
            assert len(drains.of("drain_sessions")) == watch + 1, (
                "WO-1: an event-free lap drained again after the one coalesced refresh")
        finally:
            reader.close()
    finally:
        world.close()


def test_wo2_standalone_session_turn_start_reaches_claude_list_and_zero_idle_churn(tmp_path, monkeypatch):
    """WO-2 (Option A): `session.changed` carries a standalone Manager's turn start to ClaudeList; no idle churn."""
    settings = _scratch_settings(tmp_path, monkeypatch)
    world = W4EWorld(tmp_path, monkeypatch, programs=0, members=0)
    try:
        world.feeds["claude"].put(_manager_card())
        assert world.step()["errors"] == []
        row = index.sessions(world.store, ids=[STANDALONE_MANAGER])[0]
        assert row["program"] is None and row["tracked"] == 1 and row["place"] == "MANAGER", row

        facade, follower = _claude_follower(settings)
        try:
            follower.autostart = False
            follower.request_view("all")
            follower.follow()
            assert follower.last_error is None, follower.last_error
            assert STANDALONE_MANAGER in follower._room_items
            assert follower._room_items[STANDALONE_MANAGER]["turn_live"] is False

            # (a) idle -> busy with an UNCHANGED last input: the record-only session.changed is the signal.
            head = _head(world)
            world.feeds["claude"].put(_manager_card(busy=True))
            assert world.step()["errors"] == []
            kinds = _kinds_since(world, head)
            assert kinds == ["session.changed"], (
                f"WO-2: an idle -> busy flip must emit exactly one session.changed, got {kinds}")
            follower.follow()
            assert follower.last_error is None, follower.last_error
            assert follower._room_items[STANDALONE_MANAGER]["turn_live"] is True
            answer = facade.sessions(storeRef=facade.store_ref, view="all")
            served = {row.get("executionId"): row for row in answer["sessions"]}
            assert (served[STANDALONE_MANAGER].get("liveState") or {}).get("turn_live") is True, (
                "WO-2: ClaudeList.serve must report the standalone Manager's live turn")

            # (b) a new input is steer.arrived, never a duplicate session.changed in the same pass.
            head = _head(world)
            world.feeds["claude"].put(_manager_card(busy=True, last_input_uuid="input-wo2-b"))
            assert world.step()["errors"] == []
            kinds = _kinds_since(world, head)
            assert "steer.arrived" in kinds, kinds
            assert "session.changed" not in kinds, (
                f"WO-2: steer.arrived must coalesce the pass, got {kinds}")
            follower.follow()
            assert follower.last_error is None, follower.last_error
            assert follower._room_items[STANDALONE_MANAGER]["turn_live"] is True
            answer = facade.sessions(storeRef=facade.store_ref, view="all")
            served = {row.get("executionId"): row for row in answer["sessions"]}
            assert (served[STANDALONE_MANAGER].get("liveState") or {}).get("turn_live") is True

            # (c) 20 idle heartbeats: zero session.changed events.
            head = _head(world)
            for _ in range(20):
                world.clock.now += 5
                world.beat()
                assert world.step()["errors"] == []
            kinds = _kinds_since(world, head)
            assert "session.changed" not in kinds, (
                f"WO-2: idle heartbeats emitted session.changed: {kinds}")
        finally:
            follower.close()
    finally:
        world.close()


def test_wo3_summary_loss_and_empty_event_truncation_self_heal_with_retained_cursor(tmp_path, monkeypatch):
    """WO-3: lost summary rows and a truncated journal recover from Room/Meta while the cursor is retained."""
    world = W4EWorld(tmp_path, monkeypatch, programs=3, members=1)
    try:
        assert world.step()["errors"] == []
        handles = list(world.handles)
        assert set(summary_rows(world)) == set(handles)
        cursor = index.program_summary_cursor(world.store)
        assert cursor is not None and int(cursor["event_id"]) > 0, cursor

        def programs():
            answer = world.room.programs(include_sealed=True)
            assert answer["ok"], answer
            return answer

        def handles_with_summaries():
            return {row["handle"] for row in world.store.read("SELECT handle FROM meta_program_summaries")}

        # (a) every summary row deleted: a truthful listing BEFORE the step, full recovery after it.
        with world.store.write("meta") as tx:
            tx.execute("DELETE FROM meta_program_summaries")
        assert handles_with_summaries() == set()
        assert index.missing_summary_handles(world.store) == sorted(handles)
        with traced(world.room.store) as statements:
            listed = programs()
        assert_read_only(statements)
        assert {row["program"] for row in listed["items"]} == set(handles), (
            "WO-3: Room.programs must stay truthful when every summary row is gone")
        assert world.step()["errors"] == []
        assert handles_with_summaries() == set(handles), (
            "WO-3: Meta.step must rebuild every deleted summary row")
        assert {row["program"] for row in programs()["items"]} == set(handles)

        # (b) ONE summary row deleted: recovered in place, the other summaries untouched.
        lost = handles[1]
        with world.store.write("meta") as tx:
            tx.execute("DELETE FROM meta_program_summaries WHERE handle = ?", (lost,))
        assert index.missing_summary_handles(world.store) == [lost]
        assert index.missing_summary_handles(world.store, handles=[handles[0]]) == []
        assert index.missing_summary_handles(world.store, handles=[lost]) == [lost]
        assert {row["program"] for row in programs()["items"]} == set(handles), (
            "WO-3: Room.programs must overlay the one missing summary row")
        assert lost not in handles_with_summaries()
        assert world.step()["errors"] == []
        assert handles_with_summaries() == set(handles)

        # (c) engine_events truncated empty after a durable seal, the cursor left pointing at the old head.
        world.prog.seal(handles[0])
        assert world.step()["errors"] == []
        cursor = index.program_summary_cursor(world.store)
        assert cursor is not None and int(cursor["event_id"]) > 0
        with world.store.write("engine") as tx:
            tx.execute("DELETE FROM engine_events")
        assert not world.store.read("SELECT id FROM engine_events")
        sealed = {row["program"]: row for row in programs()["items"]}.get(handles[0])
        assert sealed is not None and sealed["lifecycle"]["sealed"] == "completed", sealed
        assert index.program_summary_cursor(world.store)["event_id"] == int(cursor["event_id"]), (
            "WO-3: Room.programs must never move the summary cursor")
        assert world.step()["errors"] == []
        assert handles_with_summaries() == set(handles)
        sealed = {row["program"]: row for row in programs()["items"]}.get(handles[0])
        assert sealed is not None and sealed["lifecycle"]["sealed"] == "completed", (
            "WO-3: a rebuild after journal truncation must keep the durable seal")
    finally:
        world.close()


def test_wo4_snapshot_builder_and_pauses_propagate_prog_migration_pending(tmp_path, monkeypatch):
    """WO-4: Room's encoded prog_migration_pending gate raises ProgNotMigrated; it never becomes an empty cache."""
    import pane_program_cards
    import pane_room
    from engine.prog.store import MIGRATED_KEY
    from engine.store import ProgNotMigrated
    from test_w4e_cards_server_view_writer import _Cards, _Evidence, _Pins

    world = W4EWorld(tmp_path, monkeypatch, programs=1, members=0)
    try:
        opened = []

        def open_room(*args, **kwargs):
            room = world.read_room()
            opened.append(room)
            return room

        monkeypatch.setattr(pane_room, "open_room", open_room)
        cards = _Cards(tmp_path / "cards")
        pins = _Pins(tmp_path / "pins.json")
        evidence = _Evidence()

        # The incremental chunk path first: one migrated build, then a changed program while the gate is closed.
        builder = pane_program_cards.SnapshotBuilder(cards, pins, evidence)

        def lap_programs(target):
            room = pane_room.open_room()
            try:
                return target._programs(pane_room.store_identity(), room)
            finally:
                pane_room.close_room(room)

        built = lap_programs(builder)
        assert built is not None and world.handles[0][4:-1] in built
        assert builder._programs_cache is not None
        world.event("prog.record_changed", program=world.handles[0])
        with world.store.write("prog") as tx:
            tx.execute("DELETE FROM prog_meta WHERE key = ?", (MIGRATED_KEY,))
        with pytest.raises(ProgNotMigrated):
            lap_programs(builder)
        assert builder._programs_cache is None, (
            "WO-4: a pending-migration answer must never leave an empty program cache")
        assert builder._room is None

        # The cold drain path, Room.programs, room_programs and both _room_pauses paths.
        answer = world.room.programs(include_sealed=True)
        assert answer["ok"] is False and answer["error"]["code"] == "prog_migration_pending", answer
        fresh = pane_program_cards.SnapshotBuilder(cards, pins, evidence)
        with pytest.raises(ProgNotMigrated):
            lap_programs(fresh)
        assert fresh._programs_cache is None
        with pytest.raises(ProgNotMigrated):
            pane_program_cards.room_programs()
        owner = SimpleNamespace(meta_db_path=None)
        core = world.handles[0][4:-1]
        with pytest.raises(ProgNotMigrated):
            pane_program_cards._room_pauses(owner, cards, pins, evidence, core, None)
        with pytest.raises(ProgNotMigrated):
            pane_program_cards._room_pauses(owner, cards, pins, evidence, None, None)
        pane_room.close_room(None)
        for room in opened:
            pane_room.close_room(room)
    finally:
        world.close()


def test_wo5_established_room_loss_discloses_room_degraded_without_native_fallback(tmp_path, monkeypatch):
    """WO-5: an established Room loss is disclosed and recovered; no legacy native refresh is ever spawned."""
    import opencode_programs
    import pane_room
    from opencode_programs import OpenCodePrograms

    settings = _scratch_settings(tmp_path, monkeypatch)
    world = _world(tmp_path, monkeypatch,
                   [_session_row(OC_SESSION, backend="opencode", kind="worker", role="worker")])
    try:
        spawned = []
        reader = OpenCodePrograms(
            request=_offline_request([{"id": OC_SESSION, "title": "WO-5 fixture",
                                       "time": {"created": int((T0 - 60) * 1000),
                                                "updated": int((T0 - 30) * 1000)},
                                       "metadata": {"program": PROGRAM, "kind": "worker"}}]),
            clock=world.clock, spawn=spawned.append, universe_state=_universe(settings))
        try:
            reader._follow_once()
            assert reader._room_seen is True
            assert reader._room_store_id is not None
            assert "roomDegraded" not in reader.programs("all")
            assert spawned == []

            real_open = pane_room.open_room
            try:
                pane_room.open_room = lambda *args, **kwargs: None
                reader._follow_once()
                world.clock.now += opencode_programs.CACHE_SECONDS + 1
                answer = reader.programs("all")
                assert answer.get("status") == "complete", answer
                assert answer.get("roomDegraded") == "established Room store unavailable", answer
                assert reader._room_seen is True, (
                    "WO-5: an established Room loss must keep the reader in Room mode")
                assert spawned == [], (
                    "WO-5: a lost established Room must never fall back to a native HTTP refresh")
            finally:
                pane_room.open_room = real_open

            reader._follow_once()
            assert "roomDegraded" not in reader.programs("all"), (
                "WO-5: one clean anchored refill must clear roomDegraded when the Room returns")
            assert reader._room_seen is True
            assert spawned == []
        finally:
            reader.close()
    finally:
        world.close()
