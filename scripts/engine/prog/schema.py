"""The program records' one schema (``prog.records``): ``prog_records`` for the seven retained extended kinds.

``prog_records`` holds the seven retained ``EXTENDED_KINDS`` (``archive_cut``, ``dev_artifact``,
``dev_artifact_cleanup``, ``curation_checkpoint``, ``tether``, ``carry_container``, ``launch_clearance``) — one
primary key ``(program, kind, id)``, a compare-and-set ``version`` and a JSON ``body`` carrying the record's own
payload. Every field the store queries is promoted to a typed column, so the schema carries zero JSON-payload
extraction predicates and zero expression indexes.

Steps 1 and 2 remain verbatim so any v1 or v2 store migrates cleanly in sequence. Step 3 (Unit 5 ``U5-P6``, raising
``min_writer_version = 3`` and ``min_reader_version = 3``) deletes all rows of the eight cut control-plane kinds
(``wait``, ``milestone``, ``stop``, ``resume``, ``seal``, ``seal_request``, ``pause``, ``program_config``), rebuilds
``prog_records`` by copy-drop-copy (never a table rename: SQLite's rename fixup reads and rewrites
``sqlite_temp_master``, which the store's one-database rule refuses) with ``CHECK(kind IN (...))`` narrowed to the
seven ``EXTENDED_KINDS``, drops the three cut partial indexes (``prog_records_open_waits``,
``prog_records_queue_due``, ``prog_records_active_pauses``), keeps ``prog_records_kind_ending`` and
``prog_records_updated``, and drops ``prog_meta``.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import math
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..store import Store

SCHEMA_NAME = "prog.records"
MIN_WRITER_VERSION = 3
MIN_READER_VERSION = 3

# The seven retained extended kinds (Destination 2 Unit 5 U5-P6).
EXTENDED_KINDS: tuple[str, ...] = (
    "archive_cut", "dev_artifact", "dev_artifact_cleanup", "curation_checkpoint",
    "tether", "carry_container", "launch_clearance",
)
RECORD_KINDS: tuple[str, ...] = EXTENDED_KINDS

# Historical kind lists frozen solely for Steps 1-2 replay and Step 3's cut-kind deletion.
_CUT_KINDS: tuple[str, ...] = (
    "wait", "milestone", "stop", "resume", "seal", "seal_request", "pause", "program_config",
)
_V2_RECORD_KINDS: tuple[str, ...] = (*_CUT_KINDS, *EXTENDED_KINDS)

# Typed vocabularies for the seven retained extended kinds.
ARCHIVE_CUT_STATUSES: tuple[str, ...] = ("staged", "exported", "verified", "failed")
CLEANUP_DISPOSITIONS: tuple[str, ...] = ("removed", "already_gone", "handed_on", "failed")
TETHER_STATES: tuple[str, ...] = ("active", "released")
CARRY_STATES: tuple[str, ...] = ("staged", "applied", "archived")
CLEARANCE_STATES: tuple[str, ...] = ("cleared", "revoked")

# Legacy constant definitions deferred to checkpoint 5h alongside import removals in
# engine/prog/{__init__,store}.py; unused by PROG_SCHEMA, RECORD_KINDS, or validate_body.
WAIT_SUBKINDS: tuple[str, ...] = ("decision", "scheduled_event")
SEAL_STATES: tuple[str, ...] = ("sealed", "reopened")
SEAL_OUTCOMES: tuple[str, ...] = ("completed", "stopped")
SEAL_REQUEST_STATES: tuple[str, ...] = ("queued", "running", "done", "refused", "cancelled", "uncertain")
SEAL_REQUEST_ACTIONS: tuple[str, ...] = ("seal", "reopen", "release", "release_revoke", "pause", "unpause")
POLICY_SOURCES: tuple[str, ...] = ("stage_config", "root_policy", "quick_policy", "seed_stub")
PROGRAM_KINDS: tuple[str, ...] = ("quick", "full")
PAUSE_VIAS: tuple[str, ...] = ("cli", "app:desktop", "app:phone")
STRIP_POLICY_KEYS: frozenset[str] = frozenset({"hold_lines", "max_lines"})

_AP = r"\[ap:[A-Za-z0-9]{2,}\]"
_V2_KIND_LIST = ", ".join(f"'{kind}'" for kind in _V2_RECORD_KINDS)
_CUT_KIND_LIST = ", ".join(f"'{kind}'" for kind in _CUT_KINDS)
_EXTENDED_KIND_LIST = ", ".join(f"'{kind}'" for kind in EXTENDED_KINDS)

# Step 2's shape verbatim, parameterized by table name only (exact 11-column order for INSERT ... SELECT).
_PROG_RECORDS_V2_SQL = (
    "CREATE TABLE {name} ("
    "program TEXT NOT NULL CHECK("
    "substr(program, 1, 4) = '[ap:' "
    "AND substr(program, -1, 1) = ']' "
    "AND length(program) >= 6 "
    "AND substr(program, 5, length(program) - 5) NOT GLOB '*[^A-Za-z0-9]*'), "
    "kind TEXT NOT NULL CHECK("
    "kind IN (" + _V2_KIND_LIST + ")), "
    "id TEXT NOT NULL CHECK(length(trim(id)) > 0), "
    "subkind TEXT NULL, "
    "opened_at REAL NOT NULL, "
    "ended_at REAL NULL, "
    "ending TEXT NULL, "
    "due_at REAL NULL, "
    "body TEXT NOT NULL DEFAULT '{{}}' CHECK(json_valid(body)), "
    "updated_at REAL NOT NULL, "
    "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
    "PRIMARY KEY (program, kind, id))"
)

# Step 3's shape: exact same 11 columns, types, order, and PRIMARY KEY, narrowed to the 7 EXTENDED_KINDS.
_PROG_RECORDS_V3_SQL = (
    "CREATE TABLE {name} ("
    "program TEXT NOT NULL CHECK("
    "substr(program, 1, 4) = '[ap:' "
    "AND substr(program, -1, 1) = ']' "
    "AND length(program) >= 6 "
    "AND substr(program, 5, length(program) - 5) NOT GLOB '*[^A-Za-z0-9]*'), "
    "kind TEXT NOT NULL CHECK("
    "kind IN (" + _EXTENDED_KIND_LIST + ")), "
    "id TEXT NOT NULL CHECK(length(trim(id)) > 0), "
    "subkind TEXT NULL, "
    "opened_at REAL NOT NULL, "
    "ended_at REAL NULL, "
    "ending TEXT NULL, "
    "due_at REAL NULL, "
    "body TEXT NOT NULL DEFAULT '{{}}' CHECK(json_valid(body)), "
    "updated_at REAL NOT NULL, "
    "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
    "PRIMARY KEY (program, kind, id))"
)

# Steps 1-2 stay verbatim so v1 -> v2 -> v3 migrates cleanly; Step 3 is the breaking cut to the 7 EXTENDED_KINDS.
PROG_SCHEMA: tuple = (
    (
        "CREATE TABLE IF NOT EXISTS prog_meta ("
        "key TEXT PRIMARY KEY CHECK(length(trim(key)) > 0), "
        "value TEXT NOT NULL, "
        "updated_at REAL NOT NULL)",

        "CREATE TABLE IF NOT EXISTS prog_records ("
        "program TEXT NOT NULL CHECK("
        "substr(program, 1, 4) = '[ap:' "
        "AND substr(program, -1, 1) = ']' "
        "AND length(program) >= 6 "
        "AND substr(program, 5, length(program) - 5) NOT GLOB '*[^A-Za-z0-9]*'), "
        "kind TEXT NOT NULL CHECK("
        "kind IN ('wait', 'milestone', 'stop', 'resume', 'seal', 'seal_request')), "
        "id TEXT NOT NULL CHECK(length(trim(id)) > 0), "
        "subkind TEXT NULL, "
        "opened_at REAL NOT NULL, "
        "ended_at REAL NULL, "
        "ending TEXT NULL, "
        "due_at REAL NULL, "
        "body TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(body)), "
        "updated_at REAL NOT NULL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "PRIMARY KEY (program, kind, id))",

        "CREATE INDEX IF NOT EXISTS prog_records_kind_ending "
        "ON prog_records(kind, ending, program)",

        "CREATE INDEX IF NOT EXISTS prog_records_open_waits "
        "ON prog_records(program, subkind, due_at) "
        "WHERE kind = 'wait' AND ended_at IS NULL",

        "CREATE INDEX IF NOT EXISTS prog_records_queue_due "
        "ON prog_records(due_at, opened_at) "
        "WHERE kind = 'seal_request' AND ending IN ('queued', 'running')",

        "CREATE INDEX IF NOT EXISTS prog_records_updated "
        "ON prog_records(kind, updated_at)",
    ),
    # 2 · W6-Engine-Typed P3: `prog_records` is rebuilt so fifteen closed kinds are admitted. Step 1's
    # column order is kept, so INSERT ... SELECT copies every existing row; the table is installed under its final
    # name via copy-drop-copy, and every index is recreated beside the timed-pause partial index.
    (
        _PROG_RECORDS_V2_SQL.format(name="prog_records_v2"),
        "INSERT INTO prog_records_v2 SELECT * FROM prog_records",
        "DROP TABLE prog_records",
        _PROG_RECORDS_V2_SQL.format(name="prog_records"),
        "INSERT INTO prog_records SELECT * FROM prog_records_v2",
        "DROP TABLE prog_records_v2",

        "CREATE INDEX IF NOT EXISTS prog_records_kind_ending "
        "ON prog_records(kind, ending, program)",

        "CREATE INDEX IF NOT EXISTS prog_records_open_waits "
        "ON prog_records(program, subkind, due_at) "
        "WHERE kind = 'wait' AND ended_at IS NULL",

        "CREATE INDEX IF NOT EXISTS prog_records_queue_due "
        "ON prog_records(due_at, opened_at) "
        "WHERE kind = 'seal_request' AND ending IN ('queued', 'running')",

        "CREATE INDEX IF NOT EXISTS prog_records_updated "
        "ON prog_records(kind, updated_at)",

        "CREATE INDEX IF NOT EXISTS prog_records_active_pauses "
        "ON prog_records(program, due_at) "
        "WHERE kind = 'pause' AND ended_at IS NULL",
    ),
    # 3 · Destination 2 Unit 5 (U5-P6): breaking step raising min_writer_version = 3 and min_reader_version = 3.
    # Deletes all rows of the 8 cut control-plane kinds, rebuilds prog_records via copy-drop-copy with
    # CHECK(kind IN (<7 EXTENDED_KINDS>)), keeps only the 2 retained indexes, and drops prog_meta.
    (
        "DELETE FROM prog_records WHERE kind IN (" + _CUT_KIND_LIST + ")",
        _PROG_RECORDS_V3_SQL.format(name="prog_records_v3"),
        "INSERT INTO prog_records_v3 SELECT * FROM prog_records",
        "DROP TABLE prog_records",
        _PROG_RECORDS_V3_SQL.format(name="prog_records"),
        "INSERT INTO prog_records SELECT * FROM prog_records_v3",
        "DROP TABLE prog_records_v3",

        "CREATE INDEX IF NOT EXISTS prog_records_kind_ending "
        "ON prog_records(kind, ending, program)",

        "CREATE INDEX IF NOT EXISTS prog_records_updated "
        "ON prog_records(kind, updated_at)",

        "DROP TABLE IF EXISTS prog_meta",
    ),
)


# @beacon[
#   id=engine.prog.schema@ensure,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Applies PROG_SCHEMA through Store.schema('prog.records', ...) raising min_writer_version and min_reader_version to 3 atomically (deleting the 8 cut kinds, rebuilding prog_records to the 7 EXTENDED_KINDS, dropping the 3 cut partial indexes and prog_meta).,
# ]
def ensure(store: Store) -> int:
    """Apply ``prog.records`` steps through Step 3 and raise writer/reader floors to 3."""
    return store.schema(
        SCHEMA_NAME,
        PROG_SCHEMA,
        min_writer_version=MIN_WRITER_VERSION,
        min_reader_version=MIN_READER_VERSION,
    )


# ------------------------------------------------------------------------------ typed per-kind body validation


def _str(value: Any, what: str, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} is a non-empty string")
    return value


def _ap(value: Any, what: str, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not re.fullmatch(_AP, value.strip()):
        raise ValueError(f"{what} is a bracketed [ap:ALNUM] handle")
    return value.strip()


def _number(value: Any, what: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{what} is a finite number")
    if minimum is not None and float(value) < minimum:
        raise ValueError(f"{what} is >= {minimum}")
    return float(value)


def _integer(value: Any, what: str, *, minimum: int | None = None, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{what} is an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{what} is >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{what} is <= {maximum}")
    return value


def _enum(value: Any, what: str, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise ValueError(f"{what} is one of {', '.join(allowed)}, not {value!r}")
    return value


def _strings(value: Any, what: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{what} is a list of strings")
    return list(value)


def validate_body(kind: str, body: Mapping[str, Any]) -> dict[str, Any]:
    """One typed body for a retained extended ``kind`` → a clean copy of the validated payload.

    Pure: raises ``ValueError`` on any cut or unknown kind or field violation, so ``ProgRecords`` converts it to
    ``ProgInvalidRecord`` before opening a transaction and a bad payload leaves the database byte-identical.
    """
    if kind not in EXTENDED_KINDS:
        raise ValueError(f"{kind!r} is not a retained program record kind (one of {', '.join(EXTENDED_KINDS)})")
    if not isinstance(body, Mapping):
        raise ValueError(f"a {kind} body is a mapping, not {type(body).__name__}")
    data = deepcopy(dict(body))
    if kind == "archive_cut":
        _ap(data.get("cut_dock_ap"), "cut_dock_ap")
        _number(data.get("cut_at"), "cut_at")
        _integer(data.get("cut_number"), "cut_number")
        _integer(data.get("count"), "count", minimum=0)
        _enum(data.get("status"), "status", ARCHIVE_CUT_STATUSES)
        return data
    if kind == "dev_artifact":
        _str(data.get("path"), "path")
        _str(data.get("owner_unit"), "owner_unit")
        _str(data.get("purpose"), "purpose")
        _str(data.get("release_when"), "release_when")
        _number(data.get("recorded_at"), "recorded_at")
        return data
    if kind == "dev_artifact_cleanup":
        _str(data.get("path"), "path")
        _enum(data.get("disposition"), "disposition", CLEANUP_DISPOSITIONS)
        _ap(data.get("handed_to_ap"), "handed_to_ap", optional=True)
        _number(data.get("cleaned_at"), "cleaned_at")
        return data
    if kind == "curation_checkpoint":
        data["tags"] = _strings(data.get("tags"), "tags")
        data["diagram_paths"] = _strings(data.get("diagram_paths"), "diagram_paths")
        _str(data.get("commit_sha"), "commit_sha")
        _integer(data.get("level"), "level", minimum=1, maximum=3)
        _number(data.get("recorded_at"), "recorded_at")
        return data
    if kind == "tether":
        _str(data.get("target_handle"), "target_handle")
        _str(data.get("kind"), "kind")
        _enum(data.get("state"), "state", TETHER_STATES)
        _number(data.get("recorded_at"), "recorded_at")
        return data
    if kind == "carry_container":
        _ap(data.get("container_ap"), "container_ap")
        _str(data.get("from_session_id"), "from_session_id")
        _str(data.get("to_session_id"), "to_session_id")
        _enum(data.get("state"), "state", CARRY_STATES)
        _number(data.get("recorded_at"), "recorded_at")
        return data
    # launch_clearance
    _str(data.get("scope_handle"), "scope_handle")
    _str(data.get("cleared_by"), "cleared_by")
    _ap(data.get("clearance_ap"), "clearance_ap", optional=True)
    _enum(data.get("state"), "state", CLEARANCE_STATES)
    _number(data.get("recorded_at"), "recorded_at")
    return data
