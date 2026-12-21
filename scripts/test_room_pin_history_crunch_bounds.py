"""Existing Room selectors at three script consumers (A25a-b, A26).

Each proof opens a private file-backed Store, seeds at least 5,000 unrelated stopped
sessions plus thousands of unrelated rows of the actual queried type, calls the real
consumer against a real Room, and instruments only spies that delegate to the real
implementation.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import claude_crunch
import oc_history
import oc_pins
from engine.alloc import Allocator
from engine.mark import schema as mark_schema
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store

NOW = 1_800_000_000.0


def _open_store(tmp_path: Path, *, alloc: bool = False) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    mark_schema.ensure(store)
    purge_schema.ensure(store)
    if alloc:
        Allocator(store)
    return store


def _seed_stopped(tx, count: int = 5000, *, prefix: str = "unrelated") -> None:
    for number in range(count):
        tx.execute(
            "INSERT INTO sessions(id, engine, role, program_kind, holds_seat, covered_seq, "
            "close_on_done, live_state, started_at, last_activity_at) "
            "VALUES (?, 'opencode', 'worker', 'freestanding', 0, 0, 0, 'stopped', 100.0, ?)",
            (f"{prefix}-{number:05}", float(number)),
        )


def _plan_details(store: Store, sql: str, args=()) -> str:
    """The real SQLite plan at one selector question; asserts existing keysets only, never a new index."""
    return " | ".join(row[3] for row in store.read("EXPLAIN QUERY PLAN " + sql, args))


# --------------------------------------------------------------------------- A25a


PIN_PROGRAMS = 205
PIN_SESSIONS = 110
UNRELATED_MARKS = 2500


def test_session_pins_all_selects_program_and_session_mark_prefixes(tmp_path, monkeypatch):
    """A25a: SessionPins.all keeps only program/session star and keep namespaces."""
    with _open_store(tmp_path) as store:
        with store.write("state") as tx:
            _seed_stopped(tx, 5000)
            for number in range(PIN_SESSIONS):
                tx.execute(
                    "INSERT INTO sessions(id, engine, role, program_kind, holds_seat, covered_seq, "
                    "close_on_done, live_state, started_at, last_activity_at) "
                    "VALUES (?, 'opencode', 'worker', 'freestanding', 0, 0, 0, 'stopped', 100.0, ?)",
                    (f"ses_pin{number:05d}", float(number)),
                )
        expected = {}
        with store.write("mark") as tx:
            for number in range(UNRELATED_MARKS):
                for kind in ("star", "keep"):
                    tx.execute(
                        "INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, ?, 1)",
                        (f"turn:ses_other{number:05d}@msg_{number}", kind),
                    )
                tx.execute(
                    "INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'keep', 1)",
                    (f"view:vw_{number:08x}",),
                )
                tx.execute(
                    "INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'keep', 1)",
                    (f"model:vendor{number}/model{number}",),
                )
            for number in range(PIN_PROGRAMS):
                core = f"PI{number:04d}"
                tx.execute(
                    "INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'star', ?)",
                    (f"program:[ap:{core}]", 1000.0 + number),
                )
                expected[f"program:{core}"] = {"pinned_at": 1000.0 + number}
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, set_at) VALUES ('program:[ap:PI0000]', 'keep', 1)"
            )
            expected["program:PI0000"]["mark"] = "keep"
            for number in range(PIN_SESSIONS):
                sid = f"ses_pin{number:05d}"
                tx.execute(
                    "INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'star', ?)",
                    (f"session:{sid}", 2000.0 + number),
                )
                expected[f"session:opencode:{sid}"] = {"pinned_at": 2000.0 + number}
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, set_at) VALUES ('session:ses_pin00000', 'keep', 1)"
            )
            expected["session:opencode:ses_pin00000"]["mark"] = "keep"
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, set_at, cleared_at) VALUES (?, 'star', 1, 2)",
                ("program:[ap:CLR000]",),
            )
        expected_subjects = (
            {f"program:[ap:PI{number:04d}]" for number in range(PIN_PROGRAMS)}
            | {f"session:ses_pin{number:05d}" for number in range(PIN_SESSIONS)}
        )
        room = Room.over(store, clock=lambda: NOW)
        observed = []
        original = room._mark_item

        def project(row):
            observed.append(row["subject"])
            return original(row)

        monkeypatch.setattr(room, "_mark_item", project)
        entries = oc_pins.SessionPins(room=room).all()
        prefix_plan = _plan_details(
            store,
            "SELECT * FROM mark_marks WHERE kind=? AND substr(subject, 1, ?)=? AND cleared_at IS NULL "
            "ORDER BY id ASC LIMIT ?",
            ("star", 8, "program:", 101),
        )
        assert "mark_marks_kind_active" in prefix_plan
        assert entries == expected
        assert set(observed) == expected_subjects
        assert len(observed) == PIN_PROGRAMS + PIN_SESSIONS + 2
        assert not any(subject.startswith(("turn:", "view:", "model:")) for subject in observed)


# --------------------------------------------------------------------------- A25b


HISTORY_NAMES = 250


def test_history_room_names_selects_session_prefix_name_marks(tmp_path, monkeypatch):
    """A25b: History names pages only session-prefixed name marks."""
    with _open_store(tmp_path) as store:
        with store.write("state") as tx:
            _seed_stopped(tx, 5000)
        expected = {}
        with store.write("mark") as tx:
            for number in range(2500):
                tx.execute(
                    "INSERT INTO mark_marks(subject, kind, value, set_at) VALUES (?, 'name', 'Unrelated', 1)",
                    (f"turn:ses_other{number:05d}@msg_{number}",),
                )
                tx.execute(
                    "INSERT INTO mark_marks(subject, kind, value, set_at) VALUES (?, 'name', 'Unrelated', 1)",
                    (f"program:[ap:NM{number:04d}]",),
                )
            for number in range(800):
                tx.execute(
                    "INSERT INTO mark_marks(subject, kind, value, set_at) VALUES (?, 'name', 'Unrelated', 1)",
                    (f"view:vw_{number:08x}",),
                )
                tx.execute(
                    "INSERT INTO mark_marks(subject, kind, value, set_at) VALUES (?, 'name', 'Unrelated', 1)",
                    (f"model:vendor{number}/model{number}",),
                )
            for number in range(HISTORY_NAMES):
                sid = f"ses_hist{number:04d}"
                tx.execute(
                    "INSERT INTO mark_marks(subject, kind, value, set_at) VALUES (?, 'name', ?, 100.0)",
                    (f"session:{sid}", f"Title {number}"),
                )
                expected[sid] = f"Title {number}"
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, set_at, cleared_at) "
                "VALUES ('session:ses_cleared000', 'name', 'Cleared', 1, 2)"
            )
        expected_subjects = {f"session:{sid}" for sid in expected}
        room = Room.over(store, clock=lambda: NOW)
        observed = []
        original = room._mark_item

        def project(row):
            observed.append(row["subject"])
            return original(row)

        monkeypatch.setattr(room, "_mark_item", project)
        names = oc_history._room_names(room)
        prefix_plan = _plan_details(
            store,
            "SELECT * FROM mark_marks WHERE kind=? AND substr(subject, 1, ?)=? AND cleared_at IS NULL "
            "ORDER BY id ASC LIMIT ?",
            ("name", 8, "session:", 101),
        )
        assert "mark_marks_kind_active" in prefix_plan
        assert names == expected
        assert len(observed) == HISTORY_NAMES
        assert set(observed) == expected_subjects


# --------------------------------------------------------------------------- A26


BOOM_ROWS = 41


@pytest.mark.parametrize("enabled_boom", [True, False])
@pytest.mark.parametrize("question", ["presence", "resolved"])
def test_has_boom_overlay_selects_boom_overlay_scope_only(tmp_path, monkeypatch, enabled_boom, question):
    """A26: the enabled Boom-overlay question reads only overlay_scope='boom' resolved=False."""
    with _open_store(tmp_path, alloc=True) as store:
        with store.write("state") as tx:
            _seed_stopped(tx, 5000)
        with store.write("alloc") as tx:
            for number in range(1200):
                tx.execute(
                    "INSERT INTO alloc_ladders(ladder_id, scope_kind, scope_key, ladder_name, roles_json, "
                    "enabled, pinned, version, updated_at, updated_by) "
                    "VALUES (?, 'global', '*', ?, '[]', 1, 0, 1, 100.0, 'ses_alloc')",
                    (f"global-{number:04d}", f"global-ladder-{number:04d}"),
                )
                tx.execute(
                    "INSERT INTO alloc_ladders(ladder_id, scope_kind, scope_key, ladder_name, roles_json, "
                    "enabled, pinned, version, updated_at, updated_by) "
                    "VALUES (?, 'program', '[ap:PRG001]', ?, '[]', 1, 0, 1, 100.0, 'ses_alloc')",
                    (f"program-{number:04d}", f"program-ladder-{number:04d}"),
                )
                tx.execute(
                    "INSERT INTO alloc_ladders(ladder_id, scope_kind, scope_key, ladder_name, roles_json, "
                    "enabled, pinned, version, updated_at, updated_by) "
                    "VALUES (?, 'crunch_overlay', ?, ?, '[]', 1, 0, 1, 100.0, 'ses_alloc')",
                    (f"overlay-{number:04d}", f"other_{number % 7}", f"overlay-ladder-{number:04d}"),
                )
            for number in range(BOOM_ROWS):
                enabled = 1 if enabled_boom and number == 0 else 0
                tx.execute(
                    "INSERT INTO alloc_ladders(ladder_id, scope_kind, scope_key, ladder_name, roles_json, "
                    "enabled, pinned, version, updated_at, updated_by) "
                    "VALUES (?, 'crunch_overlay', 'boom', ?, '[]', ?, 0, 1, 100.0, 'ses_alloc')",
                    (f"boom-{number:02d}", f"boom-ladder-{number:02d}", enabled),
                )
        room = Room.over(store, clock=lambda: NOW)
        from test_room_allocator_selection_bounds import RoomProbe
        probe = RoomProbe(monkeypatch)
        seen = []
        original = room.allocator_ladders

        def record(**kwargs):
            answer = original(**kwargs)
            seen.append((
                dict(kwargs),
                [(row.get("scope_kind"), row.get("scope_key")) for row in (answer.get("items") or [])],
            ))
            return answer

        monkeypatch.setattr(room, "allocator_ladders", record)
        if question == "presence":
            assert claude_crunch._has_boom_overlay(room=room) is enabled_boom
        else:
            result = claude_crunch._boom_ladders(room=room)
            assert (result is not None) is enabled_boom
            if result is not None:
                assert len(result) == 1201
        assert "sqlite_autoindex_alloc_ladders_1" in _plan_details(
            store, "SELECT * FROM alloc_ladders ORDER BY ladder_id",
        )
        assert "sqlite_autoindex_alloc_ladder_rungs_1" in _plan_details(
            store, "SELECT * FROM alloc_ladder_rungs ORDER BY ladder_id, tier, ordinal",
        )
        assert len(seen) == (2 if question == "resolved" and enabled_boom else 1)
        kwargs, scopes = seen[0]
        assert kwargs == {"overlay_scope": "boom", "resolved": False}
        assert scopes == [("crunch_overlay", "boom")] * BOOM_ROWS
        wanted = {f"boom-{number:02d}" for number in range(BOOM_ROWS)}
        if question == "resolved" and enabled_boom:
            wanted.update(f"global-{number:04d}" for number in range(1200))
        assert set(probe.projected_ids("ladder")) <= wanted
        assert any("alloc_ladders" in plan for plan in probe.plans)
