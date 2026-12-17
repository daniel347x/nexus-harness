"""The retained program records' one writer and read surface (Unit 5 U5-P12): ``ProgRecords`` over ``prog_records``.

``ProgRecords`` writes only ``prog_records`` for the seven retained ``EXTENDED_KINDS`` (``archive_cut``,
``dev_artifact``, ``dev_artifact_cleanup``, ``curation_checkpoint``, ``tether``, ``carry_container``,
``launch_clearance``) in single-module ``Store.write("prog")`` transactions with compare-and-set ``version``
and strict upfront payload validation. Static readers (``get``, ``list_records``, ``list_typed_records``) work
on both writable ``Store`` and read-only ``Store.reader()`` instances with no migration gate and no cross-module
coupling.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import json
import math
import re
import sqlite3
import time
from typing import Any, Callable, Iterator

from ..store import ProgConflict, ProgError, ProgInvalidRecord, ProgNotFound, ProgNotMigrated, Store, Tx
from .schema import EXTENDED_KINDS, PROG_SCHEMA, SCHEMA_NAME, ensure as ensure_records_schema, validate_body

_AP = re.compile(r"^\[ap:[A-Za-z0-9]{2,}\]$")


def _canon_program(value: Any) -> str:
    """The bracketed canonical program handle, ``[ap:CORE]``; ``ProgInvalidRecord`` for anything else."""
    if not isinstance(value, str):
        raise ProgInvalidRecord(f"a program handle is a string like '[ap:CORE]', not {value!r}")
    text = value.strip()
    if not _AP.fullmatch(text):
        raise ProgInvalidRecord(f"a program handle is a bracketed [ap:ALNUM] core, not {value!r}")
    return "[ap:" + text[4:-1].upper() + "]"


def _validate_kind(kind: Any) -> str:
    if not isinstance(kind, str) or kind not in EXTENDED_KINDS:
        raise ProgInvalidRecord(
            f"{kind!r} is not a retained program record kind (one of {', '.join(EXTENDED_KINDS)})"
        )
    return kind


def _validate_record_id(record_id: Any) -> str:
    if not isinstance(record_id, str) or not record_id.strip():
        raise ProgInvalidRecord("record_id is a non-empty string")
    return record_id


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _load(text: Any) -> dict[str, Any]:
    """Decode one stored JSON object strictly; raise ``ProgInvalidRecord`` rather than defaulting."""
    if not isinstance(text, str):
        raise ProgInvalidRecord(f"stored record body must be a JSON object string, not {type(text).__name__}")
    try:
        parsed = json.loads(text)
    except ValueError as error:
        raise ProgInvalidRecord(f"stored record body is not valid JSON: {error}") from None
    if not isinstance(parsed, dict):
        raise ProgInvalidRecord(f"stored record body must decode to a JSON object, not {type(parsed).__name__}")
    return parsed


def _epoch(value: Any, what: str, *, optional: bool = False) -> float | None:
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ProgInvalidRecord(f"{what} is epoch seconds, not {value!r}")
    return float(value)


def _optional_str(value: Any, what: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ProgInvalidRecord(f"{what} is a non-empty string or None, not {value!r}")
    return value


@dataclass(frozen=True)
class ProgRecord:
    """One ``prog_records`` row as read: its typed columns and its parsed body."""

    program: str
    kind: str
    id: str
    subkind: str | None
    opened_at: float
    ended_at: float | None
    ending: str | None
    due_at: float | None
    body: dict[str, Any]
    updated_at: float
    version: int

    @property
    def open(self) -> bool:
        return self.ended_at is None

    def to_dict(self) -> dict[str, Any]:
        return {
            "program": self.program,
            "kind": self.kind,
            "id": self.id,
            "subkind": self.subkind,
            "opened_at": self.opened_at,
            "ended_at": self.ended_at,
            "ending": self.ending,
            "due_at": self.due_at,
            "body": deepcopy(self.body),
            "updated_at": self.updated_at,
            "version": self.version,
            "open": self.open,
        }


def _record(row: sqlite3.Row) -> ProgRecord:
    return ProgRecord(
        program=row["program"],
        kind=row["kind"],
        id=row["id"],
        subkind=row["subkind"],
        opened_at=row["opened_at"],
        ended_at=row["ended_at"],
        ending=row["ending"],
        due_at=row["due_at"],
        body=_load(row["body"]),
        updated_at=row["updated_at"],
        version=row["version"],
    )


# @beacon[
#   id=prog@ProgRecords,
#   slice_labels=opc-program-core,opc-engine,opc-data-map,
#   kind=ast,
#   comment=Single-module prog_records authority for the seven retained EXTENDED_KINDS: applies prog.records Step 3 via ensure, validates payloads before Store.write('prog') CAS upserts in put_typed_record, and serves gate-free static readers (get, list_records, list_typed_records) on Store and Store.reader.,
# ]
class ProgRecords:
    """Retained ``prog_records`` writer and static reader surface over one engine store."""

    def __init__(self, store: Store, *, clock: Callable[[], float] = time.time):
        self.store = store
        self.clock = clock

    # ------------------------------------------------------------------ schema

    @classmethod
    def ensure(cls, store: Store) -> int:
        """Apply ``prog.records`` Step 3 (floors 3/3); on ``Store.reader()`` verify version without writing."""
        if getattr(store, "read_only", False):
            rows = store.read("SELECT version FROM engine_schema WHERE name = ?", (SCHEMA_NAME,))
            if rows and int(rows[0][0]) >= len(PROG_SCHEMA):
                return int(rows[0][0])
            raise ProgNotMigrated(
                f"{SCHEMA_NAME} is not applied at version {len(PROG_SCHEMA)} and a read-only store cannot apply it"
            )
        return ensure_records_schema(store)

    # ------------------------------------------------------------------ write helpers

    @contextmanager
    def _tx(self, tx: Tx | None) -> Iterator[Tx]:
        """The caller's open transaction when given, else one literal single-module ``"prog"`` write."""
        if tx is not None:
            yield tx
            return
        with self.store.write("prog") as inner:
            yield inner

    def _update_row(
        self,
        tx: Tx,
        program: str,
        kind: str,
        record_id: str,
        version: int,
        *,
        subkind: str | None,
        opened_at: float,
        ended_at: float | None,
        ending: str | None,
        due_at: float | None,
        body: Mapping[str, Any],
        updated_at: float,
    ) -> None:
        """Compare-and-set one existing row; a stale version rolls the enclosing transaction back."""
        cursor = tx.execute(
            "UPDATE prog_records SET subkind = ?, opened_at = ?, ended_at = ?, ending = ?, due_at = ?, body = ?, "
            "updated_at = ?, version = version + 1 "
            "WHERE program = ? AND kind = ? AND id = ? AND version = ?",
            (
                subkind,
                opened_at,
                ended_at,
                ending,
                due_at,
                _dump(body),
                updated_at,
                program,
                kind,
                record_id,
                int(version),
            ),
        )
        if cursor.rowcount != 1:
            raise ProgConflict(f"{program} {kind} {record_id} changed under a stale version; nothing written")

    def _insert_row(
        self,
        tx: Tx,
        program: str,
        kind: str,
        record_id: str,
        *,
        subkind: str | None,
        opened_at: float,
        ended_at: float | None,
        ending: str | None,
        due_at: float | None,
        body: Mapping[str, Any],
        updated_at: float,
    ) -> None:
        tx.execute(
            "INSERT INTO prog_records(program, kind, id, subkind, opened_at, ended_at, ending, due_at, body, "
            "updated_at, version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (program, kind, record_id, subkind, opened_at, ended_at, ending, due_at, _dump(body), updated_at),
        )

    def _row(self, tx: Tx, program: str, kind: str, record_id: str) -> sqlite3.Row | None:
        return tx.execute(
            "SELECT * FROM prog_records WHERE program = ? AND kind = ? AND id = ?",
            (program, kind, record_id),
        ).fetchone()

    # ------------------------------------------------------------------ writer

    # @beacon[
    #   id=prog@put_typed_record,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=Upserts one retained EXTENDED_KINDS row in prog_records: validates program, kind, record_id, typed body, timestamps, optional strings, and expected_version BEFORE opening a single-module Store.write('prog') transaction, then compare-and-sets version and writes with zero cross-module calls.,
    # ]
    def put_typed_record(
        self,
        program: str,
        kind: str,
        record_id: str,
        body: Mapping[str, Any],
        *,
        subkind: str | None = None,
        opened_at: float | None = None,
        ended_at: float | None = None,
        ending: str | None = None,
        due_at: float | None = None,
        expected_version: int | None = None,
        tx: Tx | None = None,
    ) -> ProgRecord:
        """Upsert one typed record of a retained extended ``kind``, validating every input before any SQLite write."""
        handle = _canon_program(program)
        clean_kind = _validate_kind(kind)
        clean_id = _validate_record_id(record_id)
        try:
            clean_body = validate_body(clean_kind, body)
        except ValueError as error:
            raise ProgInvalidRecord(str(error)) from None
        clean_subkind = _optional_str(subkind, "subkind")
        clean_ending = _optional_str(ending, "ending")
        clean_ended_at = _epoch(ended_at, "ended_at", optional=True)
        clean_due_at = _epoch(due_at, "due_at", optional=True)
        if expected_version is not None:
            if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 1:
                raise ProgInvalidRecord(
                    f"expected_version is a positive integer or None, not {expected_version!r}"
                )
        stamp = _epoch(self.clock(), "clock()")
        assert stamp is not None
        opened = stamp if opened_at is None else _epoch(opened_at, "opened_at")
        assert opened is not None
        with self._tx(tx) as cur:
            existing = self._row(cur, handle, clean_kind, clean_id)
            if expected_version is not None and (
                existing is None or int(existing["version"]) != expected_version
            ):
                raise ProgConflict(
                    f"{handle} {clean_kind} {clean_id} changed under expected version {expected_version}; "
                    "nothing written"
                )
            values: dict[str, Any] = {
                "subkind": clean_subkind,
                "opened_at": opened,
                "ended_at": clean_ended_at,
                "ending": clean_ending,
                "due_at": clean_due_at,
                "body": clean_body,
                "updated_at": stamp,
            }
            if existing is None:
                self._insert_row(cur, handle, clean_kind, clean_id, **values)
            else:
                self._update_row(cur, handle, clean_kind, clean_id, int(existing["version"]), **values)
            saved = self._row(cur, handle, clean_kind, clean_id)
            if saved is None:
                raise ProgError(f"{handle} {clean_kind} {clean_id} missing immediately after write")
            return _record(saved)

    # ------------------------------------------------------------------ read helpers (static, reader-safe)

    @staticmethod
    def get(store: Store, program: str, kind: str, record_id: str) -> ProgRecord | None:
        """Read one retained ``prog_records`` row by primary key, or ``None`` if absent."""
        handle = _canon_program(program)
        clean_kind = _validate_kind(kind)
        clean_id = _validate_record_id(record_id)
        rows = store.read(
            "SELECT * FROM prog_records WHERE program = ? AND kind = ? AND id = ?",
            (handle, clean_kind, clean_id),
        )
        return _record(rows[0]) if rows else None

    @staticmethod
    def list_records(
        store: Store,
        program: str | None = None,
        *,
        kind: str | None = None,
        open_only: bool = False,
        limit: int = 20,
        after: tuple[str, str, str] | None = None,
    ) -> tuple[list[ProgRecord], bool]:
        """List retained ``prog_records`` rows ordered by ``(program, kind, id)``, with cursor pagination."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ProgInvalidRecord(f"limit is a positive integer, not {limit!r}")
        where: list[str] = []
        args: list[Any] = []
        if program is not None:
            where.append("program = ?")
            args.append(_canon_program(program))
        if kind is not None:
            where.append("kind = ?")
            args.append(_validate_kind(kind))
        if open_only:
            where.append("ended_at IS NULL")
        if after is not None:
            if (
                not isinstance(after, tuple)
                or len(after) != 3
                or not all(isinstance(part, str) for part in after)
            ):
                raise ProgInvalidRecord(f"after is a 3-string tuple (program, kind, id), not {after!r}")
            first, second, third = after
            where.append("(program > ? OR (program = ? AND (kind > ? OR (kind = ? AND id > ?))))")
            args.extend([first, first, second, second, third])
        sql = "SELECT * FROM prog_records"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY program ASC, kind ASC, id ASC LIMIT ?"
        args.append(limit + 1)
        rows = store.read(sql, args)
        has_more = len(rows) > limit
        return [_record(row) for row in rows[:limit]], has_more

    @staticmethod
    def list_typed_records(
        store: Store,
        kind: str,
        *,
        program: str | None = None,
        open_only: bool = False,
    ) -> list[ProgRecord]:
        """Every retained row of one extended ``kind``, reader-safe, optionally filtered by program and open state."""
        clean_kind = _validate_kind(kind)
        where: list[str] = ["kind = ?"]
        args: list[Any] = [clean_kind]
        if program is not None:
            where.append("program = ?")
            args.append(_canon_program(program))
        if open_only:
            where.append("ended_at IS NULL")
        rows = store.read(
            "SELECT * FROM prog_records WHERE " + " AND ".join(where) + " ORDER BY program ASC, id ASC",
            tuple(args),
        )
        return [_record(row) for row in rows]
