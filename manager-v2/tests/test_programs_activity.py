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
    assert cores(payload) == ["RUN001", "RUN002", "SEA001", "NEW001", "SIX001", "DAY001"]
    first = payload["programs"][0]
    assert first["last_active_at"] == NOW - HOUR  # Stopped member, not the running member or the stance.
    assert first["last_active_ms"] == (NOW - HOUR) * 1000
    assert first["has_running_sessions"] is True


@pytest.mark.parametrize("view, expected", [
    ("1h", ["RUN001", "RUN002", "SEA001", "NEW001"]),
    ("6h", ["RUN001", "RUN002", "SEA001", "NEW001", "SIX001"]),
    ("24h", ["RUN001", "RUN002", "SEA001", "NEW001", "SIX001", "DAY001"]),
    ("7d", ["RUN001", "RUN002", "SEA001", "NEW001", "SIX001", "DAY001", "WEK001"]),
    ("starred", ["OLD001"]),
    ("pinned", ["OLD001"]),
    ("bookmarked", ["OLD001"]),
])
def test_activity_windows_and_marks_are_selected_by_room(room, view, expected):
    payload = reader.programs_payload(room, view=view)
    assert cores(payload) == expected


def test_unknown_activity_stays_null_without_fallback(room):
    with room.store.write("mark") as tx:
        tx.execute("INSERT INTO mark_marks (subject, kind, set_at) VALUES ('program:[ap:NUL001]', 'bookmark', ?)", (NOW,))
    payload = reader.programs_payload(room, view="bookmarked")
    unknown = next(p for p in payload["programs"] if p["handle"] == "[ap:NUL001]")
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
    assert cores(handler.answer[1]) == ["RUN001", "RUN002", "SEA001", "NEW001"]
    assert v2server.dispatch(handler, "/api/v2/programs", "view=wrong")
    assert handler.answer[0] == 400
    assert v2server.dispatch(handler, "/api/v2/programs", "view=all")
    assert handler.answer[0] == 400


def test_part_b_sealed_programs_cap_and_bounded_recent_seats(room, monkeypatch):
    with room.store.write("state") as tx:
        for idx, (sid, age_s) in enumerate([
            ("ses_free_new", 30),
            ("ses_free_mid", 2 * HOUR),
            ("ses_free_day", 20 * HOUR),
            ("ses_free_week", 5 * 86400),
            ("ses_free_old", 14 * 86400),
        ]):
            tx.execute(
                "INSERT INTO sessions (id, engine, role, program, program_kind, holds_seat, covered_seq, "
                "close_on_done, started_at, live_state, last_activity_at) "
                "VALUES (?, 'claude', 'worker', NULL, 'freestanding', 0, 0, 1, ?, 'stopped', ?)",
                (sid, NOW - 30 * 86400, NOW - age_s),
            )
        tx.execute(
            "INSERT INTO sessions (id, engine, role, program, program_kind, holds_seat, covered_seq, "
            "close_on_done, started_at, live_state, last_activity_at) "
            "VALUES ('ses_free_run', 'claude', 'manager', NULL, 'freestanding', 0, 0, 0, ?, 'running', ?)",
            (NOW - HOUR, NOW - 10),
        )
    with room.store.write("mark") as tx:
        tx.execute(
            "INSERT INTO mark_marks (subject, kind, set_at) VALUES ('program:[ap:SEA001]', 'star', ?)",
            (NOW,),
        )
        tx.execute(
            "INSERT INTO mark_marks (subject, kind, value, set_at) VALUES ('session:ses_free_new', 'name', 'Recent Free', ?)",
            (NOW,),
        )

    # 1. Sealed programs appear in timed and mark views; 'all' is rejected.
    p24 = reader.programs_payload(room, view="24h")
    assert "SEA001" in cores(p24)
    assert p24["programs_capped"] is False
    assert p24["programs_limit"] == 1000
    assert [s["id"] for s in p24["recent"]] == ["ses_free_run"]
    assert [s["id"] for s in p24["recent_seats"]] == ["ses_free_new", "ses_free_mid", "ses_free_day"]
    assert p24["recent_seats"][0]["display_name"] == "Recent Free"
    assert p24["recent_seats_capped"] is False
    assert p24["recent_seats_limit"] == 200
    assert p24["recent_seats_next_cursor"] is None

    p_star = reader.programs_payload(room, view="starred")
    assert set(cores(p_star)) == {"OLD001", "SEA001"}
    assert p_star["recent_seats"] == []
    assert p_star["recent_seats_capped"] is False

    with pytest.raises(reader.MarkBridgeError) as exc:
        reader.programs_payload(room, view="all")
    assert exc.value.code == 400

    # 2. Local 1,000-program cap stops paging and reports programs_capped=True honestly.
    monkeypatch.setattr(reader, "PROGRAMS_CAP", 3)
    capped = reader.programs_payload(room, view="7d")
    assert len(capped["programs"]) == 3
    assert capped["programs_capped"] is True
    assert capped["programs_limit"] == 3
    monkeypatch.setattr(reader, "PROGRAMS_CAP", 1000)

    # 3. Bounded recent_seats cap stops at limit, preserves Room continuation cursor, reports recent_seats_capped=True.
    monkeypatch.setattr(reader, "RECENT_SEATS_LIMIT", 2)
    seat_capped = reader.programs_payload(room, view="7d")
    assert [s["id"] for s in seat_capped["recent_seats"]] == ["ses_free_new", "ses_free_mid"]
    assert seat_capped["recent_seats_capped"] is True
    assert seat_capped["recent_seats_limit"] == 2
    assert isinstance(seat_capped["recent_seats_next_cursor"], str) and seat_capped["recent_seats_next_cursor"]


