"""The locked optimizer declaration table: no scheduling or duplicate session state."""
from __future__ import annotations

from ..store import Store

SCHEMA_NAME: str = "optimizer"

# @beacon[
#   id=engine.optimizer.schema@OPTIMIZER_SCHEMA,
#   slice_labels=opc-optimizer-clock,opc-data-map,
#   kind=ast,
#   comment=One kept optimizer schema step: optimizer_passes has 10 declaration columns, the four locked per-kind CHECK branches and two optimizer-prefixed program/id indexes; zero defaults, foreign keys, triggers or session-start copies.,
# ]
OPTIMIZER_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE IF NOT EXISTS optimizer_passes (
            id INTEGER PRIMARY KEY,
            program TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('done', 'skip', 'skip_clear', 'release')),
            session TEXT,
            hot_list TEXT,
            next_at REAL,
            skip_until REAL,
            why TEXT,
            at REAL NOT NULL,
            by TEXT NOT NULL,
            CHECK (
                (kind = 'done' AND skip_until IS NULL AND (next_at IS NOT NULL OR (why IS NOT NULL AND length(trim(why)) > 0)))
                OR (kind = 'skip' AND next_at IS NULL AND hot_list IS NULL AND session IS NULL AND why IS NOT NULL AND length(trim(why)) > 0)
                OR (kind = 'skip_clear' AND next_at IS NULL AND skip_until IS NULL AND hot_list IS NULL AND session IS NULL)
                OR (kind = 'release' AND next_at IS NULL AND skip_until IS NULL AND hot_list IS NULL AND session IS NOT NULL AND why IS NOT NULL AND length(trim(why)) > 0)
            )
        )""",
        "CREATE INDEX IF NOT EXISTS optimizer_passes_program_id ON optimizer_passes(program, id DESC)",
        "CREATE INDEX IF NOT EXISTS optimizer_passes_program_kind_id ON optimizer_passes(program, kind, id DESC)",
    ),
)


def ensure(store: Store) -> int:
    """Apply the optimizer schema with its module-prefixed indexes and return its version."""
    return store.schema(SCHEMA_NAME, OPTIMIZER_SCHEMA)
