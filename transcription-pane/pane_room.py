"""Shared read-only Room access and complete paged reads for Manager App readers."""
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
# One process-wide lock serializing Manager App SQLite reads against CPython's
# _sqlite3.Cursor.fetchall() per-row GIL release/reacquire futex convoy (measured:
# 8 concurrent multi-hundred-row readers = ~40 s wall / ~71 s CPU unlocked vs
# ~0.29 s wall / ~0.30 s CPU serialized).
SQLITE_READ_LOCK = threading.RLock()


class _SerializedProxy:
    """Delegate attribute access to ``target`` while serializing callable calls under ``SQLITE_READ_LOCK``.

    Dynamic lookup preserves class-level monkeypatches (such as ``Room.session`` in tests) and passes
    non-callable attributes (such as ``room.store``) through directly."""

    __slots__ = ('_target',)

    def __init__(self, target):
        object.__setattr__(self, '_target', target)

    def __getattr__(self, name: str):
        target = object.__getattribute__(self, '_target')
        attr = getattr(target, name)
        if not callable(attr):
            return attr

        def _locked(*args, **kwargs):
            with SQLITE_READ_LOCK:
                return getattr(target, name)(*args, **kwargs)

        return _locked

    def __repr__(self) -> str:
        return repr(object.__getattribute__(self, '_target'))


def serialize_sqlite(target):
    """Wrap a SQLite-backed reader object so its method calls serialize on ``SQLITE_READ_LOCK``."""
    return target if isinstance(target, _SerializedProxy) else _SerializedProxy(target)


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


# A drain asks for its inventory in large pages: Room.sessions projects every row of a page in one batched read, so
# a few large pages cost far less than dozens of small ones (the same 2,000 pane_program_cards._DRAIN_PAGE walks with).
# Measured on the live store (2026-12-10, 5,139 OpenCode sessions): page 200 · 865 ms and 63 MB peak, page 2,000 ·
# 742 ms and 98 MB, page 20,000 · 763 ms and 168 MB — 2,000 is the fast one without the memory a single whole-index
# page costs. A store larger than this still pages cleanly on has_more/next_cursor.
DRAIN_PAGE = 2000


def store_identity(path: str | os.PathLike | None = None) -> tuple[str, int, int] | None:
    """Identify the resolved store file without opening or creating it."""
    try:
        resolved = (Path(path) if path is not None else default_path()).expanduser().resolve()
        st = resolved.stat()
        return str(resolved), st.st_dev, st.st_ino
    except OSError:
        return None


# @beacon[
#   id=opc-pane@open_room,
#   slice_labels=opc-pane,opc-programs,opc-host-callers,opc-room-api,
#   kind=ast,
#   comment=Read-only Room opener and paged drain helpers for Manager App readers; returns None on missing or unreadable engine store with zero direct SQLite connections and wraps returned Room objects so concurrent App threads serialize SQLite reads on SQLITE_READ_LOCK without triggering CPython's per-row fetchall GIL futex convoy.,
# ]
def open_room(db_path: str | os.PathLike | None = None) -> Room | None:
    """Open only an existing readable Room, without schema admission or writes."""
    try:
        with SQLITE_READ_LOCK:
            room = Room.open() if db_path is None else Room.open(db_path)
        return serialize_sqlite(room)
    except ROOM_READ_ERRORS:
        return None


def close_room(room: Room | None) -> None:
    """Release a cached Room's reader, including after a failed read."""
    if room is not None:
        target = getattr(room, '_target', room)
        try:
            with SQLITE_READ_LOCK:
                target.store.close()
        except Exception:
            pass


# @beacon[
#   id=opc-pane@keeper,
#   slice_labels=opc-pane,opc-room-api,opc-programs,
#   kind=ast,
#   comment=Room's O(1) keeper-heartbeat freshness ({present, last_at, age_s, state, stale, why} from engine_heartbeat WHERE id=1, never a session or a program scan) for a follower reusing a cached listing: a dead or never-run keeper can never ride a cached snapshot as current. The caller's clock wins; None when Room cannot answer, so the caller fails closed.,
# ]
def keeper(room, *, now: float | None = None) -> dict | None:
    """The keeper heartbeat's freshness, at ``now`` when given, or None when Room cannot answer it."""
    if room is None:
        return None
    try:
        answer = room.keeper(now=now)
    except ROOM_READ_ERRORS:
        return None
    data = answer.get('data') if isinstance(answer, dict) and answer.get('ok') else None
    return data if isinstance(data, dict) else None


