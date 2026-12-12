"""The program records' one schema (W4-B §2.1; W6-Engine-Typed P3 §6.5): ``prog_meta`` and ``prog_records``.

``prog_records`` holds the fifteen closed kinds — the six lean ones (``wait``, ``milestone``, ``stop``, ``resume``,
``seal``, ``seal_request``), Dan's ``pause`` record and the program's ``program_config`` authority, plus the seven
extended kinds (``archive_cut``, ``dev_artifact``, ``dev_artifact_cleanup``, ``curation_checkpoint``, ``tether``,
``carry_container``, ``launch_clearance``) — one primary key ``(program, kind, id)``, a compare-and-set ``version`` and
a JSON ``body`` that only ever carries the record's own payload. Every field the store queries is promoted to a typed
column, so the schema carries zero JSON-payload extraction predicates and zero expression indexes (W4-B A9).

``prog_meta`` holds the two keys W4-B owns — ``records_migrated_at`` (the fail-closed cutover gate every reader and
writer checks before touching ``prog_records``) and ``seal_queue_meta`` (the Seal Queue's global pause and counters) —
beside W6-Engine-Typed's own gate and digest keys, which live here because ``prog_meta`` survives every rebuild.

Step 2 is the W6-Engine-Typed rebuild that widens ``CHECK(kind IN (...))`` to the fifteen closed kinds. It is a
copy-drop-copy rebuild (never ``ALTER TABLE RENAME``: SQLite's rename fixup reads and rewrites ``sqlite_temp_master``,
and the store's one-database rule refuses a statement aimed at temp), installed under its final name with Step 1's
exact column order so ``INSERT … SELECT`` copies every existing row, then every index is recreated plus the timed-pause
partial index. Step 1's DDL stays verbatim, so a live store already at version 1 migrates in one transaction.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime, timezone
import json
import math
import re
from typing import Any

SCHEMA_NAME = "prog.records"

# The fifteen closed kinds W6-Engine-Typed owns (L7WER9 rev 6 §6.5), in the contract's exact order. W4-C
# (`prog.boom`) and W4-D (`prog.bookkeeping`) keep their own sub-schemas, and the W4-C/W4-D table-shaped kinds are
# deliberately not program record kinds here.
RECORD_KINDS: tuple[str, ...] = (
    "wait", "milestone", "stop", "resume", "seal", "seal_request",
    "pause", "program_config", "archive_cut", "dev_artifact",
    "dev_artifact_cleanup", "curation_checkpoint", "tether",
    "carry_container", "launch_clearance",
)
WAIT_SUBKINDS: tuple[str, ...] = ("decision", "scheduled_event")
SEAL_STATES: tuple[str, ...] = ("sealed", "reopened")
SEAL_OUTCOMES: tuple[str, ...] = ("completed", "stopped")
SEAL_REQUEST_STATES: tuple[str, ...] = ("queued", "running", "done", "refused", "cancelled", "uncertain")
SEAL_REQUEST_ACTIONS: tuple[str, ...] = ("seal", "reopen", "release", "release_revoke", "pause", "unpause")

# The typed vocabularies of the kinds W6-Engine-Typed adds: one closed list per field, so a body is validated against
# exactly what its writer may say and nothing else.
POLICY_SOURCES: tuple[str, ...] = ("stage_config", "root_policy", "quick_policy", "seed_stub")
PROGRAM_KINDS: tuple[str, ...] = ("quick", "full")
PAUSE_VIAS: tuple[str, ...] = ("cli", "app:desktop", "app:phone")
ARCHIVE_CUT_STATUSES: tuple[str, ...] = ("staged", "exported", "verified", "failed")
CLEANUP_DISPOSITIONS: tuple[str, ...] = ("removed", "already_gone", "handed_on", "failed")
TETHER_STATES: tuple[str, ...] = ("active", "released")
CARRY_STATES: tuple[str, ...] = ("staged", "applied", "archived")
CLEARANCE_STATES: tuple[str, ...] = ("cleared", "revoked")
EXTENDED_KINDS: tuple[str, ...] = ("archive_cut", "dev_artifact", "dev_artifact_cleanup", "curation_checkpoint",
                                   "tether", "carry_container", "launch_clearance")
# The allocator's line caps are a display budget, never part of the policy a program owns (L7WER9 rev 6 §6.5).
STRIP_POLICY_KEYS: frozenset[str] = frozenset({"hold_lines", "max_lines"})

_AP = r"\[ap:[A-Za-z0-9]{2,}\]"
_KIND_LIST = ", ".join(f"'{kind}'" for kind in RECORD_KINDS)

# Step 1's shape verbatim, parameterized by table name only (its column order is what INSERT … SELECT relies on).
_PROG_RECORDS_V2_SQL = (
    "CREATE TABLE {name} ("
    "program TEXT NOT NULL CHECK("
    "substr(program, 1, 4) = '[ap:' "
    "AND substr(program, -1, 1) = ']' "
    "AND length(program) >= 6 "
    "AND substr(program, 5, length(program) - 5) NOT GLOB '*[^A-Za-z0-9]*'), "
    "kind TEXT NOT NULL CHECK("
    "kind IN (" + _KIND_LIST + ")), "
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

# Version 1. Its DDL is the locked W4-B §2.1 text: the program handle's shape is enforced by CHECK (a bracketed
# [ap:ALNUM] core, nothing else), the kind's by CHECK (the six lean kinds only), the body's by json_valid, and the
# version's by CHECK(version >= 1). The four indexes are the only read paths the store plans for.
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
    # 2 · W6-Engine-Typed P3: `prog_records` is rebuilt so exactly fifteen closed kinds are admitted (Dan's `pause`
    # record, the `program_config` policy authority and the seven extended kinds join the six lean ones). Step 1's
    # column order is kept, so INSERT … SELECT copies every existing row; the table is installed under its final name
    # rather than via ALTER TABLE RENAME, and every index is recreated beside the new timed-pause partial index.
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


def _utc(value: Any, what: str, *, optional: bool = False) -> str | None:
    """The record's own spelling of an instant: an ISO-8601 string with a zone (``…Z`` or an explicit offset)."""
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} is a UTC ISO-8601 time")
    text = value.strip()
    try:
        moment = datetime.fromisoformat(text[:-1] + "+00:00" if text[-1] in "Zz" else text)
    except ValueError as error:
        raise ValueError(f"{what} is a UTC ISO-8601 time ({error})") from None
    if moment.tzinfo is None:
        raise ValueError(f"{what} needs a zone (UTC, …Z or an explicit offset)")
    return text


