"""The Conductor's bookkeeping rows and ledger items (Tail Packet 3 §3.2): ``prog.rows``.

What a caller learns:

- ``RowsStore(store)`` is the one writer of ``prog_bookkeeping_rows`` and ``prog_ledger_items``; it applies
  ``prog.rows`` on a writable store and leaves every W4-D table (``prog_conductor_state``, ``prog_conductor_items``,
  ``prog_operation_journals``, ``prog_bookkeeping_reclaim``) untouched.
- The cutover gate is the cards' one: every writer and reader calls ``CardsStore.require_migrated`` first, so an
  unmigrated store raises ``CardsNotMigrated`` (``cards_migration_pending``, exit 75) instead of answering empty.
- Every mutation is one literal ``"prog"`` transaction with a compare-and-set ``version`` (``ProgConflict``) and its
  ``prog.row_changed`` fact in the same transaction.
- ``expected_version=None`` is an unconditional upsert, ``0`` is insert-only (version 1 only when absent, conflict when
  present) and a positive integer is an exact existing version; negative, boolean and non-integer values are invalid.
- ``get_row`` and ``get_ledger_item`` are O(1) read-only primary-key readers, so CAS callers never scan ``list_rows``.
- ``commit_batch`` validates every row and ledger item (and rejects duplicate keys) in memory before one transaction
  applies all of them; any conflict rolls the whole batch back, events included.
- ``payload_json`` is Tier-3 evidence only: every queried control field is a typed column, so no statement here
  extracts a value out of a JSON column.
"""
from __future__ import annotations

import json
import time
from collections.abc import Mapping
from typing import Any, Callable, Sequence

from ..store import ProgConflict, ProgInvalidRecord, Store, WriteRefused
from .cards import CardsStore, _optional_epoch, _optional_text, _positive_limit, _required_text, _row, anchor_point

SCHEMA_NAME = "prog.rows"

ROW_KINDS: tuple[str, ...] = ("result", "decision", "consolidation", "verdict", "scope", "spec", "audit",
                              "handoff", "continuation")
ROW_STATUSES: tuple[str, ...] = ("dispatched", "partial", "draft", "landed", "closed")
ACT_KINDS: tuple[str, ...] = ("exit", "cert", "go", "amend", "no_go", "revise", "uphold", "agree", "disagree")
ITEM_KINDS: tuple[str, ...] = ("obligation", "nit", "deferred", "waiver", "debt", "other")
ITEM_STATUSES: tuple[str, ...] = ("open", "discharged", "superseded", "waived")

_AP_CHECK = ("substr({column}, 1, 4) = '[ap:' AND substr({column}, -1, 1) = ']' AND length({column}) >= 7")

ROWS_SCHEMA: tuple = (
    (
        "CREATE TABLE IF NOT EXISTS prog_bookkeeping_rows ("
        "program TEXT NOT NULL CHECK(" + _AP_CHECK.format(column="program") + "), "
        "ap TEXT NOT NULL CHECK(" + _AP_CHECK.format(column="ap") + "), "
        "row_kind TEXT NOT NULL CHECK(row_kind IN "
        "('result', 'decision', 'consolidation', 'verdict', 'scope', 'spec', 'audit', 'handoff', "
        "'continuation')), "
        "status TEXT NOT NULL CHECK(status IN ('dispatched', 'partial', 'draft', 'landed', 'closed')), "
        "act_kind TEXT NULL CHECK(act_kind IS NULL OR act_kind IN "
        "('exit', 'cert', 'go', 'amend', 'no_go', 'revise', 'uphold', 'agree', 'disagree')), "
        "scope_kind TEXT, "
        "session_role TEXT, "
        "human_ap TEXT NULL CHECK(human_ap IS NULL OR (" + _AP_CHECK.format(column="human_ap") + ")), "
        "payload_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(payload_json)), "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "updated_at REAL NOT NULL, "
        "PRIMARY KEY(program, ap))",

        "CREATE INDEX IF NOT EXISTS prog_bookkeeping_rows_kind_idx "
        "ON prog_bookkeeping_rows(program, row_kind, status)",

        "CREATE TABLE IF NOT EXISTS prog_ledger_items ("
        "program TEXT NOT NULL CHECK(" + _AP_CHECK.format(column="program") + "), "
        "item_id TEXT NOT NULL CHECK(length(trim(item_id)) > 0), "
        "item_kind TEXT NOT NULL CHECK(item_kind IN ('obligation', 'nit', 'deferred', 'waiver', 'debt', 'other')), "
        "status TEXT NOT NULL CHECK(status IN ('open', 'discharged', 'superseded', 'waived')), "
        "ref_ap TEXT NULL CHECK(ref_ap IS NULL OR (" + _AP_CHECK.format(column="ref_ap") + ")), "
        "payload_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(payload_json)), "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "updated_at REAL NOT NULL, "
        "PRIMARY KEY(program, item_id))",

        "CREATE INDEX IF NOT EXISTS prog_ledger_items_status_idx ON prog_ledger_items(program, status, item_kind)",
    ),
)


