"""The role clock's table (spec [ap:D0GOY0] §13.1, §17): a duty's due time is a field of the role, never of a session.

Table ``seats_duties`` (schema ``seats.duties``): role · duty · due_at · last_done_at · last_woken_at · woken_session ·
state · detail, one row per (role, duty). ``detail`` is a small JSON note beside the row (the batch window's reason, a
wake's text), so a reading never reconstructs a due time from anything else (the stale "batch due 05:31" of
[ap:X6YKXD] came from such a reconstruction).

S-A keeps two rows here: the inbox's ``batch`` window (opened when the first item is held into an empty batch; the
batch duty sends at ``due_at``) and a holder's reported ``done`` (``record_done``: the allocator's wake, its ``--next``).
S-B adds the keeper's step that wakes the current holder of every due duty.
"""
from __future__ import annotations

import json
import time

from ..store import Store

SCHEMA_NAME = "seats.duties"
SCHEMA = (
    ("CREATE TABLE seats_duties(role TEXT NOT NULL, duty TEXT NOT NULL, due_at REAL, last_done_at REAL, "
     "last_woken_at REAL, woken_session TEXT, state TEXT, detail TEXT, PRIMARY KEY(role, duty))",
     "CREATE INDEX seats_duties_due ON seats_duties(due_at) WHERE due_at IS NOT NULL"),
)
FIELDS = ("due_at", "last_done_at", "last_woken_at", "woken_session", "state", "detail")


def ensure(store: Store) -> None:
    store.schema(SCHEMA_NAME, SCHEMA)


def duty(store: Store, role: str, name: str) -> dict | None:
    """The (role, duty) row as a dict (``detail`` decoded), or None when it was never set."""
    ensure(store)
    rows = store.read("SELECT * FROM seats_duties WHERE role=? AND duty=?", (role, name))
    return _row(rows[0]) if rows else None


def write(tx, role: str, name: str, **fields) -> None:
    """Set some of a duty's fields inside an open ``seats`` write (``detail`` is a dict or None)."""
    unknown = sorted(set(fields) - set(FIELDS))
    if unknown:
        raise ValueError(f"seats_duties has no {', '.join(unknown)}")
    if "detail" in fields and fields["detail"] is not None:
        fields["detail"] = json.dumps(fields["detail"], ensure_ascii=False, sort_keys=True)
    tx.execute("INSERT INTO seats_duties(role, duty) VALUES (?,?) ON CONFLICT(role, duty) DO NOTHING", (role, name))
    if fields:
        sets = ", ".join(f"{k}=?" for k in fields)
        tx.execute(f"UPDATE seats_duties SET {sets} WHERE role=? AND duty=?", (*fields.values(), role, name))


def record_done(store: Store, role: str, name: str, *, next_at: float | None, now: float | None = None) -> dict:
    """A holder's report that the duty's work is complete, and when it is next due. → the row."""
    ensure(store)
    at = time.time() if now is None else now
    with store.write("seats") as tx:
        write(tx, role, name, last_done_at=at, due_at=next_at, state="done")
    return duty(store, role, name)


def _row(row) -> dict:
    out = {k: row[k] for k in row.keys()}
    out["detail"] = json.loads(out["detail"]) if out.get("detail") else None
    return out
