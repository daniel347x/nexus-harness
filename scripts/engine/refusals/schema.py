"""Locked DDL for Store module ``refusals`` (F4 O27 #9, §3.14.6, Conductor -041 index prefix)."""
from __future__ import annotations

from ..store import Store

SCHEMA_NAME: str = "refusals"

# @beacon[
#   id=engine.refusals.schema@REFUSALS_SCHEMA,
#   slice_labels=opc-data-map,opc-stores,
#   kind=ast,
#   comment=One kept refusals schema step: 13-column refusals_events table with INTEGER PRIMARY KEY AUTOINCREMENT (never reusing ids after 30-day retention deletes) and module-prefixed index refusals_events_at_id(at, id); zero defaults, foreign keys, or triggers.,
# ]
REFUSALS_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE IF NOT EXISTS refusals_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at REAL NOT NULL,
            act TEXT NOT NULL,
            code TEXT NOT NULL,
            engine TEXT CHECK (engine IS NULL OR engine IN ('claude', 'opencode', 'antigravity')),
            provider TEXT,
            pool TEXT,
            login TEXT,
            model TEXT,
            program TEXT,
            session TEXT,
            caller TEXT,
            detail TEXT
        )""",
        "CREATE INDEX IF NOT EXISTS refusals_events_at_id ON refusals_events(at, id)",
    ),
)


def ensure(store: Store) -> int:
    """Apply the refusals schema with its module-prefixed index and return its version."""
    return store.schema(SCHEMA_NAME, REFUSALS_SCHEMA)
