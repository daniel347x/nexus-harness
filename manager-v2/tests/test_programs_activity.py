"""Programs activity and window contracts against a real, private Room, not a copied reader double."""
from __future__ import annotations

import importlib
from pathlib import Path
import sys

import pytest

REPO = Path(__file__).resolve().parents[2]
for path in (REPO, REPO / "scripts", REPO / "transcription-pane"):
    sys.path.insert(0, str(path))

reader = importlib.import_module("manager-v2.reader")
v2server = importlib.import_module("manager-v2.server")
from engine.room import Room
from engine.store import Store
from engine.state import schema as state_schema
from engine.mark import schema as mark_schema
from engine.purge import schema as purge_schema

NOW = 1_800_000_000.0
HOUR = 3600


@pytest.fixture
def room(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.delenv("OC_STANDING_ROLES", raising=False)
    import engine.room
    monkeypatch.setattr(engine.room, "_read_opencode_active", lambda: None)
    monkeypatch.setattr(engine.room, "_read_opencode_live_state", lambda *a, **k: {})
    with Store.open(tmp_path / "engine.sqlite3", create=True) as store:
        state_schema.ensure(store)
        mark_schema.ensure(store)
        purge_schema.ensure(store)
        with store.write("state") as tx:
            for core in ("RUN001", "RUN002", "NEW001", "SIX001", "DAY001", "WEK001", "OLD001", "NUL001", "SEA001"):
                tx.execute(
                    "INSERT INTO programs (id, title, lifecycle, started_at, stance_at) VALUES (?, ?, ?, ?, ?)",
                    (f"[ap:{core}]", core, "sealed" if core == "SEA001" else "open", NOW, NOW + 100),
                )
            rows = [
                ("running_old", "RUN001", "running", NOW - 20 * 86400),
                ("running_new", "RUN002", "running", NOW - 2 * HOUR),
                ("stopped_in_running", "RUN001", "stopped", NOW - HOUR),
                ("new", "NEW001", "stopped", NOW - 60),
                ("six", "SIX001", "stopped", NOW - 6 * HOUR),
                ("day", "DAY001", "stopped", NOW - 24 * HOUR),
                ("week", "WEK001", "stopped", NOW - 7 * 86400),
                ("old", "OLD001", "stopped", NOW - 30 * 86400),
                ("unknown", "NUL001", "stopped", None),
                ("sealed", "SEA001", "stopped", NOW),
            ]
            for sid, core, state, activity in rows:
                tx.execute(
                    "INSERT INTO sessions (id, engine, role, program, holds_seat, covered_seq, close_on_done, "
                    "started_at, live_state, last_activity_at) VALUES (?, 'opencode', 'worker', ?, 0, 0, 1, ?, ?, ?)",
                    (f"ses_{sid}", f"[ap:{core}]", NOW - 40 * 86400, state, activity),
                )
        with store.write("mark") as tx:
            for kind in ("star", "showcase", "bookmark"):
                tx.execute(
                    "INSERT INTO mark_marks (subject, kind, set_at) VALUES ('program:[ap:OLD001]', ?, ?)",
                    (kind, NOW),
                )
        yield Room.over(store, clock=lambda: NOW)


def cores(payload):
    return [p["handle"][4:-1] for p in payload["programs"]]


def test_default_activity_window_and_running_first(room):
    payload = reader.programs_payload(room)
    assert payload["view"] == "24h"
    assert cores(payload) == ["RUN001", "RUN002", "NEW001", "SIX001", "DAY001"]
    first = payload["programs"][0]
    assert first["last_active_at"] == NOW - HOUR  # Stopped member, not the running member or the stance.
    assert first["last_active_ms"] == (NOW - HOUR) * 1000
    assert first["has_running_sessions"] is True


@pytest.mark.parametrize("view, expected", [
    ("1h", ["RUN001", "RUN002", "NEW001"]),
    ("6h", ["RUN001", "RUN002", "NEW001", "SIX001"]),
    ("24h", ["RUN001", "RUN002", "NEW001", "SIX001", "DAY001"]),
    ("7d", ["RUN001", "RUN002", "NEW001", "SIX001", "DAY001", "WEK001"]),
    ("all", ["RUN001", "RUN002", "NEW001", "SIX001", "DAY001", "WEK001", "OLD001", "NUL001"]),
    ("starred", ["OLD001"]),
    ("pinned", ["OLD001"]),
    ("bookmarked", ["OLD001"]),
])
def test_activity_windows_and_marks_are_selected_by_room(room, view, expected):
    payload = reader.programs_payload(room, view=view)
    assert cores(payload) == expected
    if view == "all":
        unknown = payload["programs"][-1]
        assert unknown["last_active_at"] is None
        assert unknown["last_active_ms"] is None  # No birth, stance, context or current-time fallback.


def test_room_activity_pages_use_existing_indexes_and_only_aggregate_visible_programs(room, monkeypatch):
    reads = []
    original = room._sql_read

    def record(sql, args=(), **kwargs):
        reads.append((sql, args))
        return original(sql, args, **kwargs)

    monkeypatch.setattr(room, "_sql_read", record)
    seen = []
    cursor = None
    while True:
        answer = room.programs(activity_since=NOW - HOUR, with_activity=True, limit=2, cursor=cursor, live=False)
        assert answer["ok"], answer
        page = answer["items"]
        seen.extend(p["id"] for p in page)
        if not answer["has_more"]:
            break
        cursor = answer["next_cursor"]
    assert set(seen) == {"[ap:RUN001]", "[ap:RUN002]", "[ap:NEW001]"}
    assert len(seen) == len(set(seen))
    activity_reads = [(sql, args) for sql, args in reads if "MAX(last_activity_at)" in sql]
    assert len(activity_reads) == 2  # One batch per bounded program page, never one call per program.
    assert all(set(args) <= set(seen) for _, args in activity_reads)
    assert all(len(args) <= 2 for _, args in activity_reads)
    selection_reads = [(sql, args) for sql, args in reads if "idx_sessions_stopped_activity" in sql]
    assert selection_reads
    with room.store.read_snapshot() as snap:
        for sql, args in selection_reads + activity_reads:
            plan = " ".join(str(row["detail"]) for row in original("EXPLAIN QUERY PLAN " + sql, args, tx=snap))
            assert "SCAN sessions" not in plan
            if "MAX(last_activity_at)" in sql:
                assert "idx_sessions_program" in plan
            else:
                assert "idx_sessions_stopped_activity (last_activity_at>?)" in plan


def test_activity_aggregation_does_not_project_stopped_rows_or_make_per_program_calls(room, monkeypatch):
    original = room._project_session_view
    projected = []

    def record(row, **kwargs):
        projected.append(row["live_state"])
        return original(row, **kwargs)

    monkeypatch.setattr(room, "_project_session_view", record)
    monkeypatch.setattr(room, "sessions", lambda **kwargs: pytest.fail("No per-program session reads"))
    reader.programs_payload(room, view="starred")
    assert projected == [], "Hidden programs must not pay for live session projections"
    reader.programs_payload(room)
    assert "stopped" not in projected


def test_programs_route_accepts_window_and_rejects_unknown_view(room, monkeypatch):
    from contextlib import contextmanager

    @contextmanager
    def request_room(handler):
        yield room

    class Handler:
        command = "GET"
        headers = {}
        answer = None

        def _json(self, code, payload, **kwargs):
            self.answer = code, payload

        _bounded_json = _json

    monkeypatch.setattr(v2server, "_request_room", request_room)
    handler = Handler()
    assert v2server.dispatch(handler, "/api/v2/programs", "view=1h")
    assert handler.answer[0] == 200
    assert cores(handler.answer[1]) == ["RUN001", "RUN002", "NEW001"]
    assert v2server.dispatch(handler, "/api/v2/programs", "view=wrong")
    assert handler.answer[0] == 400