def drain_ok(ans: object) -> bool:
    """Distinguish a clean list, including an empty one, from unavailable coverage."""
    return isinstance(ans, dict) and bool(ans.get("ok")) and isinstance(ans.get("items"), list)


def drain_sessions(room: Room, *, page_size: int = DRAIN_PAGE, **kwargs) -> tuple[list[dict], dict | None]:
    """Read every indexed session page, discarding partial results on failure (one large page by default)."""
    items, cursor = [], None
    while True:
        ans = room.sessions(limit=page_size, cursor=cursor, **kwargs)
        if not drain_ok(ans):
            return [], ans
        items.extend(ans["items"])
        if not ans.get("has_more") or not ans.get("next_cursor"):
            return items, ans
        cursor = ans["next_cursor"]


# @beacon[
#   id=opc-room-api@pane_room.drain_programs,
#   slice_labels=opc-room-api,opc-programs,
#   kind=ast,
#   comment=Read every program page from Room, discarding partial results on any failed page or a repeated cursor so a caller never mistakes a loop for complete coverage.,
# ]
def drain_programs(room: Room, *, page_size: int = 200, **kwargs) -> tuple[list[dict], dict | None]:
    """Read every indexed program page, discarding partial results on failure or a repeated cursor."""
    items, cursor, seen_cursors = [], None, set()
    while True:
        ans = room.programs(limit=page_size, cursor=cursor, **kwargs)
        if not drain_ok(ans):
            return [], ans
        items.extend(ans.get("items") or ())
        if not ans.get("has_more") or not ans.get("next_cursor"):
            return items, ans
        next_cursor = ans["next_cursor"]
        if next_cursor == cursor or next_cursor in seen_cursors:
            return [], ans
        seen_cursors.add(next_cursor)
        cursor = next_cursor


def drain_socket(room: Room, handle: str, *, page_size: int = 200, **kwargs) -> tuple[list[dict], dict | None]:
    """Read every socket member page, discarding partial results on failure."""
    items, cursor = [], None
    while True:
        ans = room.socket(handle, limit=page_size, cursor=cursor, **kwargs)
        if not drain_ok(ans):
            return [], ans
        items.extend(ans["items"])
        if not ans.get("has_more") or not ans.get("next_cursor"):
            return items, ans
        cursor = ans["next_cursor"]


def drain_program_sessions(room: Room, handle: str, *, page_size: int = 200,
                           **kwargs) -> tuple[dict | None, list[dict], dict | None]:
    """Read all members and retain the latest non-None program data across pages."""
    program_data, items, cursor = None, [], None
    kwargs.pop("sessions", None)
    while True:
        ans = room.program(handle, sessions=True, limit=page_size, cursor=cursor, **kwargs)
        if not drain_ok(ans):
            return ans.get("data") if isinstance(ans, dict) else None, [], ans
        if ans.get("data") is not None:
            program_data = ans["data"]
        items.extend(ans["items"])
        if not ans.get("has_more") or not ans.get("next_cursor"):
            return program_data, items, ans
        cursor = ans["next_cursor"]


def drain_tenures(room: Room, scope: str, *, page_size: int = 200, **kwargs) -> tuple[list[dict], dict | None]:
    """Read every tenure page, discarding partial results on failure."""
    items, cursor = [], None
    while True:
        ans = room.tenures(scope, limit=page_size, cursor=cursor, **kwargs)
        if not drain_ok(ans):
            return [], ans
        items.extend(ans["items"])
        if not ans.get("has_more") or not ans.get("next_cursor"):
            return items, ans
        cursor = ans["next_cursor"]


def drain_turns(room: Room, sid: str, *, page_size: int = 200, **kwargs) -> tuple[list[dict], dict | None]:
    """Read the complete turn copy in chronological order across newest-first pages."""
    pages, cursor = [], None
    while True:
        ans = room.turns(sid, last=page_size, limit=page_size, cursor=cursor, **kwargs)
        if not drain_ok(ans):
            return [], ans
        pages.append(list(ans["items"]))
        if not ans.get("has_more") or not ans.get("next_cursor"):
            return [item for page in reversed(pages) for item in page], ans
        cursor = ans["next_cursor"]