def _choice(value: Any, field: str, allowed: Sequence[str]) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise ProgInvalidRecord(f"{field} {value!r} is not one of {', '.join(allowed)}")
    return value


def _optional_choice(value: Any, field: str, allowed: Sequence[str]) -> str | None:
    return None if value is None else _choice(value, field, allowed)


def _payload_json(value: Any, field: str = "payload") -> str:
    if value is None:
        return "{}"
    if not isinstance(value, dict):
        raise ProgInvalidRecord(f"{field} must be a JSON object, not {value!r}")
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError, OverflowError) as error:
        raise ProgInvalidRecord(f"{field} must be a JSON object ({error})") from None


def _decode_payload(row: dict[str, Any]) -> dict[str, Any]:
    try:
        decoded = json.loads(row.get("payload_json") or "{}")
    except (TypeError, ValueError):
        decoded = {}
    row["payload"] = decoded if isinstance(decoded, dict) else {}
    return row


def _expected_version(value: Any) -> int | None:
    """``None`` unconditional, ``0`` insert-only, a positive exact version; anything else invalid."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ProgInvalidRecord(
            f"expected_version must be None, 0 (insert-only) or a positive integer, not {value!r}")
    return int(value)


def _row_values(ap: Any, *, row_kind: Any, status: Any, act_kind: Any = None, scope_kind: Any = None,
                session_role: Any = None, human_ap: Any = None, payload: Any = None,
                expected_version: Any = None) -> dict[str, Any]:
    """Validate every field of one bookkeeping row in memory; zero writes."""
    return {
        "ap": anchor_point(ap, "ap"),
        "row_kind": _choice(row_kind, "row_kind", ROW_KINDS),
        "status": _choice(status, "status", ROW_STATUSES),
        "act_kind": _optional_choice(act_kind, "act_kind", ACT_KINDS),
        "scope_kind": _optional_text(scope_kind, "scope_kind"),
        "session_role": _optional_text(session_role, "session_role"),
        "human_ap": None if human_ap is None else anchor_point(human_ap, "human_ap"),
        "payload_json": _payload_json(payload),
        "expected_version": _expected_version(expected_version),
    }


def _ledger_values(item_id: Any, *, item_kind: Any, status: Any, ref_ap: Any = None, payload: Any = None,
                   expected_version: Any = None) -> dict[str, Any]:
    """Validate every field of one ledger item in memory; zero writes."""
    return {
        "item_id": _required_text(item_id, "item_id"),
        "item_kind": _choice(item_kind, "item_kind", ITEM_KINDS),
        "status": _choice(status, "status", ITEM_STATUSES),
        "ref_ap": None if ref_ap is None else anchor_point(ref_ap, "ref_ap"),
        "payload_json": _payload_json(payload),
        "expected_version": _expected_version(expected_version),
    }


def _write_row(tx: Any, program: str, values: dict[str, Any], stamp: float) -> dict[str, Any]:
    """One exact-CAS row upsert inside an open ``prog`` transaction; emits ``prog.row_changed``."""
    identity = values["ap"]
    expected = values["expected_version"]
    existing = _row(tx.execute(
        "SELECT * FROM prog_bookkeeping_rows WHERE program = ? AND ap = ?", (program, identity)).fetchone())
    if existing is None:
        if expected not in (None, 0):
            raise ProgConflict(f"no bookkeeping row {program}/{identity} at version {expected}")
        tx.execute(
            "INSERT INTO prog_bookkeeping_rows(program, ap, row_kind, status, act_kind, scope_kind, "
            "session_role, human_ap, payload_json, version, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
            (program, identity, values["row_kind"], values["status"], values["act_kind"], values["scope_kind"],
             values["session_role"], values["human_ap"], values["payload_json"], stamp),
        )
        version = 1
    else:
        current = int(existing["version"])
        if expected == 0:
            raise ProgConflict(
                f"bookkeeping row {program}/{identity} already exists at version {current}: "
                "expected_version=0 inserts only")
        if expected is not None and expected != current:
            raise ProgConflict(
                f"bookkeeping row version conflict for {program}/{identity}: expected {expected}, found {current}")
        tx.execute(
            "UPDATE prog_bookkeeping_rows SET row_kind = ?, status = ?, act_kind = ?, scope_kind = ?, "
            "session_role = ?, human_ap = ?, payload_json = ?, updated_at = ?, version = version + 1 "
            "WHERE program = ? AND ap = ? AND version = ?",
            (values["row_kind"], values["status"], values["act_kind"], values["scope_kind"],
             values["session_role"], values["human_ap"], values["payload_json"], stamp, program, identity, current),
        )
        version = current + 1
    tx.event("prog.row_changed", program=program, subject=identity,
             body={"ap": identity, "row_kind": values["row_kind"], "status": values["status"], "version": version})
    stored = _row(tx.execute(
        "SELECT * FROM prog_bookkeeping_rows WHERE program = ? AND ap = ?", (program, identity)).fetchone())
    assert stored is not None
    return _decode_payload(stored)


def _write_ledger_item(tx: Any, program: str, values: dict[str, Any], stamp: float) -> dict[str, Any]:
    """One exact-CAS ledger upsert inside an open ``prog`` transaction; emits ``prog.row_changed``."""
    identity = values["item_id"]
    expected = values["expected_version"]
    existing = _row(tx.execute(
        "SELECT * FROM prog_ledger_items WHERE program = ? AND item_id = ?", (program, identity)).fetchone())
    if existing is None:
        if expected not in (None, 0):
            raise ProgConflict(f"no ledger item {program}/{identity} at version {expected}")
        tx.execute(
            "INSERT INTO prog_ledger_items(program, item_id, item_kind, status, ref_ap, payload_json, "
            "version, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
            (program, identity, values["item_kind"], values["status"], values["ref_ap"],
             values["payload_json"], stamp),
        )
        version = 1
    else:
        current = int(existing["version"])
        if expected == 0:
            raise ProgConflict(
                f"ledger item {program}/{identity} already exists at version {current}: "
                "expected_version=0 inserts only")
        if expected is not None and expected != current:
            raise ProgConflict(
                f"ledger item version conflict for {program}/{identity}: expected {expected}, found {current}")
        tx.execute(
            "UPDATE prog_ledger_items SET item_kind = ?, status = ?, ref_ap = ?, payload_json = ?, "
            "updated_at = ?, version = version + 1 WHERE program = ? AND item_id = ? AND version = ?",
            (values["item_kind"], values["status"], values["ref_ap"], values["payload_json"], stamp,
             program, identity, current),
        )
        version = current + 1
    tx.event("prog.row_changed", program=program, subject=identity,
             body={"item_id": identity, "item_kind": values["item_kind"], "status": values["status"],
                   "version": version})
    stored = _row(tx.execute(
        "SELECT * FROM prog_ledger_items WHERE program = ? AND item_id = ?", (program, identity)).fetchone())
    assert stored is not None
    return _decode_payload(stored)


def ensure(store: Store) -> int:
    """Apply ``prog.rows``; on a ``Store.reader()`` verify the version and never write."""
    if getattr(store, "read_only", False):
        rows = store.read("SELECT version FROM engine_schema WHERE name = ?", (SCHEMA_NAME,))
        if rows and int(rows[0][0]) >= len(ROWS_SCHEMA):
            return int(rows[0][0])
        raise WriteRefused(f"{SCHEMA_NAME} is not applied and a read-only store cannot apply it")
    return store.schema(SCHEMA_NAME, ROWS_SCHEMA)


# @beacon[
#   id=engine-prog@RowsStore,
#   slice_labels=opc-cards-reports,opc-engine,opc-program-core,
#   kind=ast,
#   comment=Sole CAS SQLite authority for prog_bookkeeping_rows and prog_ledger_items: insert-only/exact-version CAS, O(1) primary-key readers, one-transaction commit_batch, zero overlap with W4-D prog_conductor_* tables.,
# ]
class RowsStore:
    """The Conductor's bookkeeping rows and ledger items on one engine store: exact CAS, O(1) primary-key reads and
    one-transaction batches."""

    def __init__(self, store: Store, *, clock: Callable[[], float] = time.time):
        self.store = store
        self.clock = clock
        ensure(store)

    # ------------------------------------------------------------------ writers

    def put_row(self, program: str, ap: str, *, row_kind: str, status: str, act_kind: str | None = None,
                scope_kind: str | None = None, session_role: str | None = None, human_ap: str | None = None,
                payload: dict[str, Any] | None = None, now: float | None = None,
                expected_version: int | None = None) -> dict[str, Any]:
        """Insert or update one bookkeeping row under exact CAS; ``prog.row_changed`` commits in the same transaction."""
        CardsStore.require_migrated(self.store)
        handle = anchor_point(program, "program")
        values = _row_values(ap, row_kind=row_kind, status=status, act_kind=act_kind, scope_kind=scope_kind,
                             session_role=session_role, human_ap=human_ap, payload=payload,
                             expected_version=expected_version)
        stamp = float(self.clock()) if now is None else _optional_epoch(now, "now")
        with self.store.write("prog") as tx:
            return _write_row(tx, handle, values, stamp)

    def put_ledger_item(self, program: str, item_id: str, *, item_kind: str, status: str,
                        ref_ap: str | None = None, payload: dict[str, Any] | None = None,
                        now: float | None = None, expected_version: int | None = None) -> dict[str, Any]:
        """Insert or update one ledger item under exact CAS; ``prog.row_changed`` commits in the same transaction."""
        CardsStore.require_migrated(self.store)
        handle = anchor_point(program, "program")
        values = _ledger_values(item_id, item_kind=item_kind, status=status, ref_ap=ref_ap, payload=payload,
                                expected_version=expected_version)
        stamp = float(self.clock()) if now is None else _optional_epoch(now, "now")
        with self.store.write("prog") as tx:
            return _write_ledger_item(tx, handle, values, stamp)

    def commit_batch(self, program: str, *, rows: Sequence[Mapping[str, Any]] = (),
                     ledger_items: Sequence[Mapping[str, Any]] = (), now: float | None = None) -> dict[str, Any]:
        """Validate every row and item (and duplicate keys) in memory, then apply all of them in one transaction; any
        conflict rolls the whole batch back, events included."""
        CardsStore.require_migrated(self.store)
        handle = anchor_point(program, "program")
        row_values: list[dict[str, Any]] = []
        seen_rows: set[str] = set()
        for row in rows:
            if not isinstance(row, Mapping):
                raise ProgInvalidRecord(f"row must be a mapping, not {row!r}")
            values = _row_values(
                row.get("ap"), row_kind=row.get("row_kind"), status=row.get("status"),
                act_kind=row.get("act_kind"), scope_kind=row.get("scope_kind"),
                session_role=row.get("session_role"), human_ap=row.get("human_ap"),
                payload=row.get("payload"), expected_version=row.get("expected_version"),
            )
            if values["ap"] in seen_rows:
                raise ProgInvalidRecord(f"duplicate bookkeeping row {handle}/{values['ap']} in one commit_batch")
            seen_rows.add(values["ap"])
            row_values.append(values)
        item_values: list[dict[str, Any]] = []
        seen_items: set[str] = set()
        for item in ledger_items:
            if not isinstance(item, Mapping):
                raise ProgInvalidRecord(f"ledger item must be a mapping, not {item!r}")
            values = _ledger_values(
                item.get("item_id"), item_kind=item.get("item_kind"), status=item.get("status"),
                ref_ap=item.get("ref_ap"), payload=item.get("payload"),
                expected_version=item.get("expected_version"),
            )
            if values["item_id"] in seen_items:
                raise ProgInvalidRecord(
                    f"duplicate ledger item {handle}/{values['item_id']} in one commit_batch")
            seen_items.add(values["item_id"])
            item_values.append(values)
        stamp = float(self.clock()) if now is None else _optional_epoch(now, "now")
        stored_rows: list[dict[str, Any]] = []
        stored_items: list[dict[str, Any]] = []
        with self.store.write("prog") as tx:
            for values in row_values:
                stored_rows.append(_write_row(tx, handle, values, stamp))
            for values in item_values:
                stored_items.append(_write_ledger_item(tx, handle, values, stamp))
        return {"rows": stored_rows, "ledger_items": stored_items}

    # ------------------------------------------------------------------ readers

    @staticmethod
    def get_row(store: Store, program: str, ap: str) -> dict[str, Any] | None:
        """One bookkeeping row by its primary key, or ``None``; zero writes."""
        CardsStore.require_migrated(store)
        handle = anchor_point(program, "program")
        identity = anchor_point(ap, "ap")
        rows = store.read(
            "SELECT * FROM prog_bookkeeping_rows WHERE program = ? AND ap = ?", (handle, identity))
        row = _row(rows[0]) if rows else None
        return None if row is None else _decode_payload(row)

    @staticmethod
    def get_ledger_item(store: Store, program: str, item_id: str) -> dict[str, Any] | None:
        """One ledger item by its primary key, or ``None``; zero writes."""
        CardsStore.require_migrated(store)
        handle = anchor_point(program, "program")
        identity = _required_text(item_id, "item_id")
        rows = store.read(
            "SELECT * FROM prog_ledger_items WHERE program = ? AND item_id = ?", (handle, identity))
        row = _row(rows[0]) if rows else None
        return None if row is None else _decode_payload(row)

    @staticmethod
    def list_rows(store: Store, program: str, *, row_kind: str | None = None, status: str | None = None,
                  limit: int = 50) -> list[dict[str, Any]]:
        """Bookkeeping rows for one program, newest first; zero writes."""
        CardsStore.require_migrated(store)
        handle = anchor_point(program, "program")
        count = _positive_limit(limit)
        where = ["program = ?"]
        args: list[Any] = [handle]
        if row_kind is not None:
            where.append("row_kind = ?")
            args.append(_choice(row_kind, "row_kind", ROW_KINDS))
        if status is not None:
            where.append("status = ?")
            args.append(_choice(status, "status", ROW_STATUSES))
        rows = store.read(
            "SELECT * FROM prog_bookkeeping_rows WHERE " + " AND ".join(where) +
            " ORDER BY updated_at DESC, ap ASC LIMIT ?",
            (*args, count),
        )
        return [_decode_payload(row) for row in (_row(row) for row in rows) if row is not None]

    @staticmethod
    def list_ledger_items(store: Store, program: str, *, status: str | None = None,
                          item_kind: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """Ledger items for one program, newest first; zero writes."""
        CardsStore.require_migrated(store)
        handle = anchor_point(program, "program")
        count = _positive_limit(limit)
        where = ["program = ?"]
        args: list[Any] = [handle]
        if status is not None:
            where.append("status = ?")
            args.append(_choice(status, "status", ITEM_STATUSES))
        if item_kind is not None:
            where.append("item_kind = ?")
            args.append(_choice(item_kind, "item_kind", ITEM_KINDS))
        rows = store.read(
            "SELECT * FROM prog_ledger_items WHERE " + " AND ".join(where) +
            " ORDER BY updated_at DESC, item_id ASC LIMIT ?",
            (*args, count),
        )
        return [_decode_payload(row) for row in (_row(row) for row in rows) if row is not None]
