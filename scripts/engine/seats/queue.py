"""The role's queue (spec [ap:D0GOY0] §12.1, §13.3, §19.1): its items, batches, counters, findings and batch window,
kept in the store under the ROLE, never under a session. A message that arrives while the role changes hands is in
the role's queue either way, so nothing addressed to a role is lost to a handover; the 📥N and B-number counters are
the role's and run on across every handover.

Tables (module ``seats``, schema ``seats.queue``):
- ``seats_items(role, n, state, at, body)``: one item per (role, n); ``body`` is the item as JSON (sender, program,
  reply address, summary …), ``state`` and ``at`` mirror it for the indexed reads, and the typed mirror columns
  (``subject_kind``, ``subject_ref``, ``reason_kind``, ``reason_detail``, ``program_ap``, ``unanswered_asked``) carry
  the structured fields every query reads.
- ``seats_batches(role, id, state, at, body)``: one batch per (role, B0141 …), with the typed Desk columns
  (``urgent``, ``sent_at``, ``settled_at``, ``desk_state``, ``desk_run_id``, ``offer_token``,
  ``offer_accepted_at_ms``, ``item_count``, ``message_id``) mirroring the batch's offer record.
- ``seats_counters(role, name, value)``: ``item`` (the next 📥N) and ``batch`` (the next B-number).
- ``seats_findings(role, key, body, finding_kind, subject_kind, subject_ref, detail_key, updated_at)``: the hourly
  check-in's once-per-key memory, keyed by the injective 5-branch split and still unique on (role, key).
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

from ..store import Store, StoreError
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
    # W6-Engine-Typed P5 (spec [ap:L7WER9] rev 6 §6.7): the typed mirrors of the batch's Desk offer, the item's
    # structured subject/reason and the finding's injective key split. Steps 1-3 stay shipped as they landed.
    (
        "ALTER TABLE seats_batches ADD COLUMN urgent INTEGER NOT NULL DEFAULT 0 CHECK(urgent IN (0, 1))",
        "ALTER TABLE seats_batches ADD COLUMN sent_at REAL NULL",
        "ALTER TABLE seats_batches ADD COLUMN settled_at REAL NULL",
        "ALTER TABLE seats_batches ADD COLUMN desk_state TEXT NULL CHECK(desk_state IS NULL OR desk_state IN ("
        "'owed','offering','claimed','accepted','released','withdrawn','unknown','declined','skipped','failed',"
        "'settled','desk'))",
        "ALTER TABLE seats_batches ADD COLUMN desk_run_id TEXT NULL",
        "ALTER TABLE seats_batches ADD COLUMN offer_token TEXT NULL",
        "ALTER TABLE seats_batches ADD COLUMN offer_accepted_at_ms INTEGER NULL",
        "ALTER TABLE seats_batches ADD COLUMN item_count INTEGER NOT NULL DEFAULT 0 CHECK(item_count >= 0)",
        # message_id is the Mail row id when the Mail schema is present. It carries no inline REFERENCES: seats.queue
        # must install in a store that has not admitted the Mail module (the P5 acceptance case builds exactly such a
        # store, and SQLite resolves an inline parent table even for a NULL child value and refuses the insert).
        "ALTER TABLE seats_batches ADD COLUMN message_id INTEGER NULL",
        "CREATE INDEX IF NOT EXISTS seats_batches_desk_held ON seats_batches(role, desk_state) "
        "WHERE desk_state IN ('offering', 'claimed', 'accepted')",
        "ALTER TABLE seats_items ADD COLUMN subject_kind TEXT NULL CHECK(subject_kind IS NULL OR subject_kind IN ("
        "'session','socket','program','role','workflowy','store','host','other'))",
        "ALTER TABLE seats_items ADD COLUMN subject_ref TEXT NULL",
        "ALTER TABLE seats_items ADD COLUMN reason_kind TEXT NULL",
        "ALTER TABLE seats_items ADD COLUMN reason_detail TEXT NULL",
        "ALTER TABLE seats_items ADD COLUMN program_ap TEXT NULL",
        "ALTER TABLE seats_items ADD COLUMN unanswered_asked INTEGER NOT NULL DEFAULT 0 CHECK(unanswered_asked >= 0)",
        "CREATE INDEX IF NOT EXISTS seats_items_subject ON seats_items(role, subject_kind, subject_ref) "
        "WHERE subject_ref IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS seats_items_reason ON seats_items(role, reason_kind) WHERE reason_kind IS NOT NULL",
        "ALTER TABLE seats_item_keys ADD COLUMN subject_kind TEXT NULL",
        "ALTER TABLE seats_item_keys ADD COLUMN subject_ref TEXT NULL",
        "ALTER TABLE seats_item_keys ADD COLUMN reason_kind TEXT NULL",
        "ALTER TABLE seats_item_keys ADD COLUMN reason_detail TEXT NULL",
        # The findings rebuild: copy every shipped row through the provably injective 5-branch key split (substr and
        # instr only, never a LIKE and never a JSON path extraction), then install the composite typed primary key
        # beside the original UNIQUE(role, key).
        "CREATE TABLE seats_findings_v4 ("
        "role TEXT NOT NULL, key TEXT NOT NULL, "
        "finding_kind TEXT NOT NULL CHECK(length(trim(finding_kind)) > 0), "
        "subject_kind TEXT NOT NULL CHECK(subject_kind IN ('session','socket','program','role','workflowy','store',"
        "'host','cursor','other')), "
        "subject_ref TEXT NOT NULL, detail_key TEXT NOT NULL DEFAULT '', "
        "body TEXT NOT NULL CHECK(json_valid(body)), updated_at REAL NOT NULL, "
        "PRIMARY KEY (role, finding_kind, subject_kind, subject_ref, detail_key), UNIQUE (role, key))",
        "INSERT INTO seats_findings_v4(role, key, finding_kind, subject_kind, subject_ref, detail_key, body, "
        "updated_at) "
        "SELECT role, key, "
        "CASE "
        "WHEN key = 'meta:cards' THEN 'meta_cursor' "
        "WHEN substr(key, 1, 5) = 'core:' THEN 'core' "
        "WHEN substr(key, 1, 7) = 'socket:' THEN 'socket' "
        "WHEN instr(key, ':') > 0 THEN 'other:' || substr(key, 1, instr(key, ':') - 1) "
        "ELSE 'legacy' END, "
        "CASE "
        "WHEN key = 'meta:cards' THEN 'cursor' "
        "WHEN substr(key, 1, 5) = 'core:' THEN 'session' "
        "WHEN substr(key, 1, 7) = 'socket:' THEN 'session' "
        "ELSE 'other' END, "
        "CASE "
        "WHEN key = 'meta:cards' THEN 'meta:cards' "
        "WHEN substr(key, 1, 5) = 'core:' THEN substr(key, 6) "
        "WHEN substr(key, 1, 7) = 'socket:' THEN substr(key, 8) "
        "WHEN instr(key, ':') > 0 THEN substr(key, instr(key, ':') + 1) "
        "ELSE key END, '', body, 0.0 "
        "FROM seats_findings",
        "DROP TABLE seats_findings",
        "CREATE TABLE seats_findings ("
        "role TEXT NOT NULL, key TEXT NOT NULL, "
        "finding_kind TEXT NOT NULL CHECK(length(trim(finding_kind)) > 0), "
        "subject_kind TEXT NOT NULL CHECK(subject_kind IN ('session','socket','program','role','workflowy','store',"
        "'host','cursor','other')), "
        "subject_ref TEXT NOT NULL, detail_key TEXT NOT NULL DEFAULT '', "
        "body TEXT NOT NULL CHECK(json_valid(body)), updated_at REAL NOT NULL, "
        "PRIMARY KEY (role, finding_kind, subject_kind, subject_ref, detail_key), UNIQUE (role, key))",
        "INSERT INTO seats_findings SELECT * FROM seats_findings_v4",
        "DROP TABLE seats_findings_v4",
        "CREATE INDEX IF NOT EXISTS seats_findings_kind ON seats_findings(role, finding_kind, subject_kind, subject_ref)",
    ),
    # W5-B.9: the ingress Mail identity, not the native receipt or the outgoing batch reply's message_id.
    (
        "ALTER TABLE seats_items ADD COLUMN mail_id INTEGER NULL",
        "CREATE UNIQUE INDEX IF NOT EXISTS seats_items_mail ON seats_items(mail_id) WHERE mail_id IS NOT NULL",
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
    store.schema(SCHEMA_NAME, SCHEMA, min_writer_version=0, min_reader_version=0)


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


_SUBJECT_KINDS = frozenset({"session", "socket", "program", "role", "workflowy", "store", "host", "other"})
_DESK_STATES = frozenset({"owed", "offering", "claimed", "accepted", "released", "withdrawn", "unknown",
                          "declined", "skipped", "failed", "settled", "desk"})
# The batch body's Desk record also passes through two transitional exits that the typed column maps onto the closed
# 12: a Desk that took none of the offered items is a decline, and an offer whose seat never started is a release.
_DESK_STATE_ALIASES = {"none accepted": "declined", "not started": "released"}


def _split_finding_key(key: str) -> tuple[str, str, str, str]:
    """One finding key split injectively into (finding_kind, subject_kind, subject_ref, detail_key).

    Five pairwise-disjoint ``finding_kind`` namespaces make a collision impossible over every string: the intake
    cursor, the ``core:`` and ``socket:`` session keys, any other first colon (split ONCE, so a colon-bearing subject
    stays intact), and a key with no colon at all. ``watch``'s readers and ``prune`` share it."""
    if key == "meta:cards":
        return ("meta_cursor", "cursor", "meta:cards", "")
    if key.startswith("core:"):
        return ("core", "session", key[5:], "")
    if key.startswith("socket:"):
        return ("socket", "session", key[7:], "")
    if ":" in key:
        prefix, _, rest = key.partition(":")
        return (f"other:{prefix}", "other", rest, "")
    return ("legacy", "other", key, "")


