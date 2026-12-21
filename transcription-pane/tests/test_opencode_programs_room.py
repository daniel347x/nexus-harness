"""Room-sourced OpenCode attribution and universe windowing for /api/opencode/programs (WO-1).

Every test runs against a private tmp_path engine store (`OC_ENGINE_DIR`) and an injected OpenCode
session list; nothing opens the live engine store, live OpenCode service (port 4096), or live marks.
"""
from __future__ import annotations

import json
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
PANE_DIR = HERE.parent
REPO = PANE_DIR.parent
for _p in (str(PANE_DIR), str(REPO / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import opencode_programs  # noqa: E402
from opencode_programs import OpenCodePrograms, opencode_row, program_rows  # noqa: E402


WORKER_SID = "ses_worker00000001"
STALE_SID = "ses_stale000000002"
MANAGER_SID = "ses_manager0000003"
CONDUCTOR_SID = "ses_conduct0000004"
FREESTANDING_SID = "ses_freest00000005"
WARM_SID = "ses_warmbase000006"
PARENT_SID = "ses_parent00000007"


def _engine_path():
    from engine.store import default_path

    return default_path()


def _ensure_store() -> None:
    from engine.mark import schema as mark_schema
    from engine.purge import schema as purge_schema
    from engine.state import schema as state_schema
    from engine.store import Store

    with Store.open(_engine_path(), create=True) as store:
        state_schema.ensure(store)
        mark_schema.ensure(store)
        purge_schema.ensure(store)  # Room.running_sessions / Room.session read purges ([ap:40QKKD] rev 4 §2.2).


def _write_state(sql: str, args: tuple = ()) -> None:
    from engine.store import Store

    with Store.open(_engine_path(), create=True) as store:
        with store.write("state") as tx:
            tx.execute(sql, args)


def _native_session(sid: str, *, now_ms: int | None = None, **extra) -> dict:
    ts = now_ms if now_ms is not None else int(time.time() * 1000)
    base = {
        "id": sid,
        "title": f"Native title {sid}",
        "agent": "build",
        "model": {"providerID": "openai", "id": "gpt-test", "variant": "high"},
        "time": {"created": ts - 5000, "updated": ts, "idle": ts},
        "directory": "/tmp/example",
    }
    base.update(extra)
    return base


def test_opencode_row_uses_room_row_only_with_zero_native_metadata_fallback():
    native_missing = _native_session(WORKER_SID)
    room_worker = {
        "id": WORKER_SID,
        "engine": "opencode",
        "role": "worker",
        "program": "[ap:RMPRG1]",
        "parent": PARENT_SID,
        "socket": "[ap:SOCK01]",
        "turn": "running",
    }
    row = opencode_row(native_missing, {WORKER_SID: native_missing}, room_worker)
    assert row is not None
    assert row["program"] == "RMPRG1"
    assert row["kind"] == "worker"
    assert row["role"] == "worker"
    assert row["parent"] == PARENT_SID
    assert row["socket"] == "[ap:SOCK01]"
    assert row["turn_live"] is True
    assert row["model"] == "openai/gpt-test#high"
    assert row["providerID"] == "openai"
    assert row["title"] == f"Native title {WORKER_SID}"

    # Stale native metadata, agent, and parentID must NEVER override or supply managed placement.
    native_stale = _native_session(
        STALE_SID,
        agent="conductor",
        parentID=PARENT_SID,
        metadata={
            "program": "[ap:STALE9]",
            "kind": "conductor",
            "conductor_n": 99,
            "socket": "[ap:WRONG1]",
            "parent_seat": PARENT_SID,
            "quick": True,
        },
    )
    room_stale = {
        "id": STALE_SID,
        "engine": "opencode",
        "role": "helper",
        "program": "[ap:ROOM02]",
        "parent": None,
        "socket": None,
    }
    stale_row = opencode_row(native_stale, {STALE_SID: native_stale}, room_stale)
    assert stale_row is not None
    assert stale_row["program"] == "ROOM02"
    assert stale_row["kind"] == "helper"
    assert stale_row["role"] == "helper"
    assert "parent" not in stale_row
    assert "parentId" not in stale_row
    assert "conductorN" not in stale_row
    assert "socket" not in stale_row

    # Without a Room row (placed=None), native metadata/agent/parentID still supply ZERO placement.
    unplaced = opencode_row(native_stale, {STALE_SID: native_stale}, None)
    assert unplaced is not None
    assert "program" not in unplaced
    assert "parent" not in unplaced
    assert "parentId" not in unplaced
    assert "conductorN" not in unplaced
    assert "socket" not in unplaced
    assert unplaced["kind"] == "seat"
    assert "manager" not in unplaced


def test_opencode_row_manager_conductor_freestanding_and_parked_warm():
    mgr_native = _native_session(MANAGER_SID, agent="build", metadata={"program": "[ap:WRONG1]", "kind": "worker"})
    mgr_room = {"id": MANAGER_SID, "engine": "opencode", "role": "manager", "seat_number": 421}
    mgr_row = opencode_row(mgr_native, {MANAGER_SID: mgr_native}, mgr_room)
    assert mgr_row is not None
    assert mgr_row["kind"] == "manager"
    assert mgr_row["role"] == "Manager"
    assert mgr_row["manager"] is True
    assert mgr_row["backend"] == "opencode"
    assert mgr_row["managerSession"] == "421"
    assert "program" not in mgr_row

    cond_native = _native_session(CONDUCTOR_SID, agent="build")
    cond_room = {
        "id": CONDUCTOR_SID,
        "engine": "opencode",
        "role": "conductor",
        "program": "[ap:COND01]",
        "seat_number": 7,
    }
    cond_row = opencode_row(cond_native, {CONDUCTOR_SID: cond_native}, cond_room)
    assert cond_row is not None
    assert cond_row["kind"] == "conductor"
    assert cond_row["program"] == "COND01"
    assert cond_row["conductorN"] == 7

    free_native = _native_session(FREESTANDING_SID)
    free_room = {
        "id": FREESTANDING_SID,
        "engine": "opencode",
        "role": "worker",
        "program": None,
        "program_kind": "freestanding",
    }
    free_row = opencode_row(free_native, {FREESTANDING_SID: free_native}, free_room)
    assert free_row is not None
    assert free_row["freestanding"] is True
    assert "program" not in free_row

    warm_native = _native_session(WARM_SID, metadata={"kind": "warm"})
    assert opencode_row(warm_native, {WARM_SID: warm_native}, None) is None
    assert program_rows([warm_native, free_native], places={FREESTANDING_SID: free_room}) == [free_row]


def test_http_opencode_programs_wires_room_places_and_universe_views(tmp_path, monkeypatch):
    import engine.room
    import server

    _ensure_store()
    monkeypatch.setattr(engine.room, "_read_opencode_active", lambda: {WORKER_SID})
    monkeypatch.setattr(
        engine.room,
        "_read_opencode_live_state",
        lambda _sid, **_kw: {"idle_since": None, "tokens": None, "live_context": None, "last_turn_outcome": None},
    )

    now_s = time.time()
    now_ms = int(now_s * 1000)
    _write_state("INSERT INTO programs (id, title, lifecycle) VALUES ('[ap:RMPRG1]', 'Alpha', 'open')")
    # Seed live_state='running' explicitly for Room.running_sessions ([ap:40QKKD] rev 4 §§2.1, 2.2).
    _write_state(
        "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, program, socket, started_at, live_state) "
        "VALUES (?, 'opencode', 'worker', 0, 0, 0, '[ap:RMPRG1]', '[ap:SOCK01]', ?, 'running')",
        (WORKER_SID, now_s),
    )
    _write_state(
        "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, program, started_at, live_state) "
        "VALUES (?, 'opencode', 'worker', 0, 0, 0, '[ap:RMPRG1]', ?, 'running')",
        (STALE_SID, now_s),
    )
    _write_state(
        "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, seat_number, started_at, live_state) "
        "VALUES (?, 'opencode', 'manager', 1, 0, 0, 422, ?, 'running')",
        (MANAGER_SID, now_s),
    )

    native_list = [
        _native_session(WORKER_SID, now_ms=now_ms),
        _native_session(STALE_SID, now_ms=now_ms, metadata={"program": "[ap:STALE9]", "kind": "conductor"}),
        _native_session(MANAGER_SID, now_ms=now_ms),
    ]

    def fake_request(path: str, *, raw: bool = False):
        assert path == "/api/session"
        return {"data": native_list}

    monkeypatch.setattr(opencode_programs, "default_request", fake_request)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    try:
        with urllib.request.urlopen(base + "/api/opencode/programs?view=all") as resp:
            assert resp.status == 200
            all_body = json.loads(resp.read().decode("utf-8"))
        by_id = {row["id"]: row for row in all_body["sessions"]}
        assert set(by_id) == {WORKER_SID, STALE_SID, MANAGER_SID}
        assert by_id[WORKER_SID]["program"] == "RMPRG1"
        assert by_id[WORKER_SID]["socket"] == "[ap:SOCK01]"
        assert by_id[STALE_SID]["program"] == "RMPRG1"
        assert by_id[STALE_SID]["kind"] == "worker"
        assert by_id[MANAGER_SID]["kind"] == "manager"
        assert by_id[MANAGER_SID]["manager"] is True

        with urllib.request.urlopen(base + "/api/opencode/programs?view=week") as resp:
            assert resp.status == 200
            week_body = json.loads(resp.read().decode("utf-8"))
        assert week_body["status"] == "complete"
        assert isinstance(week_body["windowDays"], int) and week_body["windowDays"] > 0
        week_ids = {row["id"] for row in week_body["sessions"]}
        assert {WORKER_SID, STALE_SID, MANAGER_SID}.issubset(week_ids)

        with urllib.request.urlopen(base + "/api/opencode/programs?view=month") as resp:
            assert resp.status == 200
            month_body = json.loads(resp.read().decode("utf-8"))
        assert month_body["status"] == "complete"
        assert isinstance(month_body["windowDays"], int) and month_body["windowDays"] >= week_body["windowDays"]
    finally:
        httpd.shutdown()
        thread.join(5)
        httpd.server_close()


def test_open_code_programs_requires_universe_for_windowed_views_when_unwired():
    reader = OpenCodePrograms(
        request=lambda _path: {"data": [_native_session(WORKER_SID)]},
        places={WORKER_SID: {"id": WORKER_SID, "role": "worker", "program": "[ap:RMPRG1]"}},
    )
    with pytest.raises(opencode_programs.ReaderError) as err:
        reader.programs(view="week", open_ids=[WORKER_SID])
    assert err.value.code == 503 and err.value.status == "unknown_coverage"
