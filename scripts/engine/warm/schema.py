"""Kept `warm` module DDL (`warm_bases` table + active-horizon partial index) in `engine.sqlite3` (Unit 3, Design §5.8 rev 38d).

Owns strictly the `warm_bases` table and its additive partial index under `Store.write("warm")`
(`_EXACT_MODULE_TABLES["warm"]`). Zero SQL defaults, zero foreign keys, zero triggers, and zero baton tables.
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
    (
        """CREATE INDEX IF NOT EXISTS idx_warm_bases_active_until
            ON warm_bases(until, session) WHERE released_at IS NULL""",
    ),
)


# @beacon[
#   id=engine-warm@schema,
#   slice_labels=opc-host-store,opc-session-lifecycle,
#   kind=ast,
#   comment=Applies the kept warm module schema (SCHEMA_NAME='warm', WARM_SCHEMA v2, F7 [ap:1GR8BN] rev 38d) under Store.write('warm'): step 1 creates warm_bases (primary key session, nullable max_age/until/set_by/released_at/released_by with four coupled CHECK constraints permitting a release-only row; zero SQL defaults, foreign keys, or triggers); step 2 adds partial index idx_warm_bases_active_until ON warm_bases(until, session) WHERE released_at IS NULL; idempotent and a no-op on a current Store.reader.,
# ]
def ensure(store: Store) -> int:
    """Apply `WARM_SCHEMA` to `store` under module `'warm'` and return the installed version."""
    return store.schema(SCHEMA_NAME, WARM_SCHEMA)
