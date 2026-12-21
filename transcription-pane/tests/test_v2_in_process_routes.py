"""Manager App v2 is mounted in-process by the one App handler, behind its one verified door.

The V2 namespace (`/v2`, `/v2/<asset>`, `/api/v2/*`) is answered by `manager-v2.server.dispatch` from
`transcription-pane/server.py`'s own route table: no second HTTP service, no proxy, no private store.
Every request below goes through a real `Handler` on loopback, so the door, the route classes and the
dispatcher are exercised together. `/api/neon/sessions` answers its own conjunction: the recorded Neon
rows AND the one live OS Antigravity process pass, never a cache.

`conftest._private_engine_store` points OC_ENGINE_DIR at this test's tmp_path; every transcript and every
Settings file here lives under tmp_path, so nothing reads a live store, a live transcript root or the
live Manager Library.
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
for directory in (REPO, REPO / "scripts", REPO / "transcription-pane"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))
CLAUDE_SID = "cc-dddddddd-dddd-dddd-dddd-dddddddddddd"
NEON_ALIVE = "agy-eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
NEON_GONE = "agy-ffffffff-ffff-ffff-ffff-ffffffffffff"
PROGRAM = "[ap:AB12CD]"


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
        purge_schema.ensure(store)
        mark_schema.ensure(store)


def _write(sql: str, args: tuple = ()) -> None:
    from engine.store import Store

    with Store.open(_engine_path(), create=True) as store:
        with store.write("state") as tx:
            tx.execute(sql, args)


def _transcript(path: Path) -> Path:
    rows = [
        {"type": "user", "uuid": "u-1", "timestamp": "2026-12-15T10:00:00.000Z",
         "message": {"role": "user", "content": "hello"}},
        {"type": "assistant", "uuid": "a-1", "timestamp": "2026-12-15T10:00:01.000Z",
         "message": {"id": "msg_1", "model": "claude-test",
                     "content": [{"type": "text", "text": "hi"}]}},
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


@pytest.fixture
def app(tmp_path):
    import server

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    httpd.daemon_threads = True
    httpd.antigravity_processes = lambda: []
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield httpd, f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        thread.join(5)
        httpd.server_close()


def _get(base: str, path: str) -> tuple[int, object]:
    with urllib.request.urlopen(base + path) as response:
        body = response.read()
        content_type = response.headers.get("Content-Type", "")
    if content_type.startswith("application/json"):
        return 200, json.loads(body.decode("utf-8"))
    return 200, body


def test_v2_routes_answer_from_the_one_handler(app, tmp_path):
    _ensure_store()
    transcript = _transcript(tmp_path / "claude.jsonl")
    _write("INSERT INTO programs (id, title, lifecycle) VALUES (?, 'Alpha', 'open')", (PROGRAM,))
    _write("INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, program, "
           "transcript_path, engine_session_id, started_at, live_state, last_activity_at) "
           "VALUES (?, 'claude', 'manager', 0, 0, 0, ?, ?, ?, 1800000000.0, 'running', 1800000000.0)",
           (CLAUDE_SID, PROGRAM, str(transcript), CLAUDE_SID[3:]))
    httpd, base = app

    status, programs = _get(base, "/api/v2/programs")
    assert status == 200 and programs["ok"] is True
    assert [entry["handle"] for entry in programs["programs"]] == [PROGRAM]

    status, session = _get(base, f"/api/v2/sessions/{CLAUDE_SID}")
    assert status == 200 and session["session"]["id"] == CLAUDE_SID
    assert session["session"]["runtime"] == "claude" and session["copy"] == "live"

    status, turns = _get(base, f"/api/v2/sessions/{CLAUDE_SID}/turns")
    assert status == 200 and [turn["subject"] for turn in turns["turns"]] == [
        f"turn:{CLAUDE_SID}@u-1", f"turn:{CLAUDE_SID}@msg_1"]

    status, page = _get(base, "/v2/")
    assert status == 200 and b"v2-app" in page

    status, marks = _get(base, f"/api/v2/marks?session={CLAUDE_SID}")
    assert status == 200 and marks["session_id"] == CLAUDE_SID


def test_v2_marks_post_on_loopback_is_refused_by_the_dan_door(app):
    _ensure_store()
    _httpd, base = app
    body = json.dumps({"subject": f"session:{CLAUDE_SID}", "kind": "star", "action": "set"}).encode("utf-8")
    request = urllib.request.Request(base + "/api/v2/marks", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as failure:
        urllib.request.urlopen(request)
    answer = json.loads(failure.value.read().decode("utf-8"))
    assert failure.value.code == 403
    assert answer["status"] == "dan_door_required"


def test_neon_sessions_shows_rows_os_list_and_safe_to_sign_in_conjunction(app):
    _ensure_store()
    # Seed live_state='running' explicitly for Room.running_sessions ([ap:40QKKD] rev 4 §§2.1, 2.2).
    _write("INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, pid, pid_start, "
           "boot_id, live_state) VALUES (?, 'antigravity', 'worker', 0, 0, 0, 424242, 99, 'old-boot', 'running')", (NEON_ALIVE,))
    _write("INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, live_state) "
           "VALUES (?, 'antigravity', 'worker', 0, 0, 0, 'running')", (NEON_GONE,))
    httpd, base = app

    # One live OS process for our user, whatever its witness: the AND passes only when both sides are clear.
    witness = {"startTicks": 1, "bootId": "b"}
    httpd.antigravity_processes = lambda: [{"pid": 515151, "executable": "/usr/bin/antigravity", **witness}]
    status, payload = _get(base, "/api/neon/sessions")
    assert status == 200 and payload["safeToSignIn"] is False
    assert [row["id"] for row in payload["sessions"]] == [NEON_ALIVE, NEON_GONE]
    assert any(row["pid"] == 515151 for row in payload["processes"])

    # With processes empty but NEON_GONE lacking an OS witness (process == 'not known'), safeToSignIn stays False.
    httpd.antigravity_processes = lambda: []
    status, payload = _get(base, "/api/neon/sessions")
    assert status == 200 and payload["safeToSignIn"] is False

    # Once every open Neon row carries a gone OS witness and no OS Antigravity process exists, safeToSignIn is True.
    _write("UPDATE sessions SET pid = 424243, pid_start = 99, boot_id = 'old-boot' WHERE id = ?", (NEON_GONE,))
    status, payload = _get(base, "/api/neon/sessions")
    assert status == 200
    assert all(row["process"] == "gone" for row in payload["sessions"])
    assert payload["safeToSignIn"] is True
