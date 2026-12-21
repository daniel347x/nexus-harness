"""Part D: real owned request doors serialize SQL operations, never whole native/provider scopes."""
from __future__ import annotations

import importlib
from pathlib import Path
import sqlite3
import sys
import threading
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "scripts", ROOT / "transcription-pane"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import app_room_hub
import pane_room
import server as pane_server
from engine.store import Store, default_path
from engine.state.schema import ensure as ensure_state
from engine.purge.schema import ensure as ensure_purge
from engine.mark.schema import ensure as ensure_marks
import engine.room as room_module

v2server = importlib.import_module("manager-v2.server")
reader = importlib.import_module("manager-v2.reader")


@pytest.fixture
def private_readers(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.setattr(room_module, "_read_opencode_active", lambda: set())
    monkeypatch.setattr(room_module, "_read_opencode_live_state",
                        lambda *_a, **_kw: {"idle_since": None, "tokens": None,
                                           "live_context": None, "last_turn_outcome": None})
    with Store.open(default_path(), create=True) as store:
        ensure_state(store)
        ensure_purge(store)
        ensure_marks(store)
        with store.write("state") as tx:
            for number in range(5000):
                tx.execute("INSERT INTO sessions(id, engine, role, live_state, started_at, last_activity_at, "
                           "holds_seat, covered_seq, close_on_done) "
                           "VALUES (?, 'opencode', 'worker', 'stopped', 1, 1, 0, 0, 0)", (f"worker-{number}",))
            for number in range(6):
                tx.execute("INSERT INTO sessions(id, engine, role, live_state, started_at, last_activity_at, "
                           "holds_seat, covered_seq, close_on_done) "
                           "VALUES (?, 'opencode', 'manager', 'stopped', 1, ?, 0, 0, 0)",
                           (f"ses_pillsboundary0000{number}", number))
    return default_path()


@pytest.mark.parametrize("door", ["v1", "v2"])
def test_owned_hot_doors_use_serialized_operations_and_leave_native_work_unlocked(private_readers, monkeypatch, door):
    """D1 and joined offline route proof; no server.room/server.store injection or elapsed-time criterion."""
    scope = pane_server.request_room if door == "v1" else v2server._request_room
    barrier = threading.Barrier(2)
    guarded, native_gates, factories, errors, projected = [], [], [], [], []
    probe_guard = threading.Lock()
    active, peak = 0, 0
    original_project = room_module.Room._project_session_view

    def projection(self, row, **kwargs):
        projected.append(row["id"])
        return original_project(self, row, **kwargs)

    def native_decoder(_sid):
        native_gates.append(pane_room.SQLITE_READ_LOCK._is_owned())
        return {"messages": []}

    monkeypatch.setattr(room_module.Room, "_project_session_view", projection)
    monkeypatch.setattr(reader.opencode_records, "read_conversation", native_decoder)

    def run():
        nonlocal active, peak
        try:
            with scope(SimpleNamespace(server=SimpleNamespace())) as room:
                factories.append(isinstance(room.store.db, pane_room.SerializedConnection))

                def operation_probe():
                    nonlocal active, peak
                    with probe_guard:
                        active += 1
                        peak = max(peak, active)
                        guarded.append(pane_room.SQLITE_READ_LOCK._is_owned())
                        active -= 1
                    return 1

                room.store.db.create_function("operation_probe", 0, operation_probe)
                barrier.wait(10)
                room.store.db.execute("SELECT operation_probe(), id FROM sessions LIMIT 7").fetchall()
                assert len(reader.managers_payload(room)["managers"]) == 5
                reader.turns_payload(room, "ses_pillsboundary00005")
                reader.rounds_payload(room, scope="conversation", session_id="ses_pillsboundary00005")
                reader.programs_payload(room, view="24h")
                # Exercise the real usage route at its existing inert provider-reader seam.
                def provider_read(_args):
                    native_gates.append(pane_room.SQLITE_READ_LOCK._is_owned())
                    return {"backend": "usage", "accounts": []}
                handler = SimpleNamespace(command="GET", server=SimpleNamespace(usage_reader=provider_read),
                                          _query=lambda _q: {}, _json=lambda code, body: (code, body))
                assert pane_server.Handler._usage_route(handler, "")[0] == 200
        except BaseException as error:
            errors.append(error)
            barrier.abort()

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)
    assert not any(thread.is_alive() for thread in threads)
    assert not errors, errors
    assert factories == [True, True]
    assert guarded and all(guarded) and peak == 1
    assert native_gates and not any(native_gates)
    assert projected and all(not sid.startswith("worker-") for sid in projected)


