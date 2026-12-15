"""F2 snapshots schema (Design §3.9.10): single-module etch-only snapshots table and scope index."""
from __future__ import annotations

from ..store import Store

SCHEMA_NAME: str = "snapshots"

SNAPSHOTS_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE IF NOT EXISTS snapshots (
            handle TEXT PRIMARY KEY,
            dock TEXT NOT NULL,
            mode TEXT NOT NULL CHECK (mode IN ('program', 'shelves', 'scoped')),
            scope_key TEXT NOT NULL,
            root_uuid TEXT,
            created_at TEXT NOT NULL,
            created_by TEXT NOT NULL,
            etched_at TEXT
        )""",
        "CREATE INDEX IF NOT EXISTS snapshots_scope_idx ON snapshots(dock, mode, scope_key)",
    ),
)


# @beacon[
#   id=engine.snapshots.schema@ensure,
#   slice_labels=opc-engine-stores,opc-trim,opc-data-map,
#   kind=ast,
#   comment=Applies the single-module F2 etch-only snapshots kept schema (snapshots table, mode CHECK, snapshots_scope_idx) via Store.schema('snapshots', ...) with writer/reader floors at 1 and zero state write pairs.,
# ]
def ensure(store: Store) -> int:
    """Apply the single-module F2 `snapshots` schema and return its version."""
    return store.schema(SCHEMA_NAME, SNAPSHOTS_SCHEMA, min_writer_version=1, min_reader_version=1)
