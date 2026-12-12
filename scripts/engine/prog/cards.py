"""The program cards, their Owed items and those items' owners (Tail Packet 3 §3.2): ``prog.cards``.

What a caller learns:

- ``CardsStore(store)`` is the one writer of ``prog_cards_meta``, ``prog_cards``, ``prog_owed`` and
  ``prog_owed_owners``; it applies ``prog.cards`` on a writable store and never touches ``prog_records``,
  ``prog_boom_*`` or the W4-D ``prog.bookkeeping`` tables.
- ``prog_cards_meta['migrated_at']`` is the fail-closed cutover gate: every writer and every reader calls
  ``require_migrated`` first, so an unmigrated store raises ``CardsNotMigrated`` (``cards_migration_pending``, exit 75)
  instead of answering empty or writing.
- Every mutation is one literal ``"prog"`` transaction with a compare-and-set ``version`` (``ProgConflict``) and its
  ``prog.card_changed`` / ``prog.owed_changed`` fact in the same transaction.
- The readers are static and SQL-only: ``needs_you_owed`` selects open Owed items that have a ``dan`` owner, and no
  statement here extracts a value out of a JSON column (every queried field is a typed column).
- Passive Seal requests are one all-or-none group on the card, never operational ``prog_records`` queue entries.
- ``project_card`` attaches that group without SQL; ``render_card_markdown`` presents it between Result and Owed.
"""
from __future__ import annotations

import math
import re
import sqlite3
import time
from typing import Any, Callable, Iterable, Mapping, Sequence

from actors_vocab import format_owed_prefix, normalize_owed_owners
from anchor_ids import parse_handle

from ..store import ProgConflict, ProgInvalidRecord, ProgNotFound, ProgNotMigrated, Store, WriteRefused

SCHEMA_NAME = "prog.cards"

CARD_KINDS: tuple[str, ...] = ("full", "quick")
PURPOSE_WHYS: tuple[str, ...] = ("initial", "steered", "discovery", "backfill")
RESULT_STATES: tuple[str, ...] = ("done", "halted", "running")
OWED_ACTION_KINDS: tuple[str, ...] = ("seal_only", "decision", "review", "action", "other")
OWED_STATES: tuple[str, ...] = ("open", "done", "withdrawn")
OWED_URGENCIES: tuple[str, ...] = ("immediate", "batch")

MIGRATED_KEY = "migrated_at"

_UNSET = object()

# The one AP shape the CHECK constraints carry: a bracketed core of at least three ASCII alphanumerics.
_AP_CHECK = ("substr({column}, 1, 4) = '[ap:' AND substr({column}, -1, 1) = ']' AND length({column}) >= 7")
_CORE = re.compile(r"[A-Za-z0-9]{3,}")