def test_hub_native_gate_cannot_block_another_manager_read(private_readers, monkeypatch):
    """D2: a witnessed blocked-lock branch releases the old hub path, so red never hangs."""
    entered, release, wrong_order = threading.Event(), threading.Event(), threading.Event()
    original_lock = pane_room.SQLITE_READ_LOCK
    events, errors = [], []

    class ObservedLock:
        def __enter__(self):
            if not original_lock.acquire(blocking=False):
                if threading.current_thread().name == "manager-read":
                    events.append("manager blocked behind native work")
                    wrong_order.set()
                    release.set()
                original_lock.acquire()
            return self

        def __exit__(self, *_args):
            original_lock.release()

    monkeypatch.setattr(pane_room, "SQLITE_READ_LOCK", ObservedLock())

    def native_read():
        if threading.current_thread().name == "native-gate":
            events.append("native entered")
            entered.set()
            assert release.wait(15), "test cleanup failed to release the native gate"
            events.append("native released")
        return set()

    monkeypatch.setattr(room_module, "_read_opencode_active", native_read)

    def run(name):
        try:
            with app_room_hub.open_room(private_readers) as room:
                assert len(reader.managers_payload(room)["managers"]) == 5
                if name == "manager":
                    events.append("manager complete")
        except BaseException as error:
            errors.append(error)

    native = threading.Thread(target=run, args=("native",), name="native-gate")
    manager = threading.Thread(target=run, args=("manager",), name="manager-read")
    native.start()
    try:
        assert entered.wait(10)
        manager.start()
        manager.join(15)
        completed_before_release = not manager.is_alive() and not release.is_set()
    finally:
        release.set()
        native.join(15)
        if manager.ident is not None:
            manager.join(15)
    assert not errors, errors
    assert not native.is_alive() and not manager.is_alive()
    assert not wrong_order.is_set() and completed_before_release, events
    assert events.index("manager complete") < events.index("native released")


def test_default_store_reader_keeps_readonly_behavior(private_readers):
    """Preservation guard: already green before Part D, not a claimed failing-first change."""
    with Store.reader(private_readers) as store:
        assert type(store.db) is sqlite3.Connection
        assert store.db.row_factory is sqlite3.Row
        with pytest.raises(sqlite3.DatabaseError):
            store.db.execute("DELETE FROM sessions")


def test_store_reader_factory_keeps_readonly_behavior(private_readers):
    with Store.reader(private_readers, factory=pane_room.SerializedConnection) as store:
        assert isinstance(store.db, pane_room.SerializedConnection)
        assert store.db.row_factory is sqlite3.Row
        with pytest.raises(sqlite3.DatabaseError):
            store.db.execute("DELETE FROM sessions")
    with Store.open(private_readers, exclusive=True) as store:
        assert store.read("SELECT count(*) FROM sessions")[0][0] == 5006


def test_hot_doors_preserve_borrowed_room_and_store_ownership(private_readers):
    with Store.open(private_readers) as store:
        borrowed = room_module.Room.over(store)
        for scope in (pane_server.request_room, v2server._request_room):
            with scope(SimpleNamespace(server=SimpleNamespace(room=borrowed))) as room:
                assert room is borrowed
            assert store.read("SELECT count(*) FROM sessions")[0][0] == 5006
        with pane_server.request_room(SimpleNamespace(server=SimpleNamespace(store=store))) as room:
            assert room.store is store
        assert store.read("SELECT count(*) FROM sessions")[0][0] == 5006