def _extract_reason(mapping: dict) -> tuple[str | None, str | None]:
    """One item's structured reason as (code, subtype), preferring ``reason_obj``, then a structured ``reason``, then
    a reason object in the key's third slot, and only then a plain code string (never colon-split)."""
    if not isinstance(mapping, dict):
        return None, None
    for slot in ("reason_obj", "reason"):
        value = mapping.get(slot)
        if isinstance(value, dict):
            return value.get("code"), value.get("subtype")
    key = mapping.get("key")
    if isinstance(key, list) and len(key) == 3 and isinstance(key[2], dict):
        return key[2].get("code"), key[2].get("subtype")
    reason = mapping.get("reason")
    if isinstance(reason, str) and reason:
        return reason, None
    return None, None


def _extract_item_typed(value: dict) -> tuple:
    """One queue item's typed mirror: (subject_kind, subject_ref, reason_kind, reason_detail, program_ap,
    unanswered_asked, mail_id). Accepts a plain item or watch envelope; only an integer is a Mail identity."""
    entry = value.get("item") if isinstance(value.get("item"), dict) else value
    detail = entry.get("detail") if isinstance(entry.get("detail"), dict) else {}
    raw_kind = value.get("subject_kind") or entry.get("subject_kind") or detail.get("subject_kind")
    subject_kind = raw_kind if raw_kind in _SUBJECT_KINDS else None
    key_list = entry.get("key") if isinstance(entry.get("key"), list) and len(entry.get("key")) == 3 else None
    raw_ref = value.get("subject_ref") if value.get("subject_ref") is not None else entry.get("subject_ref")
    if raw_ref is not None:
        subject_ref = str(raw_ref)
    elif key_list is not None and key_list[0] is not None:
        subject_ref = str(key_list[0])
    else:
        subject_ref = None
    reason_kind, reason_detail = _extract_reason(entry)
    if reason_kind is None and entry is not value:
        reason_kind, reason_detail = _extract_reason(value)
    program_ap = (value.get("program_ap") or value.get("program") or entry.get("program_ap")
                  or entry.get("program") or detail.get("program"))
    unanswered_asked = int(value.get("unanswered_asked") or 0)
    mid = value.get("mail_id")
    return (subject_kind, subject_ref, reason_kind, reason_detail,
            str(program_ap) if program_ap else None, unanswered_asked, mid if type(mid) is int else None)


