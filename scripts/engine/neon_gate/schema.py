"""Kept `neon_gate` module DDL (F3, Design §3.11) in `engine.sqlite3`.

Owns strictly one singleton row table under `Store.write("neon_gate")`:
- `neon_gate`: singleton row (`id = 1`) holding the operator-written Neon start gate
  (`state` in `'open'|'closed'`, ISO-8601 UTC `set_at`, §3.1-attested `set_by`,
  and monotonic CAS `version >= 1`). Zero SQL defaults, zero foreign keys,
  zero triggers, zero secondary indexes, and zero legacy `account`/`reason`/`epoch` columns.
"""
from __future__ import annotations

from ..store import Store

SCHEMA_NAME: str = "neon_gate"

NEON_GATE_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE IF NOT EXISTS neon_gate (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            state TEXT NOT NULL CHECK (state IN ('open', 'closed')),
            set_at TEXT NOT NULL CHECK (length(trim(set_at)) > 0),
            set_by TEXT NOT NULL CHECK (length(trim(set_by)) > 0),
            version INTEGER NOT NULL CHECK (version >= 1)
        )""",
    ),
)


# @beacon[
#   id=engine.neon_gate@ensure,
#   slice_labels=opc-host-store,opc-neon-host,
#   kind=ast,
#   comment=Applies the kept F3 neon_gate module schema (SCHEMA_NAME='neon_gate', NEON_GATE_SCHEMA v1) creating the singleton 5-column neon_gate table (zero SQL defaults, FKs, triggers, or secondary indexes) under Store.write('neon_gate').,
# ]
def ensure(store: Store) -> int:
    """Apply `NEON_GATE_SCHEMA` to `store` under module `'neon_gate'` and return the installed version."""
    return store.schema(SCHEMA_NAME, NEON_GATE_SCHEMA)
