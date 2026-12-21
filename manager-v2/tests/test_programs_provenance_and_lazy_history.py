"""Real-owner regressions for Programs pane provenance, timestamps, lazy closed-session paging,
and History select_copy for closed unpurged OpenCode sessions.

Runs strictly against private tmp_path engine stores, real Room.over(store), real manager-v2
reader/server dispatcher, and real history_archive.select_copy.
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path
import sys
from typing import Any

import pytest

V2_DIR = Path(__file__).resolve().parents[1]
REPO = V2_DIR.parent
for _p in (str(REPO), str(REPO / "scripts"), str(REPO / "transcription-pane")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

marks_bridge = importlib.import_module("manager-v2.marks_bridge")
reader = importlib.import_module("manager-v2.reader")
v2server = importlib.import_module("manager-v2.server")
import history_archive  # noqa: E402
from engine.mark import schema as mark_schema  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402


@pytest.fixture(autouse=True)
def private_engine(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.delenv("OC_STANDING_ROLES", raising=False)
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    import engine.room
    monkeypatch.setattr(engine.room, "_read_opencode_active", lambda: None)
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


def test_imports_resolve_inside_worktree():
    repo_root = str(REPO.resolve())
    for mod in (reader, v2server, history_archive, Room):
        resolved = str(Path(mod.__file__).resolve()) if hasattr(mod, "__file__") else str(Path(sys.modules[mod.__module__].__file__).resolve())
        assert resolved.startswith(repo_root), f"{mod} imported outside worktree: {resolved}"


def test_session_meta_projects_raw_model_requested_model_effort_and_recorded_times():
    store = _init_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, title, lifecycle, started_at, stance_at) "
                "VALUES ('[ap:PRG100]', 'Active Prog', 'open', 1800000000.0, 1800000500.0)"
            )
            # 1. OpenCode session: model=None, requested_model + effort set, context_at=None, stopped_at=T2
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, row, program, program_kind, seat, holds_seat,
                    model, requested_model, effort, started_at, stopped_at, stop_kind, context_at,
                    live_state, last_activity_at, covered_seq, close_on_done
                ) VALUES (
                    'ses_oc_1', 'opencode', 'worker', 'IMPL.primary', '[ap:PRG100]', 'program', NULL, 0,
                    NULL, 'openai/gpt-6.1-sol', 'xhigh', 1800000100.0, 1800000400.0, 'done', NULL,
                    'running', 1800000400.0, 0, 1
                )"""
            )
            # 2. Neon pre-context session: model set, context_at=None -> model must NOT be dropped!
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, row, program, program_kind, seat, holds_seat,
                    model, requested_model, effort, started_at, context_at, live_state, covered_seq, close_on_done
                ) VALUES (
                    'agy-neon-1', 'antigravity', 'manager', 'MANAGER', '[ap:PRG100]', 'program', 'role:primary', 1,
                    'antigravity/gemini-4-neon', 'antigravity/gemini-4-neon', 'high', 1800000200.0, NULL, 'running', 0, 0
                )"""
            )
            # 3. Pre-cutover carried stopped Neon session: model=None, requested_model=None, effort='xhigh', last_activity_at=T2 (§2.1)
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, program, program_kind, holds_seat,
                    model, requested_model, effort, started_at, live_state, last_activity_at,
                    generation, stop_act_generation, covered_seq, close_on_done
                ) VALUES (
                    'agy-carried-1', 'antigravity', 'worker', '[ap:PRG100]', 'program', 0,
                    NULL, NULL, 'xhigh', 1790000000.0, 'stopped', 1790000900.0, 1, 1, 0, 1
                )"""
            )
        room = Room.over(store)
        oc_meta = reader.session_meta(room.session("ses_oc_1", live=False)["data"])
        assert oc_meta["model"] is None
        assert oc_meta["requested_model"] == "openai/gpt-6.1-sol"
        assert oc_meta["effort"] == "xhigh"
        assert oc_meta["stopped_at"] == 1800000400.0
        assert oc_meta["stop_kind"] == "done"
        assert oc_meta["context_at"] is None
        assert oc_meta["started_ms"] == 1800000100000
        assert oc_meta["last_recorded_at"] == 1800000400.0
        assert oc_meta["last_recorded_ms"] == 1800000400000
        assert oc_meta["last_recorded_basis"] == "stopped_at"
        assert oc_meta["holds_seat"] is False and oc_meta["is_primary"] is False

        neon_meta = reader.session_meta(room.session("agy-neon-1", live=False)["data"])
        assert neon_meta["model"] == "antigravity/gemini-4-neon"
        assert neon_meta["effort"] == "high"
        assert neon_meta["holds_seat"] is True and neon_meta["is_primary"] is True
        assert neon_meta["last_recorded_basis"] == "started_at"

        carried_meta = reader.session_meta(room.session("agy-carried-1", live=False)["data"])
        assert carried_meta["model"] is None and carried_meta["requested_model"] is None
        assert carried_meta["effort"] == "xhigh"
        assert carried_meta["last_recorded_at"] == 1790000900.0
        assert carried_meta["last_recorded_basis"] == "last_activity_at"  # §2.1 / §2.2
        assert carried_meta["live_state"] == "stopped" and carried_meta["ended_by_act"] is True  # §2.2

        hmeta = reader.history_meta("ses_old", {"id": "ses_old", "backend": "opencode", "role": "worker"})
        assert hmeta["effort"] is None and hmeta["row"] is None and hmeta["stopped_at"] is None
        assert hmeta["holds_seat"] is None and hmeta["is_primary"] is None
    finally:
        store.close()