def _upsert_item_row(tx, role: str, n: int, item_dict: dict) -> None:
    """The single item writer: persist the JSON document and every indexed SQL mirror together."""
    value = {**item_dict, "n": int(n), "state": item_dict.get("state") or "new",
             "at": float(item_dict.get("at") or 0)}
    typed = _extract_item_typed(value)
    value["mail_id"] = typed[-1]
    tx.execute(
        "INSERT INTO seats_items(role, n, state, at, body, subject_kind, subject_ref, reason_kind, "
        "reason_detail, program_ap, unanswered_asked, mail_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(role, n) DO UPDATE SET state=excluded.state, at=excluded.at, body=excluded.body, "
        "subject_kind=excluded.subject_kind, subject_ref=excluded.subject_ref, "
        "reason_kind=excluded.reason_kind, reason_detail=excluded.reason_detail, "
        "program_ap=excluded.program_ap, unanswered_asked=excluded.unanswered_asked, mail_id=excluded.mail_id",
        (role, int(n), value["state"], value["at"], _dump(value), *typed))


def _extract_batch_typed(value: dict) -> tuple[int, float | None, float | None, str | None, str | None,
                                               str | None, int | None, int, int | None]:
    """One batch's typed mirror: (urgent, sent_at, settled_at, desk_state, desk_run_id, offer_token,
    offer_accepted_at_ms, item_count, message_id). Only the at-once copy and an accepted Desk seat stamp a millisecond
    acceptance time; a legacy string message id stays in the body, never in the integer Mail reference."""
    urgent = 1 if value.get("urgent") else 0
    sent_at = float(value["sent_at"]) if value.get("sent_at") is not None else None
    settled_at = float(value["settled_at"]) if value.get("settled_at") is not None else None
    desk = value.get("desk") if isinstance(value.get("desk"), dict) else {}
    desk_state = _DESK_STATE_ALIASES.get(desk.get("state"), desk.get("state"))
    if desk_state is not None and desk_state not in _DESK_STATES:
        desk_state = None
    accepted = desk.get("offer_accepted_at_ms")
    if accepted is not None:
        offer_accepted_at_ms = int(accepted)
    elif desk.get("accepted_at") is not None:
        offer_accepted_at_ms = round(float(desk["accepted_at"]) * 1000)
    else:
        offer_accepted_at_ms = None
    item_count = len(value.get("items") or ())
    mid = value.get("message_id")
    message_id = mid if type(mid) is int else None
    return (urgent, sent_at, settled_at, desk_state, desk.get("run") or desk.get("run_id"),
            desk.get("token"), offer_accepted_at_ms, item_count, message_id)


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
                _upsert_item_row(tx, role, int(k), value)
            elif name == "batches":
                (urgent, sent_at, settled_at, desk_state, desk_run_id, offer_token, offer_accepted_at_ms,
                 item_count, message_id) = _extract_batch_typed(value)
                tx.execute(
                    "INSERT INTO seats_batches(role, id, state, at, body, urgent, sent_at, settled_at, desk_state, "
                    "desk_run_id, offer_token, offer_accepted_at_ms, item_count, message_id) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(role, id) DO UPDATE SET state=excluded.state, at=excluded.at, body=excluded.body, "
                    "urgent=excluded.urgent, sent_at=excluded.sent_at, settled_at=excluded.settled_at, "
                    "desk_state=excluded.desk_state, desk_run_id=excluded.desk_run_id, "
                    "offer_token=excluded.offer_token, offer_accepted_at_ms=excluded.offer_accepted_at_ms, "
                    "item_count=excluded.item_count, message_id=excluded.message_id",
                    (role, k, value.get("state") or "composed", float(value.get("created_at") or 0), body,
                     urgent, sent_at, settled_at, desk_state, desk_run_id, offer_token, offer_accepted_at_ms,
                     item_count, message_id))
            else:
                finding_kind, subject_kind, subject_ref, detail_key = _split_finding_key(k)
                updated_at = float((value.get("at") or value.get("reminded_at") or time.time())
                                   if isinstance(value, dict) else time.time())
                tx.execute(
                    "INSERT INTO seats_findings(role, key, finding_kind, subject_kind, subject_ref, detail_key, "
                    "body, updated_at) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(role, key) DO UPDATE SET "
                    "finding_kind=excluded.finding_kind, subject_kind=excluded.subject_kind, "
                    "subject_ref=excluded.subject_ref, detail_key=excluded.detail_key, body=excluded.body, "
                    "updated_at=excluded.updated_at",
                    (role, k, finding_kind, subject_kind, subject_ref, detail_key, body, updated_at))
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
#   comment=Allocate a local synchronous item's number and write its queue entry with synchronized JSON and SQL mirrors. Mail-bound inbox items instead reserve their number before external capture and commit through commit_inbox_enqueue.,
# ]
def admit(store: Store, role: str, fields: dict, *, now: float | None = None) -> int:
    """Allocate the role's next item number and write the item (``state`` default ``sending``) → its number."""
    at = time.time() if now is None else now
    with edit(store, role) as doc:
        n = int(doc.get("next_item") or 1)
        doc["next_item"] = n + 1
        doc["items"][str(n)] = {"state": "sending", **fields, "n": n, "at": at}
    return n


