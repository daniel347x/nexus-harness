"""Kept `warm` module DDL (`warm_bases` table) in `engine.sqlite3` (Unit 3 U3-P12, Design §5.8).

Owns strictly the `warm_bases` table under `Store.write("warm")` (`_EXACT_MODULE_TABLES["warm"]`).
Zero SQL defaults, zero foreign keys, zero triggers, and zero baton tables.
"""
from __future__ import annotations

from ..store import Store

SCHEMA_NAME: str = "warm"

WARM_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE IF NOT EXISTS warm_bases (
            session TEXT PRIMARY KEY NOT NULL CHECK (length(trim(session)) > 0),
            max_age REAL CHECK (max_age IS NULL OR max_age > 0),
            until REAL,
            set_by TEXT CHECK (set_by IS NULL OR length(trim(set_by)) > 0),
            released_at REAL,
            released_by TEXT CHECK (released_by IS NULL OR length(trim(released_by)) > 0),
            CHECK ((until IS NULL) = (set_by IS NULL)),
            CHECK (until IS NULL OR max_age IS NOT NULL),
            CHECK ((released_at IS NULL) = (released_by IS NULL)),
            CHECK (until IS NOT NULL OR released_at IS NOT NULL)
        )""",
    ),
)


# @beacon[
#   id=engine-warm@schema,
#   slice_labels=opc-host-store,opc-session-lifecycle,
#   kind=ast,
#   comment=Applies the kept warm module schema (SCHEMA_NAME='warm', WARM_SCHEMA v1) creating warm_bases in engine.sqlite3 under Store.write('warm') with zero SQL defaults and zero baton tables; idempotent and a no-op on a current Store.reader.,
# ]
def ensure(store: Store) -> int:
    """Apply `WARM_SCHEMA` to `store` under module `'warm'` and return the installed version."""
    return store.schema(SCHEMA_NAME, WARM_SCHEMA)
