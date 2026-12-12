"""Real CLI name readers over private Room storage, including the App-to-CLI process boundary."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest

from engine.mark import MarkStore
from engine.store import default_path
from fixtures.w1_fixtures import make_card1, make_meta_store, prepare_file_store

REPO = Path(__file__).resolve().parents[1]
CC = "cc-11111111-1111-4111-8111-111111111111"
AGY = "agy-22222222-2222-4222-8222-222222222222"
ROWS = [
    {"execution_id": CC, "native_uuid": CC[3:], "role": "Manager", "labels": {},
     "owner": "host", "state": "ready", "generation": 1, "native_session_state": "idle"},
    {"execution_id": AGY, "host_uuid": AGY[4:], "native_uuid": "a-different-native-conversation",
     "role": "Manager", "labels": {}, "owner": "owned", "state": "ready", "generation": 1},
]


@pytest.fixture
def private_room(tmp_path, _private_engine_store):
    """Prove the file path before any database open; seed canonical cards and all required private schemas."""
    path = default_path().resolve()
    assert path.is_relative_to(tmp_path.resolve())
    assert Path(os.environ["OC_ENGINE_DIR"]).resolve() == path.parent
    now = time.time()
    rows = [
        {"id": row["execution_id"], "kind": "manager", "role": "manager",
         "facts": {**row, "card1": make_card1(row["execution_id"], phase="done",
                    lifetime_class="manager", role="manager", updated_at=now)}}
        for row in ROWS
    ]
    memory = make_meta_store(sessions=rows, now=now, heartbeat_at=now)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with sqlite3.connect(path) as target:
            memory.db.backup(target)
    finally:
        memory.close()
    store = prepare_file_store(path)
    store.close()
    return path


# Child processes permit only the already proven private engine and no network.
# Native inventory ports are fixed fixtures; Room, SessionNames writes, and CLI readers stay real.
CHILD_PREFIX = """
import contextlib, io, json, os, pathlib, sys, threading
from types import SimpleNamespace
from unittest.mock import patch
repo = pathlib.Path(sys.argv[1])
sys.path[:0] = [str(repo / "scripts"), str(repo / "transcription-pane")]
root = pathlib.Path(os.environ["OC_ENGINE_DIR"]).resolve()
def private_io(event, args):
    if event == "sqlite3.connect" and str(args[0]) != ":memory:":
        raw = str(args[0]).removeprefix("file:").split("?", 1)[0]
        assert pathlib.Path(raw).resolve().is_relative_to(root), raw
    if event == "socket.connect":
        raise AssertionError("The offline CLI proof must not contact a service")
sys.addaudithook(private_io)
from engine.store import default_path
assert default_path().resolve().parent == root
"""


def child(source, *args):
    completed = subprocess.run(
        [sys.executable, "-c", CHILD_PREFIX + source, str(REPO), *args],
        env=dict(os.environ), text=True, capture_output=True, timeout=30, check=False)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return json.loads(completed.stdout)


READER = """
import app_room_hub
assert app_room_hub._default_hub is None
hub = app_room_hub.get_hub()
assert hub._thread is None and hub.snapshot().status == "unavailable"
import oc_doorbells, oc_managers, oc_agy, oc_client, oc_inbox_agent, oc_seat
from test_oc_doorbells import Host
rows = json.loads(sys.argv[2])
claude = [r for r in rows if r["execution_id"].startswith("cc-")]
native = [r for r in rows if r["execution_id"].startswith("agy-")]
with contextlib.ExitStack() as stack:
    stack.enter_context(patch.object(oc_doorbells.oc_backend, "connect", return_value=Host(claude)))
    stack.enter_context(patch.object(oc_agy, "connect", return_value=SimpleNamespace()))
    stack.enter_context(patch.object(oc_agy, "select", side_effect=lambda host, by, value: native if by == "role" else []))
    stack.enter_context(patch.object(oc_agy, "state", side_effect=lambda host, eid: {
        **next(r for r in native if r["execution_id"] == eid), "tasks": {"coverage": "complete", "items": []}}))
    stack.enter_context(patch.object(oc_doorbells, "oc_list", return_value=[]))
    stack.enter_context(patch.object(oc_client, "oc_list", return_value=[]))
    stack.enter_context(patch.object(oc_inbox_agent, "watch_report", return_value={}))
    stack.enter_context(patch.object(oc_seat, "live_manager_forks", return_value=[]))
    notes = []
    names, _, numbers = oc_managers._pane_readers(notes)
    convs, ok, conversation_notes = oc_managers.read_conversations(records=claude)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        status = oc_doorbells.main(["--all"], environ={})
assert app_room_hub._default_hub is hub and hub._thread is None
assert hub.snapshot().status == "unavailable"
assert not any(t.name == "app-room-hub" for t in threading.enumerate())
print(json.dumps({"pid": os.getpid(), "names": names, "numbers": numbers, "notes": notes,
                  "conversations": convs, "ok": ok, "conversation_notes": conversation_notes,
                  "doorbells_status": status, "doorbells": out.getvalue(), "hub_started": False}))
