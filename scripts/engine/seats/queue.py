"""The role's queue (spec [ap:D0GOY0] §12.1, §13.3, §19.1): its items, batches, counters, findings and batch window,
kept in the store under the ROLE, never under a session. A message that arrives while the role changes hands is in
the role's queue either way, so nothing addressed to a role is lost to a handover; the 📥N and B-number counters are
the role's and run on across every handover.

Tables (module ``seats``, schema ``seats.queue``):
- ``seats_items(role, n, state, at, body)``: one item per (role, n); ``body`` is the item as JSON (sender, program,
  reply address, summary …), ``state`` and ``at`` mirror it for the indexed reads.
- ``seats_batches(role, id, state, at, body)``: one batch per (role, B0141 …).
- ``seats_counters(role, name, value)``: ``item`` (the next 📥N) and ``batch`` (the next B-number).
- ``seats_findings(role, key, body)``: the hourly check-in's once-per-key memory.
- ``seats_batch_replies(batch_id, item_id, reply_state, message_id, answer_kind, settled_at)``: the Manager's batch
  replies, settled when enqueued (``answered_enqueued``, ``noted``, ``held``, ``unanswered``) and flipped to
  ``delivery_returned`` by the Mail return mirror; never the delivery's own state.
- The batch window is the role's batch duty row in ``seats_duties`` (clock.py): its stored ``due_at``.

What a caller learns: one document per role, the shape the inbox's verbs have always used:
``{"items": {"N": item}, "batches": {"B0141": batch}, "next_item", "next_batch", "findings": {key: …}, "window":
None | {"due_at", "opened_at", "every", "why"}}``.
- ``read(store, role)`` → the document (a snapshot).
- ``with edit(store, role) as doc:`` one store transaction over it; on exit only what changed is written, so two
  processes editing one role queue serialise (BEGIN IMMEDIATE) and never lose each other's items.
- ``admit(store, role, fields)`` → n: the next item number and the item, in one transaction.
- ``open_items``, ``waiting``, ``due``, ``undisposed``: the readings every caller shares (no second copy anywhere).
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
import json
import sys
import time
from typing import Iterator

from ..store import Store
from . import clock

SCHEMA_NAME = "seats.queue"
SCHEMA = (
    ("CREATE TABLE seats_items(role TEXT NOT NULL, n INTEGER NOT NULL, state TEXT NOT NULL, at REAL NOT NULL, "
     "body TEXT NOT NULL, PRIMARY KEY(role, n))",
     "CREATE INDEX seats_items_state ON seats_items(role, state, at)",
     "CREATE TABLE seats_batches(role TEXT NOT NULL, id TEXT NOT NULL, state TEXT NOT NULL, at REAL NOT NULL, "
     "body TEXT NOT NULL, PRIMARY KEY(role, id))",
     "CREATE INDEX seats_batches_state ON seats_batches(role, state)",
     "CREATE TABLE seats_counters(role TEXT NOT NULL, name TEXT NOT NULL, value INTEGER NOT NULL, "
     "PRIMARY KEY(role, name))",
     "CREATE TABLE seats_findings(role TEXT NOT NULL, key TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(role, key))"),
    # P3 E2.2: an open cause keeps its one queue number, including while the seat's disposition stands.
    ("CREATE TABLE seats_item_keys(role TEXT NOT NULL, key TEXT NOT NULL, n INTEGER NOT NULL, PRIMARY KEY(role, key))",),
    # W2-B P5 (spec [ap:LUX62J] §3 P5): the Manager's batch replies, separate from their Mail delivery. One row per
    # (batch, item): the reply is settled when it is enqueued (answered_enqueued), and the Mail return mirror flips
    # the same row to delivery_returned without ever re-asking the Manager.
    (
        "CREATE TABLE IF NOT EXISTS seats_batch_replies("
        "batch_id TEXT NOT NULL, "
        "item_id INTEGER NOT NULL, "
        "reply_state TEXT NOT NULL CHECK(reply_state IN "
        "('answered_enqueued','noted','held','unanswered','delivery_returned')), "
        "message_id INTEGER NULL REFERENCES msg_messages(id), "
        "answer_kind TEXT NULL CHECK(answer_kind IS NULL OR answer_kind IN ('writes','rules','dan')), "
        "settled_at REAL NOT NULL, "
        "PRIMARY KEY(batch_id, item_id))",
        "CREATE INDEX IF NOT EXISTS seats_batch_replies_message "
        "ON seats_batch_replies(message_id) WHERE message_id IS NOT NULL",
    ),
)
OPEN = ("new", "held", "urgent")   # an item still owed something: a disposition, or an answer from the primary
OUT = ("composed", "sent", "replied")   # a batch out with the primary: its items ride no other batch until it settles
KEEP = ("sending", "claimed", "delivering")   # outside OPEN, never settled yet: an admission or a fork doorbell's claim
RETAIN_UNTIL_CLEARED = ("stalled_unanswered",)   # outside OPEN, still owed a human's look: pruned only once cleared
WINDOW = "batch"                   # the duty whose due time is the batch window (the role's `batch` duty)
_TABLES = (("items", "seats_items", "n"), ("batches", "seats_batches", "id"), ("findings", "seats_findings", "key"))
_COUNTERS = {"next_item": "item", "next_batch": "batch"}


def ensure(store: Store) -> None:
    clock.ensure(store)
    store.schema(SCHEMA_NAME, SCHEMA)


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _load(rows_of, role: str) -> dict:
    doc: dict = {"items": {}, "batches": {}, "findings": {}, "next_item": 1, "next_batch": 1, "window": None}
    for name, table, key in _TABLES:
        for row in rows_of(f"SELECT {key} AS k, body FROM {table} WHERE role=?", (role,)):
            doc[name][str(row["k"])] = json.loads(row["body"])
    for row in rows_of("SELECT name, value FROM seats_counters WHERE role=?", (role,)):
        doc[f"next_{row['name']}"] = int(row["value"])
    for row in rows_of("SELECT due_at, detail FROM seats_duties WHERE role=? AND duty=?", (role, WINDOW)):
        if row["due_at"] is not None:
            detail = json.loads(row["detail"]) if row["detail"] else {}
            doc["window"] = {**detail, "due_at": row["due_at"]}
    return doc


def read(store: Store, role: str) -> dict:
    """The role's queue document, as it is now."""
    ensure(store)
    return _load(store.read, role)


