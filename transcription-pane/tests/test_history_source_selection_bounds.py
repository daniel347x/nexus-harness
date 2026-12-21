"""Focused failing-first proof for the V1 HistoryReader._source sender join.

This exercises the real HTTP Handler route over a real private Store and real Room, with
projection instrumentation on Room._project_message.  The selected population crosses the
existing 200-row message page size while thousands of unrelated rows of the queried type
(NULL native_id) remain out of the projection.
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

PANE = Path(__file__).resolve().parents[1]
REPO = PANE.parent
for _path in (str(PANE), str(REPO / "scripts"), str(REPO)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

SID = "cc-abababab-abab-4bab-8bab-abababababab"
OTHER = "cc-bcbcbcbc-bcbc-4cbc-8cbc-bcbcbcbcbcbc"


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


def _transcript(path):
    rows = [
        {"type": "user", "uuid": "u-1", "timestamp": "2026-12-15T10:00:00.000Z",
         "message": {"role": "user", "content": "hello"}},
        {"type": "assistant", "uuid": "a-1", "timestamp": "2026-12-15T10:00:01.000Z",
         "message": {"id": "msg_1", "model": "claude-test", "content": [{"type": "text", "text": "hi"}]}},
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


def _get(base: str, path: str):
    try:
        with urllib.request.urlopen(base + path) as response:
            body = response.read()
            content_type = response.headers.get("Content-Type", "")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode("utf-8"))
    if content_type.startswith("application/json"):
        return 200, json.loads(body.decode("utf-8"))
    return 200, body


def _message_tuple(mid, *, state, passed_to, native_id, carry_of=None, sender="job:fixture"):
    return (
        mid, f"k-{mid}", "steer", sender, passed_to, "hi", "now", "steer",
        1800000000.0, state, passed_to, native_id, 1, 1, 1800000001.0, mid, carry_of,
    )


def test_history_source_sender_join_selects_nonnull_native_ids_at_room(app, tmp_path, monkeypatch):
    import engine.room as room_mod
    import server
    from engine.store import Store

    _ensure_store()
    transcript = _transcript(tmp_path / "claude.jsonl")
    monkeypatch.setattr(room_mod, "_read_claude_turn", lambda _row, _process: "running")

    rows = []
    observed_expected_ids = set()
    next_id = 1

    def add(*, state, passed_to, native_id, carry_of=None):
        nonlocal next_id
        mid = next_id
        next_id += 1
        rows.append(_message_tuple(mid, state=state, passed_to=passed_to, native_id=native_id, carry_of=carry_of))
        return mid

    # Selected population: 450 passed rows (> 200 page size, three pages) plus other sender states.
    for number in range(450):
        mid = add(state="passed", passed_to=SID, native_id=f"u-{number:03d}")
        observed_expected_ids.add(mid)
    # Empty string is admitted by native_id IS NOT NULL and must stay projected.
    empty_mid = add(state="passed", passed_to=SID, native_id="")
    observed_expected_ids.add(empty_mid)
    # Returned state also crosses the 200-row page size.
    for number in range(230):
        mid = add(state="returned", passed_to=SID, native_id=f"r-{number:03d}")
        observed_expected_ids.add(mid)
    for number in range(5):
        mid = add(state="not known", passed_to=SID, native_id=f"n-{number}")
        observed_expected_ids.add(mid)
    # Thousands of unrelated rows of the actual queried type: same selected session, NULL native_id.
    for number in range(5000):
        add(state="passed", passed_to=SID, native_id=None)
    # Thousands of other-session rows with native ids (out of passed_to population).
    for number in range(5000):
        add(state="passed", passed_to=OTHER, native_id=f"other-{number}")

    with Store.open(_engine_path(), create=True) as store:
        with store.write("state") as tx:
            tx.executemany(
                "INSERT INTO sessions(id, engine, role, program_kind, holds_seat, covered_seq, "
                "close_on_done, live_state, started_at, last_activity_at) "
                "VALUES (?, 'opencode', 'worker', 'freestanding', 0, 0, 0, 'stopped', 1, -1)",
                [(f"unrelated-{number:05}",) for number in range(5000)],
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, "
                "transcript_path, engine_session_id, started_at, generation, live_state, last_activity_at) "
                "VALUES (?, 'claude', 'manager', 0, 0, 0, ?, ?, 1800000000.0, 1, 'running', 1800000000.0)",
                (SID, str(transcript), SID[3:]),
            )
            tx.executemany(
                'INSERT INTO messages(id, key, kind, sender, "to", body, wake, delivery, created_at, '
                "state, passed_to, native_id, generation, claims, passed_at, passed_seq, carry_of) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

    observed = []
    original_project = room_mod._project_message

    def project(row):
        observed.append((row["id"], row["native_id"]))
        return original_project(row)

    monkeypatch.setattr(room_mod, "_project_message", project)
    message_calls = []
    original_messages = room_mod.Room.messages

    def capture_messages(self, *args, **kwargs):
        message_calls.append(kwargs)
        return original_messages(self, *args, **kwargs)

    monkeypatch.setattr(room_mod.Room, "messages", capture_messages)
    sql_calls = []
    original_sql_read = room_mod.Room._sql_read

    def capture_sql(self, sql, args=(), *, tx=None):
        sql_calls.append((sql, tuple(args)))
        return original_sql_read(self, sql, args, tx=tx)

    monkeypatch.setattr(room_mod.Room, "_sql_read", capture_sql)

    _, base = app
    status, page = _get(base, f"/api/claude/events?session={SID}")
    assert status == 200, page

    observed_ids = [mid for mid, _native in observed]
    observed_native = [native for _mid, native in observed]
    assert len(observed_ids) == len(observed_expected_ids)
    assert set(observed_ids) == observed_expected_ids
    assert None not in observed_native
    assert "" in observed_native
    assert len(message_calls) >= len(server.SENDER_MESSAGE_STATES)
    assert all(call.get("native_id_required") == "not_null" for call in message_calls)
    assert all(call.get("passed_to") == SID for call in message_calls)
    assert {call.get("state") for call in message_calls} == set(server.SENDER_MESSAGE_STATES)
    passed_sqls = [
        (sql, args) for sql, args in sql_calls
        if "FROM messages" in sql and "passed_to" in sql and "ORDER BY id" in sql
    ]
    assert passed_sqls
    with Store.open(_engine_path()) as store:
        for sql, args in passed_sqls:
            assert "native_id IS NOT NULL" in sql
            assert "native_id != ''" not in sql
            plan = " ".join(str(row["detail"]) for row in store.read("EXPLAIN QUERY PLAN " + sql, args))
            assert "idx_messages_passed_to_state" in plan
            assert "SCAN messages" not in plan
