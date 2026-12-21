"""Targeted real-Room regressions for Leg 3 Programs pane hierarchy:
- additive default-off `Room.sessions(..., newest_first=True)` indexed over `idx_sessions_program_live_state`
  (zero SCAN sessions, exact keyset cursor, NULL last_activity_at last, unchanged ASC default);
- `GET /api/v2/programs/<P>/sessions` (`scope=open|closed|all`, `newest_first=1`, closed `live=False`,
  open-first 300-row budget with honest `open_capped` / `closed_capped` / `closed_not_loaded` flags);
- `programs_payload` top-level open-forest root preview in `seat_cards` (capped at 3, zero extra queries).
"""
from __future__ import annotations

import importlib
from pathlib import Path
import sys
from typing import Any

import pytest

V2_DIR = Path(__file__).resolve().parents[1]
REPO = V2_DIR.parent
for _p in (str(REPO), str(REPO / "scripts"), str(REPO / "transcription-pane")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

reader = importlib.import_module("manager-v2.reader")
v2server = importlib.import_module("manager-v2.server")
from engine.mark import schema as mark_schema  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402

NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def private_engine(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.delenv("OC_STANDING_ROLES", raising=False)
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    import engine.room

    monkeypatch.setattr(engine.room, "_read_opencode_active", lambda: set())
    monkeypatch.setattr(
        engine.room,
        "_read_opencode_live_state",
        lambda _sid, **_kw: {
            "idle_since": None,
            "tokens": None,
            "live_context": None,
            "last_turn_outcome": None,
        },
    )
    yield


def _init_store() -> Store:
    from engine.store import default_path

    store = Store.open(default_path(), create=True)
    state_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    return store


class _FakeHandler:
    def __init__(self, method: str = "GET"):
        self.command = method
        self.headers: dict[str, str] = {}
        self.server = type("Srv", (), {})()
        self.answer: tuple[str, int, Any] | None = None

    def _json(self, code: int, payload: Any, **_kw):
        self.answer = ("json", code, payload)

    def _bounded_json(self, code: int, payload: Any, **_kw):
        self.answer = ("json", code, payload)


def _insert_session(
    tx,
    sid: str,
    *,
    program: str,
    live_state: str,
    last_activity_at: float | None,
    parent: str | None = None,
    role: str = "worker",
    engine: str = "opencode",
    started_at: float = NOW - 5000.0,
) -> None:
    tx.execute(
        """INSERT INTO sessions (
            id, engine, role, row, program, program_kind, parent, holds_seat,
            covered_seq, close_on_done, started_at, live_state, last_activity_at
        ) VALUES (?, ?, ?, 'IMPL.primary', ?, 'program', ?, 0, 0, ?, ?, ?, ?)""",
        (sid, engine, role, program, parent, 0 if live_state == "running" else 1, started_at, live_state, last_activity_at),
    )


def test_room_sessions_newest_first_indexed_keyset_and_unchanged_default():
    store = _init_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, title, lifecycle, started_at) VALUES ('[ap:NF0001]', 'NF Prog', 'open', ?)",
                (NOW - 10000,),
            )
            tx.execute(
                "INSERT INTO programs (id, title, lifecycle, started_at) VALUES ('[ap:NF0002]', 'Other Prog', 'open', ?)",
                (NOW - 10000,),
            )
            # Deliberately non-monotonic IDs relative to last_activity_at, plus ties and NULL activity.
            rows = [
                ("ses_z_oldest", "stopped", NOW - 500),
                ("ses_a_newest", "stopped", NOW - 100),
                ("ses_m_tie_a", "stopped", NOW - 200),
                ("ses_m_tie_b", "stopped", NOW - 200),
                ("ses_b_null_1", "stopped", None),
                ("ses_c_null_2", "stopped", None),
                ("ses_open_1", "running", NOW - 50),
            ]
            for sid, state, act in rows:
                _insert_session(tx, sid, program="[ap:NF0001]", live_state=state, last_activity_at=act)
            # Noise in another program must never appear.
            for idx in range(10):
                _insert_session(
                    tx, f"ses_other_{idx:02d}", program="[ap:NF0002]", live_state="stopped", last_activity_at=NOW - idx
                )

        room = Room.over(store)

        # 1. Default newest_first=False keeps immutable id ASC order and existing cursor behavior.
        asc_ids: list[str] = []
        cursor = None
        while True:
            page = room.sessions(program="[ap:NF0001]", live_state="stopped", limit=2, cursor=cursor, live=False)
            assert page["ok"] is True, page
            asc_ids.extend(r["id"] for r in page["items"])
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        assert asc_ids == [
            "ses_a_newest", "ses_b_null_1", "ses_c_null_2", "ses_m_tie_a", "ses_m_tie_b", "ses_z_oldest",
        ]

        # 2. newest_first=True returns last_activity_at DESC, id DESC with NULLs last and exact keyset paging.
        desc_ids: list[str] = []
        cursor = None
        seen_cursors: set[str] = set()
        while True:
            page = room.sessions(
                program="[ap:NF0001]", live_state="stopped", newest_first=True, limit=2, cursor=cursor, live=False
            )
            assert page["ok"] is True, page
            desc_ids.extend(r["id"] for r in page["items"])
            if not page["has_more"]:
                break
            nc = page["next_cursor"]
            assert isinstance(nc, str) and nc not in seen_cursors
            seen_cursors.add(nc)
            cursor = nc
        assert desc_ids == [
            "ses_a_newest", "ses_m_tie_b", "ses_m_tie_a", "ses_z_oldest", "ses_c_null_2", "ses_b_null_1",
        ]

        # Cross-mode cursor rejected cleanly.
        p_asc = room.sessions(program="[ap:NF0001]", live_state="stopped", limit=1, live=False)
        bad_cur = room.sessions(
            program="[ap:NF0001]", live_state="stopped", newest_first=True, limit=1, cursor=p_asc["next_cursor"], live=False
        )
        assert bad_cur["ok"] is False and bad_cur["error"]["code"] == "invalid_argument"

        # 3. EXPLAIN QUERY PLAN verifies idx_sessions_program_live_state and zero SCAN sessions.
        with store.read_snapshot() as snap:
            plan = " ".join(
                str(r["detail"])
                for r in snap.read(
                    "EXPLAIN QUERY PLAN SELECT * FROM sessions INDEXED BY idx_sessions_program_live_state "
                    "WHERE program = ? AND live_state = ? ORDER BY last_activity_at DESC, id DESC LIMIT ?",
                    ("[ap:NF0001]", "stopped", 301),
                )
            )
            assert "idx_sessions_program_live_state" in plan
            assert "SCAN sessions" not in plan
    finally:
        store.close()