CARDS_SCHEMA: tuple = (
    (
        "CREATE TABLE IF NOT EXISTS prog_cards_meta ("
        "key TEXT PRIMARY KEY, "
        "value TEXT NOT NULL)",

        "CREATE TABLE IF NOT EXISTS prog_cards ("
        "program TEXT PRIMARY KEY CHECK(" + _AP_CHECK.format(column="program") + "), "
        "card_ap TEXT NULL CHECK(card_ap IS NULL OR (" + _AP_CHECK.format(column="card_ap") + ")), "
        "kind TEXT NOT NULL CHECK(kind IN ('full', 'quick')), "
        "purpose_text TEXT, "
        "purpose_rev INTEGER NULL CHECK(purpose_rev IS NULL OR purpose_rev >= 1), "
        "purpose_why TEXT NULL CHECK(purpose_why IS NULL OR purpose_why IN "
        "('initial', 'steered', 'discovery', 'backfill')), "
        "purpose_at REAL, "
        "purpose_by TEXT, "
        "progress_text TEXT, "
        "progress_at REAL, "
        "progress_by TEXT, "
        "result_state TEXT NULL CHECK(result_state IS NULL OR result_state IN ('done', 'halted', 'running')), "
        "result_text TEXT, "
        "result_report_ap TEXT NULL CHECK(result_report_ap IS NULL OR ("
        + _AP_CHECK.format(column="result_report_ap") + ")), "
        "result_no_report_reason TEXT, "
        "result_at REAL, "
        "result_by TEXT, "
        "seal_request_why TEXT NULL, "
        "seal_request_at REAL NULL, "
        "seal_request_by TEXT NULL, "
        "last_rendered_sha256 TEXT, "
        "updated_at REAL NOT NULL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "CHECK("
        "(seal_request_why IS NULL AND seal_request_at IS NULL AND seal_request_by IS NULL) "
        "OR ("
        "seal_request_why IS NOT NULL AND length(trim(seal_request_why)) > 0 "
        "AND seal_request_at IS NOT NULL "
        "AND seal_request_by IS NOT NULL AND length(trim(seal_request_by)) > 0"
        ")))",

        "CREATE TABLE IF NOT EXISTS prog_owed ("
        "program TEXT NOT NULL REFERENCES prog_cards(program) ON DELETE CASCADE, "
        "owed_id TEXT NOT NULL CHECK(length(trim(owed_id)) > 0), "
        "action_kind TEXT NOT NULL CHECK(action_kind IN ('seal_only', 'decision', 'review', 'action', 'other')), "
        "text TEXT NOT NULL CHECK(length(trim(text)) > 0), "
        "state TEXT NOT NULL CHECK(state IN ('open', 'done', 'withdrawn')), "
        "urgency TEXT NOT NULL DEFAULT 'batch' CHECK(urgency IN ('immediate', 'batch')), "
        "source_ref TEXT, "
        "created_at REAL NOT NULL, "
        "updated_at REAL NOT NULL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "PRIMARY KEY(program, owed_id))",

        "CREATE INDEX IF NOT EXISTS prog_owed_state_idx ON prog_owed(program, state)",

        "CREATE TABLE IF NOT EXISTS prog_owed_owners ("
        "program TEXT NOT NULL, "
        "owed_id TEXT NOT NULL, "
        "actor TEXT NOT NULL CHECK(actor IN "
        "('dan', 'manager', 'conductor', 'desk', 'worker', 'allocator', 'watch')), "
        "PRIMARY KEY(program, owed_id, actor), "
        "FOREIGN KEY(program, owed_id) REFERENCES prog_owed(program, owed_id) ON DELETE CASCADE)",

        "CREATE INDEX IF NOT EXISTS prog_owed_owners_actor_idx ON prog_owed_owners(actor, program)",
    ),
)


class CardsNotMigrated(ProgNotMigrated):
    """``prog.cards`` is not migrated yet (``prog_cards_meta['migrated_at']`` unset): every writer and every reader
    refuses with zero side effects (CLI exit 75, ``code = 'cards_migration_pending'``), never an empty answer."""

    code = "cards_migration_pending"
    exit_code = 75


def ensure(store: Store) -> int:
    """Apply ``prog.cards``; on a ``Store.reader()`` verify the version and never write."""
    if getattr(store, "read_only", False):
        rows = store.read("SELECT version FROM engine_schema WHERE name = ?", (SCHEMA_NAME,))
        if rows and int(rows[0][0]) >= len(CARDS_SCHEMA):
            return int(rows[0][0])
        raise WriteRefused(f"{SCHEMA_NAME} is not applied and a read-only store cannot apply it")
    return store.schema(SCHEMA_NAME, CARDS_SCHEMA)


def anchor_point(value: Any, field: str = "handle") -> str:
    """The one stored AP spelling ``[ap:CORE]``, or ``ProgInvalidRecord`` for anything that is not an Anchor Point."""
    try:
        handle = parse_handle(value)
    except (TypeError, ValueError):
        handle = None
    if handle is None or handle.kind != "ap":
        raise ProgInvalidRecord(f"{field} must be an Anchor Point handle such as [ap:CORE], not {value!r}")
    return handle.canonical


def program_handle(value: Any) -> str:
    """A program as ``[ap:CORE]``: a bracketed AP handle or a bare core (the card caches' own spelling)."""
    if isinstance(value, str) and _CORE.fullmatch(value.strip()):
        return f"[ap:{value.strip().upper()}]"
    return anchor_point(value, "program")


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProgInvalidRecord(f"{field} must be a non-empty string, not {value!r}")
    return value.strip()


def _optional_text(value: Any, field: str) -> str | None:
    if value is None:
        return None
    return _required_text(value, field)


def _choice(value: Any, field: str, allowed: Sequence[str]) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise ProgInvalidRecord(f"{field} {value!r} is not one of {', '.join(allowed)}")
    return value


def _optional_choice(value: Any, field: str, allowed: Sequence[str]) -> str | None:
    return None if value is None else _choice(value, field, allowed)


