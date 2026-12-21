"""The App's read-only Room adapters: SQLite read serialization and bounded keyset drains.

No follower, cache or publication lives here. Each helper takes the caller's one ``Room`` and
reports what the core answered; a failed page or a repeated cursor raises ``RoomDrainError`` so a
partial list can never pass as complete coverage. Turn bodies come from the engines' own readers,
never from a Room turn copy.
"""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import sys
import threading

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from engine.room import Room
from engine.store import StoreError, default_path

ROOM_READ_ERRORS = (StoreError, sqlite3.Error, OSError)
# One process-wide lock serializing the App's Room reads against CPython's
# _sqlite3.Cursor.fetchall() per-row GIL release/reacquire futex convoy (measured:
# 8 concurrent multi-hundred-row readers = ~40 s wall / ~71 s CPU unlocked vs
# ~0.29 s wall / ~0.30 s CPU serialized).
SQLITE_READ_LOCK = threading.RLock()


class SerializedCursor(sqlite3.Cursor):
    """sqlite3 Cursor whose execute/fetch operations serialize on ``SQLITE_READ_LOCK``."""

    def execute(self, sql, parameters=()):
        with SQLITE_READ_LOCK:
            return super().execute(sql, parameters)

    def executemany(self, sql, seq_of_parameters):
        with SQLITE_READ_LOCK:
            return super().executemany(sql, seq_of_parameters)

    def executescript(self, sql_script):
        with SQLITE_READ_LOCK:
            return super().executescript(sql_script)

    def fetchone(self):
        with SQLITE_READ_LOCK:
            return super().fetchone()

    def fetchmany(self, size=None):
        with SQLITE_READ_LOCK:
            return super().fetchmany() if size is None else super().fetchmany(size)

    def fetchall(self):
        with SQLITE_READ_LOCK:
            return super().fetchall()

    def __next__(self):
        with SQLITE_READ_LOCK:
            return super().__next__()


class SerializedConnection(sqlite3.Connection):
    """sqlite3 Connection whose cursors serialize execute/fetch on ``SQLITE_READ_LOCK``."""

    def cursor(self, factory=SerializedCursor):
        return super().cursor(factory)

    def execute(self, sql, parameters=()):
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql, seq_of_parameters):
        return self.cursor().executemany(sql, seq_of_parameters)


class RoomDrainError(RuntimeError):
    """A paged Room listing failed or repeated a cursor; no partial result may pass as coverage."""

    code = 'room_drain_failed'

    def __init__(self, method: str, answer: object):
        self.method = method
        self.answer = answer
        error = answer.get('error') if isinstance(answer, dict) else None
        self.error = error if isinstance(error, dict) else None
        self.error_code = self.error.get('code') if self.error else None
        super().__init__(f"Room {method} could not answer: {error or 'invalid listing envelope'}")


def store_identity(path: str | os.PathLike | None = None) -> tuple[str, int, int] | None:
    """Identify the resolved store file without opening or creating it."""
    try:
        resolved = (Path(path) if path is not None else default_path()).expanduser().resolve()
        st = resolved.stat()
        return str(resolved), st.st_dev, st.st_ino
    except OSError:
        return None


def drain_ok(ans: object) -> bool:
    """Distinguish a clean list, including an empty one, from unavailable coverage."""
    return isinstance(ans, dict) and bool(ans.get("ok")) and isinstance(ans.get("items"), list)


def _listing(method: str, ans: object) -> dict:
    """Accept one listing envelope or raise its core error by name."""
    if not drain_ok(ans):
        raise RoomDrainError(method, ans)
    return ans


# @beacon[
#   id=opc-room-api@pane_room.drain_programs,
#   slice_labels=opc-room-api,opc-programs,
#   kind=ast,
#   comment=Read every program page from Room's keyset cursor; any failed page or a repeated cursor raises RoomDrainError with the core's error code, so a caller never mistakes a partial loop for complete coverage.,
# ]
def drain_programs(room: Room, *, page_size: int = 200, **kwargs) -> tuple[list[dict], dict]:
    """Read every indexed program page by keyset cursor, failing loudly on any incomplete page."""
    items, cursor, seen_cursors = [], None, set()
    while True:
        ans = _listing("programs", room.programs(limit=page_size, cursor=cursor, **kwargs))
        items.extend(ans.get("items") or ())
        if not ans.get("has_more"):
            return items, ans
        next_cursor = ans.get("next_cursor")
        if not next_cursor or next_cursor == cursor or next_cursor in seen_cursors:
            raise RoomDrainError("programs", ans)
        seen_cursors.add(next_cursor)
        cursor = next_cursor


def drain_socket(room: Room, handle: str, **kwargs) -> tuple[list[dict], dict]:
    """Every running session Room attributes to one socket, from one bounded read."""
    ans = _listing("running_sessions", room.running_sessions(socket=handle, **kwargs))
    return list(ans["items"]), ans


def drain_marks(room: Room, kind: str, *, page_size: int = 500, **kwargs) -> tuple[list[dict], dict]:
    """Every active mark row of one kind by keyset cursor, failing loudly on any incomplete page."""
    items, cursor, seen_cursors = [], None, set()
    while True:
        ans = _listing("marks", room.marks(kind=kind, limit=page_size, cursor=cursor, **kwargs))
        items.extend(ans.get("items") or ())
        if not ans.get("has_more"):
            return items, ans
        next_cursor = ans.get("next_cursor")
        if not next_cursor or next_cursor == cursor or next_cursor in seen_cursors:
            raise RoomDrainError("marks", ans)
        seen_cursors.add(next_cursor)
        cursor = next_cursor


def drain_program_sessions(room: Room, handle: str, **kwargs) -> tuple[dict | None, list[dict], dict]:
    """One program's recorded row and every running session Room attributes to it, each read by name."""
    answer = room.program(handle)
    if not isinstance(answer, dict):
        raise RoomDrainError("program", answer)
    if answer.get("ok"):
        program_data = answer.get("data")
    elif (answer.get("error") or {}).get("code") == "not_found":
        program_data = None
    else:
        raise RoomDrainError("program", answer)
    ans = _listing("running_sessions", room.running_sessions(program=handle, **kwargs))
    return program_data, list(ans["items"]), ans