def test_programs_payload_zero_closed_scan_and_truthful_times(monkeypatch):
    store = _init_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, title, lifecycle, started_at, stance_at) "
                "VALUES ('[ap:PRG201]', 'Post Active', 'open', 1800000000.0, 1800000800.0)"
            )
            tx.execute(
                "INSERT INTO programs (id, title, lifecycle, started_at, stance_at) "
                "VALUES ('[ap:PRG202]', 'Post Finished', 'open', 1800000100.0, 1800000900.0)"
            )
            tx.execute(
                "INSERT INTO programs (id, title, lifecycle, started_at, stance_at) "
                "VALUES ('[ap:PRG203]', 'Pre Cutover', NULL, NULL, NULL)"
            )
            # Active running session on PRG201 (§2.1)
            tx.execute(
                "INSERT INTO sessions (id, engine, role, program, program_kind, holds_seat, covered_seq, close_on_done, "
                "started_at, context_at, live_state, last_activity_at) "
                "VALUES ('cc-open-1', 'claude', 'worker', '[ap:PRG201]', 'program', 0, 0, 1, 1800000050.0, 1800001200.0, 'running', 1800001200.0)"
            )
            # Stopped sessions across all 3 programs (must NOT be scanned by default programs_payload!)
            for idx in range(5):
                tx.execute(
                    "INSERT INTO sessions (id, engine, role, program, program_kind, holds_seat, covered_seq, close_on_done, "
                    "started_at, live_state, last_activity_at) "
                    "VALUES (?, 'opencode', 'worker', '[ap:PRG202]', 'program', 0, 0, 1, ?, 'stopped', ?)",
                    (f"ses_closed_202_{idx}", 1800000200.0 + idx, 1800000300.0 + idx),
                )
            for idx in range(10):
                tx.execute(
                    "INSERT INTO sessions (id, engine, role, program, program_kind, holds_seat, covered_seq, close_on_done, "
                    "started_at, live_state, last_activity_at) "
                    "VALUES (?, 'antigravity', 'worker', '[ap:PRG203]', 'program', 0, 0, 1, ?, 'stopped', ?)",
                    (f"agy_closed_203_{idx}", 1799998000.0 + idx, 1799999000.0 + idx),
                )

        room = Room.over(store, clock=lambda: 1800001500.0)
        closed_calls: list[Any] = []
        orig_sessions = room.sessions

        def spy_sessions(*args, **kwargs):
            closed_calls.append((args, kwargs))
            return orig_sessions(*args, **kwargs)

        monkeypatch.setattr(room, "sessions", spy_sessions)
        payload = reader.programs_payload(room, view="24h")

        assert closed_calls == [], "GET /api/v2/programs must NEVER call Room.sessions(close_requested=True)"
        assert payload["capabilities"]["program_sessions"] is True
        by_h = {p["handle"]: p for p in payload["programs"]}

        p1 = by_h["[ap:PRG201]"]
        assert p1["open_count"] == 1 and len(p1["sessions"]) == 1
        assert p1["first_recorded_at"] == 1800000000.0 and p1["first_recorded_basis"] == "program_birth"
        assert p1["last_recorded_at"] == 1800001200.0 and p1["last_recorded_basis"] == "open_session_context"

        p2 = by_h["[ap:PRG202]"]
        assert p2["open_count"] == 0 and p2["sessions"] == []
        assert p2["first_recorded_at"] == 1800000100.0 and p2["first_recorded_basis"] == "program_birth"
        assert p2["last_recorded_at"] == 1800000900.0 and p2["last_recorded_basis"] == "stance"

        p3 = by_h["[ap:PRG203]"]
        assert p3["open_count"] == 0 and p3["sessions"] == []
        assert p3["first_recorded_at"] is None and p3["first_recorded_basis"] is None
        assert p3["last_recorded_at"] is None and p3["last_recorded_basis"] is None
    finally:
        store.close()


