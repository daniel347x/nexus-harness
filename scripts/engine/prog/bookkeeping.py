"""The program bookkeeping (W4-D): ``prog.bookkeeping`` on the one engine store.

Five typed tables under the ``prog`` module are the sole operational authority for a
Conductor's state, its open items and its operation journals:

- ``prog_bookkeeping_meta`` — the fail-closed cutover gate (``migrated_at``).
- ``prog_conductor_state`` — one row per program: a single ``next_step``, the bounded
  history Dock handle, the monotonic mirror's last rendered SHA-256, the handoff baton,
  and the state's compare-and-set ``version``. It deliberately carries no consolidated
  scope or unhandled-return JSON blobs and no single last-operation slot: scopes and
  unreviewed arrivals live only in ``prog_conductor_items``, and per-operation progress
  only in ``prog_operation_journals``.
- ``prog_conductor_items`` — the four closed kinds (``in_flight``, ``wait``,
  ``scope_entry``, ``unreviewed_arrival``) and three closed statuses, one row per key.
- ``prog_operation_journals`` — the per-operation Phase-2 commit ledger
  (``phase2_committed_at``/``phase2_state_version``), the terminal outcome, and the
  disk journal's location.
- ``prog_bookkeeping_reclaim`` — journal directories queued for the detached,
  lock-checked ``oc.sh room bookkeeping reclaim`` worker.

Every guarded read and write fails closed with :class:`ProgNotMigrated` before
``migrated_at`` is set, while ``history_dock`` and ``retarget_handoff`` stay safe no-ops
so a plain ``Room.program(P)`` and ``oc_launch`` never break during the rollout window.
All SQL here is plain typed columns and JSON *validity* checks — never a JSON
extraction predicate — and every command runs in exactly one ``Store.write("prog")``
transaction. The mirror renderer emits valid ``conductor_state`` YAML in progressive,
structured steps and never slices bytes.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import time
from typing import Any

import yaml

from ..store import (
    ProgError,
    ProgNotMigrated,
    RetentionStep,
    Store,
    Tx,
    WriteRefused,
    step_retention_delete,
)
from .store import ProgConflict, ProgInvalidRecord, ProgNotFound

__all__ = [
    "BOOKKEEPING_SCHEMA",
    "Bookkeeping",
    "BookkeepingConflict",
    "BookkeepingError",
    "BookkeepingInvalid",
    "BookkeepingNotFound",
    "HANDOFF_FACTS_MAX_BYTES",
    "HISTORY_DOCK_PIN_REASON",
    "ITEM_KINDS",
    "ITEM_STATUSES",
    "ITEMS_RETENTION_DAYS",
    "JOURNAL_DIR_RETENTION_DAYS",
    "JOURNAL_KINDS",
    "JOURNAL_OUTCOMES",
    "JOURNAL_ROW_RETENTION_DAYS",
    "LIVE_OUTCOME_TO_SQL",
    "ProgNotMigrated",
    "RECEIPT_MAX_BYTES",
    "RECLAIM_KINDS",
    "RETENTION_BATCH_LIMIT",
    "SCHEMA_NAME",
    "STATE_MIRROR_MAX_BYTES",
    "TERMINAL_OUTCOMES",
    "acquire_bookkeeping_shared_lock",
    "arrival_item_key",
    "default_bookkeeping_dir",
    "in_flight_item_key",
    "normalize_outcome",
    "normalize_program",
    "render_conductor_state",
    "scope_entry_item_key",
    "wait_item_key",
]

_UNSET = object()

SCHEMA_NAME = "prog.bookkeeping"

ITEM_KINDS: tuple[str, ...] = ("in_flight", "wait", "scope_entry", "unreviewed_arrival")
ITEM_STATUSES: tuple[str, ...] = ("open", "settled", "retired")
JOURNAL_KINDS: tuple[str, ...] = ("step", "handoff")
JOURNAL_OUTCOMES: tuple[str, ...] = ("in_progress", "completed", "failed", "unknown", "abandoned")
TERMINAL_OUTCOMES: tuple[str, ...] = ("completed", "failed", "abandoned")
LIVE_OUTCOME_TO_SQL: dict[str, str] = {
    "in progress": "in_progress",
    "still running": "in_progress",
    "in_progress": "in_progress",
    "completed": "completed",
    "failed": "failed",
    "observation unknown": "unknown",
    "unknown": "unknown",
    "abandoned": "abandoned",
}
RECLAIM_KINDS: tuple[str, ...] = ("journal_dir",)

ITEMS_RETENTION_DAYS = 90
JOURNAL_DIR_RETENTION_DAYS = 30
JOURNAL_ROW_RETENTION_DAYS = 90
RETENTION_BATCH_LIMIT = 50

STATE_MIRROR_MAX_BYTES = 8192
RECEIPT_MAX_BYTES = 2048
HANDOFF_FACTS_MAX_BYTES = 512
HISTORY_DOCK_PIN_REASON = "bounded Conductor history Dock: always writable; frozen children archive individually"

_AP_HANDLE = re.compile(r"\[ap:[A-Za-z0-9]+\]")
_AP_PROGRAM = re.compile(r"\[ap:([A-Za-z0-9]{2,})\]")
_MIRROR_TAIL = " … [see oc.sh room program --baton]"
_MIRROR_READS_TAIL = "… [see oc.sh room program --baton]"
_MIRROR_KEEP_EXTRA = ("stage_configuration", "keep_writable", "ledger", "profile")

# ---------------------------------------------------------------------------------
# Schema (version 1). Five tables, four indexes, and the locked column prohibitions.
# ---------------------------------------------------------------------------------

BOOKKEEPING_SCHEMA: tuple = (
    (
        "CREATE TABLE IF NOT EXISTS prog_bookkeeping_meta ("
        "key TEXT PRIMARY KEY CHECK(length(trim(key)) > 0), "
        "value TEXT NOT NULL)",

        "CREATE TABLE IF NOT EXISTS prog_conductor_state ("
        "program TEXT PRIMARY KEY CHECK("
        "substr(program, 1, 4) = '[ap:' "
        "AND substr(program, -1, 1) = ']' "
        "AND length(program) >= 6 "
        "AND substr(program, 5, length(program) - 5) NOT GLOB '*[^A-Za-z0-9]*'), "
        "state_handle TEXT NULL, "
        "last_rendered_sha256 TEXT NULL, "
        "history_dock_ap TEXT NULL CHECK("
        "history_dock_ap IS NULL OR ("
        "substr(history_dock_ap, 1, 4) = '[ap:' "
        "AND substr(history_dock_ap, -1, 1) = ']' "
        "AND length(history_dock_ap) >= 6 "
        "AND substr(history_dock_ap, 5, length(history_dock_ap) - 5) NOT GLOB '*[^A-Za-z0-9]*')), "
        "log_head_ap TEXT NULL, "
        "next_step TEXT NULL, "
        "next_reads_json TEXT NOT NULL DEFAULT '[]' "
        "CHECK(json_valid(next_reads_json) AND json_type(next_reads_json) = 'array'), "
        "pending_halt_json TEXT NULL "
        "CHECK(pending_halt_json IS NULL OR json_valid(pending_halt_json)), "
        "handoff_active INTEGER NOT NULL DEFAULT 0 CHECK(handoff_active IN (0, 1)), "
        "handoff_reason TEXT NULL, "
        "handoff_stopped_at REAL NULL, "
        "handoff_predecessor_n INTEGER NULL, "
        "handoff_successor_n INTEGER NULL, "
        "handoff_chat_notes_json TEXT NOT NULL DEFAULT '[]' "
        "CHECK(json_valid(handoff_chat_notes_json) AND json_type(handoff_chat_notes_json) = 'array'), "
        "state_extra_json TEXT NOT NULL DEFAULT '{}' "
        "CHECK(json_valid(state_extra_json) AND json_type(state_extra_json) = 'object'), "
        "updated_at REAL NOT NULL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1))",

        "CREATE TABLE IF NOT EXISTS prog_conductor_items ("
        "program TEXT NOT NULL REFERENCES prog_conductor_state(program) ON DELETE CASCADE, "
        "item_kind TEXT NOT NULL CHECK("
        "item_kind IN ('in_flight', 'wait', 'scope_entry', 'unreviewed_arrival')), "
        "item_key TEXT NOT NULL CHECK(length(trim(item_key)) > 0), "
        "socket_ap TEXT NULL, "
        "session_id TEXT NULL, "
        "status TEXT NOT NULL CHECK(status IN ('open', 'settled', 'retired')), "
        "payload_json TEXT NOT NULL DEFAULT '{}' "
        "CHECK(json_valid(payload_json) AND json_type(payload_json) = 'object'), "
        "opened_at REAL NOT NULL, "
        "settled_at REAL NULL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "PRIMARY KEY (program, item_kind, item_key))",

        "CREATE INDEX IF NOT EXISTS prog_conductor_items_open "
        "ON prog_conductor_items(program, status, item_kind)",

        "CREATE INDEX IF NOT EXISTS prog_conductor_items_settled_age "
        "ON prog_conductor_items(status, settled_at)",

        "CREATE TABLE IF NOT EXISTS prog_operation_journals ("
        "journal_key TEXT PRIMARY KEY CHECK(length(trim(journal_key)) > 0), "
        "program TEXT NOT NULL CHECK("
        "substr(program, 1, 4) = '[ap:' "
        "AND substr(program, -1, 1) = ']' "
        "AND length(program) >= 6 "
        "AND substr(program, 5, length(program) - 5) NOT GLOB '*[^A-Za-z0-9]*'), "
        "operation_id TEXT NOT NULL CHECK(length(trim(operation_id)) > 0), "
        "kind TEXT NOT NULL CHECK(kind IN ('step', 'handoff')), "
        "instruction_ref TEXT NULL, "
        "input_sha256 TEXT NOT NULL CHECK(length(trim(input_sha256)) > 0), "
        "input_bytes INTEGER NOT NULL CHECK(input_bytes >= 0), "
        "outcome TEXT NOT NULL CHECK("
        "outcome IN ('in_progress', 'completed', 'failed', 'unknown', 'abandoned')), "
        "phase2_committed_at REAL NULL, "
        "phase2_state_version INTEGER NULL, "
        "receipt_ap TEXT NULL, "
        "journal_dir TEXT NULL, "
        "journal_path TEXT NOT NULL CHECK(length(trim(journal_path)) > 0), "
        "summary_json TEXT NOT NULL CHECK(json_valid(summary_json)), "
        "started_at REAL NOT NULL, "
        "updated_at REAL NOT NULL, "
        "finished_at REAL NULL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1))",

        "CREATE INDEX IF NOT EXISTS prog_operation_journals_program "
        "ON prog_operation_journals(program, started_at DESC)",

        "CREATE INDEX IF NOT EXISTS prog_operation_journals_outcome_age "
        "ON prog_operation_journals(outcome, finished_at)",

        "CREATE TABLE IF NOT EXISTS prog_bookkeeping_reclaim ("
        "path TEXT PRIMARY KEY CHECK(length(trim(path)) > 0), "
        "journal_key TEXT NOT NULL CHECK(length(trim(journal_key)) > 0), "
        "kind TEXT NOT NULL CHECK(kind IN ('journal_dir')), "
        "queued_at REAL NOT NULL)",
    ),
)

# ---------------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------------


class BookkeepingError(ProgError):
    """A bookkeeping refusal or failure, with a stable machine code in ``code``."""

    def __init__(self, message: str, *, code: str = "bookkeeping_error"):
        super().__init__(message)
        self.code = code


class BookkeepingConflict(BookkeepingError, ProgConflict):
    """A compare-and-set mismatch, a held journal lock, or an illegal transition."""

    def __init__(self, message: str, *, code: str = "conflict"):
        BookkeepingError.__init__(self, message, code=code)


class BookkeepingNotFound(BookkeepingError, ProgNotFound):
    """A missing program, journal or item."""

    def __init__(self, message: str, *, code: str = "not_found"):
        BookkeepingError.__init__(self, message, code=code)


class BookkeepingInvalid(BookkeepingError, ProgInvalidRecord):
    """An invalid handle, kind, outcome, path, cursor or JSON payload."""

    def __init__(self, message: str, *, code: str = "invalid_argument"):
        BookkeepingError.__init__(self, message, code=code)


# ---------------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------------


def default_bookkeeping_dir() -> Path:
    """The journal root: ``$OC_BOOKKEEPING_DIR`` when set, else under ``$HOME``."""
    configured = os.environ.get("OC_BOOKKEEPING_DIR")
    if configured:
        return Path(configured)
    return Path.home() / ".local" / "state" / "opencode-companion" / "conductor-bookkeeping"


def normalize_program(handle: str) -> str:
    """The canonical ``[ap:CORE]`` program handle (uppercased), or ``BookkeepingInvalid``."""
    if not isinstance(handle, str):
        raise BookkeepingInvalid(f"a program handle is an [ap:CORE] string, not {handle!r}")
    match = _AP_PROGRAM.fullmatch(handle.strip())
    if match is None:
        raise BookkeepingInvalid(f"a program handle is [ap:ALNUM] with at least two characters, not {handle!r}")
    return f"[ap:{match.group(1).upper()}]"


def normalize_outcome(raw: str) -> str:
    """Map a live journal outcome label (``"in progress"``, ``"still running"``, …) to SQL."""
    if not isinstance(raw, str):
        raise BookkeepingInvalid(f"an operation outcome is a string, not {raw!r}")
    try:
        return LIVE_OUTCOME_TO_SQL[raw.strip().lower()]
    except KeyError:
        raise BookkeepingInvalid(
            f"an operation outcome is one of {', '.join(sorted(LIVE_OUTCOME_TO_SQL))}, not {raw!r}"
        ) from None


def in_flight_item_key(entry: Any, index: int | None = None) -> str:
    """The one canonical key of an ``in_flight`` entry: its socket, else its session id, else its own key."""
    if isinstance(entry, Mapping):
        for name in ("socket", "session_id", "item_key"):
            value = entry.get(name)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""
    return f"in_flight-{index}" if index is not None else ""


def wait_item_key(wait: Any, index: int | None = None) -> str:
    """The one canonical key of a ``wait`` entry: ``<kind>:<target|socket>``, else its own key, else its index."""
    if not isinstance(wait, Mapping):
        return ""
    kind = str(wait.get("kind") or "wait").strip() or "wait"
    ident = str(wait.get("target") or wait.get("socket") or "").strip()
    if ident:
        return f"{kind}:{ident}"
    own = str(wait.get("item_key") or "").strip()
    if own:
        return own
    return f"{kind}:{index}" if index is not None else ""


def scope_entry_item_key(entry: Any, index: int | None = None) -> str:
    """The one canonical key of a ``scope_entry``: its handle, scope, ap, name or own key."""
    if isinstance(entry, Mapping):
        for name in ("handle", "scope", "ap", "name", "item_key"):
            value = entry.get(name)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return f"scope-{index}" if index is not None else ""
    value = str(entry or "").strip()
    if value:
        return value
    return f"scope-{index}" if index is not None else ""


def arrival_item_key(arrival: Any, index: int = 0) -> str:
    """The one canonical key of an ``unreviewed_arrival``: its return id, socket or id, else its index."""
    if isinstance(arrival, Mapping):
        for name in ("return_id", "socket", "id", "item_key"):
            value = arrival.get(name)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return f"arrival-{index}"


@contextmanager
def acquire_bookkeeping_shared_lock(base_dir: Path | None = None) -> Iterator[None]:
    """Hold a non-blocking shared ``_migrate.lock`` for the duration of one operation.

    ``oc.sh room bookkeeping migrate`` holds the exclusive lock; a shared holder is what
    keeps a cutover from starting under an in-flight step, handoff, abandon or reclaim.
    """
    root = Path(base_dir) if base_dir is not None else default_bookkeeping_dir()
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / "_migrate.lock"
    stream = lock_path.open("a+b")
    try:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BookkeepingConflict(
                "bookkeeping_migration_in_progress: an exclusive cutover lock is held", code="bookkeeping_migration_in_progress"
            ) from None
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    finally:
        stream.close()


def _as_mapping(value: Any) -> dict[str, Any] | None:
    """A mapping, or a JSON object string, as a plain ``dict``; anything else is ``None``."""
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return None
        return dict(parsed) if isinstance(parsed, Mapping) else None
    return None


def _as_list(value: Any) -> list[Any] | None:
    """A list, or a JSON array string, as a plain ``list``; anything else is ``None``."""
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return None
        return list(parsed) if isinstance(parsed, list) else None
    return None


def _iso_utc(value: Any) -> str | None:
    """An epoch float as a UTC ISO-8601 ``…Z`` string (``None`` when unusable)."""
    try:
        stamp = float(value)
    except (TypeError, ValueError):
        return None
    try:
        return datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return None


def _valid_ap(value: Any, what: str) -> str:
    """An ``[ap:CORE]`` handle unchanged, or ``BookkeepingInvalid``."""
    text = str(value)
    if _AP_HANDLE.fullmatch(text) is None:
        raise BookkeepingInvalid(f"{what} must be an [ap:CORE] handle, not {value!r}")
    return text


def _state_dict(row: Any) -> dict[str, Any]:
    """One ``prog_conductor_state`` row as a dict with its JSON columns decoded."""
    data = dict(row)
    data["next_reads"] = _as_list(data.get("next_reads_json")) or []
    data["pending_halt"] = _as_mapping(data.get("pending_halt_json"))
    data["handoff_chat_notes"] = _as_list(data.get("handoff_chat_notes_json")) or []
    data["state_extra"] = _as_mapping(data.get("state_extra_json")) or {}
    data["handoff_active"] = bool(data.get("handoff_active"))
    return data


def _open_items(tx: Tx, program: str) -> list[dict[str, Any]]:
    """The program's open items, each with its ``payload`` decoded."""
    rows = tx.execute(
        "SELECT * FROM prog_conductor_items WHERE program = ? AND status = 'open' "
        "ORDER BY opened_at ASC, item_kind ASC, item_key ASC",
        (program,),
    ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["payload"] = _as_mapping(item.get("payload_json")) or {}
        items.append(item)
    return items


def _phase2_ambiguous(journal_row: Any) -> bool:
    """A pre-cutover Cohort-C marker on the journal row (defense in depth)."""
    summary = _as_mapping(journal_row["summary_json"])
    if not summary:
        return False
    return summary.get("phase2_ambiguous") is True or summary.get("cohort") == "C"


def _json_object(value: Any, what: str) -> str:
    """A mapping (or a JSON object string) as a canonical JSON object string."""
    if isinstance(value, str):
        parsed = _as_mapping(value)
        if parsed is None:
            raise BookkeepingInvalid(f"{what} must be a JSON object, not {value!r}")
        return json.dumps(parsed, ensure_ascii=False, sort_keys=True)
    if not isinstance(value, Mapping):
        raise BookkeepingInvalid(f"{what} must be a JSON object, not {value!r}")
    return json.dumps(dict(value), ensure_ascii=False, sort_keys=True)


def _json_array(value: Any, what: str) -> str:
    """A sequence (or a JSON array string) as a canonical JSON array string."""
    if isinstance(value, str):
        parsed = _as_list(value)
        if parsed is None:
            raise BookkeepingInvalid(f"{what} must be a JSON array, not {value!r}")
        return json.dumps(parsed, ensure_ascii=False, sort_keys=True)
    if not isinstance(value, (list, tuple)):
        raise BookkeepingInvalid(f"{what} must be a JSON array, not {value!r}")
    return json.dumps(list(value), ensure_ascii=False, sort_keys=True)


# ---------------------------------------------------------------------------------
# The one-way <= 8 KiB ConductorState mirror
# ---------------------------------------------------------------------------------


def _mirror_in_flight(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for item in items:
        if item.get("item_kind") != "in_flight":
            continue
        payload = item.get("payload") or {}
        socket = item.get("socket_ap")
        session = item.get("session_id")
        rows.append({
            "socket": socket if socket is not None else payload.get("socket"),
            "session_id": session if session is not None else payload.get("session_id"),
            "role": payload.get("role"),
            "agent": payload.get("agent"),
            "status": payload.get("status") if payload.get("status") is not None else item.get("status"),
            "since": payload.get("since") if payload.get("since") is not None else _iso_utc(item.get("opened_at")),
        })
    return rows


def _mirror_waits(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for item in items:
        if item.get("item_kind") != "wait":
            continue
        payload = dict(item.get("payload") or {})
        payload.setdefault("item_key", item.get("item_key"))
        rows.append(payload)
    return rows


def _mirror_scopes(items: Sequence[Mapping[str, Any]]) -> list[Any]:
    scopes = []
    for item in items:
        if item.get("item_kind") != "scope_entry":
            continue
        payload = item.get("payload") or {}
        handle = payload.get("handle") if payload.get("handle") is not None else item.get("item_key")
        if handle is not None:
            scopes.append(handle)
    return scopes


def _mirror_arrivals(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    arrivals = [item for item in items if item.get("item_kind") == "unreviewed_arrival"]
    arrivals.sort(key=lambda item: (float(item.get("opened_at") or 0.0), str(item.get("item_key") or "")))
    return {"count": len(arrivals), "newest": [str(item.get("item_key")) for item in arrivals[-5:]]}


def _mirror_body(document: Mapping[str, Any]) -> str:
    return yaml.safe_dump({"conductor_state": dict(document)}, sort_keys=False, allow_unicode=True)


def _fenced_conductor_state(document: Mapping[str, Any]) -> str:
    return "```yaml\n" + _mirror_body(document) + "```\n"


def _bytes(note: str) -> int:
    return len(note.encode("utf-8"))


# @beacon[
#   id=engine-prog@render_conductor_state,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=Renders the one-way ConductorState mirror as valid conductor_state YAML no larger than 8,192 UTF-8 bytes: one next_step, the four preserved state_extra keys, compact handoff_status and deterministic progressive trims A-E that never slice bytes.,
# ]
def render_conductor_state(
    state_row: Mapping[str, Any],
    open_items: Sequence[Mapping[str, Any]],
    *,
    updated_iso: str | None = None,
) -> tuple[str, str]:
    """Render one program's current state as the bounded ``conductor_state`` YAML mirror.

    The input row and items are never mutated. The document carries exactly one
    ``next_step`` (never a ``handoff`` mapping), a compact ``handoff_status`` while a
    baton is active, the four preserved ``state_extra`` keys, and open in-flight/waits/
    scopes/arrivals projections. Over budget it applies Steps A–E in order and re-renders
    valid YAML after each, so the output is always parseable and ``<= 8,192`` bytes.
    """
    row = deepcopy(dict(state_row))
    extra = _as_mapping(row.get("state_extra"))
    if extra is None:
        extra = _as_mapping(row.get("state_extra_json")) or {}
    reads = _as_list(row.get("next_reads"))
    if reads is None:
        reads = _as_list(row.get("next_reads_json")) or []
    pending = _as_mapping(row.get("pending_halt"))
    if pending is None:
        pending = _as_mapping(row.get("pending_halt_json"))
    live: list[dict[str, Any]] = []
    for raw in open_items or ():
        item = dict(raw)
        if str(item.get("status") or "open") != "open":
            continue
        payload = _as_mapping(item.get("payload"))
        if payload is None:
            payload = _as_mapping(item.get("payload_json")) or {}
        item["payload"] = payload
        live.append(item)
    program = str(row.get("program") or "")
    document: dict[str, Any] = {
        "schema_version": 1,
        "version": int(row.get("version") or 1),
        "updated": updated_iso if updated_iso is not None else _iso_utc(row.get("updated_at")),
        "history_dock": row.get("history_dock_ap"),
        "log_head": row.get("log_head_ap"),
    }
    extra_keys = set(extra)
    for key, value in extra.items():
        document[key] = value
    if pending is not None:
        document["pending_halt"] = pending
    document["next_step"] = row.get("next_step")
    document["next_reads"] = reads
    document["in_flight"] = _mirror_in_flight(live)
    document["waits"] = _mirror_waits(live)
    document["active_scopes"] = _mirror_scopes(live)
    document["unreviewed_arrivals"] = _mirror_arrivals(live)
    if int(row.get("handoff_active") or 0) == 1:
        document["handoff_status"] = {
            "active": True,
            "reason": row.get("handoff_reason"),
            "predecessor_n": row.get("handoff_predecessor_n"),
            "successor_n": row.get("handoff_successor_n"),
            "stopped_at": _iso_utc(row.get("handoff_stopped_at")),
        }

    def rendered() -> str:
        return _fenced_conductor_state(document)

    note = rendered()
    if _bytes(note) > STATE_MIRROR_MAX_BYTES:
        # Step A: drop non-essential state_extra prose, always keeping the four keys.
        for key in extra_keys - set(_MIRROR_KEEP_EXTRA):
            document.pop(key, None)
        document["truncated"] = True
        note = rendered()
    if _bytes(note) > STATE_MIRROR_MAX_BYTES:
        # Step B: cap next_reads to 8 entries and reduce unreviewed arrivals to a count.
        if isinstance(document.get("next_reads"), list) and len(document["next_reads"]) > 8:
            document["next_reads"] = list(document["next_reads"][:8]) + [_MIRROR_READS_TAIL]
        arrivals = document.get("unreviewed_arrivals")
        if isinstance(arrivals, Mapping):
            document["unreviewed_arrivals"] = {"count": int(arrivals.get("count") or 0)}
        note = rendered()
    if _bytes(note) > STATE_MIRROR_MAX_BYTES:
        # Step C: truncate the display next_step (the SQLite row keeps the full text).
        step_text = document.get("next_step")
        if isinstance(step_text, str) and len(step_text) > 512:
            document["next_step"] = step_text[:512] + _MIRROR_TAIL
        note = rendered()
    if _bytes(note) > STATE_MIRROR_MAX_BYTES:
        # Step D: slim in-flight rows and cap active scopes.
        document["in_flight"] = [
            {"socket": item.get("socket"), "session_id": item.get("session_id"), "status": item.get("status")}
            for item in (document.get("in_flight") or [])
        ]
        scopes = document.get("active_scopes")
        if isinstance(scopes, list) and len(scopes) > 16:
            document["active_scopes"] = scopes[:16]
        note = rendered()
    if _bytes(note) > STATE_MIRROR_MAX_BYTES:
        # Step E: the minimal valid document.
        document = {
            "schema_version": 1,
            "version": int(row.get("version") or 1),
            "updated": document.get("updated"),
            "history_dock": row.get("history_dock_ap"),
            "log_head": row.get("log_head_ap"),
            "stage_configuration": document.get("stage_configuration"),
            "keep_writable": document.get("keep_writable"),
            "handoff_active": int(row.get("handoff_active") or 0) == 1,
            "truncated": True,
            "baton_cmd": f'oc.sh room program "{program}" --baton',
        }
        note = rendered()
    # Step E's safety net: cap the largest surviving preview until the document fits.
    guard = 0
    while _bytes(note) > STATE_MIRROR_MAX_BYTES and guard < 128:
        guard += 1
        changed = False
        for key in ("stage_configuration", "keep_writable", "baton_cmd", "updated", "history_dock", "log_head"):
            value = document.get(key)
            if isinstance(value, str) and len(value) > 16:
                document[key] = value[: max(len(value) // 2, 8)]
                changed = True
                break
            if isinstance(value, (list, tuple)) and value:
                document[key] = list(value[:-1])
                changed = True
                break
            if isinstance(value, Mapping) and value:
                nodes = list(value.get("nodes") or [])
                document[key] = {"nodes": nodes[:-1]} if nodes else None
                changed = True
                break
        if not changed:
            document = {"schema_version": 1, "truncated": True, "baton_cmd": "…"}
        note = rendered()
    if _bytes(note) > STATE_MIRROR_MAX_BYTES:   # pragma: no cover - the loop above always terminates
        raise BookkeepingInvalid("the conductor state mirror cannot be rendered within its byte budget")
    parsed = yaml.safe_load(_mirror_body(document))
    if not isinstance(parsed, dict) or "conductor_state" not in parsed:
        raise BookkeepingInvalid("the conductor state mirror did not render as YAML")
    return note, hashlib.sha256(note.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------------
# The gate descriptor: callable as Bookkeeping.f(store), Bookkeeping.f(bk), bk.f(), bk.f(store)
# ---------------------------------------------------------------------------------


class _StoreOrSelfMethod:
    """A gate method callable as ``Bookkeeping.f(store)``, ``Bookkeeping.f(bk)``, ``bk.f()`` or ``bk.f(store)``."""

    def __init__(self, function: Callable[[Any, Store], Any]):
        self._function = function

    def __get__(self, instance: Any, owner: type | None = None) -> Callable[..., Any]:
        function = self._function

        def bound(target: Any = None) -> Any:
            if isinstance(target, Bookkeeping):
                return function(target, target.store)
            if target is not None:
                return function(instance, target)
            if instance is None:
                raise TypeError("this gate needs a Store or a Bookkeeping instance")
            return function(instance, instance.store)

        bound.__name__ = getattr(function, "__name__", "gate")
        return bound


# @beacon[
#   id=engine-prog@Bookkeeping,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=The sole writer of the five prog.bookkeeping tables: the fail-closed migrated_at gate, the per-operation Phase-2 commit ledger inside one prog transaction, all four handoff_active exits, the atomic seal hook, SQLite-only retention steps and lock-checked path-confined disk reclaim.,
# ]
class Bookkeeping:
    """The Conductor state, items, journals, retention and reclaim on one engine store."""

    def __init__(self, store: Store, *, clock: Callable[[], float] = time.time, base_dir: Path | None = None):
        self.store = store
        self.clock = clock
        self.base_dir = Path(base_dir) if base_dir is not None else None

    # ------------------------------------------------------------------ schema and gate

    @classmethod
    def ensure(cls, store: Store) -> int:
        """Apply ``prog.bookkeeping``; on a ``Store.reader()`` verify the version and never write."""
        if getattr(store, "read_only", False):
            rows = store.read("SELECT version FROM engine_schema WHERE name = ?", (SCHEMA_NAME,))
            if rows and int(rows[0][0]) >= len(BOOKKEEPING_SCHEMA):
                return int(rows[0][0])
            raise WriteRefused(f"{SCHEMA_NAME} is not applied and a read-only store cannot apply it")
        return store.schema(SCHEMA_NAME, BOOKKEEPING_SCHEMA)

    def _is_migrated(self, store: Store) -> bool:
        store = store.store if isinstance(store, Bookkeeping) else store
        try:
            rows = store.read("SELECT value FROM prog_bookkeeping_meta WHERE key = 'migrated_at'")
        except sqlite3.OperationalError:   # the bookkeeping tables are not admitted yet
            return False
        if not rows:
            return False
        try:
            value = float(rows[0][0])
        except (TypeError, ValueError):
            return False
        return math.isfinite(value)

    def _require_migrated(self, store: Store) -> float:
        store = store.store if isinstance(store, Bookkeeping) else store
        try:
            rows = store.read("SELECT value FROM prog_bookkeeping_meta WHERE key = 'migrated_at'")
        except sqlite3.OperationalError:
            rows = []
        if rows:
            try:
                value = float(rows[0][0])
            except (TypeError, ValueError):
                value = None
            if value is not None and math.isfinite(value):
                return value
        raise ProgNotMigrated("bookkeeping_migration_pending: run oc.sh room bookkeeping migrate")

    is_migrated = _StoreOrSelfMethod(_is_migrated)
    require_migrated = _StoreOrSelfMethod(_require_migrated)

    def mark_migrated(self, *, at: float | None = None, tx: Tx | None = None) -> float:
        """Record the cutover gate: the one transactional switch every guarded read waits for."""
        stamp = float(self.clock()) if at is None else float(at)
        sql = "INSERT OR REPLACE INTO prog_bookkeeping_meta(key, value) VALUES ('migrated_at', ?)"
        if tx is not None:
            tx.execute(sql, (str(float(stamp)),))
        else:
            with self.store.write("prog") as cur:
                cur.execute(sql, (str(float(stamp)),))
        return stamp

    # ------------------------------------------------------------------ read-only queries

    @staticmethod
    def get_state(store: Store, program: str) -> dict[str, Any] | None:
        """One program's state row with its JSON columns decoded (requires migration)."""
        Bookkeeping.require_migrated(store)
        handle = normalize_program(program)
        rows = store.read("SELECT * FROM prog_conductor_state WHERE program = ?", (handle,))
        return _state_dict(rows[0]) if rows else None

    @staticmethod
    def get_baton(store: Store, program: str, *, include_settled: bool = False) -> dict[str, Any] | None:
        """The state row plus its open (or all) items grouped by ``item_kind``."""
        Bookkeeping.require_migrated(store)
        handle = normalize_program(program)
        state = Bookkeeping.get_state(store, handle)
        if state is None:
            return None
        where = "program = ?" if include_settled else "program = ? AND status = 'open'"
        rows = store.read(
            f"SELECT * FROM prog_conductor_items WHERE {where} ORDER BY opened_at ASC, item_kind ASC, item_key ASC",
            (handle,),
        )
        grouped: dict[str, list[dict[str, Any]]] = {kind: [] for kind in ITEM_KINDS}
        for row in rows:
            item = dict(row)
            item["payload"] = _as_mapping(item.get("payload_json")) or {}
            grouped.setdefault(item["item_kind"], []).append(item)
        return {**state, "items": grouped}

    @staticmethod
    def history_dock(store: Store, program: str) -> str | None:
        """The bounded history Dock handle, or ``None`` (safe before cutover and when absent)."""
        if not Bookkeeping.is_migrated(store):
            return None
        try:
            rows = store.read(
                "SELECT history_dock_ap FROM prog_conductor_state WHERE program = ?",
                (normalize_program(program),),
            )
        except (sqlite3.OperationalError, BookkeepingInvalid):
            return None
        if not rows:
            return None
        value = rows[0][0]
        return str(value) if value else None

    @staticmethod
    def get_journal(store: Store, journal_key: str) -> dict[str, Any] | None:
        """One operation journal row with its ``summary`` decoded (requires migration)."""
        Bookkeeping.require_migrated(store)
        rows = store.read("SELECT * FROM prog_operation_journals WHERE journal_key = ?", (str(journal_key),))
        if not rows:
            return None
        data = dict(rows[0])
        data["summary"] = _as_mapping(data.get("summary_json")) or {}
        return data

    @staticmethod
    def list_journals(
        store: Store,
        program: str | None = None,
        *,
        outcome: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], bool, str | None]:
        """A page of journals ordered ``(started_at DESC, journal_key DESC)``, with a keyset cursor."""
        Bookkeeping.require_migrated(store)
        if int(limit) < 1:
            raise BookkeepingInvalid("a journal page limit is at least 1")
        clauses: list[str] = []
        args: list[Any] = []
        if program is not None:
            clauses.append("program = ?")
            args.append(normalize_program(program))
        if outcome is not None:
            clauses.append("outcome = ?")
            args.append(normalize_outcome(outcome))
        if cursor is not None:
            age, key = _decode_journal_cursor(cursor)
            clauses.append("(started_at < ? OR (started_at = ? AND journal_key < ?))")
            args.extend([age, age, key])
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = store.read(
            f"SELECT * FROM prog_operation_journals{where} ORDER BY started_at DESC, journal_key DESC LIMIT ?",
            (*args, int(limit) + 1),
        )
        has_more = len(rows) > int(limit)
        page = rows[: int(limit)]
        items = []
        for row in page:
            item = dict(row)
            item["summary"] = _as_mapping(item.get("summary_json")) or {}
            items.append(item)
        next_cursor = None
        if has_more and items:
            next_cursor = _encode_journal_cursor(float(items[-1]["started_at"]), str(items[-1]["journal_key"]))
        return items, has_more, next_cursor

    @staticmethod
    def check_mirror_drift(store: Store, program: str, live_note_utf8: str) -> dict[str, Any]:
        """Compare a live ``⚙️ ConductorState`` note with the last rendered SHA-256."""
        actual = hashlib.sha256(live_note_utf8.encode("utf-8")).hexdigest()
        state = Bookkeeping.get_state(store, program)
        expected = state.get("last_rendered_sha256") if state else None
        drifted = bool(expected) and actual != expected
        return {
            "drifted": drifted,
            "expected_sha256": expected,
            "actual_sha256": actual,
            "code": "mirror_drift_detected" if drifted else None,
        }

    @staticmethod
    def reclaim_pending(store: Store) -> bool:
        """Whether any journal directory is queued for the detached reclaim worker."""
        try:
            rows = store.read("SELECT 1 FROM prog_bookkeeping_reclaim LIMIT 1")
        except sqlite3.OperationalError:
            return False
        return bool(rows)

    # ------------------------------------------------------------------ CAS command writers

    def _now(self, now: float | None) -> float:
        return float(self.clock()) if now is None else float(now)

    @contextmanager
    def _tx(self, tx: Tx | None) -> Iterator[Tx]:
        if tx is not None:
            yield tx
            return
        with self.store.write("prog") as inner:
            yield inner

    def record_journal(
        self,
        *,
        journal_key: str,
        program: str,
        operation_id: str,
        kind: str,
        instruction_ref: str | None,
        input_sha256: str,
        input_bytes: int,
        outcome: str,
        receipt_ap: str | None = None,
        journal_dir: str | None = None,
        journal_path: str,
        summary: Mapping[str, Any],
        started_at: float | None = None,
        finished_at: float | None = None,
        now: float | None = None,
        tx: Tx | None = None,
    ) -> dict[str, Any]:
        """Upsert one operation journal row, preserving its Phase-2 ledger on update."""
        self.require_migrated()
        key = str(journal_key)
        if not key.strip():
            raise BookkeepingInvalid("a journal key is required")
        handle = normalize_program(program)
        if kind not in JOURNAL_KINDS:
            raise BookkeepingInvalid(f"a journal kind is one of {JOURNAL_KINDS}, not {kind!r}")
        sql_outcome = normalize_outcome(outcome)
        if not isinstance(input_sha256, str) or not input_sha256.strip():
            raise BookkeepingInvalid("an input SHA-256 is required")
        if int(input_bytes) < 0:
            raise BookkeepingInvalid("input bytes cannot be negative")
        if not isinstance(journal_path, str) or not journal_path.strip():
            raise BookkeepingInvalid("a journal path is required")
        stamp = self._now(now)
        started = float(started_at) if started_at is not None else stamp
        finished = float(finished_at) if finished_at is not None else None
        receipt = _valid_ap(receipt_ap, "receipt_ap") if receipt_ap is not None else None
        directory = str(journal_dir) if journal_dir is not None else None
        payload = dict(summary) if isinstance(summary, Mapping) else None
        if payload is None:
            raise BookkeepingInvalid(f"a journal summary is a mapping, not {summary!r}")
        payload.setdefault("outcome", str(outcome))
        summary_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self._tx(tx) as cursor:
            row = cursor.execute(
                "SELECT version, outcome FROM prog_operation_journals WHERE journal_key = ?", (key,)
            ).fetchone()
            if row is not None and row["outcome"] == "abandoned" and sql_outcome != "abandoned":
                raise BookkeepingConflict("journal_abandoned", code="conflict")
            if row is None:
                cursor.execute(
                    "INSERT INTO prog_operation_journals("
                    "journal_key, program, operation_id, kind, instruction_ref, input_sha256, input_bytes, outcome, "
                    "receipt_ap, journal_dir, journal_path, summary_json, started_at, updated_at, finished_at, version"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
                    (key, handle, str(operation_id), kind, instruction_ref, input_sha256, int(input_bytes),
                     sql_outcome, receipt, directory, journal_path, summary_json, started, stamp, finished),
                )
                version = 1
            else:
                version = int(row["version"])
                updated = cursor.execute(
                    "UPDATE prog_operation_journals SET program = ?, operation_id = ?, kind = ?, instruction_ref = ?, "
                    "input_sha256 = ?, input_bytes = ?, outcome = ?, receipt_ap = ?, journal_dir = ?, journal_path = ?, "
                    "summary_json = ?, started_at = ?, updated_at = ?, finished_at = ?, version = version + 1 "
                    "WHERE journal_key = ? AND version = ?",
                    (handle, str(operation_id), kind, instruction_ref, input_sha256, int(input_bytes), sql_outcome,
                     receipt, directory, journal_path, summary_json, started, stamp, finished, key, version),
                ).rowcount
                if updated != 1:
                    raise BookkeepingConflict(f"journal {key} changed under us", code="conflict")
                version += 1
        return {
            "journal_key": key,
            "program": handle,
            "kind": kind,
            "outcome": sql_outcome,
            "version": version,
            "started_at": started,
            "updated_at": stamp,
            "finished_at": finished,
        }

    def set_history_dock(
        self,
        program: str,
        history_dock_ap: str,
        *,
        state_handle: str | None = None,
        now: float | None = None,
        tx: Tx | None = None,
    ) -> dict[str, Any]:
        """Set (or create) the one bounded history Dock handle for a program."""
        self.require_migrated()
        handle = normalize_program(program)
        dock = _valid_ap(history_dock_ap, "history_dock_ap")
        state = _valid_ap(state_handle, "state_handle") if state_handle is not None else None
        stamp = self._now(now)
        with self._tx(tx) as cursor:
            row = cursor.execute(
                "SELECT version FROM prog_conductor_state WHERE program = ?", (handle,)
            ).fetchone()
            if row is None:
                cursor.execute(
                    "INSERT INTO prog_conductor_state(program, state_handle, history_dock_ap, updated_at, version) "
                    "VALUES (?, ?, ?, ?, 1)",
                    (handle, state, dock, stamp),
                )
                version = 1
            else:
                version = int(row["version"])
                updated = cursor.execute(
                    "UPDATE prog_conductor_state SET history_dock_ap = ?, state_handle = COALESCE(?, state_handle), "
                    "updated_at = ?, version = version + 1 WHERE program = ? AND version = ?",
                    (dock, state, stamp, handle, version),
                ).rowcount
                if updated != 1:
                    raise BookkeepingConflict(f"state version conflict for {handle}", code="conflict")
                version += 1
        return {"program": handle, "history_dock_ap": dock, "version": version}

    def set_rendered_sha256(
        self,
        program: str,
        sha256_hex: str,
        *,
        state_handle: str | None = None,
        min_version: int | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Stamp the mirror's last rendered SHA-256, never from a stale renderer.

        A renderer that read version ``V`` may stamp only while the state is still at
        ``V``; when the state has moved on, nothing is written and the current version is
        returned so the caller re-reads and re-renders instead of overwriting a newer
        mirror with an older one. The state's own ``version`` never moves here.
        """
        self.require_migrated()
        handle = normalize_program(program)
        digest = str(sha256_hex).strip().lower()
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise BookkeepingInvalid(f"a rendered SHA-256 is 64 hexadecimal characters, not {sha256_hex!r}")
        state = _valid_ap(state_handle, "state_handle") if state_handle is not None else None
        stamp = self._now(now)
        with self.store.write("prog") as cursor:
            row = cursor.execute(
                "SELECT version FROM prog_conductor_state WHERE program = ?", (handle,)
            ).fetchone()
            if row is None:
                raise BookkeepingNotFound(f"no conductor state for {handle}")
            current = int(row["version"])
            if min_version is not None and current != int(min_version):
                return {"updated": False, "current_version": current}
            cursor.execute(
                "UPDATE prog_conductor_state SET last_rendered_sha256 = ?, state_handle = COALESCE(?, state_handle), "
                "updated_at = ? WHERE program = ? AND version = ?",
                (digest, state, stamp, handle, current),
            )
        return {"updated": True, "current_version": current, "sha256": digest}

    def _commit_phase2(
        self,
        *,
        program: str,
        journal_key: str,
        expected_version: int,
        stamp: float,
        assignments: Sequence[tuple[str, Sequence[Any]]],
        upsert_items: Sequence[Mapping[str, Any]],
        settle_items: Sequence[tuple[str, str]],
    ) -> dict[str, Any]:
        """The one Phase-2 transaction shared by ``step`` and ``handoff``."""
        handle = normalize_program(program)
        key = str(journal_key)
        expected = int(expected_version)
        with self.store.write("prog") as tx:
            journal = tx.execute(
                "SELECT * FROM prog_operation_journals WHERE journal_key = ?", (key,)
            ).fetchone()
            if journal is None:
                raise BookkeepingNotFound(f"no operation journal {key}")
            if _phase2_ambiguous(journal):
                raise BookkeepingConflict(
                    f"ambiguous_phase2_state: journal {key} carries a pre-cutover ambiguity marker",
                    code="ambiguous_phase2_state",
                )
            state = tx.execute(
                "SELECT * FROM prog_conductor_state WHERE program = ?", (handle,)
            ).fetchone()
            if state is None:
                raise BookkeepingNotFound(f"no conductor state for {handle}")
            if journal["phase2_committed_at"] is not None:
                # Idempotent no-op: a newer operation may own the state; never roll it back.
                return {
                    "already_committed": True,
                    "state_version": int(journal["phase2_state_version"] or 0),
                    "current_state_version": int(state["version"]),
                    "state": _state_dict(state),
                    "open_items": _open_items(tx, handle),
                }
            found = int(state["version"])
            if found != expected:
                raise BookkeepingConflict(
                    f"state version conflict for {handle}: expected {expected}, found {found}", code="conflict"
                )
            column_sql = ["updated_at = ?", "version = version + 1"]
            column_args: list[Any] = [stamp]
            for fragment, values in assignments:
                column_sql.append(fragment)
                column_args.extend(values)
            changed = tx.execute(
                f"UPDATE prog_conductor_state SET {', '.join(column_sql)} WHERE program = ? AND version = ?",
                (*column_args, handle, expected),
            ).rowcount
            if changed != 1:
                raise BookkeepingConflict(
                    f"state version conflict for {handle}: expected {expected}, found {found}", code="conflict"
                )
            _apply_items(tx, handle, upsert_items, settle_items, stamp)
            new_version = expected + 1
            stamped = tx.execute(
                "UPDATE prog_operation_journals SET phase2_committed_at = ?, phase2_state_version = ?, "
                "updated_at = ?, version = version + 1 WHERE journal_key = ? AND phase2_committed_at IS NULL",
                (stamp, new_version, stamp, key),
            ).rowcount
            if stamped != 1:
                raise BookkeepingConflict(
                    f"ambiguous_phase2_state: journal {key} was committed by another writer",
                    code="ambiguous_phase2_state",
                )
            after = tx.execute(
                "SELECT * FROM prog_conductor_state WHERE program = ?", (handle,)
            ).fetchone()
            return {
                "already_committed": False,
                "state_version": new_version,
                "current_state_version": new_version,
                "state": _state_dict(after),
                "open_items": _open_items(tx, handle),
            }

    def step(
        self,
        program: str,
        *,
        journal_key: str,
        expected_version: int,
        next_step: Any = _UNSET,
        next_reads: Any = _UNSET,
        pending_halt: Any = _UNSET,
        log_head_ap: Any = _UNSET,
        state_handle: Any = _UNSET,
        state_extra: Any = _UNSET,
        upsert_items: Sequence[Mapping[str, Any]] = (),
        settle_items: Sequence[tuple[str, str]] = (),
        ack_handoff: bool = True,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Commit one step's Phase 2 (state + items + this operation's ledger) atomically."""
        self.require_migrated()
        stamp = self._now(now)
        assignments: list[tuple[str, Sequence[Any]]] = []
        if next_step is not _UNSET:
            assignments.append(("next_step = ?", (None if next_step is None else str(next_step),)))
        if next_reads is not _UNSET:
            assignments.append(("next_reads_json = ?", (_json_array(next_reads, "next_reads"),)))
        if pending_halt is not _UNSET:
            assignments.append((
                "pending_halt_json = ?",
                (None if pending_halt is None else _json_object(pending_halt, "pending_halt"),),
            ))
        if log_head_ap is not _UNSET:
            assignments.append(("log_head_ap = ?", (None if log_head_ap is None else _valid_ap(log_head_ap, "log_head_ap"),)))
        if state_handle is not _UNSET:
            assignments.append(("state_handle = ?", (None if state_handle is None else _valid_ap(state_handle, "state_handle"),)))
        if state_extra is not _UNSET:
            assignments.append((
                "state_extra_json = ?",
                ("{}" if state_extra is None else _json_object(state_extra, "state_extra"),),
            ))
        if ack_handoff:
            assignments.append(("handoff_active = 0", ()))
        return self._commit_phase2(
            program=program,
            journal_key=journal_key,
            expected_version=expected_version,
            stamp=stamp,
            assignments=assignments,
            upsert_items=upsert_items,
            settle_items=settle_items,
        )

    def handoff(
        self,
        program: str,
        *,
        journal_key: str,
        expected_version: int,
        reason: str,
        predecessor_n: int,
        successor_n: int | None = None,
        stopped_at: float | None = None,
        chat_notes: Sequence[Mapping[str, Any]] = (),
        next_step: Any = _UNSET,
        next_reads: Any = _UNSET,
        pending_halt: Any = _UNSET,
        log_head_ap: Any = _UNSET,
        state_handle: Any = _UNSET,
        state_extra: Any = _UNSET,
        upsert_items: Sequence[Mapping[str, Any]] = (),
        settle_items: Sequence[tuple[str, str]] = (),
        now: float | None = None,
    ) -> dict[str, Any]:
        """Commit one handoff's Phase 2, raising the baton in the same transaction."""
        self.require_migrated()
        stamp = self._now(now)
        stop = float(stopped_at) if stopped_at is not None else stamp
        notes = [dict(note) if isinstance(note, Mapping) else note for note in chat_notes]
        assignments: list[tuple[str, Sequence[Any]]] = [
            ("handoff_active = 1", ()),
            ("handoff_reason = ?", (str(reason),)),
            ("handoff_predecessor_n = ?", (int(predecessor_n),)),
            ("handoff_successor_n = ?", (int(successor_n) if successor_n is not None else None,)),
            ("handoff_stopped_at = ?", (stop,)),
            ("handoff_chat_notes_json = ?", (json.dumps(notes, ensure_ascii=False, sort_keys=True),)),
        ]
        if next_step is not _UNSET:
            assignments.append(("next_step = ?", (None if next_step is None else str(next_step),)))
        if next_reads is not _UNSET:
            assignments.append(("next_reads_json = ?", (_json_array(next_reads, "next_reads"),)))
        if pending_halt is not _UNSET:
            assignments.append((
                "pending_halt_json = ?",
                (None if pending_halt is None else _json_object(pending_halt, "pending_halt"),),
            ))
        if log_head_ap is not _UNSET:
            assignments.append(("log_head_ap = ?", (None if log_head_ap is None else _valid_ap(log_head_ap, "log_head_ap"),)))
        if state_handle is not _UNSET:
            assignments.append(("state_handle = ?", (None if state_handle is None else _valid_ap(state_handle, "state_handle"),)))
        if state_extra is not _UNSET:
            assignments.append((
                "state_extra_json = ?",
                ("{}" if state_extra is None else _json_object(state_extra, "state_extra"),),
            ))
        return self._commit_phase2(
            program=program,
            journal_key=journal_key,
            expected_version=expected_version,
            stamp=stamp,
            assignments=assignments,
            upsert_items=upsert_items,
            settle_items=settle_items,
        )

    def ack_handoff(
        self,
        program: str,
        *,
        reason: str,
        actor: str,
        expected_version: int | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Exit (iii): an explicit acknowledgement clears ``handoff_active`` and records who."""
        self.require_migrated()
        handle = normalize_program(program)
        stamp = self._now(now)
        with self.store.write("prog") as tx:
            row = tx.execute(
                "SELECT * FROM prog_conductor_state WHERE program = ?", (handle,)
            ).fetchone()
            if row is None:
                raise BookkeepingNotFound(f"no conductor state for {handle}")
            current = int(row["version"])
            if expected_version is not None and int(expected_version) != current:
                raise BookkeepingConflict(
                    f"state version conflict for {handle}: expected {int(expected_version)}, found {current}",
                    code="conflict",
                )
            extra = _as_mapping(row["state_extra_json"]) or {}
            extra["last_handoff_ack"] = {"reason": str(reason), "actor": str(actor), "at": stamp}
            changed = tx.execute(
                "UPDATE prog_conductor_state SET handoff_active = 0, state_extra_json = ?, updated_at = ?, "
                "version = version + 1 WHERE program = ? AND version = ?",
                (json.dumps(extra, ensure_ascii=False, sort_keys=True), stamp, handle, current),
            ).rowcount
            if changed != 1:
                raise BookkeepingConflict(f"state version conflict for {handle}", code="conflict")
        return {"program": handle, "handoff_active": False, "version": current + 1, "acked": True}

    def retarget_handoff(self, program: str, *, successor_n: int, now: float | None = None) -> dict[str, Any]:
        """Exit (ii): point a live baton at the replacement Conductor, never blocking launch."""
        if not self.is_migrated():
            return {"retargeted": False, "reason": "not_migrated"}
        handle = normalize_program(program)
        stamp = self._now(now)
        with self.store.write("prog") as tx:
            row = tx.execute(
                "SELECT * FROM prog_conductor_state WHERE program = ?", (handle,)
            ).fetchone()
            if row is None or int(row["handoff_active"]) != 1:
                return {"retargeted": False, "reason": "no_active_handoff"}
            current = int(row["version"])
            changed = tx.execute(
                "UPDATE prog_conductor_state SET handoff_successor_n = ?, updated_at = ?, version = version + 1 "
                "WHERE program = ? AND version = ? AND handoff_active = 1",
                (int(successor_n), stamp, handle, current),
            ).rowcount
            if changed != 1:
                raise BookkeepingConflict(f"state version conflict for {handle}", code="conflict")
        return {"retargeted": True, "program": handle, "successor_n": int(successor_n), "version": current + 1}

    def settle_item(
        self,
        program: str,
        item_kind: str,
        item_key: str,
        *,
        status: str = "settled",
        now: float | None = None,
    ) -> dict[str, Any]:
        """Move one open item to ``settled`` or ``retired`` under its own version."""
        self.require_migrated()
        handle = normalize_program(program)
        if item_kind not in ITEM_KINDS:
            raise BookkeepingInvalid(f"an item kind is one of {ITEM_KINDS}, not {item_kind!r}")
        if status not in ("settled", "retired"):
            raise BookkeepingInvalid(f"a settled status is 'settled' or 'retired', not {status!r}")
        stamp = self._now(now)
        with self.store.write("prog") as tx:
            row = tx.execute(
                "SELECT version FROM prog_conductor_items WHERE program = ? AND item_kind = ? AND item_key = ?",
                (handle, item_kind, str(item_key)),
            ).fetchone()
            if row is None:
                raise BookkeepingNotFound(f"no item {item_kind}:{item_key} for {handle}")
            version = int(row["version"])
            changed = tx.execute(
                "UPDATE prog_conductor_items SET status = ?, settled_at = ?, version = version + 1 "
                "WHERE program = ? AND item_kind = ? AND item_key = ? AND version = ?",
                (status, stamp, handle, item_kind, str(item_key), version),
            ).rowcount
            if changed != 1:
                raise BookkeepingConflict(f"item {item_kind}:{item_key} changed under us", code="conflict")
        return {"program": handle, "item_kind": item_kind, "item_key": str(item_key),
                "status": status, "version": version + 1}

    def update_item(
        self,
        program: str,
        item_kind: str,
        item_key: str,
        *,
        session_id: str | None = None,
        payload_updates: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Merge a start readback into one open item under its own version.

        A missing or already settled/retired row is a clean no-op (``updated: False``): a quick
        program and a support job carry no ``in_flight`` item, and a late readback must never
        fail the operation that already recorded its start."""
        self.require_migrated()
        handle = normalize_program(program)
        kind = str(item_kind)
        key = str(item_key)
        if kind not in ITEM_KINDS:
            raise BookkeepingInvalid(f"an item kind is one of {ITEM_KINDS}, not {kind!r}")
        if not key.strip():
            raise BookkeepingInvalid("an item key is required")
        updates = dict(payload_updates or {})
        if session_id is not None:
            updates.setdefault("session_id", str(session_id))
        stamp = self._now(now)
        with self.store.write("prog") as tx:
            row = tx.execute(
                "SELECT version, status, session_id, payload_json FROM prog_conductor_items "
                "WHERE program = ? AND item_kind = ? AND item_key = ?",
                (handle, kind, key),
            ).fetchone()
            if row is None or row["status"] != "open":
                return {"program": handle, "item_kind": kind, "item_key": key,
                        "session_id": session_id, "updated": False, "at": stamp}
            version = int(row["version"])
            payload = _as_mapping(row["payload_json"]) or {}
            payload.update(updates)
            session = str(session_id) if session_id is not None else row["session_id"]
            changed = tx.execute(
                "UPDATE prog_conductor_items SET session_id = ?, payload_json = ?, version = version + 1 "
                "WHERE program = ? AND item_kind = ? AND item_key = ? AND version = ? AND status = 'open'",
                (session, _json_object(payload, "item payload"), handle, kind, key, version),
            ).rowcount
            if changed != 1:
                raise BookkeepingConflict(f"item {kind}:{key} changed under us", code="conflict")
        return {"program": handle, "item_kind": kind, "item_key": key, "session_id": session,
                "updated": True, "status": "open", "version": version + 1, "at": stamp}

    def abandon_journal(
        self,
        journal_key: str,
        *,
        reason: str,
        actor: str,
        base_dir: Path | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Transition an in-progress/unknown journal to ``abandoned`` under its disk lock."""
        self.require_migrated()
        key = str(journal_key)
        stamp = self._now(now)
        rows = self.store.read("SELECT * FROM prog_operation_journals WHERE journal_key = ?", (key,))
        if not rows:
            raise BookkeepingNotFound(f"no operation journal {key}")
        row = dict(rows[0])
        if row["outcome"] not in ("in_progress", "unknown"):
            raise BookkeepingConflict(
                f"journal {key} is {row['outcome']!r}; only in-progress or unknown can be abandoned",
                code="conflict",
            )
        stream = None
        try:
            directory = row.get("journal_dir")
            if directory:
                folder = Path(str(directory))
                if folder.exists():
                    lock_path = folder / "execution.lock"
                    stream = lock_path.open("a+b")
                    try:
                        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        raise BookkeepingConflict(
                            f"journal_lock_held: an executor holds {lock_path}", code="journal_lock_held"
                        ) from None
            summary = _as_mapping(row.get("summary_json")) or {}
            summary["outcome"] = summary.get("outcome", row["outcome"])
            summary["abandon_reason"] = str(reason)
            summary["abandoned_by"] = str(actor)
            summary["abandoned_at"] = stamp
            version = int(row["version"])
            with self.store.write("prog") as tx:
                changed = tx.execute(
                    "UPDATE prog_operation_journals SET outcome = 'abandoned', finished_at = ?, updated_at = ?, "
                    "summary_json = ?, version = version + 1 WHERE journal_key = ? AND version = ?",
                    (stamp, stamp, json.dumps(summary, ensure_ascii=False, sort_keys=True), key, version),
                ).rowcount
                if changed != 1:
                    raise BookkeepingConflict(f"journal {key} changed under us", code="conflict")
        finally:
            if stream is not None:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
                stream.close()
        return {"journal_key": key, "outcome": "abandoned", "version": version + 1, "at": stamp}

    @staticmethod
    def on_program_seal(tx: Tx, program: str, ts: float) -> None:
        """Exit (iv): the seal's own transaction clears the baton and retires open items."""
        exists = tx.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'prog_conductor_state'"
        ).fetchone()
        if exists is None:
            return
        try:
            handle = normalize_program(program)
        except BookkeepingInvalid:
            return
        stamp = float(ts)
        tx.execute(
            "UPDATE prog_conductor_state SET handoff_active = 0, updated_at = ?, version = version + 1 "
            "WHERE program = ? AND handoff_active = 1",
            (stamp, handle),
        )
        tx.execute(
            "UPDATE prog_conductor_items SET status = 'retired', settled_at = COALESCE(settled_at, ?), "
            "version = version + 1 WHERE program = ? AND status = 'open'",
            (stamp, handle),
        )

    # ------------------------------------------------------------------ SQLite-only retention

    def prune_items_step(
        self,
        now: float,
        after: tuple[float, int] | None = None,
        *,
        delete_limit: int = RETENTION_BATCH_LIMIT,
        examine_limit: int = 200,
    ) -> RetentionStep:
        """Delete at most one bounded batch of settled/retired items older than 90 days."""
        if not self.is_migrated():
            return RetentionStep(0, 0, None, True)
        cutoff = float(now) - ITEMS_RETENTION_DAYS * 86400
        with self.store.write("prog") as tx:
            return step_retention_delete(
                tx,
                table="prog_conductor_items",
                age_expr="settled_at",
                cutoff=cutoff,
                after=after,
                columns="status",
                predicate=lambda row: row["status"] in ("settled", "retired"),
                nullable_age=True,
                delete_limit=int(delete_limit),
                examine_limit=int(examine_limit),
            )

    def prune_journals_step(
        self,
        now: float,
        after: tuple[float, int] | None = None,
        *,
        limit: int = RETENTION_BATCH_LIMIT,
    ) -> RetentionStep:
        """Queue old terminal journal directories and prune old terminal rows; SQLite only."""
        if not self.is_migrated():
            return RetentionStep(0, 0, None, True)
        stamp = float(now)
        cutoff_dir = stamp - JOURNAL_DIR_RETENTION_DAYS * 86400
        cutoff_row = stamp - JOURNAL_ROW_RETENTION_DAYS * 86400
        batch = int(limit)
        fetch = batch + 1
        with self.store.write("prog") as tx:
            sql = (
                "SELECT rowid AS _rowid, finished_at AS _age, journal_key, journal_dir "
                "FROM prog_operation_journals "
                "WHERE outcome IN ('completed', 'failed', 'abandoned') AND finished_at IS NOT NULL "
                "AND finished_at < ? AND ("
                "(journal_dir IS NOT NULL AND NOT EXISTS ("
                "SELECT 1 FROM prog_bookkeeping_reclaim r WHERE r.path = prog_operation_journals.journal_dir)) "
                "OR (journal_dir IS NULL AND finished_at < ?)) "
            )
            args: list[Any] = [cutoff_dir, cutoff_row]
            if after is not None:
                last_age, last_rowid = float(after[0]), int(after[1])
                sql += "AND (finished_at > ? OR (finished_at = ? AND rowid > ?)) "
                args.extend([last_age, last_age, last_rowid])
            sql += "ORDER BY finished_at ASC, rowid ASC LIMIT ?"
            args.append(fetch)
            rows = tx.execute(sql, tuple(args)).fetchall()
            examined = 0
            queued_new = 0
            deleted = 0
            actions = 0
            hit_cap = False
            last_key = after
            for row in rows:
                if actions >= batch:
                    hit_cap = True
                    break
                examined += 1
                last_key = (float(row["_age"]), int(row["_rowid"]))
                if row["journal_dir"] is not None:
                    inserted = tx.execute(
                        "INSERT OR IGNORE INTO prog_bookkeeping_reclaim(path, journal_key, kind, queued_at) "
                        "VALUES (?, ?, 'journal_dir', ?)",
                        (str(row["journal_dir"]), str(row["journal_key"]), stamp),
                    ).rowcount
                    queued_new += inserted
                    actions += inserted
                else:
                    removed = tx.execute(
                        "DELETE FROM prog_operation_journals WHERE journal_key = ?", (str(row["journal_key"]),)
                    ).rowcount
                    deleted += removed
                    actions += removed
            exhausted = (not hit_cap) and (len(rows) < fetch)
            return RetentionStep(
                examined=examined,
                deleted=deleted,
                cursor=None if exhausted else last_key,
                exhausted=exhausted,
            )

    # ------------------------------------------------------------------ off-keeper disk reclaim

    def reclaim_disk(
        self,
        *,
        base_dir: Path | None = None,
        limit: int = 32,
        budget_s: float = 10.0,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Reclaim queued journal directories: locked, confined beneath the root, one row at a time."""
        self.require_migrated()
        root = (Path(base_dir) if base_dir is not None
                else (self.base_dir if self.base_dir is not None else default_bookkeeping_dir())).resolve()
        stamp = self._now(now)
        started = time.monotonic()
        reclaimed = 0
        already_gone = 0
        skipped_locked = 0
        errors: list[dict[str, Any]] = []
        rows = self.store.read(
            "SELECT path, journal_key FROM prog_bookkeeping_reclaim ORDER BY queued_at ASC, rowid ASC LIMIT ?",
            (int(limit),),
        )
        for row in rows:
            if time.monotonic() - started >= float(budget_s):
                break
            raw = str(row["path"])
            target = Path(raw).resolve()
            if not (target.is_relative_to(root) and target != root
                    and target.parent != root and target.parent.parent == root):
                errors.append({"path": raw, "code": "path_escape_refused"})
                continue
            stream = None
            try:
                if target.exists():
                    stream = (target / "execution.lock").open("a+b")
                    try:
                        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        skipped_locked += 1
                        continue
                    try:
                        shutil.rmtree(target)
                    except FileNotFoundError:
                        already_gone += 1
                    except OSError as error:
                        errors.append({"path": raw, "code": "delete_failed", "detail": str(error)})
                        continue
                    else:
                        reclaimed += 1
                else:
                    already_gone += 1
            finally:
                if stream is not None:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
                    stream.close()
            with self.store.write("prog") as tx:
                tx.execute(
                    "UPDATE prog_operation_journals SET journal_dir = NULL, updated_at = ?, version = version + 1 "
                    "WHERE journal_key = ?",
                    (stamp, str(row["journal_key"])),
                )
                tx.execute("DELETE FROM prog_bookkeeping_reclaim WHERE path = ?", (raw,))
        remaining_rows = self.store.read("SELECT COUNT(*) AS n FROM prog_bookkeeping_reclaim")
        return {
            "ok": not errors,
            "reclaimed": reclaimed,
            "already_gone": already_gone,
            "skipped_locked": skipped_locked,
            "errors": errors,
            "remaining": int(remaining_rows[0]["n"]) if remaining_rows else 0,
        }


# ---------------------------------------------------------------------------------
# Small internal helpers that need the class's exceptions
# ---------------------------------------------------------------------------------


def _apply_items(
    tx: Tx,
    program: str,
    upsert_items: Sequence[Mapping[str, Any]],
    settle_items: Sequence[tuple[str, str]],
    stamp: float,
) -> None:
    """Upsert open items and settle existing ones inside the caller's Phase-2 transaction."""
    for raw in upsert_items or ():
        item = dict(raw)
        kind = str(item.get("item_kind") or "")
        key = str(item.get("item_key") or "")
        if kind not in ITEM_KINDS:
            raise BookkeepingInvalid(f"an item kind is one of {ITEM_KINDS}, not {kind!r}")
        if not key.strip():
            raise BookkeepingInvalid("an item key is required")
        socket_ap = item.get("socket_ap")
        socket_ap = _valid_ap(socket_ap, "socket_ap") if socket_ap is not None else None
        session_id = item.get("session_id")
        session_id = str(session_id) if session_id is not None else None
        payload_json = item.get("payload_json")
        if payload_json is None:
            payload_json = _json_object(item.get("payload") or {}, "item payload")
        else:
            payload_json = _json_object(payload_json, "item payload")
        status = str(item.get("status") or "open")
        if status not in ITEM_STATUSES:
            raise BookkeepingInvalid(f"an item status is one of {ITEM_STATUSES}, not {status!r}")
        existing = tx.execute(
            "SELECT version FROM prog_conductor_items WHERE program = ? AND item_kind = ? AND item_key = ?",
            (program, kind, key),
        ).fetchone()
        if existing is None:
            tx.execute(
                "INSERT INTO prog_conductor_items(program, item_kind, item_key, socket_ap, session_id, status, "
                "payload_json, opened_at, settled_at, version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
                (program, kind, key, socket_ap, session_id, status, payload_json, stamp,
                 None if status == "open" else stamp),
            )
        else:
            version = int(existing["version"])
            changed = tx.execute(
                "UPDATE prog_conductor_items SET socket_ap = ?, session_id = ?, status = ?, payload_json = ?, "
                "settled_at = ?, version = version + 1 WHERE program = ? AND item_kind = ? AND item_key = ? "
                "AND version = ?",
                (socket_ap, session_id, status, payload_json, None if status == "open" else stamp,
                 program, kind, key, version),
            ).rowcount
            if changed != 1:
                raise BookkeepingConflict(f"item {kind}:{key} changed under us", code="conflict")
    for pair in settle_items or ():
        try:
            kind, key = pair
        except (TypeError, ValueError):
            raise BookkeepingInvalid(f"a settle item is a (kind, key) pair, not {pair!r}") from None
        if kind not in ITEM_KINDS:
            raise BookkeepingInvalid(f"an item kind is one of {ITEM_KINDS}, not {kind!r}")
        tx.execute(
            "UPDATE prog_conductor_items SET status = 'settled', settled_at = ?, version = version + 1 "
            "WHERE program = ? AND item_kind = ? AND item_key = ? AND status = 'open'",
            (stamp, program, kind, str(key)),
        )


def _encode_journal_cursor(started_at: float, journal_key: str) -> str:
    return json.dumps([float(started_at), str(journal_key)])


def _decode_journal_cursor(cursor: str) -> tuple[float, str]:
    try:
        parsed = json.loads(str(cursor))
    except (TypeError, ValueError):
        raise BookkeepingInvalid(f"a journal cursor is [started_at, journal_key], not {cursor!r}") from None
    if (not isinstance(parsed, list) or len(parsed) != 2
            or not isinstance(parsed[1], str)):
        raise BookkeepingInvalid(f"a journal cursor is [started_at, journal_key], not {cursor!r}")
    try:
        return float(parsed[0]), parsed[1]
    except (TypeError, ValueError):
        raise BookkeepingInvalid(f"a journal cursor is [started_at, journal_key], not {cursor!r}") from None