def _optional_positive_int(value: Any, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ProgInvalidRecord(f"{field} must be a positive integer, not {value!r}")
    return int(value)


def _optional_epoch(value: Any, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ProgInvalidRecord(f"{field} must be a finite epoch-seconds number, not {value!r}")
    return float(value)


def _positive_limit(value: Any, field: str = "limit") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ProgInvalidRecord(f"{field} must be a positive integer, not {value!r}")
    return int(value)


def _seal_request_columns(value: Any) -> dict[str, Any]:
    """Validate the grouped passive Seal part for both live writes and the one-time importer."""
    if value is None:
        return {"seal_request_why": None, "seal_request_at": None, "seal_request_by": None}
    if not isinstance(value, Mapping) or set(value) != {"why", "at", "by"}:
        raise ProgInvalidRecord("seal_request must be None or a mapping with exactly why, at, and by")
    text = {}
    for field in ("why", "by"):
        raw = value[field]
        normalized = _required_text(raw, f"seal_request.{field}")
        if "\n" in raw or "\r" in raw:
            raise ProgInvalidRecord(f"seal_request.{field} must be a single line")
        text[field] = normalized
    at = _optional_epoch(value["at"], "seal_request.at")
    if at is None:
        raise ProgInvalidRecord("seal_request.at must be a finite epoch-seconds number, not None")
    return {"seal_request_why": text["why"], "seal_request_at": at, "seal_request_by": text["by"]}


def _row(row: Any) -> dict[str, Any] | None:
    return None if row is None else {key: row[key] for key in row.keys()}


def _open_owners(tx: Any, program: str, owed_id: str) -> list[str]:
    rows = tx.execute(
        "SELECT actor FROM prog_owed_owners WHERE program = ? AND owed_id = ? ORDER BY actor", (program, owed_id)
    ).fetchall()
    return [row["actor"] for row in rows]


# @beacon[
#   id=engine-prog@CardsStore,
#   slice_labels=opc-cards-reports,opc-engine,opc-program-core,
#   kind=ast,
#   comment=Sole CAS SQLite writer for cards and Owed owners with one atomic multi-mutation commit and shared transaction helpers; all inputs validate before BEGIN, conflicts roll back rows and events, and passive Seal projection and Dan-only Needs you remain migration-gated.,
# ]
class CardsStore:
    """CAS cards and Owed owners, individually or atomically, with passive Seal and SQL-only readers."""

    MIGRATED_KEY = MIGRATED_KEY

    def __init__(self, store: Store, *, clock: Callable[[], float] = time.time):
        self.store = store
        self.clock = clock
        ensure(store)

    # ------------------------------------------------------------------ schema and gate

    @staticmethod
    def is_migrated(store: Store) -> bool:
        """Whether ``prog_cards_meta['migrated_at']`` holds a finite epoch stamp; zero writes."""
        try:
            rows = store.read("SELECT value FROM prog_cards_meta WHERE key = ?", (MIGRATED_KEY,))
        except sqlite3.OperationalError:   # the cards tables are not admitted yet
            return False
        if not rows:
            return False
        try:
            value = float(str(rows[0][0]).strip())
        except (TypeError, ValueError):
            return False
        return math.isfinite(value)

    @staticmethod
    def require_migrated(store: Store) -> str:
        """The recorded ``migrated_at`` stamp, or ``CardsNotMigrated`` with zero side effects."""
        try:
            rows = store.read("SELECT value FROM prog_cards_meta WHERE key = ?", (MIGRATED_KEY,))
        except sqlite3.OperationalError:   # an unmigrated store may not carry the cards tables at all
            rows = []
        if rows:
            value = str(rows[0][0] or "").strip()
            try:
                stamp = float(value)
            except ValueError:
                stamp = None
            if stamp is not None and math.isfinite(stamp):
                return value
        raise CardsNotMigrated(
            "prog cards not migrated (cards_migration_pending, exit 75); run oc.sh room cards migrate --apply")

    # ------------------------------------------------------------------ card writer

    def upsert_card(self, program: str, *, kind: str, card_ap: Any = _UNSET, purpose_text: Any = _UNSET,
                    purpose_rev: Any = _UNSET, purpose_why: Any = _UNSET, purpose_at: Any = _UNSET,
                    purpose_by: Any = _UNSET, progress_text: Any = _UNSET, progress_at: Any = _UNSET,
                    progress_by: Any = _UNSET, result_state: Any = _UNSET, result_text: Any = _UNSET,
                    result_report_ap: Any = _UNSET, result_no_report_reason: Any = _UNSET,
                    result_at: Any = _UNSET, result_by: Any = _UNSET, last_rendered_sha256: Any = _UNSET,
                    seal_request: Any = _UNSET,
                    updated_at: float | None = None, expected_version: int | None = None) -> dict[str, Any]:
        """Insert or update one card; ``expected_version`` is the compare-and-set guard.

        An optional argument left unpassed keeps its stored value on an update; passing it (even ``None``) writes
        that value. The row's ``version`` starts at 1 and is bumped by every update, and one ``prog.card_changed``
        fact commits in the same transaction. ``seal_request`` follows the same preserve / clear semantics, with
        its ``why``, ``at`` and ``by`` validated and written as one indivisible passive group.
        """
        CardsStore.require_migrated(self.store)
        handle = program_handle(program)
        values = self._card_values(
            kind=kind, card_ap=card_ap, purpose_text=purpose_text, purpose_rev=purpose_rev,
            purpose_why=purpose_why, purpose_at=purpose_at, purpose_by=purpose_by, progress_text=progress_text,
            progress_at=progress_at, progress_by=progress_by, result_state=result_state, result_text=result_text,
            result_report_ap=result_report_ap, result_no_report_reason=result_no_report_reason,
            result_at=result_at, result_by=result_by, last_rendered_sha256=last_rendered_sha256,
            seal_request=seal_request)
        stamp = float(self.clock()) if updated_at is None else _optional_epoch(updated_at, "updated_at")
        with self.store.write("prog") as tx:
            return self._upsert_card_tx(tx, handle, values, stamp, expected_version)

    @staticmethod
    def _card_values(*, kind: str, card_ap: Any = _UNSET, purpose_text: Any = _UNSET,
                     purpose_rev: Any = _UNSET, purpose_why: Any = _UNSET, purpose_at: Any = _UNSET,
                     purpose_by: Any = _UNSET, progress_text: Any = _UNSET, progress_at: Any = _UNSET,
                     progress_by: Any = _UNSET, result_state: Any = _UNSET, result_text: Any = _UNSET,
                     result_report_ap: Any = _UNSET, result_no_report_reason: Any = _UNSET,
                     result_at: Any = _UNSET, result_by: Any = _UNSET, last_rendered_sha256: Any = _UNSET,
                     seal_request: Any = _UNSET) -> dict[str, Any]:
        """Validate supplied card fields in memory; omitted fields preserve their stored values."""
        values: dict[str, Any] = {"kind": _choice(kind, "kind", CARD_KINDS)}
        if card_ap is not _UNSET:
            values["card_ap"] = None if card_ap is None else anchor_point(card_ap, "card_ap")
        if purpose_text is not _UNSET:
            values["purpose_text"] = _optional_text(purpose_text, "purpose_text")
        if purpose_rev is not _UNSET:
            values["purpose_rev"] = _optional_positive_int(purpose_rev, "purpose_rev")
        if purpose_why is not _UNSET:
            values["purpose_why"] = _optional_choice(purpose_why, "purpose_why", PURPOSE_WHYS)
        if purpose_at is not _UNSET:
            values["purpose_at"] = _optional_epoch(purpose_at, "purpose_at")
        if purpose_by is not _UNSET:
            values["purpose_by"] = _optional_text(purpose_by, "purpose_by")
        if progress_text is not _UNSET:
            values["progress_text"] = _optional_text(progress_text, "progress_text")
        if progress_at is not _UNSET:
            values["progress_at"] = _optional_epoch(progress_at, "progress_at")
        if progress_by is not _UNSET:
            values["progress_by"] = _optional_text(progress_by, "progress_by")
        if result_state is not _UNSET:
            values["result_state"] = _optional_choice(result_state, "result_state", RESULT_STATES)
        if result_text is not _UNSET:
            values["result_text"] = _optional_text(result_text, "result_text")
        if result_report_ap is not _UNSET:
            values["result_report_ap"] = (
                None if result_report_ap is None else anchor_point(result_report_ap, "result_report_ap"))
        if result_no_report_reason is not _UNSET:
            values["result_no_report_reason"] = _optional_text(result_no_report_reason, "result_no_report_reason")
        if result_at is not _UNSET:
            values["result_at"] = _optional_epoch(result_at, "result_at")
        if result_by is not _UNSET:
            values["result_by"] = _optional_text(result_by, "result_by")
        if last_rendered_sha256 is not _UNSET:
            values["last_rendered_sha256"] = _optional_text(last_rendered_sha256, "last_rendered_sha256")
        if seal_request is not _UNSET:
            values.update(_seal_request_columns(seal_request))
        return values

    @staticmethod
    def _upsert_card_tx(tx, handle, values, stamp, expected_version):
        existing = tx.execute("SELECT * FROM prog_cards WHERE program = ?", (handle,)).fetchone()
        if existing is None:
            if expected_version is not None:
                raise ProgConflict(f"no card for {handle} at version {int(expected_version)}")
            columns = {"program": handle, **values, "updated_at": stamp, "version": 1}
            tx.execute(
                "INSERT INTO prog_cards(" + ", ".join(columns) + ") "
                "VALUES (" + ", ".join("?" for _ in columns) + ")",
                tuple(columns.values()),
            )
            version = 1
        else:
            current = int(existing["version"])
            if expected_version is not None and int(expected_version) != current:
                raise ProgConflict(
                    f"card version conflict for {handle}: expected {int(expected_version)}, found {current}")
            assignments = ", ".join(f"{column} = ?" for column in values)
            tx.execute(
                f"UPDATE prog_cards SET {assignments}, updated_at = ?, version = version + 1 "
                "WHERE program = ? AND version = ?",
                (*values.values(), stamp, handle, current),
            )
            version = current + 1
        tx.event("prog.card_changed", program=handle, subject=handle,
                 body={"version": version, "kind": values["kind"]})
        card = _row(tx.execute("SELECT * FROM prog_cards WHERE program = ?", (handle,)).fetchone())
        assert card is not None
        return CardsStore.project_card(card)

    # ------------------------------------------------------------------ Owed writers

    def put_owed(self, program: str, owed_id: str, *, action_kind: str, text: str, owners: Iterable[str],
                 state: str = "open", urgency: str = "batch", source_ref: str | None = None,
                 created_at: float | None = None, now: float | None = None,
                 expected_version: int | None = None) -> dict[str, Any]:
        """Insert or update one Owed item and replace its owner rows; one ``prog.owed_changed`` fact."""
        CardsStore.require_migrated(self.store)
        handle = program_handle(program)
        values = self._owed_values(
            owed_id, action_kind=action_kind, text=text, owners=owners, state=state, urgency=urgency,
            source_ref=source_ref, created_at=created_at, now=now)
        with self.store.write("prog") as tx:
            return self._put_owed_tx(tx, handle, values, expected_version)

    def _owed_values(self, owed_id, *, action_kind, text, owners, state="open", urgency="batch",
                     source_ref=None, created_at=None, now=None):
        """Validate one Owed upsert in memory using the individual writer's existing rules."""
        identity = _required_text(owed_id, "owed_id")
        action_kind = _choice(action_kind, "action_kind", OWED_ACTION_KINDS)
        body_text = _required_text(text, "text")
        state = _choice(state, "state", OWED_STATES)
        urgency = _choice(urgency, "urgency", OWED_URGENCIES)
        normalized = normalize_owed_owners(owners)
        reference = _optional_text(source_ref, "source_ref")
        stamp = float(self.clock()) if now is None else _optional_epoch(now, "now")
        first_seen = stamp if created_at is None else _optional_epoch(created_at, "created_at")
        return dict(owed_id=identity, action_kind=action_kind, text=body_text, state=state, urgency=urgency,
                    owners=list(normalized), source_ref=reference, created_at=first_seen, updated_at=stamp)

    @staticmethod
    def _put_owed_tx(tx, handle, values, expected_version):
        identity, stamp = values["owed_id"], values["updated_at"]
        existing = tx.execute(
            "SELECT * FROM prog_owed WHERE program = ? AND owed_id = ?", (handle, identity)).fetchone()
        if existing is None:
            if expected_version is not None:
                raise ProgConflict(f"no Owed item {handle}/{identity} at version {int(expected_version)}")
            tx.execute(
                "INSERT INTO prog_owed(program, owed_id, action_kind, text, state, urgency, source_ref, "
                "created_at, updated_at, version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
                (handle, identity, values["action_kind"], values["text"], values["state"], values["urgency"],
                 values["source_ref"], values["created_at"], stamp),
            )
            version = 1
        else:
            current = int(existing["version"])
            if expected_version is not None and int(expected_version) != current:
                raise ProgConflict(
                    f"Owed version conflict for {handle}/{identity}: expected {int(expected_version)}, found {current}")
            tx.execute(
                "UPDATE prog_owed SET action_kind = ?, text = ?, state = ?, urgency = ?, source_ref = ?, "
                "updated_at = ?, version = version + 1 WHERE program = ? AND owed_id = ? AND version = ?",
                (values["action_kind"], values["text"], values["state"], values["urgency"], values["source_ref"],
                 stamp, handle, identity, current),
            )
            version = current + 1
        tx.execute("DELETE FROM prog_owed_owners WHERE program = ? AND owed_id = ?", (handle, identity))
        for actor in values["owners"]:
            tx.execute(
                "INSERT INTO prog_owed_owners(program, owed_id, actor) VALUES (?, ?, ?)",
                (handle, identity, actor),
            )
        tx.event("prog.owed_changed", program=handle, subject=identity,
                 body={"owed_id": identity, "state": values["state"], "owners": values["owners"], "version": version})
        stored = _row(tx.execute(
            "SELECT * FROM prog_owed WHERE program = ? AND owed_id = ?", (handle, identity)).fetchone())
        assert stored is not None
        stored["owners"] = list(values["owners"])
        return stored

    def close_owed(self, program: str, owed_id: str, *, state: str = "done", now: float | None = None,
                   expected_version: int | None = None) -> dict[str, Any]:
        """Close one Owed item as ``done`` or ``withdrawn``; one ``prog.owed_changed`` fact."""
        CardsStore.require_migrated(self.store)
        handle = program_handle(program)
        identity = _required_text(owed_id, "owed_id")
        state = _choice(state, "state", ("done", "withdrawn"))
        stamp = float(self.clock()) if now is None else _optional_epoch(now, "now")

        with self.store.write("prog") as tx:
            return self._close_owed_tx(tx, handle, identity, state, stamp, expected_version)

    @staticmethod
    def _close_owed_tx(tx, handle, identity, state, stamp, expected_version):
        existing = tx.execute(
            "SELECT * FROM prog_owed WHERE program = ? AND owed_id = ?", (handle, identity)).fetchone()
        if existing is None:
            raise ProgNotFound(f"no Owed item {handle}/{identity}")
        current = int(existing["version"])
        if expected_version is not None and int(expected_version) != current:
            raise ProgConflict(
                f"Owed version conflict for {handle}/{identity}: expected {int(expected_version)}, found {current}")
        tx.execute(
            "UPDATE prog_owed SET state = ?, updated_at = ?, version = version + 1 "
            "WHERE program = ? AND owed_id = ? AND version = ?",
            (state, stamp, handle, identity, current),
        )
        owners = _open_owners(tx, handle, identity)
        tx.event("prog.owed_changed", program=handle, subject=identity,
                 body={"owed_id": identity, "state": state, "owners": owners, "version": current + 1})
        stored = _row(tx.execute(
            "SELECT * FROM prog_owed WHERE program = ? AND owed_id = ?", (handle, identity)).fetchone())
        assert stored is not None
        stored["owners"] = owners
        return stored

    # @beacon[
    #   id=engine-prog@CardsStore.commit_card,
    #   slice_labels=opc-cards-reports,opc-engine,
    #   kind=ast,
    #   comment=Validate the complete Card and observed Owed mutation plan before one prog transaction; shared CAS helpers commit the card, withdrawals, puts, closes, owners and events together or roll everything back without Workflowy I/O.,
    # ]
    def commit_card(self, program: str, *, kind: str, clear_open_owed: Sequence[Mapping[str, Any]] = (),
                    owed_puts: Sequence[Mapping[str, Any]] = (), owed_closes: Sequence[Mapping[str, Any]] = (),
                    updated_at: float | None = None, expected_version: int | None = None,
                    **card_fields: Any) -> dict[str, Any]:
        """Atomically commit a Card and its complete Owed plan, returning the stored Card.

        ``clear_open_owed`` carries the caller's observed open rows as ``owed_id`` / ``expected_version``
        mappings; those rows become withdrawn before puts and done closes. All field validation is in memory
        before BEGIN. Missing rows, stale CAS, or any error roll back rows, owners and events together.
        """
        CardsStore.require_migrated(self.store)
        handle = program_handle(program)
        expected_version = _optional_positive_int(expected_version, "expected_version")
        stamp = _optional_epoch(self.clock() if updated_at is None else updated_at, "updated_at")
        try:
            values = self._card_values(kind=kind, **card_fields)
            puts, clears, closes = [], [], []
            for items, prepared, clear in ((clear_open_owed, clears, True), (owed_closes, closes, False)):
                if isinstance(items, (str, bytes, Mapping)) or not isinstance(items, Sequence):
                    raise ProgInvalidRecord("Owed closes must be a sequence of mappings")
                for item in items:
                    if not isinstance(item, Mapping) or set(item) - {"owed_id", "expected_version"}:
                        raise ProgInvalidRecord("an Owed close needs owed_id and optional expected_version")
                    identity = _required_text(item.get("owed_id"), "owed_id")
                    version = _optional_positive_int(item.get("expected_version"), "expected_version")
                    if clear and version is None:
                        raise ProgInvalidRecord("an open Owed withdrawal needs its observed expected_version")
                    prepared.append((identity, version))
            if isinstance(owed_puts, (str, bytes, Mapping)) or not isinstance(owed_puts, Sequence):
                raise ProgInvalidRecord("owed_puts must be a sequence of mappings")
            for item in owed_puts:
                if not isinstance(item, Mapping):
                    raise ProgInvalidRecord("an Owed put must be a mapping")
                fields = dict(item)
                version = _optional_positive_int(fields.pop("expected_version", None), "expected_version")
                fields.setdefault("now", stamp)
                puts.append((self._owed_values(**fields), version))
        except (TypeError, ValueError) as error:
            raise ProgInvalidRecord(str(error)) from None
        with self.store.write("prog") as tx:
            card = self._upsert_card_tx(tx, handle, values, stamp, expected_version)
            for identity, version in clears:
                self._close_owed_tx(tx, handle, identity, "withdrawn", stamp, version)
            for item, version in puts:
                self._put_owed_tx(tx, handle, item, version)
            for identity, version in closes:
                self._close_owed_tx(tx, handle, identity, "done", stamp, version)
        return card

    # ------------------------------------------------------------------ readers

    @staticmethod
    def project_card(row: Mapping[str, Any]) -> dict[str, Any]:
        """Preserve every flat column and attach the grouped passive Seal request; zero SQL."""
        card = dict(row)
        card["seal_request"] = (
            {"why": card["seal_request_why"], "at": float(card["seal_request_at"]), "by": card["seal_request_by"]}
            if card.get("seal_request_why") is not None else None)
        return card

    @staticmethod
    def needs_you_owed(store: Store, program: str) -> list[dict[str, Any]]:
        """Dan's ``Needs you`` items: open Owed rows of ``program`` that carry a ``dan`` owner, oldest first."""
        CardsStore.require_migrated(store)
        handle = program_handle(program)
        rows = store.read(
            "SELECT o.program, o.owed_id, o.action_kind, o.text, o.urgency, o.source_ref "
            "FROM prog_owed o "
            "WHERE o.program = ? AND o.state = 'open' "
            "AND EXISTS (SELECT 1 FROM prog_owed_owners ow "
            "WHERE ow.program = o.program AND ow.owed_id = o.owed_id AND ow.actor = 'dan') "
            "ORDER BY o.created_at ASC, o.owed_id ASC",
            (handle,),
        )
        found = [_row(row) for row in rows]
        owners = store.read(
            "SELECT owed_id, actor FROM prog_owed_owners WHERE program = ? ORDER BY owed_id, actor", (handle,))
        by_item: dict[str, list[str]] = {}
        for row in owners:
            by_item.setdefault(row["owed_id"], []).append(row["actor"])
        for item in found:
            assert item is not None
            item["owners"] = by_item.get(item["owed_id"], [])
        return [item for item in found if item is not None]

    @staticmethod
    def get_card(store: Store, program: str) -> dict[str, Any] | None:
        """One card with its pure Seal projection, or ``None``; zero writes."""
        CardsStore.require_migrated(store)
        rows = store.read("SELECT * FROM prog_cards WHERE program = ?", (program_handle(program),))
        return CardsStore.project_card(rows[0]) if rows else None

    @staticmethod
    def list_cards(store: Store, *, kind: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """Cards with their pure Seal projection, newest update first; zero writes."""
        CardsStore.require_migrated(store)
        count = _positive_limit(limit)
        if kind is None:
            rows = store.read(
                "SELECT * FROM prog_cards ORDER BY updated_at DESC, program ASC LIMIT ?", (count,))
        else:
            rows = store.read(
                "SELECT * FROM prog_cards WHERE kind = ? ORDER BY updated_at DESC, program ASC LIMIT ?",
                (_choice(kind, "kind", CARD_KINDS), count),
            )
        return [CardsStore.project_card(row) for row in rows]

    @staticmethod
    def list_owed(store: Store, *, program: str | None = None, state: str | None = None,
                  actor: str | None = None, exclude_action_kinds: Iterable[str] = (),
                  limit: int = 100) -> list[dict[str, Any]]:
        """Owed items with their owners, oldest first; the archival blocker uses ``actor='dan'`` and
        ``exclude_action_kinds=('seal_only',)``."""
        CardsStore.require_migrated(store)
        count = _positive_limit(limit)
        where: list[str] = []
        args: list[Any] = []
        if program is not None:
            where.append("o.program = ?")
            args.append(program_handle(program))
        if state is not None:
            where.append("o.state = ?")
            args.append(_choice(state, "state", OWED_STATES))
        if actor is not None:
            actor = normalize_owed_owners([actor])[0]
            where.append(
                "EXISTS (SELECT 1 FROM prog_owed_owners ow WHERE ow.program = o.program "
                "AND ow.owed_id = o.owed_id AND ow.actor = ?)")
            args.append(actor)
        if isinstance(exclude_action_kinds, (str, bytes)):
            raise ProgInvalidRecord("exclude_action_kinds must be an iterable of action kinds, not one string")
        excluded = tuple(exclude_action_kinds or ())
        for entry in excluded:
            _choice(entry, "exclude_action_kinds entry", OWED_ACTION_KINDS)
        if excluded:
            where.append("o.action_kind NOT IN (" + ", ".join("?" for _ in excluded) + ")")
            args.extend(excluded)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        rows = store.read(
            "SELECT r.program, r.owed_id, r.action_kind, r.text, r.state, r.urgency, r.source_ref, "
            "r.created_at, r.updated_at, r.version, ow.actor "
            "FROM (SELECT o.program, o.owed_id, o.action_kind, o.text, o.state, o.urgency, o.source_ref, "
            "o.created_at, o.updated_at, o.version FROM prog_owed o" + clause +
            " ORDER BY o.created_at ASC, o.owed_id ASC LIMIT ?) r "
            "LEFT JOIN prog_owed_owners ow ON ow.program = r.program AND ow.owed_id = r.owed_id "
            "ORDER BY r.program ASC, r.created_at ASC, r.owed_id ASC, ow.actor ASC",
            (*args, count),
        )
        items: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows:
            key = (row["program"], row["owed_id"])
            item = items.get(key)
            if item is None:
                item = {column: row[column] for column in row.keys() if column != "actor"}
                item["owners"] = []
                items[key] = item
            if row["actor"] is not None:
                item["owners"].append(row["actor"])
        return list(items.values())

    @staticmethod
    def render_card_markdown(card: dict[str, Any], owed_items: Sequence[dict[str, Any]] = (),
                             reports: Sequence[dict[str, Any]] = ()) -> str:
        """One-way Markdown, with a passive Seal line between Result and Owed only when requested."""
        lines = [f"📇 Card · {card.get('program')} · {card.get('kind')}"]
        if card.get("purpose_text"):
            revision = f" rev {int(card['purpose_rev'])}" if card.get("purpose_rev") else ""
            why = f" ({card['purpose_why']})" if card.get("purpose_why") else ""
            lines.append(f"Purpose{revision}{why}: {card['purpose_text']}")
        if card.get("progress_text"):
            lines.append(f"Progress: {card['progress_text']}")
        if card.get("result_state") or card.get("result_text"):
            result = " · ".join(part for part in (card.get("result_state"), card.get("result_text")) if part)
            lines.append(f"Result: {result}")
        if seal := card.get("seal_request"):
            lines.append(f"Seal: {seal['why']} · {seal['by']} · at {float(seal['at']):g}")
        if owed_items:
            lines.append("Owed:")
            for item in owed_items:
                owners = item.get("owners") or ()
                prefix = format_owed_prefix(owners) if owners else "Unassigned"
                urgency = " · immediate" if item.get("urgency") == "immediate" else ""
                lines.append(f"- {prefix}: {item.get('text')}{urgency}")
        else:
            lines.append("Owed: none")
        if reports:
            lines.append("Reports:")
            for report in reports:
                lines.append(f"- {report.get('title')} · {report.get('report_ap')}")
        return "\n".join(lines) + "\n"
