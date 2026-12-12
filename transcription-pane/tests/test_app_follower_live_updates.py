"""Live-update invariants after retiring the four competing engine followers.

Pagination, event patching and zero idle FDs are covered at their new AppRoomHub
owner in test_app_room_hub. These tests pin the surviving consumer behavior.
"""
from dataclasses import replace
from pathlib import Path
import sqlite3
import sys
import threading

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "transcription-pane")]
from app_room_hub import HubSnapshot, set_hub, thaw
from test_app_room_hub import real_hub


def test_every_mark_list_read_is_ram_only_and_captured_body_is_named(real_hub, monkeypatch):
    from engine.mark import MarkStore
    from engine.store import Store
    from bookmarks import Bookmarks
    from claude_launch import SessionNames
    from item_stars import ItemStars
    from round_reads import RoundReads
    from session_notes import SessionNotes
    from showcase import Showcase
    from view_roots import ViewRoots
    from mark_document import MarkDocument
    from marks import StarsKind
    from oc_pins import SessionPins
    set_hub(real_hub)
    flags = []
    original = MarkStore.list_notes

    def notes(self, *args, **kwargs):
        flags.append(kwargs.get("include_captured", True))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(MarkStore, "list_notes", notes)
    assert real_hub._lap().status == "ready"
    sid = "cc-11111111-2222-4333-8444-555555555555"
    item = f"item:claude:{sid}@msg_1"
    items = ItemStars()
    items.star(item, lambda: ({"kind": "message", "role": "assistant", "time": 1, "excerpt": "hi"},
                             {"schemaVersion": 1, "key": item, "text": "X" * 50000}))
    SessionNames().set(sid[3:], "Manager-Session-801", manager_session="801")
    Showcase().set("program:P00000", True)
    Bookmarks().set("program:P00000", True)
    SessionNotes().save_note(f"session:claude:{sid}", {"text": "note", "base": ""})
    RoundReads().write(f"claude:{sid}", {item: True})
    ViewRoots().apply({"schemaVersion": 1, "op": "visit", "root_kind": "node",
                       "root_ref": "[ap:P00000]", "render_spec": {"node": "[ap:P00000]"}})
    real_hub.stop()
    assert flags and not any(flags)

    def forbidden(*args, **kwargs):
        pytest.fail("a RAM list route opened an engine connection")

    original_reader = Store.reader
    monkeypatch.setattr(Store, "open", forbidden)
    monkeypatch.setattr(Store, "reader", forbidden)
    assert SessionNames().all()[sid[3:]] == "Manager-Session-801"
    assert "program:P00000" in Showcase().all()
    assert "program:P00000" in Bookmarks().all()
    assert SessionNotes().all()[f"session:claude:{sid}"]["note"] == "note"
    assert RoundReads().read(f"claude:{sid}")["reads"][item]["read"] is True
    assert ViewRoots().read()["roots"]
    assert MarkDocument("model-choices", "model-choices").read()["kind"] == "model-choices"
    stars = StarsKind(SessionPins()).read(None, None)
    assert StarsKind(SessionPins()).read(None, stars["revision"])["unchanged"] is True
    assert item in items.page()[1]
    monkeypatch.setattr(Store, "reader", original_reader)
    assert len(items.body(item)["text"]) == 50000


def test_progress_is_ram_only_and_keeps_authored_sections(real_hub, monkeypatch):
    from engine.store import Store
    import pane_program_cards
    set_hub(real_hub)
    assert real_hub._lap().status == "ready"
    shot = replace(real_hub.snapshot(), cards_by_program={
        "P00000": {"progress": {"text": "An authored progress line"}, "reports": {"items": [{"title": "A report"}]}}})
    real_hub._publish(shot)
    monkeypatch.setattr(Store, "reader", lambda *a, **k: pytest.fail("progress opened SQLite"))
    result = pane_program_cards.progress(real_hub.cards, ["P00000"])
    assert result["progress"]["P00000"]["text"] == "An authored progress line"
    assert result["reports"]["P00000"] == [{"title": "A report"}]


