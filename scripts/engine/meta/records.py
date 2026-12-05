"""Program Core's durable record kinds, separate from its rebuildable index.

``meta.records`` is additive and independent of ``meta.index``. Only Program
Core writes these tables, through the Store's existing per-module authorizer.
Reads never create tables or turn unavailable Overlay data into a requirement
for a program to continue.
"""
from __future__ import annotations

import json
import sqlite3
import time

from anchor_ids import canonical_ap
from ..store import StoreError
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
    return tx.executemany(f"INSERT OR IGNORE INTO meta_records({','.join(COLUMNS)}) "
                          f"VALUES ({','.join('?' for _ in COLUMNS)})",
                          [tuple(json.dumps(row[c], ensure_ascii=False, sort_keys=True)
                                 if c == "refs" and row.get(c) is not None else row.get(c)
                                 for c in COLUMNS) for row in rows]).rowcount if rows else 0


def _row(value) -> dict:
    row = dict(value)
    row["refs"] = json.loads(row["refs"]) if row["refs"] else None
    row["family"] = load_kinds().records.get(row["kind"], {}).get("family", "unknown")
    return row


def _read(store, where="", args=()) -> list[dict]:
    """Unavailable Overlay data supplies no stored answer; never a read write."""
    try:
        if store is None or not present(store):
            return []
        return [_row(row) for row in store.read("SELECT * FROM meta_records" + where + " ORDER BY ap", args)]
    except (StoreError, sqlite3.Error, OSError, ValueError, KeyError):
        return []


# @beacon[
#   id=engine-meta-records@record,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Read one stored kind by canonical AP with its family and provenance; missing or unreadable Overlay data returns no stored answer so the caller retains its own Workflowy reading.,
# ]
def record(store, ap) -> dict | None:
    """The SQL row plus ``family`` and decoded ``refs``, or None; never inferred."""
    ap = canonical_ap(ap)
    rows = _read(store, " WHERE ap=?", (ap,)) if ap else []
    return rows[0] if rows else None


# @beacon[
#   id=engine-meta-records@records,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=List a program's stored record kinds in AP order with an optional kind filter; no program lists all records and an unavailable store lists no stored answers without classifying or writing.,
# ]
def records(store, program=None, kind=None) -> list[dict]:
    """Stored rows only; readers fall back to their own reading when absent."""
    where, args = [], []
    if program is not None:
        program = canonical_ap(program)
        if program is None:
            return []
        where.append("program=?")
        args.append(program)
    if kind is not None:
        where.append("kind=?")
        args.append(kind)
    return _read(store, " WHERE " + " AND ".join(where) if where else "", args)


# @beacon[
#   id=engine-meta-records@unknown,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=List stored unknown records for one program or every program without re-judging them; an unavailable store supplies no stored answers.,
# ]
def unknown(store, program=None) -> list[dict]:
    """The explicit ``unknown`` rows, not a fresh guess about untyped nodes."""
    return records(store, program, "unknown")


# @beacon[
#   id=engine-meta-records@retype,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Intentionally type or retype one AP and append its actor reason and old and new kind in the same meta transaction; preserve placement references and carrier facts with no confirmation step.,
# ]
def retype(store, ap, kind, by, why) -> dict:
    """Update one row and append one history row atomically; an untyped AP has old=None."""
    ap = canonical_ap(ap)
    if ap is None:
        raise ValueError("not an AP handle")
    catalog = load_kinds()
    if kind not in catalog.records:
        raise ValueError(f"not a record kind: {kind}")
    ensure(store)
    now = time.time()
    with store.write("meta") as tx:
        old = tx.execute("SELECT kind FROM meta_records WHERE ap=?", (ap,)).fetchone()
        tx.execute("INSERT INTO meta_records(ap,kind,list_version,source,typed_at,typed_by) VALUES (?,?,?,?,?,?) "
                   "ON CONFLICT(ap) DO UPDATE SET kind=excluded.kind, list_version=excluded.list_version, "
                   "source=excluded.source, rule=NULL, typed_at=excluded.typed_at, typed_by=excluded.typed_by",
                   (ap, kind, catalog.list_version, "retype", now, by))
        tx.execute("INSERT INTO meta_retypes(ap,at,by,old,new,why) VALUES (?,?,?,?,?,?)",
                   (ap, now, by, old["kind"] if old else None, kind, why))
        answer = _row(tx.execute("SELECT * FROM meta_records WHERE ap=?", (ap,)).fetchone())
    return answer
