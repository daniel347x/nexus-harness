"""Shared typed SQLite error-code predicates (Python 3.11+ sqlite_errorcode)."""
from __future__ import annotations

import sqlite3

LOCKED_CODES = frozenset({sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED})
NOTADB_CODE = sqlite3.SQLITE_NOTADB


def sqlite_primary_code(error: BaseException | None) -> int | None:
    """Return SQLite's primary result code (low 8 bits) for a sqlite3.Error, else None."""
    if not isinstance(error, sqlite3.Error):
        return None
    code = getattr(error, "sqlite_errorcode", None)
    return (code & 0xFF) if isinstance(code, int) else None


def is_sqlite_locked(error: BaseException | None) -> bool:
    """True when SQLite reported SQLITE_BUSY or SQLITE_LOCKED (including extended codes)."""
    return sqlite_primary_code(error) in LOCKED_CODES


def is_sqlite_notadb(error: BaseException | None) -> bool:
    """True when SQLite reported SQLITE_NOTADB (file is not a database)."""
    return sqlite_primary_code(error) == NOTADB_CODE