def test_program_sessions_payload_open_newest_first_closed_live_false_and_combined_open_first_bounds(monkeypatch):
    store = _init_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, title, lifecycle, started_at) VALUES ('[ap:CMB001]', 'Combined Prog', 'open', ?)",
                (NOW - 10000,),
            )
            # 3 open sessions (Conductor root + 2 open workers) and 5 closed sessions (mixed parents).
            _insert_session(
                tx, "ses_cond", program="[ap:CMB001]", live_state="running",
                last_activity_at=NOW - 400, parent="cc-ext-mgr", role="conductor",
            )
            _insert_session(
                tx, "ses_open_new", program="[ap:CMB001]", live_state="running",
                last_activity_at=NOW - 10, parent="ses_cond",
            )
            _insert_session(
                tx, "ses_open_mid", program="[ap:CMB001]", live_state="running",
                last_activity_at=NOW - 50, parent="ses_closed_4",
            )
            for idx in range(5):
                _insert_session(
                    tx,
                    f"ses_closed_{idx}",
                    program="[ap:CMB001]",
                    live_state="stopped",
                    last_activity_at=NOW - 300 + idx * 40,  # 4 is newest (-140), 0 is oldest (-300)
                    parent="ses_cond",
                )

        # Spy on _read_opencode_active to prove scope=closed does NOT trigger live OpenCode probe.
        import engine.room as er

        oc_active_calls = []

        def spy_oc_active():
            oc_active_calls.append(1)
            return {"ses_open_new"}

        monkeypatch.setattr(er, "_read_opencode_active", spy_oc_active)

        # 1. HTTP scope=open&newest_first=1 returns open sessions newest-first with live=True and parent projected.
        h_open = _FakeHandler()
        assert v2server.dispatch(h_open, "/api/v2/programs/[ap:CMB001]/sessions", "scope=open&limit=10&newest_first=1")
        _, code, body = h_open.answer
        assert code == 200
        assert [s["id"] for s in body["sessions"]] == ["ses_open_new", "ses_open_mid", "ses_cond"]
        assert body["sessions"][0]["parent"] == "ses_cond"
        assert body["sessions"][0]["shows"] == "running"
        assert len(oc_active_calls) == 1

        # 2. HTTP scope=closed&newest_first=1 uses live=False (no OpenCode HTTP probe, honest shows=None).
        oc_active_calls.clear()
        h_closed = _FakeHandler()
        assert v2server.dispatch(h_closed, "/api/v2/programs/[ap:CMB001]/sessions", "scope=closed&limit=3&newest_first=1")
        _, code, body = h_closed.answer
        assert code == 200
        assert [s["id"] for s in body["sessions"]] == ["ses_closed_4", "ses_closed_3", "ses_closed_2"]
        assert body["has_more"] is True
        assert oc_active_calls == [], "scope=closed must use live=False and skip _read_opencode_active"
        assert all(s["shows"] is None for s in body["sessions"])

        # 3. scope=all under bound (limit=10): returns ALL 3 open + ALL 5 closed; none capped.
        h_all_full = _FakeHandler()
        assert v2server.dispatch(h_all_full, "/api/v2/programs/[ap:CMB001]/sessions", "scope=all&limit=10")
        _, code, body = h_all_full.answer
        assert code == 200
        assert body["scope"] == "all"
        assert body["open_count"] == 3 and body["closed_count"] == 5 and body["count"] == 8
        assert body["limit"] == 10
        assert body["has_more"] is False
        assert body["open_capped"] is False
        assert body["closed_capped"] is False
        assert body["closed_not_loaded"] is False
        assert body["next_cursor"] is None

        # 4. scope=all with open < limit < open + closed (limit=5): open-first (3 open) + 2 newest closed.
        h_all_cap = _FakeHandler()
        assert v2server.dispatch(h_all_cap, "/api/v2/programs/[ap:CMB001]/sessions", "scope=all&limit=5")
        _, code, body = h_all_cap.answer
        assert code == 200
        assert body["open_count"] == 3 and body["closed_count"] == 2 and body["count"] == 5
        assert [s["id"] for s in body["sessions"]] == [
            "ses_open_new", "ses_open_mid", "ses_cond", "ses_closed_4", "ses_closed_3",
        ]
        assert body["open_capped"] is False
        assert body["closed_capped"] is True
        assert body["closed_not_loaded"] is False
        assert body["has_more"] is True

        # 5. scope=all when open == limit (limit=3): open fills bound; closed NOT queried (closed_not_loaded=True).
        stopped_queries = []
        orig_sessions = Room.sessions

        def spy_room_sessions(self, *args, **kwargs):
            if kwargs.get("live_state") == "stopped":
                stopped_queries.append(kwargs)
            return orig_sessions(self, *args, **kwargs)

        monkeypatch.setattr(Room, "sessions", spy_room_sessions)
        h_exact = _FakeHandler()
        assert v2server.dispatch(h_exact, "/api/v2/programs/[ap:CMB001]/sessions", "scope=all&limit=3")
        _, code, body = h_exact.answer
        assert code == 200
        assert body["open_count"] == 3 and body["closed_count"] == 0 and body["count"] == 3
        assert body["open_capped"] is False
        assert body["closed_capped"] is False
        assert body["closed_not_loaded"] is True
        assert body["has_more"] is False
        assert stopped_queries == [], "When open rows fill limit, closed must not be queried"

        # 6. scope=all when open > limit (limit=2): open capped AND closed_not_loaded=True.
        h_open_cap = _FakeHandler()
        assert v2server.dispatch(h_open_cap, "/api/v2/programs/[ap:CMB001]/sessions", "scope=all&limit=2")
        _, code, body = h_open_cap.answer
        assert code == 200
        assert body["open_count"] == 2 and body["closed_count"] == 0 and body["count"] == 2
        assert [s["id"] for s in body["sessions"]] == ["ses_open_new", "ses_open_mid"]
        assert body["open_capped"] is True
        assert body["closed_capped"] is False
        assert body["closed_not_loaded"] is True
        assert body["has_more"] is True
        assert stopped_queries == []

        # 7. scope=all rejects cursor with 400 schema.
        h_cur = _FakeHandler()
        assert v2server.dispatch(h_cur, "/api/v2/programs/[ap:CMB001]/sessions", "scope=all&limit=5&cursor=abc")
        assert h_cur.answer[1] == 400 and h_cur.answer[2]["status"] == "schema"
    finally:
        store.close()