def _until(value: Any, what: str) -> None:
    """A pause's optional timed expiry: a UTC ISO-8601 string or a finite epoch number, never a bool."""
    if isinstance(value, str):
        _utc(value, what)
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{what} is a UTC ISO-8601 time or a finite epoch number")


def validate_body(kind: str, body: Mapping[str, Any]) -> dict[str, Any]:
    """One typed body for ``kind`` → a clean copy of exactly the keys the caller validated.

    Pure: raises ``ValueError`` on any violation, so ``ProgRecords`` converts it to ``ProgInvalidRecord`` before it
    opens a transaction and an invalid payload leaves the database byte-identical. ``pause`` holds only the canonical
    ``rules.pause_now`` fact fields (never a precomputed ``in_force`` and no unknown key); ``program_config`` owns the
    typed policy and has the allocator's line caps stripped; the seven extended kinds validate their own fields.
    """
    if kind not in RECORD_KINDS:
        raise ValueError(f"{kind!r} is not a program record kind (one of {', '.join(RECORD_KINDS)})")
    if not isinstance(body, Mapping):
        raise ValueError(f"a {kind} body is a mapping, not {type(body).__name__}")
    data = deepcopy(dict(body))
    if kind == "program_config":
        _enum(data.get("kind"), "kind", PROGRAM_KINDS)
        _ap(data.get("stage_config_handle"), "stage_config_handle", optional=True)
        _enum(data.get("policy_source"), "policy_source", POLICY_SOURCES)
        policy = data.get("policy")
        if not isinstance(policy, Mapping):
            raise ValueError("policy is a mapping")
        clean = {key: deepcopy(value) for key, value in policy.items() if key not in STRIP_POLICY_KEYS}
        try:
            json.dumps(clean, sort_keys=True)
        except (TypeError, ValueError) as error:
            raise ValueError(f"policy is JSON-serializable ({error})") from None
        data["policy"] = clean
        revision = data.get("policy_revision")
        if not isinstance(revision, str) or len(revision) != 16:
            raise ValueError("policy_revision is the 16-character sha256 prefix")
        _integer(data.get("superseded_root_policy"), "superseded_root_policy")
        if data["superseded_root_policy"] not in (0, 1):
            raise ValueError("superseded_root_policy is 0 or 1")
        return data
    if kind == "pause":
        if "in_force" in data:
            raise ValueError("a pause record holds facts, never a precomputed in_force")
        allowed = ("paused_at", "by", "via", "why", "ref", "unpaused_at", "unpaused_by", "unpaused_via", "until")
        unknown = sorted(set(data) - set(allowed))
        if unknown:
            raise ValueError(f"a pause body holds only {', '.join(allowed)}: not {', '.join(unknown)}")
        _utc(data.get("paused_at"), "paused_at")
        _str(data.get("by"), "by")
        _enum(data.get("via"), "via", PAUSE_VIAS)
        _str(data.get("why"), "why", optional=True)
        _ap(data.get("ref"), "ref", optional=True)
        _utc(data.get("unpaused_at"), "unpaused_at", optional=True)
        _str(data.get("unpaused_by"), "unpaused_by", optional=True)
        if data.get("unpaused_via") is not None:
            _enum(data.get("unpaused_via"), "unpaused_via", PAUSE_VIAS)
        if data.get("until") is not None:
            _until(data["until"], "until")
        return data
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
