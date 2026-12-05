"""Program Core's durable record kinds, separate from its rebuildable index.

``meta.records`` is additive and independent of ``meta.index``. Only Program
Core writes these tables, through the Store's existing per-module authorizer.
Reads never create tables or turn unavailable Overlay data into a requirement
for a program to continue.
"""
from __future__ import annotations

from .kinds import load_kinds


SCHEMA_NAME = "meta.records"
SCHEMA = ((
    "CREATE TABLE meta_records("
    "ap TEXT PRIMARY KEY, kind TEXT NOT NULL, list_version INTEGER NOT NULL, "
    "program TEXT, node TEXT, carriers INTEGER, refs TEXT, source TEXT NOT NULL, rule TEXT, "
    "typed_at REAL NOT NULL, typed_by TEXT, created_at REAL, seen_at REAL)",
    "CREATE INDEX meta_records_program ON meta_records(program, kind)",
    "CREATE INDEX meta_records_node ON meta_records(node)",
    "CREATE TABLE meta_retypes(id INTEGER PRIMARY KEY AUTOINCREMENT, ap TEXT NOT NULL, at REAL NOT NULL, "
    "by TEXT NOT NULL, old TEXT, new TEXT NOT NULL, why TEXT)",
),)
COLUMNS = ("ap", "kind", "list_version", "program", "node", "carriers", "refs", "source", "rule",
           "typed_at", "typed_by", "created_at", "seen_at")


def ensure(store) -> None:
    """Apply the independent schema step through the Store's meta writer."""
    store.schema(SCHEMA_NAME, SCHEMA)


def present(store) -> bool:
    return bool(store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta_records'"))


def put(tx, rows) -> int:
    """Insert first judgments only; a concurrently typed row is never replaced.

    The caller owns ``Store.write('meta')``. ``refs`` in input rows is a mapping
    or None, not JSON text. Piece 2 can join these inserts to its existing step
    transaction without opening a second writer.
    """
    import json
    return tx.executemany(f"INSERT OR IGNORE INTO meta_records({','.join(COLUMNS)}) "
                          f"VALUES ({','.join('?' for _ in COLUMNS)})",
                          [tuple(json.dumps(row[c], ensure_ascii=False, sort_keys=True)
                                 if c == "refs" and row.get(c) is not None else row.get(c)
                                 for c in COLUMNS) for row in rows]).rowcount if rows else 0