def reserve_item_number(store: Store, role: str = "inbox") -> int:
    """Reserve only a role counter, holding no lock during the caller's later external record capture."""
    ensure(store)
    with store.write("seats") as tx:
        row = tx.execute("SELECT value FROM seats_counters WHERE role=? AND name='item'", (role,)).fetchone()
        n = int(row["value"]) if row is not None else 1
        tx.execute("INSERT INTO seats_counters(role, name, value) VALUES (?, 'item', ?) "
                   "ON CONFLICT(role, name) DO UPDATE SET value=excluded.value", (role, n + 1))
    return n


# @beacon[
#   id=engine-seats@queue_commit_inbox_enqueue,
#   slice_labels=opc-engine,opc-desk-delivery,opc-mail,
#   kind=ast,
#   comment=Verify the Mail recipient equals the item's canonical role before any write, then commit the reserved item and injected Mail message atomically in seats+msg. Reuse an already bound key without another item and reject unrelated key collisions; admission stays sending and never claims delivery.,
# ]
def commit_inbox_enqueue(store: Store, mail, *, role: str = "inbox", n: int, item_fields: dict,
                         mail_kwargs: dict, now: float | None = None) -> tuple[int, dict, bool]:
    """Require the role's exact recipient before any write, then bind the reserved item to its integer Mail id."""
    recipient = f"role:{role}"
    if mail_kwargs.get("recipient") != recipient:
        raise StoreError(f"inbox admission recipient {mail_kwargs.get('recipient')!r} must equal {recipient!r}")
    ensure(store)
    mail.require_live()
    ts = time.time() if now is None else float(now)
    with store.write(("seats", "msg")) as tx:
        existing = mail.find_by_key_tx(tx, mail_kwargs["key"])
        if existing is not None:
            bound = tx.execute("SELECT n FROM seats_items WHERE role=? AND mail_id=?",
                               (role, existing["id"])).fetchone()
            if bound is None:
                raise StoreError("Mail key already belongs to a message without this inbox binding")
            return int(bound["n"]), existing, True
        row = mail.send(**mail_kwargs, tx=tx)
        item = {**item_fields, "n": int(n), "at": ts, "state": "sending", "mail_id": int(row["id"])}
        _upsert_item_row(tx, role, n, item)
        tx.event("seats.item_admitted", at=ts, program=item.get("program"), subject=f"📥{n}",
                 module="seats", role=role, n=n, mail_id=int(row["id"]))
        return n, row, False