@contextmanager
def edit(store: Store, role: str) -> Iterator[dict]:
    """One transaction over the role's queue document; what changed is written when the block ends cleanly."""
    ensure(store)
    with store.write("seats") as tx:
        doc = _load(lambda sql, args: tx.execute(sql, args).fetchall(), role)
        before = copy.deepcopy(doc)
        yield doc
        _save(tx, role, before, doc)


def _save(tx, role: str, before: dict, after: dict) -> None:
    for name, table, key in _TABLES:
        old, new = before.get(name) or {}, after.get(name) or {}
        for k in old.keys() - new.keys():
            tx.execute(f"DELETE FROM {table} WHERE role=? AND {key}=?", (role, int(k) if key == "n" else k))
        for k, value in new.items():
            if k in old and _dump(old[k]) == _dump(value):
                continue
            body = _dump(value)
            if name == "items":
                tx.execute("INSERT INTO seats_items(role, n, state, at, body) VALUES (?,?,?,?,?) ON CONFLICT(role, n) "
                           "DO UPDATE SET state=excluded.state, at=excluded.at, body=excluded.body",
                           (role, int(k), value.get("state") or "new", float(value.get("at") or 0), body))
            elif name == "batches":
                tx.execute("INSERT INTO seats_batches(role, id, state, at, body) VALUES (?,?,?,?,?) "
                           "ON CONFLICT(role, id) DO UPDATE SET state=excluded.state, at=excluded.at, "
                           "body=excluded.body",
                           (role, k, value.get("state") or "composed", float(value.get("created_at") or 0), body))
            else:
                tx.execute("INSERT INTO seats_findings(role, key, body) VALUES (?,?,?) ON CONFLICT(role, key) "
                           "DO UPDATE SET body=excluded.body", (role, k, body))
    for field, counter in _COUNTERS.items():
        if int(after.get(field) or 1) != int(before.get(field) or 1):
            tx.execute("INSERT INTO seats_counters(role, name, value) VALUES (?,?,?) ON CONFLICT(role, name) "
                       "DO UPDATE SET value=excluded.value", (role, counter, int(after[field])))
    window = after.get("window")
    if _dump(window) != _dump(before.get("window")):
        if window:
            due = window.get("due_at")
            if due is None:
                due = float(window.get("opened_at") or time.time()) + float(window.get("every") or 0)
            detail = {k: v for k, v in window.items() if k != "due_at"}
            clock.write(tx, role, WINDOW, due_at=float(due), state="open", detail=detail)
        else:
            clock.write(tx, role, WINDOW, due_at=None, state="idle", detail=None)


# @beacon[
#   id=engine-seats@queue_admit,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=Allocate a standing role's next item number and write the new queue entry into engine.sqlite3 seats_items (default state sending).,
# ]
def admit(store: Store, role: str, fields: dict, *, now: float | None = None) -> int:
    """Allocate the role's next item number and write the item (``state`` default ``sending``) → its number."""
    at = time.time() if now is None else now
    with edit(store, role) as doc:
        n = int(doc.get("next_item") or 1)
        doc["next_item"] = n + 1
        doc["items"][str(n)] = {"state": "sending", **fields, "n": n, "at": at}
    return n


# ---------------------------------------------------------------------------------------------- the shared readings

def sent_items(doc: dict) -> set:
    """The item numbers out with the primary in a batch not yet settled."""
    return {n for b in (doc.get("batches") or {}).values() if b.get("state") in OUT for n in b.get("items", [])}


def open_items(doc: dict) -> list[dict]:
    return sorted((i for i in (doc.get("items") or {}).values() if i.get("state") in OPEN), key=lambda i: i["n"])