def test_idle_queue_uses_ram_and_never_opens_a_writer(real_hub, monkeypatch):
    from engine.store import Store
    from seal_queue import SealQueue
    set_hub(real_hub)
    assert real_hub._lap().status == "ready"
    monkeypatch.setattr(Store, "reader", lambda *a, **k: pytest.fail("idle queue opened a reader"))
    monkeypatch.setattr(Store, "open", lambda *a, **k: pytest.fail("idle queue opened a writer"))
    queue = SealQueue()
    assert queue.recover() is True
    assert queue._next() is None and queue.run_one() is None


def test_separate_store_serialized_connection_remains_usable(tmp_path):
    import pane_room
    path = tmp_path / "usage.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE t (value TEXT)")
        db.execute("INSERT INTO t VALUES ('kept')")
    db = sqlite3.connect(path, factory=pane_room.SerializedConnection, check_same_thread=False)
    done, rows = threading.Event(), []

    def read():
        rows.extend(db.execute("SELECT value FROM t").fetchall())
        done.set()

    try:
        with pane_room.SQLITE_READ_LOCK:
            worker = threading.Thread(target=read)
            worker.start()
            assert not done.wait(0.02)
        assert done.wait(2)
        worker.join(2)
        assert rows == [("kept",)]
    finally:
        db.close()


def test_seat_turn_uses_rich_hub_evidence_without_reader_opens(real_hub, monkeypatch):
    import seat_turn
    from engine.store import Store
    assert real_hub._lap().status == "ready"
    shot = real_hub.snapshot()
    sid = next(sid for sid in shot.sessions_by_id if sid.startswith("ses_"))
    monkeypatch.setattr(Store, "reader", lambda *a, **k: pytest.fail("App seat_turn opened SQLite"))
    card = seat_turn.card(sid, room_evidence=shot)
    assert card["format"] == "card/1"
    assert "not_indexed" not in card.get("unknown", ())
    changes = seat_turn.changes(None, ids=[sid], room_evidence=shot)
    assert changes["cards"][0]["id"] == sid
    assert changes["cursor"]["engine"]["version"] == shot.cursor


def test_claude_since_delta_log_tracks_hub_changes_and_unavailability(real_hub, tmp_path, monkeypatch):
    from test_w4e_opencode_claude_followers import _claude_follower, _scratch_settings
    from app_room_hub import get_hub
    assert real_hub._lap().status == "ready"
    original = real_hub.snapshot()
    sid = "cc-11111111-2222-4333-8444-555555555555"
    row = thaw(next(iter(original.sessions_by_id.values())))
    row.update(id=sid, backend="claude", kind="manager", role="Manager",
               title="A standalone Manager", program=None, socket=None, turn_live=False, phase="done")
    row["assessment"]["work"].update(turn_live=False, phase="done")
    real_hub._publish(replace(original, sessions_by_id={sid: row}, placements={}, cursor=100))
    set_hub(real_hub)
    settings = _scratch_settings(tmp_path, monkeypatch)
    facade, observer = _claude_follower(settings)
    try:
        observer.request_view("all")
        observer.follow()
        assert observer.last_error is None, observer.last_error
        first = facade.sessions(storeRef=facade.store_ref, view="all")
        row.update(turn_live=True, phase="running")
        row["assessment"]["work"].update(turn_live=True, phase="running")
        real_hub._publish(replace(original, sessions_by_id={sid: row}, placements={}, cursor=101))
        observer.follow()
        delta = facade.sessions(storeRef=facade.store_ref, view="all", since=first["version"])
        assert delta["delta"] is True
        assert sid in {item["executionId"] for item in delta["sessions"]}
        assert observer.snapshot.log
        real_hub._publish(HubSnapshot(as_of=1, reasons=("engine unavailable in the fixture",)))
        observer.follow()
        unavailable = facade.sessions(storeRef=facade.store_ref, view="all")
        assert unavailable["observation"]["status"] == "unavailable"
    finally:
        observer.close()