# @beacon[
#   id=engine-seats@queue_on_mail_settled,
#   slice_labels=opc-engine,opc-desk-delivery,opc-mail,
#   kind=ast,
#   comment=Mirror real Mail outcomes through the indexed seats_items.mail_id in the caller's transaction: sending becomes new on delivery or terminal undelivered on withdrawal/return. Never reopen handled items, invent a recipient or close a decision; absent isolated schemas are a no-op and pre-Step-5 inbox settlement fails loudly.,
# ]
def on_mail_settled(tx, msg: dict, attempt: dict | None = None, *, now: float | None = None) -> dict | None:
    """Settle ingress from Mail's committed facts, not its enqueue receipt or a parsed body marker."""
    if not tx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='seats_items'").fetchone():
        return None
    if "mail_id" not in {r["name"] for r in tx.execute("PRAGMA table_info(seats_items)").fetchall()}:
        if msg.get("recipient") == "role:inbox":
            raise StoreError("seats_items.mail_id schema Step 5 required to settle role:inbox mail")
        return None
    row = tx.execute("SELECT role, n, state, at, body FROM seats_items WHERE mail_id=?", (msg["id"],)).fetchone()
    if row is None or msg["state"] not in ("delivered", "withdrawn", "returned"):
        return None
    role, n = row["role"], int(row["n"])
    item = json.loads(row["body"])
    ts = float(now if now is not None else
               (msg.get("settled_at") or msg.get("delivered_at") or msg.get("updated_at") or time.time()))
    if msg["state"] == "delivered":
        if row["state"] != "sending":
            changed = False
            for field in ("mail_id", "native_message_id", "delivered_to"):
                value = int(msg["id"]) if field == "mail_id" else msg.get(field)
                if item.get(field) is None and value is not None:
                    item[field], changed = value, True
            if changed:
                _upsert_item_row(tx, role, n, item)
            return item
        item.update(state="new", at=ts, delivered_at=ts, mail_id=int(msg["id"]),
                    delivered_to=msg.get("delivered_to"), native_message_id=msg.get("native_message_id"),
                    message_id=msg.get("native_message_id") or f"M-{msg['id']}",
                    delivery_evidence={"source": "mail_resolve" if attempt is None and msg.get("delivered_to") is None
                                       else "mail_worker", "mail_id": int(msg["id"]),
                                       "attempt_id": attempt.get("id") if isinstance(attempt, dict) else None,
                                       "settled_at": ts})
        _upsert_item_row(tx, role, n, item)
        tx.event("seats.item_arrived", at=ts, program=item.get("program"), session=msg.get("delivered_to"),
                 subject=f"📥{n}", module="seats", role=role, n=n, mail_id=int(msg["id"]),
                 sender=item.get("sender"), sender_kind=item.get("sender_kind"), text=str(item.get("text") or "")[:300],
                 delivered_to=msg.get("delivered_to"), native_message_id=msg.get("native_message_id"))
    elif row["state"] == "sending":
        item.update(state="undelivered", settled_at=ts, undelivered_state=msg["state"],
                    undelivered_reason=msg.get("why") or msg["state"])
        _upsert_item_row(tx, role, n, item)
        tx.event("seats.item_undelivered", at=ts, program=item.get("program"), subject=f"📥{n}", module="seats",
                 role=role, n=n, mail_id=int(msg["id"]), mail_state=msg["state"], reason=item["undelivered_reason"])
    return item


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
#   comment=Age out settled items, including terminal undelivered by settled_at, finished batches and old findings. Keep OPEN/KEEP items, uncleared stalled questions and watch causes, and active typed Desk offers until acceptance is proved. The intake cursor is never pruned; Desk checks are plain reads without control-owner imports.,
# ]
def prune(doc: dict, old: float, *, store: Store | None = None) -> int:
    """Settled items, finished batches and findings last touched before ``old`` leave the queue document (the log keeps
    them): an item still owed something (``OPEN``), a stalled unanswered question until it is dismissed (``cleared_at``
    set; ``RETAIN_UNTIL_CLEARED``), held for a fork's doorbell (``KEEP``), or answering an indexed watch cause stays,
    and so does a batch still out. A watch disposition is not the end of its cause: its row is needed if its term ends.
    With ``store``, a batch carrying a Desk record is retained while the Desk may still take it over, read from the
    typed ``seats_batches`` columns (``_retain_for_desk_typed``); only a batch not yet persisted falls back to its body
    record, and a caller without a store prunes by age alone. The intake cursor finding (``meta_cursor``) is never
    pruned. The keeper's housekeeping and ``inbox_agent tick`` both prune through here, each passing the store whose
    ``queue.edit`` holds the document."""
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
    held_rows = {}
    if store is not None and has_desk_runs:
        held_rows = {row["id"]: dict(row) for row in store.read(
            "SELECT id, desk_state, desk_run_id, offer_token, offer_accepted_at_ms FROM seats_batches "
            "WHERE desk_state IN ('offering', 'claimed', 'accepted')")}
    for key in [k for k, b in batches.items() if b.get("state") not in OUT and float(b.get("created_at") or 0) < old]:
        desk, created = batches[key].get("desk"), float(batches[key].get("created_at") or 0)
        if key in held_rows:
            if _retain_for_desk_typed(store, key, held_rows[key], created, old):
                continue
        elif store is not None and has_desk_runs and not store.read(
                "SELECT 1 FROM seats_batches WHERE id=?", (key,)):
            # Only a batch this same edit has not written yet: its body record is all there is to ask.
            if isinstance(desk, dict) and _retain_for_desk(store, key, desk, created, old):
                continue
        batches.pop(key)
        gone += 1
    findings = doc.get("findings") or {}
    for key in [k for k, f in findings.items()
                if _split_finding_key(k)[0] != "meta_cursor"
                and max(f.get("at") or 0, f.get("reminded_at") or 0) < old]:
        findings.pop(key)
        gone += 1
    return gone


def _retain_for_desk_typed(store: Store, key: str, row: dict, created: float, old: float) -> bool:
    """Whether one old batch is still the Desk's per its typed seats_batches row: an active ``offering``, or a
    ``claimed``/``accepted`` offer whose run cannot prove it took over (no run id, or a starting/running run that never
    stamped ``offer_accepted_at_ms``). A retained batch names its reason on stderr except the run-less one."""
    state = row.get("desk_state")
    if state == "offering":
        why = f"its Desk offer is still in flight ({row.get('offer_token') or 'no token'})"
    elif state in ("claimed", "accepted"):
        run_id = row.get("desk_run_id")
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
