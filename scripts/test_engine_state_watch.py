"""Unit 2 checkpoint 2c-hooks tests for simplified CH-F3-1 state.wake doorbell and Room.open_state_watch().

Private temporary SQLite stores under pytest tmp_path only; zero R36C-1 cursor/reopen machinery.
"""
from __future__ import annotations

import errno
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

import pytest

from engine.room import Room, RoomWatchError
from engine.state import schema as state_schema
from engine.store import StateWakeSignalError, Store


def test_state_wake_attrib_wakes_watcher(tmp_path: Path) -> None:
    """Outermost Store.write('state') touches 0-byte state.wake post-COMMIT and wakes Room.open_state_watch()."""
    # In-memory stores cannot be kernel-watched and fail closed with RoomWatchError.
    mem = Store.memory()
    try:
        state_schema.ensure(mem)
        with pytest.raises(RoomWatchError):
            Room(mem).open_state_watch()
    finally:
        mem.close()

    store_dir = tmp_path / "store_attrib"
    db_path = store_dir / "engine.sqlite3"
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        room = Room(store)
        with room.open_state_watch() as watch:
            wake_path = store_dir / "state.wake"
            assert watch.fileno() >= 0
            assert wake_path.is_file() and wake_path.stat().st_size == 0
            assert watch.wait(timeout=0.05) is False

            # Non-state module write does not touch state.wake while open.
            with store.write("warm") as tx:
                tx.execute(
                    "CREATE TABLE IF NOT EXISTS warm_bases("
                    "id TEXT PRIMARY KEY)"
                )
            assert watch.wait(timeout=0.05) is False

            # Background state write commits and touches state.wake (IN_ATTRIB), waking the blocked waiter.
            def _commit_state() -> None:
                time.sleep(0.05)
                with store.write("state") as tx:
                    tx.execute("INSERT INTO programs(id, lifecycle) VALUES ('[ap:WK0001]', 'open')")

            t = threading.Thread(target=_commit_state, daemon=True)
            t.start()
            woke = watch.wait(timeout=2.0)
            t.join(timeout=2.0)
            assert woke is True

            res = room.program("[ap:WK0001]")
            assert res["ok"] is True
            assert res["data"]["id"] == "[ap:WK0001]"
            assert wake_path.stat().st_size == 0


def test_sigkill_after_wal_commit_wakes_on_in_close_write(tmp_path: Path) -> None:
    """A writer killed with SIGKILL after SQLite WAL COMMIT (before touching state.wake) wakes on IN_CLOSE_WRITE."""
    store_dir = tmp_path / "store_kill"
    db_path = store_dir / "engine.sqlite3"
    scripts_dir = str(Path(__file__).resolve().parent)

    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        room = Room(store)

        child_code = (
            "import os, signal, sys\n"
            f"sys.path.insert(0, {scripts_dir!r})\n"
            "from engine.store import Store\n"
            "real_open = os.open\n"
            "def _kill_on_wake(path, *args, **kwargs):\n"
            "    if str(path).endswith('state.wake'):\n"
            "        os.kill(os.getpid(), signal.SIGKILL)\n"
            "    return real_open(path, *args, **kwargs)\n"
            "os.open = _kill_on_wake\n"
            f"s = Store.open({str(db_path)!r})\n"
            "with s.write('state') as tx:\n"
            "    tx.execute(\"INSERT INTO programs(id, lifecycle) VALUES ('[ap:WK0002]', 'open')\")\n"
        )

        with room.open_state_watch() as watch:
            watch.drain()
            proc = subprocess.Popen([sys.executable, "-c", child_code])
            try:
                woke = watch.wait(timeout=5.0)
                rc = proc.wait(timeout=5.0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2.0)

            assert rc == -signal.SIGKILL
            assert woke is True
            res = room.program("[ap:WK0002]")
            assert res["ok"] is True
            assert res["data"]["id"] == "[ap:WK0002]"


def test_state_wake_oserror_keeps_committed_row_and_raises_state_wake_signal_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Post-COMMIT state.wake OSError leaves committed SQLite row intact and raises loud StateWakeSignalError."""
    store_dir = tmp_path / "store_err"
    db_path = store_dir / "engine.sqlite3"
    real_open = os.open

    def _fail_wake_open(path: object, *args: object, **kwargs: object) -> int:
        if os.fspath(path).endswith("state.wake"):
            raise OSError(errno.EACCES, "simulated wake failure")
        return real_open(path, *args, **kwargs)

    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        room = Room(store)
        # Simplified CH-F3-1 per pass 29: zero R36C-1 cursor tracking or forced close/reopen state.
        assert not hasattr(store, "_active_cursors")
        assert not hasattr(store, "_needs_reopen")
        assert not hasattr(store, "_ensure_open")

        monkeypatch.setattr(os, "open", _fail_wake_open)
        with pytest.raises(StateWakeSignalError) as exc:
            with store.write("state") as tx:
                tx.execute("INSERT INTO programs(id, lifecycle) VALUES ('[ap:WK0003]', 'open')")
        assert isinstance(exc.value.__cause__, OSError)
        assert exc.value.__cause__.errno == errno.EACCES

        # Committed row stands and the connection remains open and readable.
        res = room.program("[ap:WK0003]")
        assert res["ok"] is True
        assert res["data"]["id"] == "[ap:WK0003]"


def test_store_dir_delete_or_move_closes_fd_and_raises_room_watch_error(tmp_path: Path) -> None:
    """Renaming or removing the watched store directory closes the inotify fd and raises RoomWatchError."""
    # Case 1: directory moved (IN_MOVE_SELF)
    move_dir = tmp_path / "dir_move"
    moved_dir = tmp_path / "dir_moved"
    with Store.open(move_dir / "engine.sqlite3", create=True) as store:
        state_schema.ensure(store)
        watch = Room(store).open_state_watch()
        try:
            assert watch.fileno() >= 0
            move_dir.rename(moved_dir)
            with pytest.raises(RoomWatchError):
                watch.wait(timeout=2.0)
            with pytest.raises(RoomWatchError):
                watch.fileno()
        finally:
            watch.close()

    # Case 2: directory deleted (IN_DELETE_SELF / IN_IGNORED)
    del_dir = tmp_path / "dir_del"
    store_del = Store.open(del_dir / "engine.sqlite3", create=True)
    state_schema.ensure(store_del)
    watch_del = Room(store_del).open_state_watch()
    store_del.close()
    try:
        for child in list(del_dir.iterdir()):
            child.unlink()
        del_dir.rmdir()
        with pytest.raises(RoomWatchError):
            watch_del.wait(timeout=2.0)
        with pytest.raises(RoomWatchError):
            watch_del.fileno()
    finally:
        watch_del.close()