def test_programs_payload_card_preview_top_level_open_roots_zero_extra_queries(monkeypatch):
    store = _init_store()
    try:
        with store.write("state") as tx:
            # Program A: 1 open root (Conductor) with 4 open children + 1 grandchild (id sorting puts children before 'ses_cond').
            tx.execute(
                "INSERT INTO programs (id, title, lifecycle, started_at) VALUES ('[ap:CRD001]', 'One Root Tree', 'open', ?)",
                (NOW - 5000,),
            )
            _insert_session(
                tx, "ses_cond", program="[ap:CRD001]", live_state="running",
                last_activity_at=NOW - 20, parent="cc-ext-mgr", role="conductor",
            )
            for idx in range(4):
                _insert_session(
                    tx, f"agy-child-{idx}", program="[ap:CRD001]", live_state="running",
                    last_activity_at=NOW - 5 - idx, parent="ses_cond",
                )
            _insert_session(
                tx, "cc-grandchild", program="[ap:CRD001]", live_state="running",
                last_activity_at=NOW - 1, parent="agy-child-0",
            )

            # Program B: 5 open roots + 2 children -> card preview capped at 3 newest roots.
            tx.execute(
                "INSERT INTO programs (id, title, lifecycle, started_at) VALUES ('[ap:CRD002]', 'Many Roots', 'open', ?)",
                (NOW - 5000,),
            )
            for idx in range(5):
                _insert_session(
                    tx, f"ses_root_{idx}", program="[ap:CRD002]", live_state="running",
                    last_activity_at=NOW - 100 + idx * 10, parent=None,
                )
            _insert_session(
                tx, "cc_sub_a", program="[ap:CRD002]", live_state="running",
                last_activity_at=NOW - 1, parent="ses_root_0",
            )

        room = Room.over(store, clock=lambda: NOW)
        monkeypatch.setattr(room, "sessions", lambda **kw: pytest.fail("Card preview must make ZERO per-program Room.sessions calls"))
        payload = reader.programs_payload(room, view="24h")
        by_h = {p["handle"]: p for p in payload["programs"]}

        p1 = by_h["[ap:CRD001]"]
        assert p1["seat_count"] == 6
        assert [s["id"] for s in p1["seat_cards"]] == ["ses_cond"]
        assert [s["id"] for s in payload["seat_cards"]["[ap:CRD001]"]] == ["ses_cond"]

        p2 = by_h["[ap:CRD002]"]
        assert p2["seat_count"] == 6
        assert [s["id"] for s in p2["seat_cards"]] == ["ses_root_4", "ses_root_3", "ses_root_2"]
        assert [s["id"] for s in payload["seat_cards"]["[ap:CRD002]"]] == ["ses_root_4", "ses_root_3", "ses_root_2"]
    finally:
        store.close()