def waiting(doc: dict) -> list[dict]:
    """Held and urgent items not in a batch that is out with the primary: what the next batch carries."""
    out = sent_items(doc)
    return [i for i in open_items(doc) if i["state"] in ("held", "urgent") and i["n"] not in out]


def unseen(doc: dict, *, older_than: float, now: float) -> list[dict]:
    """Items still ``new`` (delivered, never disposed of by the holder) for longer than ``older_than`` seconds."""
    out = sent_items(doc)
    return [i for i in open_items(doc) if i["state"] == "new" and now - float(i.get("at") or now) > older_than
            and i["n"] not in out]


# @beacon[
#   id=engine-seats@queue_prune,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=Age out one role's settled items, finished batches and old findings, retaining a row still owed something, a stalled unanswered question nobody has cleared (RETAIN_UNTIL_CLEARED, W2-B P5), held for a fork's doorbell or answering a watch cause. Given a Store, a batch carrying a Desk record waits for the Desk: an offering row stays until reconcile_offers makes it terminal, and a claimed/accepted row stays without a run id or with a starting/running run that never stamped offer_accepted_at_ms, the reason logged. The desk_runs read is plain Store.read and engine.desk is never imported, so the check runs inside the caller's own seats transaction; no Store prunes by age alone.,
# ]
def prune(doc: dict, old: float, *, store: Store | None = None) -> int:
    """Settled items, finished batches and findings last touched before ``old`` leave the queue document (the log keeps
    them): an item still owed something (``OPEN``), a stalled unanswered question until it is dismissed (``cleared_at``
    set; ``RETAIN_UNTIL_CLEARED``), held for a fork's doorbell (``KEEP``), or answering an indexed watch cause stays,
    and so does a batch still out. A watch disposition is not the end of its cause: its row is needed if its term ends.
    With ``store``, a batch carrying a Desk record is retained while the Desk may still take it over
    (``_retain_for_desk``); a caller without one prunes by age alone. The keeper's housekeeping and ``inbox_agent
    tick`` both prune through here, each passing the store whose ``queue.edit`` holds the document."""
    gone = 0
    items = doc.get("items") or {}
    for key in [k for k, i in items.items() if i.get("state") not in OPEN + KEEP
                and not (i.get("state") in RETAIN_UNTIL_CLEARED and i.get("cleared_at") is None)
                and not (isinstance(i.get("item"), dict) and i["item"].get("key") and i.get("cleared_at") is None)
                and float(i.get("settled_at") or i.get("at") or 0) < old]:
        items.pop(key)
        gone += 1
    batches = doc.get("batches") or {}
    has_desk_runs = bool(store is not None and store.read(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_runs'"))
    for key in [k for k, b in batches.items() if b.get("state") not in OUT and float(b.get("created_at") or 0) < old]:
        desk, created = batches[key].get("desk"), float(batches[key].get("created_at") or 0)
        if has_desk_runs and isinstance(desk, dict) and _retain_for_desk(store, key, desk, created, old):
            continue
        batches.pop(key)
        gone += 1
    findings = doc.get("findings") or {}
    for key in [k for k, f in findings.items() if max(f.get("at") or 0, f.get("reminded_at") or 0) < old]:
        findings.pop(key)
        gone += 1
    return gone


def _retain_for_desk(store: Store, key: str, desk: dict, created: float, old: float) -> bool:
    """Whether one old batch is still the Desk's: an active ``offering``, or a ``claimed``/``accepted`` offer whose run
    cannot prove it took over (no run id, or a starting/running run that never stamped ``offer_accepted_at_ms``). A
    retained batch names its reason on stderr except the run-less one, which has nothing to name yet."""
    state = desk.get("state")
    if state == "offering":
        why = f"its Desk offer is still in flight ({desk.get('token') or 'no token'})"
    elif state in ("claimed", "accepted"):
        run_id = desk.get("run")
        if not run_id:
            return True   # nothing proves the Desk took it over: the batch stays until it does
        rows = store.read("SELECT state, offer_accepted_at_ms FROM desk_runs WHERE run_id = ?", (run_id,))
        if not rows or rows[0]["offer_accepted_at_ms"] is not None or rows[0]["state"] not in ("starting", "running"):
            return False
        why = f"Desk run {run_id} has not accepted its offer yet (its run is {rows[0]['state']})"
    else:
        return False
    print(f"queue.prune: batch {key} retained {max(0.0, old - created) / 3600:.1f} h past the prune age: {why}",
          file=sys.stderr)
    return True


def due(doc: dict) -> float | None:
    """When the next batch goes out: at once for an urgent item, else the stored window's due time (None: nothing
    waits, or no window is open; the batch duty opens one for items that wait without it)."""
    items = waiting(doc)
    if not items:
        return None
    if any(i["state"] == "urgent" for i in items):
        return min(i.get("held_at") or i["at"] for i in items if i["state"] == "urgent")
    window = doc.get("window") or {}
    if window.get("due_at") is not None:
        return float(window["due_at"])
    if window.get("opened_at") is not None:
        return float(window["opened_at"]) + float(window.get("every") or 0)
    return None
