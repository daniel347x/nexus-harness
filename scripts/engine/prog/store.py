"""The program records' one writer and their read surface (W4-B §2.2): ``ProgRecords`` over ``prog_records``.

What a caller learns:

- ``ProgRecords(store, mail=…, docket=…, roles=…, on_seal_hooks=…)``: the one owner of ``prog_meta`` and
  ``prog_records``. Cross-module effects are delegated — ``Mail.send``/``withdraw``/``return_for_seal``,
  ``tenures.end`` and ``Docket.close_for_seal`` — never written here as foreign SQL.
- ``ProgRecords.ensure(store)``: apply ``prog.records`` (or, on a ``Store.reader()``, verify its version without
  writing). ``is_migrated`` / ``require_migrated``: the fail-closed cutover gate over
  ``prog_meta['records_migrated_at']``; every writer and every reader below calls it first, so an unmigrated store
  raises ``ProgNotMigrated`` with zero side effects instead of answering empty.
- The ten read helpers (``get``, ``list_records``, ``card_locals``, ``card_locals_many``,
  ``open_scheduled_wait``, ``seal_get``, ``seals_latest``, ``seals_active``, ``preview_seal``,
  ``seal_queue_status``) are static and work on a writable ``Store`` or a ``Store.reader()`` alike.
- The card-local writers (``record_resume``, ``record_stop``, ``upsert_decision_wait``, ``set_scheduled_wait``,
  ``clear_scheduled_wait``, ``record_milestone``) keep the exact ``ProgramCards`` local shapes; ``set_scheduled_wait``
  and ``clear_scheduled_wait`` commit the wait and its wake in ONE literal ``("prog", "msg")`` transaction.
- ``seal`` commits the atomic four-module seal in ONE literal ``("prog", "seats", "msg", "dk")`` transaction;
  ``reopen`` flips the seal row only; ``queue_mutate`` runs the Seal Queue's read-modify-write inside one ``"prog"``
  transaction. Every mutation of an existing row is compare-and-set on ``version`` and raises ``ProgConflict``,
  rolling the enclosing transaction back wholly; ``milestone`` rows are content-addressed and idempotent.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import re
import secrets
import sqlite3
import time
from typing import Any, Callable, Iterator

from ..store import ProgConflict, ProgError, ProgInvalidRecord, ProgNotFound, ProgNotMigrated, Store, Tx

from .schema import (
    PAUSE_VIAS,
    POLICY_SOURCES,
    PROG_SCHEMA,
    PROGRAM_KINDS,
    RECORD_KINDS,
    SCHEMA_NAME,
    SEAL_OUTCOMES,
    SEAL_REQUEST_ACTIONS,
    SEAL_REQUEST_STATES,
    SEAL_STATES,
    STRIP_POLICY_KEYS,
    WAIT_SUBKINDS,
    validate_body,
)

KEEP_FINISHED = 400          # the Seal Queue keeps this many finished entries, newest first
MIGRATED_KEY = "records_migrated_at"
QUEUE_META_KEY = "seal_queue_meta"


class EngineTypedNotMigrated(ProgNotMigrated):
    """W6-Engine-Typed cutover gate (``prog_meta['engine_typed_migrated_at']``) is unset."""


ENGINE_TYPED_MIGRATED_KEY = "engine_typed_migrated_at"
ENGINE_TYPED_VERIFIED_KEY = "engine_typed_verified_at"
ENGINE_TYPED_GENERATION_KEY = "engine_typed_migration_generation"
ENGINE_TYPED_CUTOVER_DIGESTS_KEY = "engine_typed_cutover_digests"
ENGINE_TYPED_MIRROR_DIGESTS_KEY = "engine_typed_mirror_digests"

_AP = re.compile(r"^\[ap:[A-Za-z0-9]{2,}\]$")
_CORE = re.compile(r"^[A-Za-z0-9]{2,}$")


def _canon_program(value: Any) -> str:
    """The bracketed canonical program handle, ``[ap:CORE]``; ProgInvalidRecord for anything else."""
    if not isinstance(value, str):
        raise ProgInvalidRecord(f"a program handle is a string like '[ap:CORE]', not {value!r}")
    text = value.strip()
    found = _AP.fullmatch(text)
    if not found:
        raise ProgInvalidRecord(f"a program handle is a bracketed [ap:ALNUM] core, not {value!r}")
    return "[ap:" + text[4:-1].upper() + "]"


def _as_program(value: Any) -> str:
    """A program handle from ``[ap:CORE]`` or a bare ``CORE`` (the seal ledger's own spelling)."""
    if isinstance(value, str) and _CORE.fullmatch(value.strip()):
        return "[ap:" + value.strip().upper() + "]"
    return _canon_program(value)


def _core_of(program: str) -> str:
    """The six-character core of a canonical handle."""
    return program[4:-1]


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _load(text: str | None) -> Any:
    return json.loads(text) if text else {}


def _epoch(value: Any, what: str, *, optional: bool = False) -> float | None:
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ProgInvalidRecord(f"{what} is epoch seconds, not {value!r}")
    return float(value)


def _ending(value: Any, what: str) -> dict[str, Any]:
    from ..meta import rules
    if not isinstance(value, Mapping) or value.get("why") not in rules.ENDINGS:
        raise ProgInvalidRecord(f"{what} is a positive ending {{at, why, ref}} whose why is one of "
                                f"{', '.join(rules.ENDINGS)}, not {value!r}")
    ref = value.get("ref")
    if ref is not None and not isinstance(ref, str):
        raise ProgInvalidRecord(f"{what}'s ref is a handle or None, not {ref!r}")
    return {"at": _epoch(value.get("at"), f"{what}'s at", optional=True), "why": value["why"], "ref": ref}


# ------------------------------------------------------------------ canonical UTC and the external-source digests

def _utc_iso(seconds: float) -> str:
    """Epoch seconds as the record writes them: whole seconds ``2026-12-05T14:02:11Z``, fractions with microseconds."""
    moment = datetime.fromtimestamp(float(seconds), timezone.utc)
    if moment.microsecond:
        return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc_epoch(value: Any, what: str, *, optional: bool = False) -> float | None:
    """Epoch seconds from a finite non-bool number or an ISO-8601 instant with a zone; ProgInvalidRecord otherwise."""
    if value is None and optional:
        return None
    if isinstance(value, bool):
        raise ProgInvalidRecord(f"{what} is UTC epoch seconds or an ISO-8601 time, not {value!r}")
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise ProgInvalidRecord(f"{what} is finite UTC epoch seconds, not {value!r}")
        return float(value)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            moment = datetime.fromisoformat(text[:-1] + "+00:00" if text[-1] in "Zz" else text)
        except ValueError:
            raise ProgInvalidRecord(f"{what} is UTC epoch seconds or an ISO-8601 time, not {value!r}") from None
        if moment.tzinfo is None:
            raise ProgInvalidRecord(f"{what} needs a zone (UTC, …Z or an explicit offset), not {value!r}")
        return moment.timestamp()
    raise ProgInvalidRecord(f"{what} is UTC epoch seconds or an ISO-8601 time, not {value!r}")


_PAUSE_LINE = re.compile(r"^program_pause[ \t]*:", re.M)
_PROG_FENCE = re.compile(r"```(?P<info>[^\n`]*)\n(?P<body>.*?)```", re.DOTALL)
_YAML_INFO = ("", "yaml", "yml")


def _program_pause_body(root_note: str | None) -> tuple[str, Any] | None:
    """The raw body and the parsed ``program_pause`` mapping of the one fenced YAML block that declares it."""
    import html
    import yaml
    text = root_note or ""
    for match in _PROG_FENCE.finditer(text):
        if (match.group("info") or "").strip().lower() not in _YAML_INFO:
            continue
        body = match.group("body")
        if not _PAUSE_LINE.search(body):
            continue
        for candidate in (body, html.unescape(body)):
            try:
                parsed = yaml.safe_load(candidate)
            except yaml.YAMLError:
                continue
            if isinstance(parsed, dict) and isinstance(parsed.get("program_pause"), Mapping):
                return body, parsed["program_pause"]
        return body, None
    return None


def pause_source_sha256(root_note: str | None) -> str:
    """The canonical digest of a root note's external ``program_pause`` state: absent, parsed, or raw-but-malformed.

    Order independent (the parsed block is re-dumped canonically), deterministic across ``islands.render_program_pause``
    and a hand edit that says the same thing, and total: a malformed block still yields a stable digest of its raw text,
    so drift is always detectable and never an exception.
    """
    found = _program_pause_body(root_note)
    if found is None:
        return hashlib.sha256(b"absent:program_pause").hexdigest()
    body, parsed = found
    if parsed is not None:
        return hashlib.sha256(_dump({"program_pause": parsed}).encode("utf-8")).hexdigest()
    return hashlib.sha256(("raw:program_pause:" + body.strip()).encode("utf-8")).hexdigest()


def _raw_block(note: str | None, key: str) -> str:
    """The raw text of the first fenced YAML block that declares ``key`` (whole note fallback), stripped."""
    text = note or ""
    for match in _PROG_FENCE.finditer(text):
        body = match.group("body")
        if re.search(rf"(?m)^\s*{re.escape(key)}\s*:", body):
            return body.strip()
    marker = re.search(rf"(?m)^\s*{re.escape(key)}\s*:", text)
    return text[marker.start():].strip() if marker else ""


def _policy_block(note: str | None, key: str) -> Any:
    """One external block as the digest sees it: its parsed mapping, raw text when unparseable, None when absent."""
    from ..meta.policy import _extract_block_status
    status, parsed = _extract_block_status(note or "", key)
    if status == "ok":
        return parsed
    if status == "unparseable":
        return _raw_block(note, key)
    return None


def policy_source_sha256(root_note: str | None, state_note: str | None = None,
                         stage_config_handle: str | None = None,
                         stage_config_note: str | None = None) -> str:
    """The canonical digest of a full program's external policy sources: the root ``policy`` block, the ConductorState
    pointer, the selected StageConfiguration's note and its resolved handle. Total: malformed external YAML hashes its
    raw text, so drift is always detectable and never an exception."""
    state = _policy_block(state_note, "conductor_state")
    pointer = None
    if isinstance(state, Mapping) and isinstance(state.get("conductor_state"), Mapping):
        pointer = state["conductor_state"].get("stage_configuration")
    canonical = None
    if isinstance(stage_config_handle, str):
        try:
            canonical = _canon_program(stage_config_handle)
        except ProgInvalidRecord:
            canonical = None
    payload = {
        "root_policy": _policy_block(root_note, "policy"),
        "conductor_state_sc": pointer,
        "stage_config_handle": canonical,
        "stage_config": _policy_block(stage_config_note, "stage_configuration"),
    }
    return hashlib.sha256(_dump(payload).encode("utf-8")).hexdigest()


def _meta_get(store: Store, key: str) -> str | None:
    """One ``prog_meta`` value, or None when the table is not admitted yet (never a stamp)."""
    try:
        rows = store.read("SELECT value FROM prog_meta WHERE key = ?", (key,))
    except sqlite3.OperationalError:
        return None
    return rows[0][0] if rows else None


def _meta_float(store: Store, key: str) -> float | None:
    """One finite ``prog_meta`` stamp, or None."""
    value = _meta_get(store, key)
    if value is None:
        return None
    try:
        stamp = float(value)
    except (TypeError, ValueError):
        return None
    return stamp if math.isfinite(stamp) else None


def _has_table(source: Any, name: str) -> bool:
    rows = source.read("SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?", (name,))
    return bool(rows)


def _columns(source: Any, table: str) -> set[str]:
    try:
        return {row["name"] for row in source.read(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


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
        return {"program": self.program, "kind": self.kind, "id": self.id, "subkind": self.subkind,
                "opened_at": self.opened_at, "ended_at": self.ended_at, "ending": self.ending,
                "due_at": self.due_at, "body": deepcopy(self.body), "updated_at": self.updated_at,
                "version": self.version, "open": self.open}


@dataclass(frozen=True)
class SealPreview:
    """What sealing a program now would settle, read strictly: nothing here writes."""
    program: str
    already_sealed: bool
    current_seal: dict[str, Any] | None
    open_tenures: tuple[dict[str, Any], ...]
    pending_messages: tuple[dict[str, Any], ...]
    pending_wakes: tuple[dict[str, Any], ...]
    in_flight_messages: tuple[dict[str, Any], ...]
    open_decisions: tuple[dict[str, Any], ...]
    open_desk_cards: tuple[str, ...]
    open_waits: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {"program": self.program, "already_sealed": self.already_sealed,
                "current_seal": deepcopy(self.current_seal),
                "open_tenures": [deepcopy(item) for item in self.open_tenures],
                "pending_messages": [deepcopy(item) for item in self.pending_messages],
                "pending_wakes": [deepcopy(item) for item in self.pending_wakes],
                "in_flight_messages": [deepcopy(item) for item in self.in_flight_messages],
                "open_decisions": [deepcopy(item) for item in self.open_decisions],
                "open_desk_cards": list(self.open_desk_cards),
                "open_waits": [deepcopy(item) for item in self.open_waits]}


@dataclass(frozen=True)
class SealSummary:
    """One committed ``room seal P``: what it settled, atomically."""
    program: str
    outcome: str
    seal_ap: str | None
    sealed_at_ms: int
    already_sealed: bool
    tenures_ended: tuple[int, ...]
    messages_returned: tuple[int, ...]
    wakes_withdrawn: tuple[int, ...]
    return_notices: tuple[int, ...]
    in_flight_messages: tuple[int, ...]
    decisions_closed: tuple[str, ...]
    desk_notice_id: int | None
    waits_closed: tuple[str, ...]
    version: int

    def to_dict(self) -> dict[str, Any]:
        return {"program": self.program, "outcome": self.outcome, "seal_ap": self.seal_ap,
                "sealed_at_ms": self.sealed_at_ms, "already_sealed": self.already_sealed,
                "tenures_ended": list(self.tenures_ended), "messages_returned": list(self.messages_returned),
                "wakes_withdrawn": list(self.wakes_withdrawn), "return_notices": list(self.return_notices),
                "in_flight_messages": list(self.in_flight_messages),
                "decisions_closed": list(self.decisions_closed), "desk_notice_id": self.desk_notice_id,
                "waits_closed": list(self.waits_closed), "version": self.version}


def _record(row: sqlite3.Row) -> ProgRecord:
    return ProgRecord(program=row["program"], kind=row["kind"], id=row["id"], subkind=row["subkind"],
                      opened_at=row["opened_at"], ended_at=row["ended_at"], ending=row["ending"],
                      due_at=row["due_at"], body=_load(row["body"]), updated_at=row["updated_at"],
                      version=row["version"])


class _StoreOrSelfMethod:
    """A gate method callable as ``ProgRecords.f(store)``, ``ProgRecords.f(owner)``, ``owner.f()`` and ``owner.f(store)``."""

    def __init__(self, function: Callable[[Any, Store], Any]):
        self._function = function

    def __get__(self, instance: Any, owner: type | None = None) -> Callable[..., Any]:
        function = self._function

        def bound(store: Any = None) -> Any:
            if isinstance(store, ProgRecords):
                return function(store, store.store)
            if store is not None:
                return function(instance, store)
            if instance is None:
                raise TypeError("this gate needs a Store or a ProgRecords instance")
            return function(instance, instance.store)

        bound.__name__ = getattr(function, "__name__", "gate")
        return bound


# @beacon[
#   id=prog@ProgRecords,
#   slice_labels=opc-program-core,opc-engine,opc-data-map,
#   kind=ast,
#   comment=The sole writer of prog_meta and prog_records: the fail-closed records_migrated_at gate on every writer and every reader, plus the W6-Engine-Typed engine_typed_migrated_at/engine_typed_verified_at gates and cutover/mirror digests; static read helpers that work on Store or Store.reader; the fifteen closed kinds with typed program_config and pause authority writers (SQLite first, prog.config_changed/prog.pause_changed in the same transaction); card-local and seal writers under compare-and-set version, the atomic four-module seal and the Seal Queue read-modify-write, with every cross-module effect delegated to Mail, tenures.end and Docket.close_for_seal.,
# ]
class ProgRecords:
    """The program records over one engine store (W4-B §2.2)."""

    def __init__(self, store: Store, *, mail: Any = None, docket: Any = None, roles: Any = None,
                 clock: Callable[[], float] = time.time,
                 on_seal_hooks: Sequence[Callable[[Tx, str, float], None]] = ()):
        self.store = store
        self.mail = mail
        self.docket = docket
        self.roles = roles
        self.clock = clock
        self._on_seal_hooks = tuple(on_seal_hooks)

    # ------------------------------------------------------------------ schema and the cutover gate

    @classmethod
    def ensure(cls, store: Store) -> int:
        """Apply ``prog.records``; on a ``Store.reader()`` verify the version and never write."""
        if getattr(store, "read_only", False):
            rows = store.read("SELECT version FROM engine_schema WHERE name = ?", (SCHEMA_NAME,))
            if rows and int(rows[0][0]) >= len(PROG_SCHEMA):
                return int(rows[0][0])
            raise ProgNotMigrated(f"{SCHEMA_NAME} is not applied and a read-only store cannot apply it")
        return store.schema(SCHEMA_NAME, PROG_SCHEMA)

    def _is_migrated(self, store: Store) -> bool:
        try:
            rows = store.read("SELECT value FROM prog_meta WHERE key = ?", (MIGRATED_KEY,))
        except sqlite3.OperationalError:   # the program schema is not admitted yet: never migrated
            return False
        if not rows:
            return False
        try:
            value = float(rows[0][0])
        except (TypeError, ValueError):
            return False
        return math.isfinite(value)

    def _require_migrated(self, store: Store) -> float:
        try:
            rows = store.read("SELECT value FROM prog_meta WHERE key = ?", (MIGRATED_KEY,))
        except sqlite3.OperationalError:
            rows = []
        if rows:
            try:
                value = float(rows[0][0])
            except (TypeError, ValueError):
                value = None
            if value is not None and math.isfinite(value):
                return value
        raise ProgNotMigrated("prog_records migration pending (prog_meta['records_migrated_at'] unset)")

    is_migrated = _StoreOrSelfMethod(_is_migrated)
    require_migrated = _StoreOrSelfMethod(_require_migrated)

    def mark_migrated(self, *, at: float | None = None, tx: Tx | None = None) -> float:
        """Record the cutover gate (or re-record it): the one transactional switch every reader waits for."""
        stamp = float(self.clock()) if at is None else float(at)
        sql = ("INSERT OR REPLACE INTO prog_meta(key, value, updated_at) VALUES (?, ?, ?)")
        args = (MIGRATED_KEY, str(float(stamp)), stamp)
        if tx is not None:
            tx.execute(sql, args)
        else:
            with self.store.write("prog") as cur:
                cur.execute(sql, args)
        return stamp

    # ------------------------------------------------------------------ the W6-Engine-Typed gate and digests

    def _engine_typed_migrated_at(self, store: Store) -> float | None:
        """``prog_meta['engine_typed_migrated_at']``: the sole W6-Engine-Typed cutover gate every reader checks."""
        return _meta_float(store, ENGINE_TYPED_MIGRATED_KEY)

    def _engine_typed_verified_at(self, store: Store) -> float | None:
        """``prog_meta['engine_typed_verified_at']``: NULL until ``typed-migrate --verify`` closes the rollout horizon."""
        return _meta_float(store, ENGINE_TYPED_VERIFIED_KEY)

    def _cutover_digests(self, store: Store) -> dict[str, dict[str, Any]]:
        """``prog_meta['engine_typed_cutover_digests']`` as ``{program: {digest: value}}`` (empty when unset)."""
        value = _meta_get(store, ENGINE_TYPED_CUTOVER_DIGESTS_KEY)
        try:
            parsed = json.loads(value) if value else {}
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    engine_typed_migrated_at = _StoreOrSelfMethod(_engine_typed_migrated_at)
    engine_typed_verified_at = _StoreOrSelfMethod(_engine_typed_verified_at)
    cutover_digests = _StoreOrSelfMethod(_cutover_digests)

    def _write_meta_json(self, tx: Tx, key: str, value: Any, stamp: float) -> None:
        tx.execute("INSERT OR REPLACE INTO prog_meta(key, value, updated_at) VALUES (?, ?, ?)",
                   (key, _dump(value), stamp))

    def mark_engine_typed_migrated(self, *, at: float | None = None, generation: str | None = None,
                                   cutover_digests: Mapping[str, Any] | None = None,
                                   tx: Tx | None = None) -> float:
        """Stamp the W6-Engine-Typed cutover gate, and (in the same transaction when given) its generation and the
        exact per-program external digests ``--verify`` compares against."""
        stamp = float(self.clock()) if at is None else float(at)
        with self._tx(tx) as cur:
            cur.execute("INSERT OR REPLACE INTO prog_meta(key, value, updated_at) VALUES (?, ?, ?)",
                        (ENGINE_TYPED_MIGRATED_KEY, str(float(stamp)), stamp))
            if generation is not None:
                cur.execute("INSERT OR REPLACE INTO prog_meta(key, value, updated_at) VALUES (?, ?, ?)",
                            (ENGINE_TYPED_GENERATION_KEY, str(generation), stamp))
            if cutover_digests is not None:
                self._write_meta_json(cur, ENGINE_TYPED_CUTOVER_DIGESTS_KEY, dict(cutover_digests), stamp)
        return stamp

    def mark_engine_typed_verified(self, *, at: float | None = None, tx: Tx | None = None) -> float:
        """Stamp ``engine_typed_verified_at``: only a green ``typed-migrate --verify`` reaches this writer."""
        stamp = float(self.clock()) if at is None else float(at)
        with self._tx(tx) as cur:
            cur.execute("INSERT OR REPLACE INTO prog_meta(key, value, updated_at) VALUES (?, ?, ?)",
                        (ENGINE_TYPED_VERIFIED_KEY, str(float(stamp)), stamp))
        return stamp

    def set_cutover_digests(self, digests: Mapping[str, Any], *, tx: Tx | None = None) -> None:
        """Replace the exact per-program external digests ``--verify`` compares against (P2's migrator)."""
        stamp = float(self.clock())
        with self._tx(tx) as cur:
            self._write_meta_json(cur, ENGINE_TYPED_CUTOVER_DIGESTS_KEY, dict(digests), stamp)

    def set_mirror_digest(self, program: str, kind: str, digest_sha256: str, *, tx: Tx | None = None) -> None:
        """Record the digest of the Workflowy mirror block this program's last one-way write left in place."""
        handle = _canon_program(program)
        stamp = float(self.clock())
        value = _meta_get(self.store, ENGINE_TYPED_MIRROR_DIGESTS_KEY)
        try:
            parsed = json.loads(value) if value else {}
        except (TypeError, ValueError):
            parsed = {}
        digests = parsed if isinstance(parsed, dict) else {}
        digests.setdefault(handle, {})[str(kind)] = str(digest_sha256)
        with self._tx(tx) as cur:
            self._write_meta_json(cur, ENGINE_TYPED_MIRROR_DIGESTS_KEY, digests, stamp)

    @staticmethod
    def mirror_digest(store: Store, program: str, kind: str) -> str | None:
        """The digest of this program's last one-way mirror write for ``kind``, falling back to the cutover baseline."""
        handle = _canon_program(program)
        try:
            rows = store.read("SELECT value FROM prog_meta WHERE key = ?", (ENGINE_TYPED_MIRROR_DIGESTS_KEY,))
        except sqlite3.OperationalError:
            rows = []
        try:
            parsed = json.loads(rows[0][0]) if rows and rows[0][0] else {}
        except (TypeError, ValueError):
            parsed = {}
        found = (parsed.get(handle) or {}).get(str(kind)) if isinstance(parsed, dict) else None
        if isinstance(found, str) and found:
            return found
        baseline = ProgRecords.cutover_digests(store).get(handle) or {}
        key = "pause_sha256" if kind == "pause" else "policy_sha256"
        value = baseline.get(key)
        return value if isinstance(value, str) and value else None

    # ------------------------------------------------------------------ write helpers

    @contextmanager
    def _tx(self, tx: Tx | None) -> Iterator[Tx]:
        """The caller's open transaction when given, else one literal ``"prog"`` write."""
        if tx is not None:
            yield tx
            return
        with self.store.write("prog") as inner:
            yield inner

    def _update_row(self, tx: Tx, program: str, kind: str, record_id: str, version: int, *,
                    subkind: str | None, opened_at: float, ended_at: float | None, ending: str | None,
                    due_at: float | None, body: Any, updated_at: float) -> None:
        """Compare-and-set one existing row; a stale version rolls the whole enclosing transaction back."""
        cursor = tx.execute(
            "UPDATE prog_records SET subkind = ?, opened_at = ?, ended_at = ?, ending = ?, due_at = ?, body = ?, "
            "updated_at = ?, version = version + 1 "
            "WHERE program = ? AND kind = ? AND id = ? AND version = ?",
            (subkind, opened_at, ended_at, ending, due_at, _dump(body), updated_at, program, kind, record_id,
             int(version)),
        )
        if cursor.rowcount != 1:
            raise ProgConflict(f"{program} {kind} {record_id} changed under a stale version; nothing written")

    def _insert_row(self, tx: Tx, program: str, kind: str, record_id: str, *,
                    subkind: str | None, opened_at: float, ended_at: float | None, ending: str | None,
                    due_at: float | None, body: Any, updated_at: float) -> None:
        tx.execute(
            "INSERT INTO prog_records(program, kind, id, subkind, opened_at, ended_at, ending, due_at, body, "
            "updated_at, version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (program, kind, record_id, subkind, opened_at, ended_at, ending, due_at, _dump(body), updated_at),
        )

    def _row(self, tx: Tx, program: str, kind: str, record_id: str) -> sqlite3.Row | None:
        return tx.execute("SELECT * FROM prog_records WHERE program = ? AND kind = ? AND id = ?",
                          (program, kind, record_id)).fetchone()

    # ------------------------------------------------------------------ read helpers (static, reader-safe)

    @staticmethod
    def get(store: Store, program: str, kind: str, record_id: str) -> ProgRecord | None:
        ProgRecords.require_migrated(store)
        handle = _canon_program(program)
        if kind not in RECORD_KINDS:
            raise ProgInvalidRecord(f"{kind!r} is not a program record kind (one of {', '.join(RECORD_KINDS)})")
        rows = store.read("SELECT * FROM prog_records WHERE program = ? AND kind = ? AND id = ?",
                          (handle, kind, record_id))
        return _record(rows[0]) if rows else None

    @staticmethod
    def list_records(store: Store, program: str | None = None, *, kind: str | None = None,
                     open_only: bool = False, limit: int = 20,
                     after: tuple[str, str, str] | None = None) -> tuple[list[ProgRecord], bool]:
        ProgRecords.require_migrated(store)
        where: list[str] = []
        args: list[Any] = []
        if program is not None:
            where.append("program = ?")
            args.append(_canon_program(program))
        if kind is not None:
            if kind not in RECORD_KINDS:
                raise ProgInvalidRecord(f"{kind!r} is not a program record kind (one of {', '.join(RECORD_KINDS)})")
            where.append("kind = ?")
            args.append(kind)
        if open_only:
            where.append("ended_at IS NULL")
        if after is not None:
            first, second, third = after
            where.append("(program > ? OR (program = ? AND (kind > ? OR (kind = ? AND id > ?))))")
            args.extend([first, first, second, second, third])
        sql = "SELECT * FROM prog_records"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY program ASC, kind ASC, id ASC LIMIT ?"
        args.append(int(limit) + 1)
        rows = store.read(sql, args)
        has_more = len(rows) > int(limit)
        return [_record(row) for row in rows[:int(limit)]], has_more

    @staticmethod
    def _locals_for(store: Any, program: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        resume = store.read("SELECT body FROM prog_records WHERE program = ? AND kind = 'resume' AND id = 'current'",
                            (program,))
        if resume:
            body = _load(resume[0]["body"])
            for key in ("resumed_at", "resumed_how"):
                if key in body:
                    out[key] = body[key]
        stop = store.read("SELECT body FROM prog_records WHERE program = ? AND kind = 'stop' AND id = 'current'",
                          (program,))
        if stop:
            out["stop"] = _load(stop[0]["body"])
        waits = store.read("SELECT body FROM prog_records WHERE program = ? AND kind = 'wait' "
                           "ORDER BY opened_at ASC, id ASC", (program,))
        if waits:
            out["waits"] = [_load(row["body"]) for row in waits]
        milestones = store.read("SELECT body FROM prog_records WHERE program = ? AND kind = 'milestone' "
                                "ORDER BY opened_at ASC, id ASC", (program,))
        if milestones:
            out["milestones"] = [_load(row["body"]) for row in milestones]
        return out

    @staticmethod
    def card_locals(store: Store, program: str) -> dict[str, Any]:
        ProgRecords.require_migrated(store)
        return ProgRecords._locals_for(store, _canon_program(program))

    @staticmethod
    def card_locals_many(store: Store, programs: Sequence[str] | None = None) -> dict[str, dict[str, Any]]:
        ProgRecords.require_migrated(store)
        handles = None if programs is None else [_canon_program(program) for program in programs]
        sql = ("SELECT * FROM prog_records WHERE kind IN ('resume', 'stop', 'wait', 'milestone')")
        args: list[Any] = []
        if handles is not None:
            if not handles:
                return {}
            sql += " AND program IN (" + ",".join("?" * len(handles)) + ")"
            args.extend(handles)
        sql += " ORDER BY program ASC, opened_at ASC, id ASC"
        out: dict[str, dict[str, Any]] = {handle: {} for handle in handles} if handles is not None else {}
        for row in store.read(sql, args):
            bucket = out.setdefault(row["program"], {})
            kind, body = row["kind"], _load(row["body"])
            if kind == "resume":
                for key in ("resumed_at", "resumed_how"):
                    if key in body:
                        bucket[key] = body[key]
            elif kind == "stop":
                bucket["stop"] = body
            elif kind == "wait":
                bucket.setdefault("waits", []).append(body)
            else:
                bucket.setdefault("milestones", []).append(body)
        return out

    @staticmethod
    def open_scheduled_wait(store: Store, program: str) -> ProgRecord | None:
        ProgRecords.require_migrated(store)
        rows = store.read("SELECT * FROM prog_records WHERE program = ? AND kind = 'wait' "
                          "AND subkind = 'scheduled_event' AND ended_at IS NULL "
                          "ORDER BY opened_at DESC LIMIT 1", (_canon_program(program),))
        return _record(rows[0]) if rows else None

    @staticmethod
    def seal_get(store: Store, program: str) -> dict[str, Any] | None:
        ProgRecords.require_migrated(store)
        rows = store.read("SELECT body FROM prog_records WHERE program = ? AND kind = 'seal' AND id = 'current'",
                          (_as_program(program),))
        return _load(rows[0]["body"]) if rows else None

    @staticmethod
    def seals_latest(store: Store, handles=None) -> dict[str, dict[str, Any]]:
        """Latest seals on the supplied connection, optionally by canonical program primary keys."""
        ProgRecords.require_migrated(store)
        wanted = None if handles is None else tuple(dict.fromkeys(_as_program(h) for h in handles))
        if wanted == ():
            return {}
        sql = "SELECT program, body FROM prog_records WHERE kind = 'seal' AND id = 'current'"
        if wanted is not None:
            sql += f" AND program IN ({','.join('?' * len(wanted))})"
        rows = store.read(sql, wanted or ())
        return {_core_of(row["program"]): _load(row["body"]) for row in rows}

    @staticmethod
    def seals_active(store: Store) -> dict[str, dict[str, Any]]:
        ProgRecords.require_migrated(store)
        rows = store.read("SELECT program, body FROM prog_records WHERE kind = 'seal' AND id = 'current' "
                          "AND ending = 'sealed'")
        return {_core_of(row["program"]): _load(row["body"]) for row in rows}

    # @beacon[
    #   id=prog@ProgRecords.preview_seal,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=Everything sealing this program now would settle, read strictly inside one read snapshot: the current seal, open typed waits, open conductor tenure, pending messages and wakes, in-flight messages, open Docket decisions and their active Desk cards — never a write, and absent peer tables simply contribute nothing.,
    # ]
    @staticmethod
    def preview_seal(store: Store, program: str) -> SealPreview:
        """Everything sealing ``program`` now would settle — strictly read inside one snapshot, never a write."""
        ProgRecords.require_migrated(store)
        handle = _canon_program(program)
        with store.read_snapshot() as snap:
            current = snap.read("SELECT * FROM prog_records WHERE program = ? AND kind = 'seal' AND id = 'current'",
                                (handle,))
            current_seal = _load(current[0]["body"]) if current else None
            already = bool(current) and current[0]["ending"] == "sealed"
            waits = tuple(_record(row).to_dict() for row in snap.read(
                "SELECT * FROM prog_records WHERE program = ? AND kind = 'wait' AND ended_at IS NULL "
                "ORDER BY opened_at ASC, id ASC", (handle,)))
            open_tenures: tuple[dict[str, Any], ...] = ()
            if _has_table(snap, "seats_tenures") and {"scope", "role", "state"} <= _columns(snap, "seats_tenures"):
                open_tenures = tuple(dict(row) for row in snap.read(
                    "SELECT * FROM seats_tenures WHERE scope = ? AND role = 'conductor' AND state = 'open'",
                    (f"program:{handle}",)))
            pending_messages: tuple[dict[str, Any], ...] = ()
            pending_wakes: tuple[dict[str, Any], ...] = ()
            in_flight: tuple[dict[str, Any], ...] = ()
            if _has_table(snap, "msg_messages"):
                rows = [dict(row) for row in snap.read(
                    "SELECT * FROM msg_messages WHERE state = 'pending' AND "
                    "(recipient = ? OR (program = ? AND recipient LIKE 'socket:%' AND no_redirect = 0)) "
                    "ORDER BY id ASC", (f"program:{handle}", handle))]
                pending_wakes = tuple(row for row in rows if row["kind"] == "wake")
                pending_messages = tuple(row for row in rows if row["kind"] != "wake")
                in_flight = tuple(dict(row) for row in snap.read(
                    "SELECT * FROM msg_messages WHERE state IN ('delivering', 'uncertain') AND "
                    "(recipient = ? OR (program = ? AND recipient LIKE 'socket:%' AND no_redirect = 0)) "
                    "ORDER BY id ASC", (f"program:{handle}", handle)))
            open_decisions: tuple[dict[str, Any], ...] = ()
            if _has_table(snap, "dk_decisions"):
                open_decisions = tuple(dict(row) for row in snap.read(
                    "SELECT * FROM dk_decisions WHERE program = ? AND state IN ('open', 'applied') "
                    "ORDER BY id ASC", (handle,)))
            open_cards: tuple[str, ...] = ()
            if open_decisions and _has_table(snap, "desk_rulings"):
                keys = [str(item.get("id")) for item in open_decisions if item.get("id") is not None]
                if keys:
                    open_cards = tuple(str(row[0]) for row in snap.read(
                        "SELECT ruling_id FROM desk_rulings WHERE decision_id IN ("
                        + ",".join("?" * len(keys)) + ") AND state = 'active' ORDER BY ruling_id", tuple(keys)))
        return SealPreview(program=handle, already_sealed=already, current_seal=current_seal,
                           open_tenures=open_tenures, pending_messages=pending_messages,
                           pending_wakes=pending_wakes, in_flight_messages=in_flight,
                           open_decisions=open_decisions, open_desk_cards=open_cards, open_waits=waits)

    @staticmethod
    def seal_queue_status(store: Store, *, active_only: bool = False, limit: int | None = None,
                          after: tuple[float, str] | None = None) -> dict[str, Any]:
        ProgRecords.require_migrated(store)
        meta = store.read("SELECT value FROM prog_meta WHERE key = ?", (QUEUE_META_KEY,))
        data: dict[str, Any] = {}
        if meta:
            loaded = _load(meta[0]["value"])
            if isinstance(loaded, dict):
                data = loaded
        where = ["kind = 'seal_request'"]
        args: list[Any] = []
        if active_only:
            where.append("ending IN ('queued', 'running')")
        if after is not None:
            moment, entry_id = after
            where.append("(opened_at > ? OR (opened_at = ? AND id > ?))")
            args.extend([float(moment), float(moment), entry_id])
        sql = "SELECT * FROM prog_records WHERE " + " AND ".join(where) + " ORDER BY opened_at ASC, id ASC"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit) + 1)
        rows = store.read(sql, args)
        has_more = False
        if limit is not None:
            has_more = len(rows) > int(limit)
            rows = rows[:int(limit)]
        return {"paused": data.get("paused"), "deadlines": data.get("deadlines", 0),
                "docks": data.get("docks", 0), "entries": [_load(row["body"]) for row in rows],
                "has_more": has_more}

    # ------------------------------------------------------------------ the card-local writers

    # @beacon[
    #   id=prog@ProgRecords.record_resume,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=Stamp the one resume row under compare-and-set version with ProgramCards.resume's exact monotonic rule: an older stamp writes nothing, a delivery never relabels an accepted resume at the same instant, and the winning kind is the row's ending and subkind.,
    # ]
    def record_resume(self, program: str, *, at: float, how: str, tx: Tx | None = None) -> ProgRecord:
        self.require_migrated()
        if how not in ("accepted", "delivery"):
            raise ProgInvalidRecord(f"a resume's how is accepted or delivery, not {how!r}")
        handle = _canon_program(program)
        stamp = _epoch(at, "a resume's at")
        with self._tx(tx) as cur:
            existing = self._row(cur, handle, "resume", "current")
            prior = _load(existing["body"]).get("resumed_at") if existing is not None else None
            if existing is not None and prior is not None and not (stamp > prior or
                                                                   (stamp == prior and how == "accepted")):
                return _record(existing)
            body = {"resumed_at": max(prior or stamp, stamp), "resumed_how": how}
            now = float(self.clock())
            if existing is None:
                self._insert_row(cur, handle, "resume", "current", subkind=how, opened_at=body["resumed_at"],
                                 ended_at=None, ending=how, due_at=None, body=body, updated_at=now)
            else:
                self._update_row(cur, handle, "resume", "current", existing["version"], subkind=how,
                                 opened_at=body["resumed_at"], ended_at=None, ending=how, due_at=None, body=body,
                                 updated_at=now)
            cur.event("prog.record_changed", at=now, program=handle, module="prog", record_kind="resume",
                      record_id="current")
            return _record(self._row(cur, handle, "resume", "current"))

    # @beacon[
    #   id=prog@ProgRecords.record_stop,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=Record a turn-end stop episode with ProgramCards.stop's exact anchor and idempotency rules, updating the matching open waits' body anchor by compare-and-set in the same prog transaction; a turn end decided twice writes nothing, and mixed anchors are refused before any write.,
    # ]
    def record_stop(self, program: str, *, at: float, identity: Sequence[str], since: float | None, by: str,
                    close: Mapping[str, Any] | None = None, tx: Tx | None = None) -> ProgRecord:
        self.require_migrated()
        handle = _canon_program(program)
        stamp = _epoch(at, "a stop's turn end")
        if stamp < 0:
            raise ProgInvalidRecord(f"a stop's turn end is a non-negative epoch second, not {stamp!r}")
        if isinstance(identity, (str, bytes, Mapping)) or not isinstance(identity, (list, tuple, set, frozenset)):
            raise ProgInvalidRecord(f"a stop's identity is a list of open wait ids, not {identity!r}")
        if not identity:
            raise ProgInvalidRecord("a stop needs the open wait ids it stops on: an empty identity is refused")
        if not all(isinstance(item, str) and item.strip() for item in identity):
            raise ProgInvalidRecord(f"every id in a stop's identity is a non-empty string: {list(identity)!r}")
        since_value = _epoch(since, "a stop's since", optional=True)
        ended = _ending(close, "a stop's close") if close is not None else None
        from ..meta import rules
        anchors = {item: rules.wait_anchor(item) for item in identity}
        with self._tx(tx) as cur:
            existing = self._row(cur, handle, "stop", "current")
            episode = _load(existing["body"]) if existing is not None else None
            if episode is not None and episode.get("ended") is None and ended is not None:
                episode = {**episode, "ended": ended}
            if episode is None or episode.get("ended") is not None:
                episode = {"since": since_value, "stops": 1, "last_at": stamp, "anchor": int(stamp),
                           "identity": sorted(anchors), "ended": None}
            elif stamp <= episode["last_at"]:
                return _record(existing)
            else:
                episode = {**episode, "stops": episode["stops"] + 1, "last_at": stamp,
                           "identity": sorted(anchors)}
            anchor = episode["anchor"]
            mixed = sorted(item for item, taken in anchors.items() if taken is not None and taken != anchor)
            if mixed:
                raise ProgInvalidRecord(f"mixed anchors: {', '.join(mixed)} not keyed at this episode's anchor "
                                        f"{anchor}; nothing written")
            now = float(self.clock())
            for wait_id in anchors:
                wait_row = self._row(cur, handle, "wait", wait_id)
                if wait_row is None:
                    continue
                wait_body = _load(wait_row["body"])
                if wait_body.get("anchor") == anchor:
                    continue
                wait_body["anchor"] = anchor
                self._update_row(cur, handle, "wait", wait_id, wait_row["version"], subkind=wait_row["subkind"],
                                 opened_at=wait_row["opened_at"], ended_at=wait_row["ended_at"],
                                 ending=wait_row["ending"], due_at=wait_row["due_at"], body=wait_body,
                                 updated_at=now)
                cur.event("prog.wait_changed", at=now, program=handle, module="prog", wait_id=wait_id)
            if existing is None:
                self._insert_row(cur, handle, "stop", "current", subkind=None, opened_at=stamp, ended_at=None,
                                 ending=None, due_at=None, body=episode, updated_at=now)
            else:
                self._update_row(cur, handle, "stop", "current", existing["version"], subkind=None,
                                 opened_at=stamp, ended_at=None, ending=None, due_at=None, body=episode,
                                 updated_at=now)
            cur.event("prog.record_changed", at=now, program=handle, module="prog", record_kind="stop",
                      record_id="current")
            return _record(self._row(cur, handle, "stop", "current"))

    # @beacon[
    #   id=prog@ProgRecords.upsert_decision_wait,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=Upsert one typed decision wait under compare-and-set version with ProgramCards.typed_wait's U04 immutability: an exact restatement writes nothing, an ended wait is never reopened, a from key never changes once set, and a new wait takes its anchor from the converting key, the open stop episode or 'next'.,
    # ]
    def upsert_decision_wait(self, program: str, *, decision: str, ref: str, since: float, by: str,
                             from_key: str | None = None, ended: Mapping[str, Any] | None = None,
                             tx: Tx | None = None) -> ProgRecord:
        self.require_migrated()
        handle = _canon_program(program)
        if not isinstance(decision, str) or not decision.strip() or decision.startswith("w:"):
            raise ProgInvalidRecord(f"a typed wait's decision is a decision id the Docket issued, never empty or a "
                                    f"legacy wait key: {decision!r}")
        if not isinstance(ref, str) or not ref.strip():
            raise ProgInvalidRecord(f"a typed wait's ref is its decision's page, not {ref!r}")
        since_value = _epoch(since, "a typed wait's since")
        from ..meta import rules
        taken = None
        if from_key is not None:
            try:
                taken = rules.wait_anchor(from_key)
            except ValueError:
                taken = None
            if taken is None:
                raise ProgInvalidRecord(f"from_key is the legacy wait key a decision converts, not {from_key!r}")
        ending = _ending(ended, "a typed wait's ending") if ended is not None else None
        with self._tx(tx) as cur:
            existing = self._row(cur, handle, "wait", decision)
            now = float(self.clock())
            if existing is None:
                anchor: Any = taken if from_key is not None else None
                if anchor is None:
                    stop_row = self._row(cur, handle, "stop", "current")
                    episode = _load(stop_row["body"]) if stop_row is not None else None
                    anchor = episode.get("anchor") if episode is not None and episode.get("ended") is None \
                        else "next"
                body = {"id": decision, "decision": decision, "wait_kind": "decision", "source": "typed",
                        "ref": ref, "words": None, "since": since_value, "anchor": anchor, "ended": ending,
                        "from": from_key}
                self._insert_row(cur, handle, "wait", decision, subkind="decision", opened_at=since_value,
                                 ended_at=(ending["at"] if ending else None),
                                 ending=(ending["why"] if ending else None), due_at=None, body=body,
                                 updated_at=now)
            else:
                item = _load(existing["body"])
                if item.get("ended") is not None and ending is None:
                    raise ProgConflict(f"{decision} has ended ({item['ended'].get('why')}): a typed wait is never "
                                       "reopened")
                if from_key is not None and item.get("from") not in (None, from_key):
                    raise ProgInvalidRecord(f"{decision} converts {item['from']}: its from never changes once set")
                updated = {**item, "ref": ref, "since": since_value, "ended": ending,
                           "from": item.get("from") if from_key is None else from_key}
                if updated == item:
                    return _record(existing)
                self._update_row(cur, handle, "wait", decision, existing["version"], subkind=existing["subkind"],
                                 opened_at=since_value, ended_at=(ending["at"] if ending else None),
                                 ending=(ending["why"] if ending else None), due_at=existing["due_at"],
                                 body=updated, updated_at=now)
            cur.event("prog.wait_changed", at=now, program=handle, module="prog", wait_id=decision)
            return _record(self._row(cur, handle, "wait", decision))

    # @beacon[
    #   id=prog@ProgRecords.set_scheduled_wait,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=Set or replace one scheduled wait and its wake in ONE literal ("prog", "msg") transaction: supersede every open scheduled_event wait by compare-and-set, withdraw its pending wake through Mail.withdraw, insert the new wait and Mail.send its prog-wait:{program}:{wait_id} wake with tx=tx, so a fault rolls both back together with no flock anywhere.,
    # ]
    def set_scheduled_wait(self, program: str, *, until: float, reason: str, by: str, ref: str | None = None,
                           wait_id: str | None = None, now: float | None = None
                           ) -> tuple[ProgRecord, dict[str, Any]]:
        self.require_migrated()
        handle = _canon_program(program)
        stamp = float(self.clock()) if now is None else float(now)
        due = _epoch(until, "a scheduled wait's until")
        if self.mail is None:
            raise ProgError("a scheduled wait needs the mailbox: Mail.send writes its wake")
        identifier = wait_id or f"sw-{secrets.token_hex(4)}"
        with self.store.write(("prog", "msg")) as cur:
            for row in cur.execute("SELECT * FROM prog_records WHERE program = ? AND kind = 'wait' "
                                   "AND subkind = 'scheduled_event' AND ended_at IS NULL", (handle,)).fetchall():
                body = _load(row["body"])
                body["ended"] = {"at": stamp, "why": "superseded", "ref": ref}
                self._update_row(cur, handle, "wait", row["id"], row["version"], subkind=row["subkind"],
                                 opened_at=row["opened_at"], ended_at=stamp, ending="superseded",
                                 due_at=row["due_at"], body=body, updated_at=stamp)
                cur.event("prog.wait_changed", at=stamp, program=handle, module="prog", wait_id=row["id"])
            for wake in cur.execute("SELECT id FROM msg_messages WHERE kind = 'wake' AND state = 'pending' "
                                    "AND program = ? AND about LIKE 'wait:%'", (handle,)).fetchall():
                self.mail.withdraw(int(wake["id"]), by=by, why="superseded", auto=True, tx=cur)
            anchor: Any = "next"
            stop_row = self._row(cur, handle, "stop", "current")
            episode = _load(stop_row["body"]) if stop_row is not None else None
            if episode is not None and episode.get("ended") is None:
                anchor = episode.get("anchor", "next")
            wake_key = f"prog-wait:{handle}:{identifier}"
            body = {"id": identifier, "wait_kind": "scheduled_event", "source": "typed", "ref": ref,
                    "reason": reason, "since": stamp, "due_at": due, "wake_key": wake_key, "anchor": anchor,
                    "ended": None}
            self._insert_row(cur, handle, "wait", identifier, subkind="scheduled_event", opened_at=stamp,
                             ended_at=None, ending=None, due_at=due, body=body, updated_at=stamp)
            wake = self.mail.send(key=wake_key, kind="wake", when="now", not_before=due, sender="engine",
                                  recipient=f"program:{handle}", program=handle, about=f"wait:{identifier}",
                                  body=reason or f"Scheduled wait {identifier} is due.", authority="system",
                                  sender_actor="engine", sender_class="system", author_kind="system_notice",
                                  wake_landed=False, tx=cur)
            cur.event("prog.wait_changed", at=stamp, program=handle, module="prog", wait_id=identifier)
            return _record(self._row(cur, handle, "wait", identifier)), wake

    # @beacon[
    #   id=prog@ProgRecords.clear_scheduled_wait,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=Clear every open scheduled wait and withdraw its pending wake in ONE literal ("prog", "msg") transaction (or the caller's), ending each wait by compare-and-set and routing every wake through Mail.withdraw with tx=tx.,
    # ]
    def clear_scheduled_wait(self, program: str, *, by: str, why: str = "cleared", now: float | None = None,
                             tx: Tx | None = None) -> list[ProgRecord]:
        self.require_migrated()
        handle = _canon_program(program)
        stamp = float(self.clock()) if now is None else float(now)
        if tx is not None:
            return self._clear_scheduled(handle, by, why, stamp, tx)
        with self.store.write(("prog", "msg")) as cur:
            return self._clear_scheduled(handle, by, why, stamp, cur)

    def _clear_scheduled(self, handle: str, by: str, why: str, stamp: float, cur: Tx) -> list[ProgRecord]:
        ended_ids: list[str] = []
        for row in cur.execute("SELECT * FROM prog_records WHERE program = ? AND kind = 'wait' "
                               "AND subkind = 'scheduled_event' AND ended_at IS NULL "
                               "ORDER BY opened_at ASC, id ASC", (handle,)).fetchall():
            body = _load(row["body"])
            body["ended"] = {"at": stamp, "why": why, "ref": None}
            self._update_row(cur, handle, "wait", row["id"], row["version"], subkind=row["subkind"],
                             opened_at=row["opened_at"], ended_at=stamp, ending=why, due_at=row["due_at"],
                             body=body, updated_at=stamp)
            cur.event("prog.wait_changed", at=stamp, program=handle, module="prog", wait_id=row["id"])
            ended_ids.append(row["id"])
        if self.mail is not None:
            for wait_id in ended_ids:
                for wake in cur.execute("SELECT id FROM msg_messages WHERE kind = 'wake' AND state = 'pending' "
                                        "AND program = ? AND about = ?", (handle, f"wait:{wait_id}")).fetchall():
                    self.mail.withdraw(int(wake["id"]), by=by, why="wait_cleared", auto=True, tx=cur)
        return [_record(self._row(cur, handle, "wait", wait_id)) for wait_id in ended_ids]

    # @beacon[
    #   id=prog@ProgRecords.record_milestone,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=Append one typed milestone under its deterministic content-addressed id: an exact restatement returns the stored row with zero writes, and a new one number-free record keeps ProgramCards.milestone's five-part evidence identity.,
    # ]
    def record_milestone(self, program: str, *, name: str, on: str | None, at: float, record: str, by: str,
                         revision: int | None = None, tx: Tx | None = None) -> ProgRecord:
        self.require_migrated()
        handle = _canon_program(program)
        for label, value in (("name", name), ("by", by)):
            if not isinstance(value, str) or not value.strip():
                raise ProgInvalidRecord(f"a milestone needs its {label}, not {value!r}")
        if not isinstance(record, str) or not _AP.fullmatch(record):
            raise ProgInvalidRecord(f"a milestone's record is its evidence's [ap:CORE] handle, not {record!r}")
        stamp = _epoch(at, "a milestone's at")
        if on is not None and not isinstance(on, str):
            raise ProgInvalidRecord(f"a milestone's on is text or None, not {on!r}")
        if revision is not None and (isinstance(revision, bool) or not isinstance(revision, int)):
            raise ProgInvalidRecord(f"a milestone's revision is an integer or None, not {revision!r}")
        evidence = [name, on, record, stamp, revision]
        identifier = hashlib.sha256(json.dumps(evidence, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
        with self._tx(tx) as cur:
            existing = self._row(cur, handle, "milestone", identifier)
            if existing is not None:
                return _record(existing)
            now = float(self.clock())
            body = {"name": name, "on": on, "at": stamp, "record": record, "by": by, "source": "typed",
                    "revision": revision}
            self._insert_row(cur, handle, "milestone", identifier, subkind=None, opened_at=stamp, ended_at=None,
                             ending="recorded", due_at=None, body=body, updated_at=now)
            cur.event("prog.record_changed", at=now, program=handle, module="prog", record_kind="milestone",
                      record_id=identifier)
            return _record(self._row(cur, handle, "milestone", identifier))

    # ------------------------------------------------------------------ the seal writers

    def record_seal_entry(self, program: str, *, sealed_at_ms: int, seal_ap: str | None, by: str,
                          via: str | None = None, outcome: str | None = None, state: str | None = None,
                          at_ms: int | None = None, tx: Tx | None = None) -> ProgRecord:
        """Append one seal transition (or start the row) keeping the whole ordered ``history``."""
        self.require_migrated()
        handle = _canon_program(program)
        if outcome not in (None, *SEAL_OUTCOMES):
            raise ProgInvalidRecord(f"a seal's outcome is completed or stopped, not {outcome!r}")
        if state not in (None, *SEAL_STATES):
            raise ProgInvalidRecord(f"a seal's state is sealed or reopened, not {state!r}")
        if seal_ap is not None and not (isinstance(seal_ap, str) and _AP.fullmatch(seal_ap)):
            raise ProgInvalidRecord(f"a seal's handle is an [ap:CORE] handle or None, not {seal_ap!r}")
        if isinstance(sealed_at_ms, bool) or not isinstance(sealed_at_ms, (int, float)):
            raise ProgInvalidRecord(f"a seal's sealed_at is epoch milliseconds, not {sealed_at_ms!r}")
        effective_state = "reopened" if state == "reopened" else "sealed"
        outcome_value = outcome or "completed"
        moment = int(at_ms) if at_ms is not None else int(float(self.clock()) * 1000)
        entry = {"at": moment, "state": effective_state, "sealed_at": int(sealed_at_ms), "seal": seal_ap,
                 "by": by, "via": via, "outcome": outcome_value}
        with self._tx(tx) as cur:
            existing = self._row(cur, handle, "seal", "current")
            now = float(self.clock())
            if existing is None:
                body = {"core": _core_of(handle), "sealed_at": int(sealed_at_ms), "seal": seal_ap, "by": by,
                        "at": moment, "via": via, "outcome": outcome_value, "state": effective_state,
                        "history": [entry]}
                opened_at = float(sealed_at_ms) / 1000.0
                self._insert_row(cur, handle, "seal", "current", subkind=outcome_value, opened_at=opened_at,
                                 ended_at=(float(moment) / 1000.0 if effective_state == "reopened" else None),
                                 ending=effective_state, due_at=None, body=body, updated_at=now)
            else:
                prior = _load(existing["body"])
                history = list(prior.get("history") or [])
                if not history:
                    history = [{"at": prior.get("at"), "state": prior.get("state", "sealed"),
                                "sealed_at": prior.get("sealed_at"), "seal": prior.get("seal"),
                                "by": prior.get("by"), "via": prior.get("via"),
                                "outcome": prior.get("outcome")}]
                body = {**prior, "core": _core_of(handle), "sealed_at": int(sealed_at_ms), "seal": seal_ap,
                        "by": by, "at": moment, "via": via, "outcome": outcome_value,
                        "state": effective_state, "history": history + [entry]}
                self._update_row(cur, handle, "seal", "current", existing["version"], subkind=outcome_value,
                                 opened_at=existing["opened_at"],
                                 ended_at=(float(moment) / 1000.0 if effective_state == "reopened" else None),
                                 ending=effective_state, due_at=None, body=body, updated_at=now)
            cur.event("prog.reopened" if effective_state == "reopened" else "prog.sealed", at=now,
                      program=handle, module="prog", sealed_at=int(sealed_at_ms), seal=seal_ap, by=by,
                      via=via, outcome=outcome_value)
            return _record(self._row(cur, handle, "seal", "current"))

    # @beacon[
    #   id=prog@ProgRecords.seal,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=The one atomic five-module seal (Store.write(("prog","seats","msg","dk","desk")) when desk_rulings exists, else ("prog","seats","msg","dk")): record the seal row, close every open wait, run the on_seal hooks, end the open conductor tenure through tenures.end, return pending messages through Mail.return_for_seal (whose Desk mirror converges desk_rulings to returned) and close open decisions through Docket.close_for_seal (which withdraws and supersedes their bound Mail and rulings) with one Desk notice — any fault rolls every module back together.,
    # ]
    def seal(self, program: str, *, outcome: str = "completed", seal_ap: str | None = None, by: str = "oc_seal",
             via: str | None = None, now: float | None = None,
             on_seal: Sequence[Callable[[Tx, str, float], None]] = ()) -> SealSummary:
        self.require_migrated()
        handle = _canon_program(program)
        if outcome not in SEAL_OUTCOMES:
            raise ProgInvalidRecord(f"a seal's outcome is completed or stopped, not {outcome!r}")
        if seal_ap is not None and not (isinstance(seal_ap, str) and _AP.fullmatch(seal_ap)):
            raise ProgInvalidRecord(f"a seal's handle is an [ap:CORE] handle or None, not {seal_ap!r}")
        stamp = float(self.clock()) if now is None else float(now)
        millis = int(stamp * 1000)
        scope = (self.store.write(("prog", "seats", "msg", "dk", "desk"))
                 if self.store.table_exists("desk_rulings") else self.store.write(("prog", "seats", "msg", "dk")))
        with scope as tx:
            prior = self._row(tx, handle, "seal", "current")
            already_sealed = prior is not None and prior["ending"] == "sealed"
            sealed = self.record_seal_entry(handle, sealed_at_ms=millis, seal_ap=seal_ap, by=by, via=via,
                                            outcome=outcome, state="sealed", at_ms=millis, tx=tx)
            waits_closed: list[str] = []
            for row in tx.execute("SELECT * FROM prog_records WHERE program = ? AND kind = 'wait' "
                                  "AND ended_at IS NULL ORDER BY opened_at ASC, id ASC", (handle,)).fetchall():
                body = _load(row["body"])
                body["ended"] = {"at": stamp, "why": "sealed", "ref": seal_ap}
                self._update_row(tx, handle, "wait", row["id"], row["version"], subkind=row["subkind"],
                                 opened_at=row["opened_at"], ended_at=stamp, ending="sealed",
                                 due_at=row["due_at"], body=body, updated_at=stamp)
                tx.event("prog.wait_changed", at=stamp, program=handle, module="prog", wait_id=row["id"])
                waits_closed.append(row["id"])
            for hook in (*self._on_seal_hooks, *on_seal):
                hook(tx, handle, stamp)
            tenures_ended: tuple[int, ...] = ()
            if self.roles is not None:
                from ..seats import tenures
                try:
                    ended = tenures.end(self.store, self.roles, scope=f"program:{handle}", role="conductor",
                                        ending="sealed", now=stamp, tx=tx)
                    tenures_ended = (int(ended.number),)
                except tenures.TenureNotFound:
                    tenures_ended = ()
            if self.mail is not None:
                mail_result = self.mail.return_for_seal(handle, by=by, now=stamp, tx=tx)
            else:
                mail_result = {"returned_ids": [], "withdrawn_wake_ids": [], "notice_ids": [],
                               "in_flight_ids": []}
            decisions_closed: tuple[str, ...] = ()
            desk_notice_id: int | None = None
            if self.docket is not None:
                decisions_closed = tuple(self.docket.close_for_seal(handle, by=by, now=stamp, tx=tx))
                if decisions_closed:
                    cards = self._active_desk_cards(tx, decisions_closed)
                    notice = self.mail.send(
                        key=f"seal-desk:{handle}:{millis}", kind="notice", when="now", sender="engine",
                        recipient="manager", program=None,
                        body=(f"Program {handle} sealed ({outcome}); closed open decision(s): "
                              f"{', '.join(decisions_closed)}"
                              + (f"; open Desk card(s): {', '.join(cards)}" if cards else "") + "."),
                        authority="system", sender_actor="engine", sender_class="system",
                        author_kind="system_notice", about=f"seal:{handle}",
                        policy_kinds=("notice",), wake_landed=False, tx=tx)
                    desk_notice_id = int(notice["id"])
            return SealSummary(program=handle, outcome=outcome, seal_ap=seal_ap, sealed_at_ms=millis,
                               already_sealed=already_sealed, tenures_ended=tenures_ended,
                               messages_returned=tuple(int(item) for item in mail_result["returned_ids"]),
                               wakes_withdrawn=tuple(int(item) for item in mail_result["withdrawn_wake_ids"]),
                               return_notices=tuple(int(item) for item in mail_result["notice_ids"]),
                               in_flight_messages=tuple(int(item) for item in mail_result["in_flight_ids"]),
                               decisions_closed=decisions_closed, desk_notice_id=desk_notice_id,
                               waits_closed=tuple(waits_closed), version=sealed.version)

    @staticmethod
    def _active_desk_cards(tx: Tx, decisions: Sequence[str]) -> list[str]:
        rows = tx.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'desk_rulings'").fetchall()
        if not rows or not decisions:
            return []
        marks = ",".join("?" * len(decisions))
        return [str(row[0]) for row in tx.execute(
            f"SELECT ruling_id FROM desk_rulings WHERE decision_id IN ({marks}) AND state = 'active' "
            "ORDER BY ruling_id", tuple(decisions)).fetchall()]

    # @beacon[
    #   id=prog@ProgRecords.reopen,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=Flip the one seal row to reopened in one prog transaction, preserving the original sealed_at and appending the transition to history; it never resurrects an ended tenure, a closed decision or a returned message, and a missing seal is ProgNotFound only under strict.,
    # ]
    def reopen(self, program: str, *, by: str = "oc_seal", via: str | None = None, now: float | None = None,
               strict: bool = False) -> dict[str, Any]:
        self.require_migrated()
        handle = _canon_program(program)
        stamp = float(self.clock()) if now is None else float(now)
        with self.store.write("prog") as tx:
            existing = self._row(tx, handle, "seal", "current")
            if existing is None:
                if strict:
                    raise ProgNotFound(f"{handle} has no seal record")
                return {"program": handle, "state": "already_open", "reopened": False}
            body = _load(existing["body"])
            record = self.record_seal_entry(handle, sealed_at_ms=int(body.get("sealed_at") or 0),
                                            seal_ap=body.get("seal"), by=by, via=via,
                                            outcome=body.get("outcome"), state="reopened",
                                            at_ms=int(stamp * 1000), tx=tx)
            return {"program": handle, "state": "reopened", "reopened": True, "seal": body.get("seal"),
                    "sealed_at": body.get("sealed_at"), "at": int(stamp * 1000), "version": record.version}

    # @beacon[
    #   id=prog@ProgRecords.queue_mutate,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=Run the Seal Queue's read-modify-write in ONE prog transaction: load prog_meta('seal_queue_meta') and every seal_request row, hand the caller one editable document, rebind and validate data['entries'] after the callback so a replacement list (SealQueue.dismiss) deletes removed rows under CAS and emits prog.seal_request_changed, prune finished entries past KEEP_FINISHED, then reconcile by compare-and-set (inserts plain, changes and removals version-guarded) and emit prog.seal_request_changed per affected program plus once for a global pause/counter change.,
    # ]
    def queue_mutate(self, fn: Callable[[dict[str, Any]], Any]) -> Any:
        self.require_migrated()
        stamp = float(self.clock())
        with self.store.write("prog") as tx:
            meta_row = tx.execute("SELECT value FROM prog_meta WHERE key = ?", (QUEUE_META_KEY,)).fetchone()
            loaded = _load(meta_row["value"]) if meta_row is not None else {}
            meta = loaded if isinstance(loaded, dict) else {}
            paused, deadlines, docks = meta.get("paused"), meta.get("deadlines", 0), meta.get("docks", 0)
            rows = tx.execute("SELECT * FROM prog_records WHERE kind = 'seal_request' "
                              "ORDER BY opened_at ASC, id ASC").fetchall()
            originals: dict[str, tuple[sqlite3.Row, str]] = {}
            entries: list[dict[str, Any]] = []
            for row in rows:
                entry = _load(row["body"])
                originals[str(entry.get("id", row["id"]))] = (row, _dump(entry))
                entries.append(deepcopy(entry))
            data = {"schemaVersion": 1, "entries": entries, "paused": deepcopy(paused),
                    "deadlines": deadlines, "docks": docks}
            result = fn(data)
            updated_entries = data.get("entries")
            if not isinstance(updated_entries, list) or not all(isinstance(entry, dict) for entry in updated_entries):
                raise ProgInvalidRecord(f"seal-queue entries must be a list of dicts, not {updated_entries!r}")
            entries = updated_entries
            finished = [entry for entry in entries if entry.get("state") not in ("queued", "running")]
            if len(finished) > KEEP_FINISHED:
                ordered = sorted(finished, key=lambda entry: (float(entry.get("ended_at") or 0),
                                                              float(entry.get("queued_at") or 0),
                                                              str(entry.get("id") or "")), reverse=True)
                keep = {str(entry.get("id")) for entry in ordered[:KEEP_FINISHED]}
                entries = [entry for entry in entries
                           if entry.get("state") in ("queued", "running") or str(entry.get("id")) in keep]
            changed_programs: set[str] = set()
            seen: set[str] = set()
            for entry in entries:
                identifier = str(entry.get("id") or "")
                if not identifier:
                    raise ProgInvalidRecord(f"a seal-request entry needs an id, not {entry!r}")
                program = _as_program(entry.get("core") or "")
                if identifier in originals:
                    row, was = originals[identifier]
                    seen.add(identifier)
                    if _dump(entry) == was:
                        continue
                    self._update_row(tx, row["program"], "seal_request", identifier, row["version"],
                                     subkind=entry.get("action"),
                                     opened_at=float(entry.get("queued_at") or 0.0),
                                     ended_at=entry.get("ended_at"), ending=entry.get("state"),
                                     due_at=float(entry.get("not_before") or 0.0), body=entry,
                                     updated_at=stamp)
                    changed_programs.add(row["program"])
                else:
                    self._insert_row(tx, program, "seal_request", identifier, subkind=entry.get("action"),
                                     opened_at=float(entry.get("queued_at") or 0.0),
                                     ended_at=entry.get("ended_at"), ending=entry.get("state"),
                                     due_at=float(entry.get("not_before") or 0.0), body=entry,
                                     updated_at=stamp)
                    changed_programs.add(program)
            for identifier, (row, _was) in originals.items():
                if identifier in seen:
                    continue
                cursor = tx.execute("DELETE FROM prog_records WHERE program = ? AND kind = 'seal_request' "
                                    "AND id = ? AND version = ?",
                                    (row["program"], identifier, row["version"]))
                if cursor.rowcount != 1:
                    raise ProgConflict(f"{row['program']} seal_request {identifier} changed under a stale version; "
                                       "nothing written")
                changed_programs.add(row["program"])
            meta_changed = (data.get("paused") != paused or data.get("deadlines") != deadlines
                            or data.get("docks") != docks)
            if meta_changed:
                tx.execute("INSERT OR REPLACE INTO prog_meta(key, value, updated_at) VALUES (?, ?, ?)",
                           (QUEUE_META_KEY, _dump({"paused": data.get("paused"),
                                                   "deadlines": data.get("deadlines"),
                                                   "docks": data.get("docks")}), stamp))
            for program in sorted(changed_programs):
                tx.event("prog.seal_request_changed", at=stamp, program=program, module="prog")
            if meta_changed:
                tx.event("prog.seal_request_changed", at=stamp, program=None, module="prog")
            return result

    # ------------------------------------------------------------------ W6-Engine-Typed typed records

    def _mirror_inside(self, cur: Tx, program: str, kind: str, digest_sha256: str, stamp: float) -> None:
        """Record one mirror digest inside the caller's transaction (same commit as the typed row it mirrors)."""
        self.set_mirror_digest(program, kind, digest_sha256, tx=cur)

    # @beacon[
    #   id=prog@set_program_config,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=The sole writer of a program's policy authority row: validates kind/policy_source/superseded_root_policy, strips the allocator line caps from the policy, derives the 16-hex policy_revision, compare-and-sets version, emits prog.config_changed in the same prog transaction and records the one-way mirror digest when the caller mirrored it.,
    # ]
    def set_program_config(self, program: str, *, kind: str, stage_config_handle: str | None,
                           policy_source: str, policy: Mapping[str, Any], superseded_root_policy: int = 0,
                           mirror_sha256: str | None = None, expected_version: int | None = None,
                           tx: Tx | None = None) -> ProgRecord:
        """Write (or replace) ``prog_records(kind='program_config', id='current')``: one typed policy authority."""
        handle = _canon_program(program)
        if kind not in PROGRAM_KINDS:
            raise ProgInvalidRecord(f"kind is one of {', '.join(PROGRAM_KINDS)}, not {kind!r}")
        if policy_source not in POLICY_SOURCES:
            raise ProgInvalidRecord(f"policy_source is one of {', '.join(POLICY_SOURCES)}, not {policy_source!r}")
        if (isinstance(superseded_root_policy, bool) or not isinstance(superseded_root_policy, int)
                or superseded_root_policy not in (0, 1)):
            raise ProgInvalidRecord("superseded_root_policy is 0 or 1")
        if stage_config_handle is not None:
            stage_config_handle = _canon_program(stage_config_handle)
        if not isinstance(policy, Mapping):
            raise ProgInvalidRecord(f"policy is a mapping, not {type(policy).__name__}")
        clean_policy = {key: deepcopy(value) for key, value in policy.items() if key not in STRIP_POLICY_KEYS}
        try:
            policy_revision = hashlib.sha256(_dump(clean_policy).encode("utf-8")).hexdigest()[:16]
        except (TypeError, ValueError) as error:
            raise ProgInvalidRecord(f"policy is JSON-serializable ({error})") from None
        try:
            body = validate_body("program_config", {
                "kind": kind, "stage_config_handle": stage_config_handle, "policy_source": policy_source,
                "policy": clean_policy, "policy_revision": policy_revision,
                "superseded_root_policy": int(superseded_root_policy)})
        except ValueError as error:
            raise ProgInvalidRecord(str(error)) from None
        stamp = float(self.clock())
        with self._tx(tx) as cur:
            existing = self._row(cur, handle, "program_config", "current")
            if expected_version is not None and (existing is None or int(existing["version"]) != int(expected_version)):
                raise ProgConflict(f"{handle} program_config changed under expected version {expected_version}; "
                                   "nothing written")
            values = dict(subkind=kind, opened_at=float(existing["opened_at"]) if existing is not None else stamp,
                          ended_at=None, ending=None, due_at=None, body=body, updated_at=stamp)
            if existing is None:
                self._insert_row(cur, handle, "program_config", "current", **values)
            else:
                self._update_row(cur, handle, "program_config", "current", int(existing["version"]), **values)
            if mirror_sha256 is not None:
                self._mirror_inside(cur, handle, "program_config", mirror_sha256, stamp)
            cur.event("prog.config_changed", at=stamp, program=handle, module="prog")
            return _record(self._row(cur, handle, "program_config", "current"))

    @staticmethod
    def program_config(store: Store, program: str) -> ProgRecord | None:
        """The program's current policy authority, reader-safe (zero live Workflowy HTTP)."""
        handle = _canon_program(program)
        rows = store.read("SELECT * FROM prog_records WHERE program = ? AND kind = 'program_config' AND id = 'current'",
                          (handle,))
        return _record(rows[0]) if rows else None

    # @beacon[
    #   id=prog@set_pause,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=The sole writer of Dan's pause fact record: validates by/via/ref and the optional timed until, stores the canonical rules.pause_now body (never an in_force boolean), promotes paused_at/until onto opened_at/due_at, compare-and-sets version, emits prog.pause_changed in the same prog transaction and records the one-way mirror digest.,
    # ]
    def set_pause(self, program: str, *, by: str, via: str, paused_at: float | None = None,
                  why: str | None = None, ref: str | None = None, until: float | None = None,
                  mirror_sha256: str | None = None, expected_version: int | None = None,
                  tx: Tx | None = None) -> ProgRecord:
        """Write the immutable pause/unpause fact record ``prog_records(kind='pause', id='current')``."""
        handle = _canon_program(program)
        if not isinstance(by, str) or not by.strip():
            raise ProgInvalidRecord("by is a non-empty string")
        if via not in PAUSE_VIAS:
            raise ProgInvalidRecord(f"via is one of {', '.join(PAUSE_VIAS)}, not {via!r}")
        if ref is not None:
            ref = _canon_program(ref)
        paused_ts = _parse_utc_epoch(paused_at, "paused_at") if paused_at is not None else float(self.clock())
        until_ts = _parse_utc_epoch(until, "until", optional=True)
        if until_ts is not None and until_ts <= paused_ts:
            raise ProgInvalidRecord("until is after the pause's paused_at")
        body: dict[str, Any] = {"paused_at": _utc_iso(paused_ts), "by": by, "via": via, "why": why, "ref": ref,
                                "unpaused_at": None, "unpaused_by": None, "unpaused_via": None}
        if until_ts is not None:
            body["until"] = _utc_iso(until_ts)
        try:
            body = validate_body("pause", body)
        except ValueError as error:
            raise ProgInvalidRecord(str(error)) from None
        stamp = float(self.clock())
        with self._tx(tx) as cur:
            existing = self._row(cur, handle, "pause", "current")
            if expected_version is not None and (existing is None or int(existing["version"]) != int(expected_version)):
                raise ProgConflict(f"{handle} pause changed under expected version {expected_version}; nothing written")
            values = dict(subkind=None, opened_at=paused_ts, ended_at=None, ending=None, due_at=until_ts,
                          body=body, updated_at=stamp)
            if existing is None:
                self._insert_row(cur, handle, "pause", "current", **values)
            else:
                self._update_row(cur, handle, "pause", "current", int(existing["version"]), **values)
            if mirror_sha256 is not None:
                self._mirror_inside(cur, handle, "pause", mirror_sha256, stamp)
            cur.event("prog.pause_changed", at=stamp, program=handle, module="prog")
            return _record(self._row(cur, handle, "pause", "current"))

    def clear_pause(self, program: str, *, by: str, via: str, unpaused_at: float | None = None,
                    mirror_sha256: str | None = None, expected_version: int | None = None,
                    tx: Tx | None = None) -> ProgRecord:
        """Record Dan's unpause on the existing pause row, preserving every prior fact field (and ``until``)."""
        handle = _canon_program(program)
        if not isinstance(by, str) or not by.strip():
            raise ProgInvalidRecord("by is a non-empty string")
        if via not in PAUSE_VIAS:
            raise ProgInvalidRecord(f"via is one of {', '.join(PAUSE_VIAS)}, not {via!r}")
        unpaused_ts = (_parse_utc_epoch(unpaused_at, "unpaused_at") if unpaused_at is not None
                       else float(self.clock()))
        stamp = float(self.clock())
        with self._tx(tx) as cur:
            existing = self._row(cur, handle, "pause", "current")
            if existing is None:
                if expected_version is not None:
                    raise ProgConflict(f"{handle} has no pause record to clear under expected version "
                                       f"{expected_version}; nothing written")
                raise ProgNotFound(f"{handle} has no pause record to clear")
            if expected_version is not None and int(existing["version"]) != int(expected_version):
                raise ProgConflict(f"{handle} pause changed under expected version {expected_version}; nothing written")
            if unpaused_ts < float(existing["opened_at"]):
                raise ProgInvalidRecord("unpaused_at is before the pause's opened_at")
            prior = _load(existing["body"])
            body: dict[str, Any] = {key: prior.get(key)
                                    for key in ("paused_at", "by", "via", "why", "ref")}
            if prior.get("until") is not None:
                body["until"] = prior["until"]
            body.update(unpaused_at=_utc_iso(unpaused_ts), unpaused_by=by, unpaused_via=via)
            try:
                body = validate_body("pause", body)
            except ValueError as error:
                raise ProgInvalidRecord(str(error)) from None
            self._update_row(cur, handle, "pause", "current", int(existing["version"]),
                             subkind=existing["subkind"], opened_at=float(existing["opened_at"]),
                             ended_at=unpaused_ts, ending="unpaused", due_at=existing["due_at"],
                             body=body, updated_at=stamp)
            if mirror_sha256 is not None:
                self._mirror_inside(cur, handle, "pause", mirror_sha256, stamp)
            cur.event("prog.pause_changed", at=stamp, program=handle, module="prog")
            return _record(self._row(cur, handle, "pause", "current"))

    @staticmethod
    def pause(store: Store, program: str) -> ProgRecord | None:
        """The program's raw pause/unpause fact record; effective state is ``rules.pause_now``'s answer."""
        handle = _canon_program(program)
        rows = store.read("SELECT * FROM prog_records WHERE program = ? AND kind = 'pause' AND id = 'current'",
                          (handle,))
        return _record(rows[0]) if rows else None

    @staticmethod
    def pauses(store: Store, programs: Sequence[str] | None = None) -> dict[str, ProgRecord]:
        """Every program's current pause record, reader-safe, optionally narrowed to ``programs``."""
        rows = store.read("SELECT * FROM prog_records WHERE kind = 'pause' AND id = 'current' ORDER BY program ASC")
        wanted = None
        if programs is not None:
            wanted = {_canon_program(program) for program in programs}
        return {row["program"]: _record(row) for row in rows if wanted is None or row["program"] in wanted}

    # @beacon[
    #   id=prog@put_typed_record,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=The typed writer for the seven extended program record kinds (and any closed kind): validates the body with the per-kind validator BEFORE opening a transaction so an invalid payload leaves the database byte-identical, compare-and-sets version, upserts and emits prog.record_changed in one prog transaction.,
    # ]
    def put_typed_record(self, program: str, kind: str, record_id: str, body: Mapping[str, Any], *,
                         subkind: str | None = None, opened_at: float | None = None,
                         ended_at: float | None = None, ending: str | None = None,
                         due_at: float | None = None, expected_version: int | None = None,
                         tx: Tx | None = None) -> ProgRecord:
        """Upsert one typed record of ``kind`` under its own id, validating its body before any SQLite write."""
        handle = _canon_program(program)
        if kind not in RECORD_KINDS:
            raise ProgInvalidRecord(f"{kind!r} is not a program record kind (one of {', '.join(RECORD_KINDS)})")
        if not isinstance(record_id, str) or not record_id.strip():
            raise ProgInvalidRecord("record_id is a non-empty string")
        try:
            clean_body = validate_body(kind, body)
        except ValueError as error:
            raise ProgInvalidRecord(str(error)) from None
        stamp = float(self.clock())
        opened = stamp if opened_at is None else _epoch(opened_at, "opened_at")
        with self._tx(tx) as cur:
            existing = self._row(cur, handle, kind, record_id)
            if expected_version is not None and (existing is None or int(existing["version"]) != int(expected_version)):
                raise ProgConflict(f"{handle} {kind} {record_id} changed under expected version {expected_version}; "
                                   "nothing written")
            values = dict(subkind=subkind, opened_at=opened,
                          ended_at=_epoch(ended_at, "ended_at", optional=True),
                          ending=ending, due_at=_epoch(due_at, "due_at", optional=True),
                          body=clean_body, updated_at=stamp)
            if existing is None:
                self._insert_row(cur, handle, kind, record_id, **values)
            else:
                self._update_row(cur, handle, kind, record_id, int(existing["version"]), **values)
            cur.event("prog.record_changed", at=stamp, program=handle, module="prog")
            return _record(self._row(cur, handle, kind, record_id))

    @staticmethod
    def list_typed_records(store: Store, kind: str, *, program: str | None = None,
                           open_only: bool = False) -> list[ProgRecord]:
        """Every record of one closed kind, reader-safe, optionally narrowed to a program and to open rows."""
        if kind not in RECORD_KINDS:
            raise ProgInvalidRecord(f"{kind!r} is not a program record kind (one of {', '.join(RECORD_KINDS)})")
        where, args = ["kind = ?"], [kind]
        if program is not None:
            where.append("program = ?")
            args.append(_canon_program(program))
        if open_only:
            where.append("ended_at IS NULL")
        rows = store.read("SELECT * FROM prog_records WHERE " + " AND ".join(where) + " ORDER BY program ASC, id ASC",
                          tuple(args))
        return [_record(row) for row in rows]