"""


def read_cli(rows=ROWS):
    return child(READER, json.dumps(rows))


def test_real_cli_readers_page_name_marks_without_a_hub(private_room):
    marks = MarkStore.open()
    try:
        for n in range(105):
            marks.set_mark(f"session:ses_padding{n:03d}", "name", value=f"Padding name {n}")
        marks.set_mark("session:" + CC, "name", value="Canonical CLI Manager", meta={"manager_session": "407"})
        marks.set_mark("session:" + AGY, "name", value="", meta={"manager_session": "408-a"})
        marks.set_mark("session:ses_cleared", "name", value="A cleared name")
        marks.clear_mark("session:ses_cleared", "name")
        marks.set_mark("program:[ap:CLINAM]", "star")
    finally:
        marks.close()
    result = read_cli()
    assert result["hub_started"] is False and not result["notes"] and not result["conversation_notes"]
    assert len(result["names"]) == 106 and "ses_cleared" not in result["names"]
    assert result["names"][CC[3:]] == "Canonical CLI Manager"
    assert result["numbers"] == {CC[3:]: "407", AGY[4:]: "408-a"}
    assert result["conversations"][CC]["title"] == "Canonical CLI Manager"
    assert result["conversations"][CC]["numbers"] == ["407"]
    assert result["conversations"][AGY]["numbers"] == ["408-a"]
    assert result["doorbells_status"] == 0 and "0 doorbells live" in result["doorbells"]


@pytest.mark.exclusive
def test_app_new_manager_name_write_is_visible_in_a_separate_cli_process(private_room):
    writer = child("""
import app_room_hub
from claude_launch import SessionNames
hub = app_room_hub.AppRoomHub(cards=SimpleNamespace(all=lambda **kwargs: {}))
app_room_hub.set_hub(hub)
try:
    SessionNames().set(sys.argv[2], "New Manager from the App", manager_session="407")
    assert hub.require_ready().status == "ready"
    assert SessionNames().get(sys.argv[2]) == "New Manager from the App"
    print(json.dumps({"pid": os.getpid(), "cursor": hub.snapshot().cursor}))
finally:
    hub.stop()
""", CC[3:])
    result = read_cli()
    assert writer["pid"] != result["pid"] and writer["cursor"] > 0
    assert result["hub_started"] is False and not result["notes"]
    assert result["names"][CC[3:]] == "New Manager from the App"
    assert result["numbers"][CC[3:]] == "407"
    assert result["conversations"][CC]["title"] == "New Manager from the App"
    assert result["conversations"][CC]["numbers"] == ["407"]
    assert result["doorbells_status"] == 0


def test_real_cli_readers_keep_truthful_host_only_degradation(private_room):
    marks = MarkStore.open()
    try:
        marks.set_mark("session:" + CC, "name", value="Do not use an unread name", meta={"manager_session": "999"})
        with marks._store.write("mark") as tx:
            tx.execute("DELETE FROM mark_meta WHERE key='migrated_at'")
    finally:
        marks.close()
    rows = [{**row, "labels": {"manager_session": str(407 + i), "title": "Host display title"}}
            for i, row in enumerate(ROWS)]
    result = read_cli(rows)
    assert result["names"] == result["numbers"] == {}
    assert "mark_migration_pending" in result["notes"][0]
    assert "host labels only" in result["notes"][0]
    assert result["conversations"][CC]["numbers"] == ["407"]
    assert result["conversations"][CC]["title"] == "Host display title"
    assert result["conversations"][AGY]["numbers"] == ["408"]
    assert result["doorbells_status"] == 1
    assert "Room session names UNKNOWN" in result["doorbells"] and "host labels only" in result["doorbells"]
    assert result["hub_started"] is False


def test_later_refused_name_page_discards_partial_names_and_closes(private_room, monkeypatch):
    import oc_doorbells
    import oc_managers
    from engine.room import Room
    opened, calls = [], []
    original_open, original_marks = Room.open, Room.marks

    def open_room(cls, path=None):
        room = original_open(path)
        opened.append(room)
        return room

    def page(room, **kwargs):
        calls.append(kwargs)
        if kwargs["cursor"] is not None:
            return {"ok": False, "error": {"code": "unknown_coverage", "message": "The next page is unavailable"}}
        answer = original_marks(room, **kwargs)
        return {**answer, "items": [{"subject": "session:" + CC, "value": "Partial name",
                 "meta": {"manager_session": "999"}}], "has_more": True, "next_cursor": "later"}

    monkeypatch.setattr(Room, "open", classmethod(open_room))
    monkeypatch.setattr(Room, "marks", page)
    notes = []
    names, _, numbers = oc_managers._pane_readers(notes)
    assert names == numbers == {} and "host labels only" in notes[0]
    assert [c["cursor"] for c in calls] == [None, "later"]
    assert all(c["kind"] == "name" and c["limit"] == 100 for c in calls)
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].store.db.execute("SELECT 1")
    with pytest.raises(ValueError, match="unknown_coverage"):
        oc_doorbells._room_names()