def test_room_stopped_sessions_additive_window_freestanding_and_newest_first(room):
    with room.store.write("state") as tx:
        for sid, ts in [
            ("ses_nf_1", NOW - 300),
            ("ses_nf_2", NOW - 200),
            ("ses_nf_3", NOW - 200),
            ("ses_nf_4", NOW - 100),
            ("ses_nf_old", NOW - 10 * 86400),
        ]:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, program, program_kind, holds_seat, covered_seq, "
                "close_on_done, started_at, live_state, last_activity_at) "
                "VALUES (?, 'claude', 'worker', NULL, 'freestanding', 0, 0, 1, ?, 'stopped', ?)",
                (sid, NOW - 20 * 86400, ts),
            )

    bad = room.stopped_sessions(freestanding=True, program="[ap:RUN001]", live=False)
    assert bad["ok"] is False and bad["error"]["code"] == "invalid_argument"

    # Descending keyset paging yields exact newest-first order with zero drops/duplicates.
    seen = []
    cursor = None
    while True:
        page = room.stopped_sessions(
            activity_since=NOW - 86400, freestanding=True, newest_first=True, limit=2, cursor=cursor, live=False,
        )
        assert page["ok"], page
        seen.extend(row["id"] for row in page["items"])
        if not page["has_more"]:
            break
        cursor = page["next_cursor"]
    assert seen == ["ses_nf_4", "ses_nf_3", "ses_nf_2", "ses_nf_1"]

    # Indexed reverse range scan with zero full scan or temp B-tree.
    with room.store.read_snapshot() as snap:
        plan = " ".join(
            str(r["detail"])
            for r in snap.read(
                "EXPLAIN QUERY PLAN SELECT * FROM sessions INDEXED BY idx_sessions_stopped_activity "
                "WHERE live_state = 'stopped' AND last_activity_at >= ? AND program IS NULL "
                "ORDER BY last_activity_at DESC, id DESC LIMIT 3",
                (NOW - 86400,),
            )
        )
        assert "SCAN sessions" not in plan
        assert "idx_sessions_stopped_activity" in plan
        assert "TEMP B-TREE" not in plan.upper()