def test_lazy_closed_sessions_route_paginates_505_rows_and_fails_closed(monkeypatch):
    store = _init_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, title, lifecycle, started_at) "
                "VALUES ('[ap:PRG505]', 'Big Program', 'open', 1800000000.0)"
            )
            for idx in range(2):
                tx.execute(
                    "INSERT INTO sessions (id, engine, role, row, program, program_kind, holds_seat, covered_seq, close_on_done, "
                    "started_at, live_state, last_activity_at) "
                    "VALUES (?, 'opencode', 'worker', 'IMPL.primary', '[ap:PRG505]', 'program', 0, 0, 1, ?, 'running', ?)",
                    (f"ses_open_{idx:03d}", 1800000000.0 + idx, 1800000000.0 + idx),
                )
            for idx in range(505):
                tx.execute(
                    "INSERT INTO sessions (id, engine, role, row, program, program_kind, holds_seat, covered_seq, close_on_done, "
                    "requested_model, effort, started_at, live_state, last_activity_at) "
                    "VALUES (?, 'opencode', 'worker', 'AUDIT_IMPL.findings', '[ap:PRG505]', 'program', 0, 0, 1, "
                    "'openai/gpt-6.1-sol', 'high', ?, 'stopped', ?)",
                    (f"ses_closed_{idx:04d}", 1800000100.0 + idx, 1800001000.0 + idx),
                )

        # Page 1 (limit=500)
        h1 = _FakeHandler()
        assert v2server.dispatch(h1, "/api/v2/programs/[ap:PRG505]/sessions", "scope=closed&limit=500") is True
        _, code1, body1 = h1.answer
        assert code1 == 200
        assert body1["ok"] is True
        assert body1["program"] == "[ap:PRG505]"
        assert body1["scope"] == "closed"
        assert body1["count"] == 500
        assert body1["has_more"] is True
        assert isinstance(body1["next_cursor"], str) and body1["next_cursor"]
        assert body1["sessions"][0]["row"] == "AUDIT_IMPL.findings"
        assert body1["sessions"][0]["effort"] == "high"
        assert body1["sessions"][0]["requested_model"] == "openai/gpt-6.1-sol"
        assert body1["sessions"][0]["model"] is None

        # Page 2 (cursor)
        h2 = _FakeHandler()
        assert v2server.dispatch(
            h2,
            "/api/v2/programs/[ap:PRG505]/sessions",
            f"scope=closed&limit=500&cursor={body1['next_cursor']}",
        ) is True
        _, code2, body2 = h2.answer
        assert code2 == 200
        assert body2["count"] == 5
        assert body2["has_more"] is False
        assert body2["next_cursor"] is None

        ids = [s["id"] for s in body1["sessions"]] + [s["id"] for s in body2["sessions"]]
        assert len(ids) == 505 and len(set(ids)) == 505
        assert not any(sid.startswith("ses_open_") for sid in ids)

        # Missing program -> 404 not_found (NEVER 200 []).
        h404 = _FakeHandler()
        assert v2server.dispatch(h404, "/api/v2/programs/[ap:ZZZZZZ]/sessions", "scope=closed") is True
        assert h404.answer[1] == 404 and h404.answer[2]["status"] == "not_found"

        # Malformed params -> 400 schema.
        for path, qs in (
            ("/api/v2/programs/not-an-ap/sessions", "scope=closed"),
            ("/api/v2/programs/[ap:PRG505]/sessions", "scope=bogus"),
            ("/api/v2/programs/[ap:PRG505]/sessions", "scope=closed&limit=501"),
            ("/api/v2/programs/[ap:PRG505]/sessions", "scope=closed&limit=0"),
            ("/api/v2/programs/[ap:PRG505]/sessions", "scope=closed&limit=abc"),
            ("/api/v2/programs/[ap:PRG505]/sessions", "scope=closed&cursor=not-a-valid-cursor"),
        ):
            hbad = _FakeHandler()
            assert v2server.dispatch(hbad, path, qs) is True
            assert hbad.answer[1] == 400 and hbad.answer[2]["status"] == "schema", f"unexpected for {path}?{qs}: {hbad.answer}"

        # Simulated Room failure -> 503 (never silent empty list).
        monkeypatch.setattr(Room, "sessions", lambda self, **_kw: {"ok": False, "code": "unknown_coverage", "message": "db unreadable"})
        h503 = _FakeHandler()
        assert v2server.dispatch(h503, "/api/v2/programs/[ap:PRG505]/sessions", "scope=closed") is True
        assert h503.answer[1] == 503 and h503.answer[2]["ok"] is False
    finally:
        store.close()


def test_history_select_copy_routes_stopped_unpurged_opencode_to_live():
    # §2.2 / §8.2: Stopped unpurged OpenCode session has transcript_path=None by design -> stays live until purged!
    res = history_archive.select_copy(
        "opencode:ses_closed_recent",
        {"engine": "opencode", "live_state": "stopped", "transcript_path": None, "purge": None},
    )
    assert res["copy"] == "live"

    # Purged OpenCode session routes strictly to historical (§6.2).
    purged = history_archive.select_copy(
        "opencode:ses_purged_1",
        {"engine": "opencode", "live_state": "stopped", "transcript_path": None, "purge": {"state": "purged"}},
    )
    assert purged == {"copy": "historical", "reason": "purged"}

    # Stopped Claude/Neon without transcript_path stays historical; with transcript_path stays live (§2.2 / §8.2).
    cl_hist = history_archive.select_copy(
        "claude:cc-1",
        {"engine": "claude", "live_state": "stopped", "transcript_path": None, "purge": None},
    )
    assert cl_hist["copy"] == "historical"
    cl_live = history_archive.select_copy(
        "claude:cc-2",
        {"engine": "claude", "live_state": "stopped", "transcript_path": "/tmp/a.jsonl", "purge": None},
    )
    assert cl_live["copy"] == "live"
