"""Boom's typed SQLite authority (W4-C P1): the eight ``prog_boom_*`` tables, the CAS command API and the
zero-I/O keeper steps.

``Boom`` is the sole writer of the ``prog.boom`` schema.  Every state transition is one ``Store.write("prog")``
transaction (``BEGIN IMMEDIATE``) using ``version`` compare-and-set, partial unique indexes and the
``(started_at, run_id)`` total order for publication and failure fencing.  ``step``, ``prune_runs_step`` and
``sweep_idle_blobs`` run on the keeper thread with zero disk I/O (SQLite + ``proc_witness`` only); every file hash,
``fsync``, ``unlink`` and ``rmtree`` runs off-keeper in the detached ``oc.sh view_run --publish-only`` /
``oc.sh boom reclaim`` children.  Heavy content blobs stay on disk referenced by path + SHA-256; ``detail_json``
fields are non-controlling diagnostics and are never queried in SQL.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence
import uuid

from ..store import ProgError, RetentionStep, Store, Tx

SCHEMA_NAME = "prog.boom"
OWNER_START_GRACE_S = 30.0
MAX_PUBLISH_RETRIES = 2
STEP_SCAN_LIMIT = 8
PRUNE_BATCH_LIMIT = 50
RUN_RETENTION_SECONDS = 30 * 86400
IDLE_SWEEP_SECONDS = 7 * 86400
TOUCH_DEBOUNCE_SECONDS = 3600.0
FAILED_COOLDOWN_SECONDS = 3600.0
TERMINAL_STATES = frozenset({"ready", "failed", "cancelled"})
FAILED_STAGES = frozenset({"launch", "probe", "gatherer", "render", "writer", "publication", "owner"})
OC_SH = Path(__file__).resolve().parents[2] / "oc.sh"
RECLAIM_COMMAND = ["bash", str(OC_SH), "boom", "reclaim", "--limit", "32", "--budget-s", "10"]

BOOM_DDL: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS prog_boom_meta (
    key TEXT PRIMARY KEY CHECK(length(trim(key)) > 0),
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS prog_boom_programs (
    program_uuid TEXT PRIMARY KEY CHECK(length(trim(program_uuid)) > 0 AND program_uuid = lower(program_uuid)),
    program TEXT NOT NULL UNIQUE CHECK(length(trim(program)) > 0),
    gathering_sha256 TEXT NULL,
    gathering_at REAL NULL,
    last_used_at REAL NULL,
    updated_at REAL NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS prog_boom_aliases (
    alias_norm TEXT PRIMARY KEY CHECK(length(trim(alias_norm)) > 0 AND alias_norm = lower(trim(alias_norm))),
    program_uuid TEXT NOT NULL REFERENCES prog_boom_programs(program_uuid) ON DELETE CASCADE,
    alias_raw TEXT NOT NULL CHECK(length(trim(alias_raw)) > 0),
    registered_at REAL NOT NULL
)""",
    """CREATE INDEX IF NOT EXISTS prog_boom_aliases_program
    ON prog_boom_aliases(program_uuid)""",
    """CREATE TABLE IF NOT EXISTS prog_boom_runs (
    run_id TEXT PRIMARY KEY CHECK(length(trim(run_id)) > 0),
    program_uuid TEXT NOT NULL REFERENCES prog_boom_programs(program_uuid),
    program TEXT NOT NULL CHECK(length(trim(program)) > 0),
    account_key TEXT NOT NULL CHECK(length(trim(account_key)) > 0),
    is_standing INTEGER NOT NULL CHECK(is_standing IN (0, 1)),
    record_id TEXT NULL,
    request_sha256 TEXT NOT NULL CHECK(length(trim(request_sha256)) > 0),
    mode TEXT NOT NULL CHECK(mode IN ('summary', 'tools')),
    kind TEXT NOT NULL CHECK(kind IN ('probe', 'focus', 'delta', 'full')),
    route TEXT NULL CHECK(route IS NULL OR route IN ('direct', 'gathered')),
    state TEXT NOT NULL CHECK(state IN (
        'launching', 'probing', 'gathering', 'gathered', 'rendering',
        'summarizing', 'generated', 'publishing', 'ready', 'failed', 'cancelled'
    )),
    no_generation INTEGER NOT NULL DEFAULT 0 CHECK(no_generation IN (0, 1)),
    publish_retries INTEGER NOT NULL DEFAULT 0 CHECK(publish_retries >= 0),
    config_model TEXT NOT NULL,
    config_effort TEXT NOT NULL,
    config_policy TEXT NOT NULL,
    no_chinese INTEGER NOT NULL DEFAULT 0 CHECK(no_chinese IN (0, 1)),
    refresh INTEGER NOT NULL DEFAULT 0 CHECK(refresh IN (0, 1)),
    full_owed INTEGER NOT NULL DEFAULT 0 CHECK(full_owed IN (0, 1)),
    owner_pid INTEGER NULL,
    owner_start TEXT NULL,
    owner_boot_id TEXT NULL,
    gatherer_session TEXT NULL,
    gatherer_socket TEXT NULL,
    gatherer_state TEXT NOT NULL DEFAULT 'none' CHECK(gatherer_state IN ('none', 'running', 'completed', 'failed', 'skipped')),
    gatherer_completed_at REAL NULL,
    manifest_path TEXT NULL,
    manifest_sha256 TEXT NULL,
    manifest_bytes INTEGER NULL,
    writer_kind TEXT NOT NULL DEFAULT 'none' CHECK(writer_kind IN ('none', 'sealed_opencode', 'sealed_claude', 'tool_answerer')),
    writer_model TEXT NULL,
    writer_effort TEXT NULL,
    writer_seconds REAL NULL,
    actual_tokens INTEGER NULL,
    writer_state TEXT NOT NULL DEFAULT 'none' CHECK(writer_state IN ('none', 'running', 'completed', 'failed', 'skipped')),
    writer_completed_at REAL NULL,
    generation_path TEXT NULL,
    generation_sha256 TEXT NULL,
    publication_state TEXT NOT NULL DEFAULT 'pending' CHECK(publication_state IN ('pending', 'published', 'not_needed', 'failed', 'superseded')),
    published_at REAL NULL,
    failed_stage TEXT NULL CHECK(failed_stage IS NULL OR failed_stage IN ('launch', 'probe', 'gatherer', 'render', 'writer', 'publication', 'owner')),
    error_code TEXT NULL,
    error_detail TEXT NULL,
    coverage_status TEXT NOT NULL DEFAULT 'unknown' CHECK(coverage_status IN ('complete', 'partial', 'unknown')),
    is_partial INTEGER NOT NULL DEFAULT 0 CHECK(is_partial IN (0, 1)),
    coverage_detail_json TEXT NULL CHECK(coverage_detail_json IS NULL OR json_valid(coverage_detail_json)),
    detail_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(detail_json)),
    quota_refused INTEGER NOT NULL DEFAULT 0 CHECK(quota_refused IN (0, 1)),
    retry_eligible_at REAL NULL,
    caller_session TEXT NULL,
    caller_runtime TEXT NULL,
    started_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    finished_at REAL NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1)
)""",
    """CREATE INDEX IF NOT EXISTS prog_boom_runs_program_started
    ON prog_boom_runs(program_uuid, started_at DESC)""",
    """CREATE INDEX IF NOT EXISTS prog_boom_runs_account_state
    ON prog_boom_runs(program_uuid, account_key, state)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS prog_boom_runs_one_active
    ON prog_boom_runs(program_uuid, account_key, config_model, config_effort, config_policy, no_chinese)
    WHERE state NOT IN ('ready', 'failed', 'cancelled')""",
    """CREATE TABLE IF NOT EXISTS prog_boom_accounts (
    program_uuid TEXT NOT NULL REFERENCES prog_boom_programs(program_uuid),
    program TEXT NOT NULL CHECK(length(trim(program)) > 0),
    account_key TEXT NOT NULL CHECK(length(trim(account_key)) > 0),
    is_standing INTEGER NOT NULL CHECK(is_standing IN (0, 1)),
    hint TEXT NULL,
    record_id TEXT NULL,
    published_run_id TEXT NULL REFERENCES prog_boom_runs(run_id),
    published_started_at REAL NULL,
    published_at REAL NULL,
    last_full_at REAL NULL,
    delta_count INTEGER NOT NULL DEFAULT 0 CHECK(delta_count >= 0),
    published_model TEXT NULL,
    published_effort TEXT NULL,
    published_policy TEXT NULL,
    published_seconds REAL NULL,
    purpose_fingerprint TEXT NULL,
    coverage_status TEXT NOT NULL DEFAULT 'unknown' CHECK(coverage_status IN ('complete', 'partial', 'unknown')),
    is_partial INTEGER NOT NULL DEFAULT 0 CHECK(is_partial IN (0, 1)),
    coverage_detail_json TEXT NULL CHECK(coverage_detail_json IS NULL OR json_valid(coverage_detail_json)),
    cut_path TEXT NULL,
    cut_sha256 TEXT NULL,
    body_path TEXT NULL,
    body_sha256 TEXT NULL,
    last_attempt_run_id TEXT NULL REFERENCES prog_boom_runs(run_id),
    last_attempt_started_at REAL NULL,
    last_attempt_state TEXT NULL CHECK(last_attempt_state IS NULL OR last_attempt_state IN ('running', 'ready', 'failed', 'quota_refused', 'cancelled')),
    last_attempt_at REAL NULL,
    last_attempt_failed_stage TEXT NULL CHECK(last_attempt_failed_stage IS NULL OR last_attempt_failed_stage IN ('launch', 'probe', 'gatherer', 'render', 'writer', 'publication', 'owner')),
    last_attempt_error_code TEXT NULL,
    last_attempt_error TEXT NULL,
    retry_eligible_at REAL NULL,
    last_used_at REAL NULL,
    detail_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(detail_json)),
    version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    PRIMARY KEY (program_uuid, account_key)
)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS prog_boom_accounts_standing
    ON prog_boom_accounts(program_uuid)
    WHERE is_standing = 1""",
    """CREATE INDEX IF NOT EXISTS prog_boom_accounts_program_standing
    ON prog_boom_accounts(program, is_standing)""",
    """CREATE TABLE IF NOT EXISTS prog_boom_operations (
    operation_id TEXT PRIMARY KEY CHECK(length(trim(operation_id)) > 0),
    run_id TEXT NOT NULL REFERENCES prog_boom_runs(run_id) ON DELETE CASCADE,
    program TEXT NOT NULL CHECK(length(trim(program)) > 0),
    request_sha256 TEXT NOT NULL CHECK(length(trim(request_sha256)) > 0),
    created_at REAL NOT NULL
)""",
    """CREATE INDEX IF NOT EXISTS prog_boom_operations_run
    ON prog_boom_operations(run_id)""",
    """CREATE TABLE IF NOT EXISTS prog_boom_waiters (
    run_id TEXT NOT NULL REFERENCES prog_boom_runs(run_id) ON DELETE CASCADE,
    pid INTEGER NOT NULL CHECK(pid > 0),
    start_token TEXT NOT NULL CHECK(length(trim(start_token)) > 0),
    boot_id TEXT NOT NULL CHECK(length(trim(boot_id)) > 0),
    registered_at REAL NOT NULL,
    PRIMARY KEY (run_id, pid, start_token, boot_id)
)""",
    """CREATE TABLE IF NOT EXISTS prog_boom_reclaim (
    path TEXT PRIMARY KEY CHECK(length(trim(path)) > 0),
    kind TEXT NOT NULL CHECK(kind IN ('scratch', 'blob', 'cut', 'gathering', 'account_idle')),
    program TEXT NULL,
    account_key TEXT NULL,
    record_id TEXT NULL,
    queued_at REAL NOT NULL
)""",
    """CREATE INDEX IF NOT EXISTS prog_boom_reclaim_queued
    ON prog_boom_reclaim(queued_at)""",
)

# A separate additive step also upgrades databases that already admitted version 1.
BOOM_INDEX_DDL: tuple[str, ...] = (
    """CREATE INDEX IF NOT EXISTS prog_boom_accounts_record_id
    ON prog_boom_accounts(program_uuid, record_id) WHERE record_id IS NOT NULL""",
    """CREATE INDEX IF NOT EXISTS prog_boom_accounts_published_run
    ON prog_boom_accounts(program_uuid, published_run_id) WHERE published_run_id IS NOT NULL""",
)

_BOOM_RUNS_V3_COLUMNS = (
    "run_id, program_uuid, program, account_key, is_standing, record_id, "
    "request_sha256, mode, kind, route, state, no_generation, publish_retries, "
    "config_model, config_effort, config_policy, refresh, full_owed, "
    "owner_pid, owner_start, owner_boot_id, attempt_key, "
    "gatherer_session, gatherer_socket, gatherer_state, gatherer_completed_at, "
    "manifest_path, manifest_sha256, manifest_bytes, "
    "writer_kind, writer_model, writer_effort, writer_seconds, actual_tokens, "
    "writer_state, writer_completed_at, generation_path, generation_sha256, "
    "publication_state, published_at, failed_stage, error_code, error_detail, "
    "coverage_status, is_partial, coverage_detail_json, detail_json, detail_dropped_at, "
    "quota_refused, retry_eligible_at, caller_session, caller_runtime, "
    "started_at, updated_at, finished_at, version"
)

_BOOM_RUNS_V3_SQL = """CREATE TABLE {name} (
    run_id TEXT PRIMARY KEY CHECK(length(trim(run_id)) > 0),
    program_uuid TEXT NOT NULL{program_fk},
    program TEXT NOT NULL CHECK(length(trim(program)) > 0),
    account_key TEXT NOT NULL CHECK(length(trim(account_key)) > 0),
    is_standing INTEGER NOT NULL CHECK(is_standing IN (0, 1)),
    record_id TEXT NULL,
    request_sha256 TEXT NOT NULL CHECK(length(trim(request_sha256)) > 0),
    mode TEXT NOT NULL CHECK(mode IN ('summary', 'tools')),
    kind TEXT NOT NULL CHECK(kind IN ('probe', 'focus', 'delta', 'full')),
    route TEXT NULL CHECK(route IS NULL OR route IN ('direct', 'gathered')),
    state TEXT NOT NULL CHECK(state IN (
        'queued', 'launching', 'probing', 'gathering', 'gathered', 'rendering',
        'summarizing', 'generated', 'publishing', 'ready', 'failed', 'cancelled'
    )),
    no_generation INTEGER NOT NULL DEFAULT 0 CHECK(no_generation IN (0, 1)),
    publish_retries INTEGER NOT NULL DEFAULT 0 CHECK(publish_retries >= 0),
    config_model TEXT NOT NULL,
    config_effort TEXT NOT NULL,
    config_policy TEXT NOT NULL,
    refresh INTEGER NOT NULL DEFAULT 0 CHECK(refresh IN (0, 1)),
    full_owed INTEGER NOT NULL DEFAULT 0 CHECK(full_owed IN (0, 1)),
    owner_pid INTEGER NULL,
    owner_start TEXT NULL,
    owner_boot_id TEXT NULL,
    attempt_key TEXT NULL,
    gatherer_session TEXT NULL,
    gatherer_socket TEXT NULL,
    gatherer_state TEXT NOT NULL DEFAULT 'none' CHECK(gatherer_state IN ('none', 'running', 'completed', 'failed', 'skipped')),
    gatherer_completed_at REAL NULL,
    manifest_path TEXT NULL,
    manifest_sha256 TEXT NULL,
    manifest_bytes INTEGER NULL,
    writer_kind TEXT NOT NULL DEFAULT 'none' CHECK(writer_kind IN ('none', 'sealed_opencode', 'sealed_claude', 'tool_answerer')),
    writer_model TEXT NULL,
    writer_effort TEXT NULL,
    writer_seconds REAL NULL,
    actual_tokens INTEGER NULL,
    writer_state TEXT NOT NULL DEFAULT 'none' CHECK(writer_state IN ('none', 'running', 'completed', 'failed', 'skipped')),
    writer_completed_at REAL NULL,
    generation_path TEXT NULL,
    generation_sha256 TEXT NULL,
    publication_state TEXT NOT NULL DEFAULT 'pending' CHECK(publication_state IN ('pending', 'published', 'not_needed', 'failed', 'superseded')),
    published_at REAL NULL,
    failed_stage TEXT NULL CHECK(failed_stage IS NULL OR failed_stage IN ('launch', 'probe', 'gatherer', 'render', 'writer', 'publication', 'owner')),
    error_code TEXT NULL,
    error_detail TEXT NULL,
    coverage_status TEXT NOT NULL DEFAULT 'unknown' CHECK(coverage_status IN ('complete', 'partial', 'unknown')),
    is_partial INTEGER NOT NULL DEFAULT 0 CHECK(is_partial IN (0, 1)),
    coverage_detail_json TEXT NULL CHECK(coverage_detail_json IS NULL OR json_valid(coverage_detail_json)),
    detail_json TEXT NOT NULL DEFAULT '{{}}' CHECK(json_valid(detail_json)),
    detail_dropped_at REAL NULL,
    quota_refused INTEGER NOT NULL DEFAULT 0 CHECK(quota_refused IN (0, 1)),
    retry_eligible_at REAL NULL,
    caller_session TEXT NULL,
    caller_runtime TEXT NULL,
    started_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    finished_at REAL NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    CHECK(
        (state IN ('queued', 'ready', 'failed', 'cancelled')
         OR (owner_pid IS NOT NULL AND owner_start IS NOT NULL AND owner_boot_id IS NOT NULL))
        AND (state != 'queued'
             OR (owner_pid IS NULL AND owner_start IS NULL AND owner_boot_id IS NULL))
    )
)"""

# Step 3 (Destination 2 breaking step, floors 3/3): FK-safe side-table rebuild of prog_boom_runs under
# PRAGMA foreign_keys=ON with zero ALTER TABLE RENAME: fails pre-C7 non-terminal null-owner rows
# (failed_stage='owner', error_code='cutover', preserving writer_state/publication_state/generation_sha256
# and all pre-C7 terminal null-owner history), adds 'queued', attempt_key, detail_dropped_at, drops
# no_chinese, and installs the working-states-only owner CHECK and retention indexes.
BOOM_V3_DDL: tuple[str, ...] = (
    """CREATE TABLE prog_boom_operations_v3_bak (
    operation_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    program TEXT NOT NULL,
    request_sha256 TEXT NOT NULL,
    created_at REAL NOT NULL
)""",
    "INSERT INTO prog_boom_operations_v3_bak(operation_id, run_id, program, request_sha256, created_at) "
    "SELECT operation_id, run_id, program, request_sha256, created_at FROM prog_boom_operations",
    "DELETE FROM prog_boom_operations",
    """CREATE TABLE prog_boom_waiters_v3_bak (
    run_id TEXT NOT NULL,
    pid INTEGER NOT NULL,
    start_token TEXT NOT NULL,
    boot_id TEXT NOT NULL,
    registered_at REAL NOT NULL,
    PRIMARY KEY (run_id, pid, start_token, boot_id)
)""",
    "INSERT INTO prog_boom_waiters_v3_bak(run_id, pid, start_token, boot_id, registered_at) "
    "SELECT run_id, pid, start_token, boot_id, registered_at FROM prog_boom_waiters",
    "DELETE FROM prog_boom_waiters",
    """CREATE TABLE prog_boom_accounts_refs_v3_bak (
    program_uuid TEXT NOT NULL,
    account_key TEXT NOT NULL,
    published_run_id TEXT NULL,
    last_attempt_run_id TEXT NULL,
    PRIMARY KEY (program_uuid, account_key)
)""",
    "INSERT INTO prog_boom_accounts_refs_v3_bak(program_uuid, account_key, published_run_id, last_attempt_run_id) "
    "SELECT program_uuid, account_key, published_run_id, last_attempt_run_id FROM prog_boom_accounts",
    "UPDATE prog_boom_accounts SET published_run_id = NULL, last_attempt_run_id = NULL",
    _BOOM_RUNS_V3_SQL.format(name="prog_boom_runs_v3_bak", program_fk=""),
    f"""INSERT INTO prog_boom_runs_v3_bak ({_BOOM_RUNS_V3_COLUMNS})
SELECT
    run_id, program_uuid, program, account_key, is_standing, record_id,
    request_sha256, mode, kind, route,
    CASE WHEN state NOT IN ('queued', 'ready', 'failed', 'cancelled')
              AND (owner_pid IS NULL OR owner_start IS NULL OR owner_boot_id IS NULL)
         THEN 'failed' ELSE state END,
    no_generation, publish_retries,
    config_model, config_effort, config_policy, refresh, full_owed,
    owner_pid, owner_start, owner_boot_id, NULL,
    gatherer_session, gatherer_socket, gatherer_state, gatherer_completed_at,
    manifest_path, manifest_sha256, manifest_bytes,
    writer_kind, writer_model, writer_effort, writer_seconds, actual_tokens,
    writer_state, writer_completed_at, generation_path, generation_sha256,
    publication_state, published_at,
    CASE WHEN state NOT IN ('queued', 'ready', 'failed', 'cancelled')
              AND (owner_pid IS NULL OR owner_start IS NULL OR owner_boot_id IS NULL)
         THEN 'owner' ELSE failed_stage END,
    CASE WHEN state NOT IN ('queued', 'ready', 'failed', 'cancelled')
              AND (owner_pid IS NULL OR owner_start IS NULL OR owner_boot_id IS NULL)
         THEN 'cutover' ELSE error_code END,
    CASE WHEN state NOT IN ('queued', 'ready', 'failed', 'cancelled')
              AND (owner_pid IS NULL OR owner_start IS NULL OR owner_boot_id IS NULL)
         THEN 'Pre-C7 non-terminal Boom run with null owner failed at prog.boom v3 cutover.' ELSE error_detail END,
    coverage_status, is_partial, coverage_detail_json, detail_json, NULL,
    quota_refused, retry_eligible_at, caller_session, caller_runtime,
    started_at, updated_at,
    CASE WHEN state NOT IN ('queued', 'ready', 'failed', 'cancelled')
              AND (owner_pid IS NULL OR owner_start IS NULL OR owner_boot_id IS NULL)
         THEN COALESCE(finished_at, updated_at) ELSE finished_at END,
    CASE WHEN state NOT IN ('queued', 'ready', 'failed', 'cancelled')
              AND (owner_pid IS NULL OR owner_start IS NULL OR owner_boot_id IS NULL)
         THEN version + 1 ELSE version END
FROM prog_boom_runs""",
    "DROP TABLE prog_boom_runs",
    _BOOM_RUNS_V3_SQL.format(
        name="prog_boom_runs",
        program_fk=" REFERENCES prog_boom_programs(program_uuid)",
    ),
    f"INSERT INTO prog_boom_runs ({_BOOM_RUNS_V3_COLUMNS}) "
    f"SELECT {_BOOM_RUNS_V3_COLUMNS} FROM prog_boom_runs_v3_bak",
    """CREATE INDEX IF NOT EXISTS prog_boom_runs_program_started
    ON prog_boom_runs(program_uuid, started_at DESC)""",
    """CREATE INDEX IF NOT EXISTS prog_boom_runs_account_state
    ON prog_boom_runs(program_uuid, account_key, state)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS prog_boom_runs_one_active
    ON prog_boom_runs(program_uuid, account_key, config_model, config_effort, config_policy)
    WHERE state NOT IN ('ready', 'failed', 'cancelled')""",
    """CREATE INDEX IF NOT EXISTS prog_boom_runs_account_started
    ON prog_boom_runs(program_uuid, account_key, started_at DESC, run_id DESC)""",
    """CREATE INDEX IF NOT EXISTS prog_boom_runs_account_published
    ON prog_boom_runs(program_uuid, account_key, published_at DESC, run_id DESC)
    WHERE publication_state = 'published'""",
    """CREATE INDEX IF NOT EXISTS prog_boom_runs_detail_retention
    ON prog_boom_runs(finished_at, run_id)
    WHERE state IN ('ready', 'failed', 'cancelled')
      AND detail_dropped_at IS NULL
      AND finished_at IS NOT NULL""",
    """UPDATE prog_boom_accounts
    SET published_run_id = (
            SELECT r.published_run_id FROM prog_boom_accounts_refs_v3_bak r
            WHERE r.program_uuid = prog_boom_accounts.program_uuid
              AND r.account_key = prog_boom_accounts.account_key
        ),
        last_attempt_run_id = (
            SELECT r.last_attempt_run_id FROM prog_boom_accounts_refs_v3_bak r
            WHERE r.program_uuid = prog_boom_accounts.program_uuid
              AND r.account_key = prog_boom_accounts.account_key
        )
    WHERE EXISTS (
        SELECT 1 FROM prog_boom_accounts_refs_v3_bak r
        WHERE r.program_uuid = prog_boom_accounts.program_uuid
          AND r.account_key = prog_boom_accounts.account_key
    )""",
    "INSERT INTO prog_boom_operations(operation_id, run_id, program, request_sha256, created_at) "
    "SELECT operation_id, run_id, program, request_sha256, created_at FROM prog_boom_operations_v3_bak",
    "INSERT INTO prog_boom_waiters(run_id, pid, start_token, boot_id, registered_at) "
    "SELECT run_id, pid, start_token, boot_id, registered_at FROM prog_boom_waiters_v3_bak",
    "DROP TABLE prog_boom_runs_v3_bak",
    "DROP TABLE prog_boom_accounts_refs_v3_bak",
    "DROP TABLE prog_boom_waiters_v3_bak",
    "DROP TABLE prog_boom_operations_v3_bak",
)

BOOM_SCHEMA: list = [BOOM_DDL, BOOM_INDEX_DDL, BOOM_V3_DDL]

__all__ = [
    "AliasConflictError", "BOOM_SCHEMA", "Boom", "BoomAnswerError", "BoomConflictError", "BoomError",
    "BoomWakeSignalError", "FAILED_COOLDOWN_SECONDS", "FAILED_STAGES", "IDLE_SWEEP_SECONDS",
    "MAX_PUBLISH_RETRIES", "OC_SH", "OWNER_START_GRACE_S", "OperationConflictError", "PRUNE_BATCH_LIMIT",
    "RUN_RETENTION_SECONDS", "SCHEMA_NAME", "STEP_SCAN_LIMIT", "TERMINAL_STATES", "TOUCH_DEBOUNCE_SECONDS",
    "request_sha256", "read_question_record", "verify_question_record",
]


class BoomError(ProgError):
    """The base domain error for every Boom operation, said plainly."""


class BoomWakeSignalError(BoomError, OSError):
    """Post-COMMIT touch of 0-byte ``boom.wake`` failed with ``OSError``; the SQLite terminal row stands."""

    code = "boom_wake_signal_failed"


class BoomAnswerError(BoomError):
    """A typed answer-read failure; callers use ``code``, never the display message."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def verify_question_record(record: Any) -> dict:
    """Pure validation of one permanent question and every present, non-empty answer checksum.

    Legacy records without a checksum remain readable. A malformed record or a mismatched checksum never becomes
    an empty or apparently ready answer. No file, SQLite or lock access occurs here.
    """
    if not isinstance(record, dict) or not all(
            isinstance(record.get(field), str) for field in ("runId", "question", "answer")):
        raise BoomAnswerError("blob_corrupt", "The stored question record is malformed.")
    try:
        digest = hashlib.sha256(record["answer"].encode("utf-8")).hexdigest()
    except UnicodeError as error:
        raise BoomAnswerError("blob_corrupt", "The stored question answer is not valid UTF-8 text.") from error
    for field in ("sha256", "answerSha256", "answer_sha256"):
        stored = record.get(field)
        if stored is not None and stored != "" and (
                not isinstance(stored, str) or stored.lower() != digest):
            raise BoomAnswerError("question_sha_mismatch", f"The stored question {field} does not match its answer.")
    return record


def _answer_bytes(path: Any, expected_sha256: str | None = None) -> bytes:
    """Off-lock content read, distinguishing absence from unreadable or checksum-corrupt bytes."""
    if not path:
        raise BoomAnswerError("blob_missing", "The published answer has no stored blob path.")
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError as error:
        raise BoomAnswerError("blob_missing", f"The stored answer blob is missing: {path}") from error
    except (OSError, UnicodeError, ValueError) as error:
        raise BoomAnswerError("blob_corrupt", f"The stored answer blob could not be read: {path}") from error
    if expected_sha256 is not None and (
            not expected_sha256 or hashlib.sha256(raw).hexdigest() != str(expected_sha256).lower()):
        raise BoomAnswerError("blob_corrupt", f"The stored answer blob SHA-256 does not match: {path}")
    return raw


def read_question_record(path: Path) -> dict:
    """Read a permanent question off-lock and apply the shared pure shape/checksum verifier."""
    raw = _answer_bytes(path)
    try:
        record = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as error:
        raise BoomAnswerError("blob_corrupt", f"The stored question JSON is corrupt: {path}") from error
    return verify_question_record(record)


class OperationConflictError(BoomError):
    """An ``operation_id`` already exists with a different ``request_sha256`` or program: the caller's request changed."""


class AliasConflictError(BoomError):
    """A program alias is already bound to a different ``program_uuid``."""


class BoomConflictError(BoomError):
    """A compare-and-set ``version`` mismatch or an invalid state transition."""


def request_sha256(*, program_uuid: str, account_key: str, mode: str, hint: str | None = None,
                   config_model: str, config_effort: str, config_policy: str, no_chinese: bool = False,
                   answer_agent: str | None = None, research_agent: str | None = None) -> str:
    """The canonical identity of one Boom request (§5.3): SHA-256 of the compact, sorted UTF-8 JSON payload."""
    normalized_hint = None
    if hint:
        from oc_view_cache import normalize_hint
        normalized_hint = normalize_hint(hint)
    payload = {
        "program_uuid": program_uuid.lower(),
        "account_key": account_key,
        "mode": mode,
        "hint": normalized_hint,
        "config_model": config_model,
        "config_effort": config_effort,
        "config_policy": config_policy,
        "no_chinese": bool(no_chinese),
        "answer_agent": answer_agent or None,
        "research_agent": research_agent or None,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


def _json_load(raw: Any, default: Any = None) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


# @beacon[
#   id=prog-boom@Boom,
#   slice_labels=opc-boom,opc-engine,
#   kind=ast,
#   comment=Boom's sole SQLite authority: gated CAS writes and indexed record_id/published_run_id/run_id answer metadata reads, split from off-lock SHA-256 verification of body/cut and permanent question checksums. Step 2 adds answer indexes to existing stores; typed read failures never become empty ready bodies. Publication and failure fencing, durable operations, debounced touch, waiter witnesses and zero-I/O keeper steps remain unchanged.,
# ]
class Boom:
    """One store's Boom authority, with SQLite-only metadata and separate off-lock content verification.

    ``clock`` is the time source (tests), ``spawner`` the detached child launcher, and ``root``/``scratch`` the
    confined content roots (default: ``oc_view_cache.ROOT`` / ``SCRATCH``, read per call).
    """

    def __init__(self, store: Store, *, clock=time.time, spawner=None,
                 root: Path | None = None, scratch: Path | None = None):
        self.store = store
        self.clock = clock
        self._spawner = spawner or subprocess.Popen
        self._root = Path(root) if root is not None else None
        self._scratch = Path(scratch) if scratch is not None else None
        self._boot_id: str | None = None
        self._boot_read = False

    # ------------------------------------------------------------------ schema

    @classmethod
    def ensure_with_report(cls, store: Store) -> dict[str, int]:
        """Apply ``prog.boom`` through breaking step 3 (floors 3/3) and report any C7 cutover cohort count."""
        cutover_failed = 0
        info = store.read("PRAGMA table_info(prog_boom_runs)")
        cols = {str(row["name"]) for row in info}
        if cols and "detail_dropped_at" not in cols:
            rows = store.read(
                "SELECT COUNT(*) AS n FROM prog_boom_runs "
                "WHERE state NOT IN ('queued', 'ready', 'failed', 'cancelled') "
                "AND (owner_pid IS NULL OR owner_start IS NULL OR owner_boot_id IS NULL)"
            )
            cutover_failed = int(rows[0]["n"]) if rows else 0
        version = store.schema(
            SCHEMA_NAME,
            BOOM_SCHEMA,
            min_writer_version=3,
            min_reader_version=3,
        )
        if cutover_failed > 0:
            print(
                f"prog.boom v3 cutover: failed {cutover_failed} pre-C7 non-terminal null-owner run(s) "
                "(failed_stage='owner', error_code='cutover')",
                file=sys.stderr,
            )
        return {"version": version, "cutover_failed_null_owner_runs": cutover_failed}

    @classmethod
    def ensure(cls, store: Store) -> int:
        """Apply ``prog.boom`` through breaking step 3 (floors 3/3); return version ``3``."""
        return cls.ensure_with_report(store)["version"]

    # ------------------------------------------------------------------ answer reads (metadata first, disk afterwards)

    @staticmethod
    def _answer_program(store: Any, program: str) -> str:
        """Resolve registered aliases, UUIDs, handles and unique dashed or compact hex prefixes in SQLite alone."""
        norm = str(program).strip().lower()
        rows = store.read("SELECT program_uuid FROM prog_boom_aliases WHERE alias_norm = ?", (norm,))
        if not rows:
            rows = store.read(
                "SELECT program_uuid FROM prog_boom_programs WHERE program_uuid = ? OR lower(program) = ?",
                (norm, norm))
        compact = norm.replace("-", "")
        if not rows and 8 <= len(compact) <= 32 and all(c in "0123456789abcdef" for c in compact):
            rows = store.read(
                "SELECT program_uuid FROM prog_boom_programs WHERE replace(program_uuid, '-', '') LIKE ?",
                (compact + "%",))
        ids = {row["program_uuid"] for row in rows}
        if len(ids) > 1:
            raise BoomAnswerError("ambiguous_boom_answer_key", f"More than one Boom program matches {program!r}.")
        if not ids:
            raise BoomAnswerError("boom_answer_not_found", f"No registered Boom program matches {program!r}.")
        return ids.pop()

    @staticmethod
    def _answer_meta(account: dict | None, run: dict | None, key: str) -> dict:
        """Detach plain answer metadata from SQLite rows; no content read occurs."""
        source = account or run
        assert source is not None
        return {
            "program_uuid": source["program_uuid"], "program": source["program"],
            "account_key": source["account_key"], "is_standing": int(source["is_standing"]),
            "key": key, "record_id": account.get("record_id") if account is not None else (run or {}).get("record_id"),
            "run_id": (run or {}).get("run_id"),
            "published_run_id": (account or {}).get("published_run_id"),
            "effective_record_id": (account or {}).get("record_id") or (run or {}).get("record_id") or key,
            "body_path": (account or {}).get("body_path"), "body_sha256": (account or {}).get("body_sha256"),
            "cut_path": (account or {}).get("cut_path"), "cut_sha256": (account or {}).get("cut_sha256"),
            "last_used_at": (account or {}).get("last_used_at"), "account_row": account, "run_row": run,
        }

    # @beacon[
    #   id=prog-boom@Boom.read_account_meta,
    #   slice_labels=opc-boom,opc-room-api,
    #   kind=ast,
    #   comment=SQLite-only answer resolution after require_migrated: indexed record_id or published_run_id, then run_id and its account or retained permanent record identity. Detects cross-account ambiguity, supports registered aliases, dashed or compact UUID prefixes and global CLI lookups, and returns detached metadata with zero blob I/O for the Room snapshot and App Hub lock boundary.,
    # ]
    @staticmethod
    def read_account_meta(store: Any, program: str | None, key: str) -> dict:
        """Resolve an answer with three indexed key arms; safe inside a SQLite snapshot or Hub I/O lock."""
        programs = ([Boom._answer_program(store, program)] if program is not None else
                    [row["program_uuid"] for row in store.read("SELECT program_uuid FROM prog_boom_programs")])
        matches: dict[tuple[str, str], dict] = {}
        for puuid in programs:
            # Explicit indexed UNION is the two-arm OR: unlike SQLite's optional OR optimization it cannot
            # choose a scan of all accounts for a program. UNION also deduplicates a row matching both keys.
            rows = store.read(
                "SELECT * FROM prog_boom_accounts INDEXED BY prog_boom_accounts_record_id "
                "WHERE program_uuid = ? AND record_id = ? UNION "
                "SELECT * FROM prog_boom_accounts INDEXED BY prog_boom_accounts_published_run "
                "WHERE program_uuid = ? AND published_run_id = ?", (puuid, key, puuid, key))
            for row in rows:
                account = dict(row)
                matches[(puuid, account["account_key"])] = account
        if len(matches) > 1:
            raise BoomAnswerError("ambiguous_boom_answer_key", f"More than one Boom account matches {key!r}.")
        if matches:
            account = next(iter(matches.values()))
            run = Boom.read_run(store, account["published_run_id"]) if account["published_run_id"] else None
            return Boom._answer_meta(account, run, key)
        # run_id is a primary key, including when the program is omitted. Do not scan question directories.
        run = Boom.read_run(store, key)
        if run is not None and run["program_uuid"] in programs:
            rows = store.read(
                "SELECT * FROM prog_boom_accounts WHERE program_uuid = ? AND account_key = ?",
                (run["program_uuid"], run["account_key"]))
            return Boom._answer_meta(dict(rows[0]) if rows else None, run, key)
        raise BoomAnswerError("boom_answer_not_found", f"No stored Boom answer matches {key!r}.")

    # @beacon[
    #   id=prog-boom@Boom.verify_and_load_answer,
    #   slice_labels=opc-boom,opc-room-api,
    #   kind=ast,
    #   comment=Off-lock content seam with zero SQLite calls: verifies standing body and optional cut against stored SHA-256, or loads questions/effective_record_id.json through the shared pure shape and answer checksum verifier; absence, corruption and question checksum mismatch retain their distinct typed errors.,
    # ]
    @staticmethod
    def verify_and_load_answer(meta: dict, *, root: Path | None = None) -> dict:
        """Load only verified content, strictly after the caller has released its snapshot and Hub I/O lock."""
        if meta["is_standing"]:
            raw = _answer_bytes(meta.get("body_path"), meta.get("body_sha256") or "")
            try:
                text = raw.decode("utf-8")
                payload = {**meta, "text": text, "body": text}
                if meta.get("cut_path") or meta.get("cut_sha256"):
                    cut = json.loads(_answer_bytes(meta.get("cut_path"), meta.get("cut_sha256") or "").decode("utf-8"))
                    if not isinstance(cut, dict):
                        raise ValueError("The stored cut is not an object.")
                    payload["cut"] = cut
                return payload
            except (UnicodeError, ValueError) as error:
                raise BoomAnswerError("blob_corrupt", "The stored answer body or cut is malformed.") from error
        import oc_view_cache
        record_id = meta["effective_record_id"]
        if not oc_view_cache.RECORD_ID.fullmatch(str(record_id or "")):
            raise BoomAnswerError("blob_corrupt", "The stored question record id is malformed.")
        path = Path(oc_view_cache.ROOT if root is None else root) / meta["program_uuid"] / "questions" / f"{record_id}.json"
        return {**meta, "record": read_question_record(path)}

    @staticmethod
    def read_account_entry(store: Any, program_uuid: str, account_key: str, *,
                           verify_blobs: bool = True, root: Path | None = None) -> dict | None:
        """Read an account row, release SQLite, then verify its published body/cut; never fabricate ready text."""
        rows = store.read("SELECT * FROM prog_boom_accounts WHERE program_uuid = ? AND account_key = ?",
                          (program_uuid, account_key))
        if not rows:
            return None
        row = dict(rows[0])
        if verify_blobs and any(row.get(field) for field in (
                "body_path", "body_sha256", "cut_path", "cut_sha256", "published_run_id")):
            # Internal cadence entries need their body/cut even for a question account. The question history
            # itself is verified by verify_and_load_answer on an explicit answer open.
            verified = Boom.verify_and_load_answer({**Boom._answer_meta(row, None, account_key), "is_standing": 1},
                                                  root=root)
            row["text"] = verified["text"]
            if "cut" in verified:
                row["cut"] = verified["cut"]
        return row

    @staticmethod
    def read_program_accounts(store: Any, program_uuid: str) -> list[dict]:
        """SQLite-only account rows for one program."""
        return [dict(row) for row in store.read("SELECT * FROM prog_boom_accounts WHERE program_uuid = ?",
                                               (program_uuid,))]

    @staticmethod
    def read_run(store: Any, run_id: str) -> dict | None:
        """SQLite-only run by primary key, preserving all typed columns and diagnostic detail."""
        rows = store.read("SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
        return dict(rows[0]) if rows else None

    @staticmethod
    def list_recent_runs(store: Any, program_uuid: str, account_key: str | None = None, *,
                         limit: int = 20) -> list[dict]:
        """SQLite-only recent runs in total publication order for one program or account."""
        where, args = "program_uuid = ?", [program_uuid]
        if account_key is not None:
            where += " AND account_key = ?"
            args.append(account_key)
        return [dict(row) for row in store.read(
            "SELECT * FROM prog_boom_runs WHERE " + where + " ORDER BY started_at DESC, run_id DESC LIMIT ?",
            (*args, limit))]

    @staticmethod
    def account_published_run(store: Any, program_uuid: str, account_key: str) -> str | None:
        """SQLite-only published run identity for the cached-operation binding path."""
        rows = store.read("SELECT published_run_id FROM prog_boom_accounts WHERE program_uuid = ? AND account_key = ?",
                          (program_uuid, account_key))
        return rows[0]["published_run_id"] if rows else None

    @staticmethod
    def has_recoverable_publish(store: Any, program_uuid: str, account_key: str, *,
                                config_model: str, config_effort: str, config_policy: str,
                                refresh: bool = False) -> str | None:
        """SQLite-only kind of the newest unpublished completed generation compatible with this request."""
        sql = ("SELECT kind FROM prog_boom_runs WHERE program_uuid = ? AND account_key = ? "
               "AND writer_state = 'completed' AND publication_state = 'pending' "
               "AND generation_sha256 IS NOT NULL AND state IN ('failed','generated','publishing') ")
        args: list[Any] = [program_uuid, account_key]
        if not refresh:
            sql += "AND config_model = ? AND config_effort = ? AND config_policy = ? "
            args.extend([config_model, config_effort, config_policy])
        rows = store.read(sql + "ORDER BY started_at DESC, run_id DESC LIMIT 1", tuple(args))
        return rows[0]["kind"] if rows else None

    # ------------------------------------------------------------------ identity

    # @beacon[
    #   id=prog-boom@Boom.register_program,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Register one canonical program (lowercase UUID) and its aliases in ONE BEGIN IMMEDIATE transaction, raising AliasConflictError before any write when an alias belongs to another UUID, auto-claiming the unique 8-hex prefix, accumulating prior aliases, and renaming the program string across programs/accounts/runs/operations atomically so standing accounts and account_key never split.,
    # ]
    def register_program(self, program_uuid: str, program: str, *, aliases: Sequence[str] = (),
                         gathering_sha256: str | None = None, gathering_at: float | None = None,
                         now: float | None = None, tx: Tx | None = None) -> dict:
        """Upsert one program and all its aliases; a program-string change cascades in the same transaction."""
        ts = float(self.clock() if now is None else now)
        puuid = (program_uuid or "").strip().lower()
        prog = (program or "").strip()
        if not puuid or not prog:
            raise BoomError("register_program needs a non-empty program_uuid and program")
        candidates: list[tuple[str, str]] = []

        def add(raw: Any) -> None:
            text = str(raw).strip()
            norm = text.lower()
            if not norm or any(norm == known for known, _ in candidates):
                return
            candidates.append((norm, text))

        add(puuid)
        add(prog)
        for alias in aliases:
            add(alias)
        with self._tx(tx) as cur:
            for norm, text in candidates:
                row = self._fetch(cur, "SELECT program_uuid FROM prog_boom_aliases WHERE alias_norm = ?", (norm,))
                if row is not None and row["program_uuid"] != puuid:
                    raise AliasConflictError(
                        f"alias {text!r} is already registered to program {row['program_uuid']}")
            short = puuid[:8] if len(puuid) >= 8 else ""
            if short:
                row = self._fetch(cur, "SELECT program_uuid FROM prog_boom_aliases WHERE alias_norm = ?", (short,))
                if row is None or row["program_uuid"] == puuid:
                    add(short)
            existing = self._fetch(cur, "SELECT * FROM prog_boom_programs WHERE program_uuid = ?", (puuid,))
            cur.execute(
                "INSERT INTO prog_boom_programs(program_uuid, program, gathering_sha256, gathering_at, "
                "last_used_at, updated_at) VALUES (?, ?, ?, ?, NULL, ?) "
                "ON CONFLICT(program_uuid) DO UPDATE SET program=excluded.program, "
                "gathering_sha256=COALESCE(excluded.gathering_sha256, gathering_sha256), "
                "gathering_at=COALESCE(excluded.gathering_at, gathering_at), updated_at=excluded.updated_at",
                (puuid, prog, gathering_sha256, gathering_at, ts))
            if existing is not None and existing["program"] != prog:
                cur.execute("UPDATE prog_boom_accounts SET program=? WHERE program_uuid=?", (prog, puuid))
                cur.execute("UPDATE prog_boom_runs SET program=? WHERE program_uuid=?", (prog, puuid))
                cur.execute(
                    "UPDATE prog_boom_operations SET program=? "
                    "WHERE run_id IN (SELECT run_id FROM prog_boom_runs WHERE program_uuid=?)", (prog, puuid))
            for norm, text in candidates:
                cur.execute(
                    "INSERT OR IGNORE INTO prog_boom_aliases(alias_norm, program_uuid, alias_raw, registered_at) "
                    "VALUES (?, ?, ?, ?)", (norm, puuid, text, ts))
            row = self._fetch(cur, "SELECT * FROM prog_boom_programs WHERE program_uuid = ?", (puuid,))
            aliases_now = [item["alias_norm"] for item in cur.execute(
                "SELECT alias_norm FROM prog_boom_aliases WHERE program_uuid = ? ORDER BY alias_norm",
                (puuid,)).fetchall()]
            result = dict(row) if row is not None else {}
            result["aliases"] = aliases_now
            return result

    # ------------------------------------------------------------------ claims

    # @beacon[
    #   id=prog-boom@Boom.claim_run,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Claim or join one build run in ONE BEGIN IMMEDIATE transaction: durable operation_id dedup/conflict by canonical request_sha256, join of the one compatible active run (union-merging keepUnder/keep_under case-insensitively, joined by session/promptAuthor and humanJoined/human_joined into its detail without merging noChinese, full_owed/kind=full upgrade on refresh), SQLite-only recovery of a completed writer's unpublished generation, a cooldown that only refresh bypasses, and a new launching run whose account upsert never clears retry_eligible_at or an older attempt's last_attempt_* fence.,
    # ]
    def claim_run(self, *, program_uuid: str, program: str, account_key: str, is_standing: bool,
                  mode: str, kind: str, config_model: str, config_effort: str, config_policy: str,
                  no_chinese: bool = False, refresh: bool = False, hint: str | None = None,
                  record_id: str | None = None, answer_agent: str | None = None,
                  research_agent: str | None = None, operation_id: str | None = None,
                  caller_session: str | None = None, caller_runtime: str | None = None,
                  detail: Mapping[str, Any] | None = None, run_id: str | None = None,
                  now: float | None = None) -> dict:
        """Claim a new run, join the live one, recover an unpublished generation, or report a cooldown."""
        ts = float(self.clock() if now is None else now)
        puuid = (program_uuid or "").strip().lower()
        prog = (program or "").strip()
        if not puuid or not prog or not account_key or not str(account_key).strip():
            raise BoomError("claim_run needs a non-empty program_uuid, program and account_key")
        req_sha = request_sha256(
            program_uuid=puuid, account_key=account_key, mode=mode, hint=hint,
            config_model=config_model, config_effort=config_effort, config_policy=config_policy,
            no_chinese=no_chinese, answer_agent=answer_agent, research_agent=research_agent)
        standing_int = 1 if is_standing else 0
        no_cn_int = 1 if no_chinese else 0
        with self.store.write("prog") as tx:
            if operation_id:
                op = self._fetch(tx, "SELECT * FROM prog_boom_operations WHERE operation_id = ?", (operation_id,))
                if op is not None:
                    if op["request_sha256"] != req_sha or op["program"] != prog:
                        raise OperationConflictError(
                            f"operation_id {operation_id!r} already names a different request or program")
                    run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (op["run_id"],))
                    return {"action": "joined", "run": self._run_dict(run), "spawn_needed": False}
            active = self._fetch(
                tx,
                "SELECT * FROM prog_boom_runs WHERE program_uuid=? AND account_key=? "
                "AND state NOT IN ('ready','failed','cancelled') "
                "AND config_model=? AND config_effort=? AND config_policy=? AND (no_chinese = 1 OR ? = 0) "
                "ORDER BY started_at DESC, run_id DESC LIMIT 1",
                (puuid, account_key, config_model, config_effort, config_policy, no_cn_int))
            if active is not None:
                if operation_id:
                    self._record_operation(tx, operation_id, active["run_id"], prog, req_sha, ts)
                updates: dict[str, Any] = {"updated_at": ts, "version": active["version"] + 1}
                detail_now = _json_load(active["detail_json"], {}) or {}
                if not isinstance(detail_now, dict):
                    detail_now = {}
                changed_detail = False
                if detail:
                    if "keep_under" in detail or "keepUnder" in detail:
                        merged_keep: list[str] = []
                        seen_keep: set[str] = set()
                        for seq in (detail_now.get("keepUnder"), detail_now.get("keep_under"),
                                    detail.get("keepUnder"), detail.get("keep_under")):
                            if isinstance(seq, (list, tuple)):
                                for raw in seq:
                                    if isinstance(raw, str) and raw.strip():
                                        val = raw.strip()
                                        norm = val.lower()
                                        if norm not in seen_keep:
                                            seen_keep.add(norm)
                                            merged_keep.append(val)
                        detail_now["keepUnder"] = merged_keep
                        if "keep_under" in detail_now or "keep_under" in detail:
                            detail_now["keep_under"] = list(merged_keep)
                        changed_detail = True
                    if "joined" in detail:
                        merged_joined: list[dict] = []
                        seen_joined: set[tuple[Any, bool]] = set()
                        for seq in (detail_now.get("joined"), detail.get("joined")):
                            if isinstance(seq, (list, tuple)):
                                for item in seq:
                                    if isinstance(item, dict):
                                        ident = (item.get("session"), bool(item.get("promptAuthor")))
                                        if ident not in seen_joined:
                                            seen_joined.add(ident)
                                            merged_joined.append(dict(item))
                        detail_now["joined"] = merged_joined
                        changed_detail = True
                    if "human_joined" in detail or "humanJoined" in detail:
                        merged_human = bool(
                            detail_now.get("humanJoined")
                            or detail_now.get("human_joined")
                            or detail.get("humanJoined")
                            or detail.get("human_joined")
                        )
                        detail_now["humanJoined"] = merged_human
                        if "human_joined" in detail_now or "human_joined" in detail:
                            detail_now["human_joined"] = merged_human
                        changed_detail = True
                if changed_detail:
                    updates["detail_json"] = _dump(detail_now)
                if refresh:
                    if active["state"] == "launching":
                        updates["kind"] = "full"
                        updates["refresh"] = 1
                    else:
                        updates["full_owed"] = 1
                self._update_one(tx, "prog_boom_runs", "run_id", active["run_id"], updates)
                run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (active["run_id"],))
                return {"action": "joined", "run": self._run_dict(run), "spawn_needed": False}
            recover_sql = ("SELECT * FROM prog_boom_runs WHERE program_uuid=? AND account_key=? "
                           "AND writer_state='completed' AND publication_state='pending' "
                           "AND generation_sha256 IS NOT NULL AND state IN ('failed','generated','publishing') ")
            recover_args: list[Any] = [puuid, account_key]
            if not refresh:
                # An automatic claim only resumes its own configuration line: a different model/effort/policy is a
                # different build, not a recovery of this one. An explicit rebuild (refresh) may recover any
                # unpublished completed generation for the account.
                recover_sql += ("AND config_model=? AND config_effort=? AND config_policy=? "
                                "AND (no_chinese = 1 OR ? = 0) ")
                recover_args.extend([config_model, config_effort, config_policy, no_cn_int])
            recover_sql += "ORDER BY started_at DESC, run_id DESC LIMIT 1"
            recover = self._fetch(tx, recover_sql, tuple(recover_args))
            if recover is not None:
                updates = {"state": "publishing", "updated_at": ts, "version": recover["version"] + 1}
                if refresh:
                    updates["full_owed"] = 1
                self._update_one(tx, "prog_boom_runs", "run_id", recover["run_id"], updates)
                if operation_id:
                    self._record_operation(tx, operation_id, recover["run_id"], prog, req_sha, ts)
                run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (recover["run_id"],))
                return {"action": "recover_publish", "run": self._run_dict(run), "spawn_needed": True}
            account = self._fetch(
                tx, "SELECT * FROM prog_boom_accounts WHERE program_uuid = ? AND account_key = ?",
                (puuid, account_key))
            if (account is not None and not refresh and account["retry_eligible_at"] is not None
                    and ts < float(account["retry_eligible_at"])):
                return {"action": "cooldown", "retry_eligible_at": account["retry_eligible_at"],
                        "account": dict(account), "run": None, "spawn_needed": False}
            if self._fetch(tx, "SELECT program_uuid FROM prog_boom_programs WHERE program_uuid = ?",
                           (puuid,)) is None:
                raise BoomError(f"unknown program {puuid!r}: register_program first")
            rid = run_id or uuid.uuid4().hex
            tx.execute(
                "INSERT INTO prog_boom_runs(run_id, program_uuid, program, account_key, is_standing, record_id, "
                "request_sha256, mode, kind, state, config_model, config_effort, config_policy, no_chinese, "
                "refresh, caller_session, caller_runtime, detail_json, started_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'launching', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (rid, puuid, prog, account_key, standing_int, record_id, req_sha, mode, kind,
                 config_model, config_effort, config_policy, no_cn_int, 1 if refresh else 0,
                 caller_session, caller_runtime, _dump(dict(detail or {})), ts, ts))
            if account is None:
                tx.execute(
                    "INSERT INTO prog_boom_accounts(program_uuid, program, account_key, is_standing, hint, "
                    "record_id, last_attempt_run_id, last_attempt_started_at, last_attempt_state, last_attempt_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'running', ?)",
                    (puuid, prog, account_key, standing_int, hint, record_id, rid, ts, ts))
            else:
                updates = {"program": prog, "is_standing": standing_int, "last_attempt_at": ts,
                           "version": account["version"] + 1}
                if account["hint"] is None and hint is not None:
                    updates["hint"] = hint
                if account["record_id"] is None and record_id is not None:
                    updates["record_id"] = record_id
                newest = account["last_attempt_started_at"] is None or account["last_attempt_run_id"] is None
                if not newest:
                    newest = (ts, rid) >= (float(account["last_attempt_started_at"]),
                                           str(account["last_attempt_run_id"]))
                if newest:
                    updates.update(last_attempt_run_id=rid, last_attempt_started_at=ts,
                                   last_attempt_state="running")
                self._update_one(tx, "prog_boom_accounts", ("program_uuid", "account_key"),
                                 (puuid, account_key), updates)
            if operation_id:
                self._record_operation(tx, operation_id, rid, prog, req_sha, ts)
            run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (rid,))
            return {"action": "claimed", "run": self._run_dict(run), "spawn_needed": True}

    def record_operation(
        self,
        operation_id: str,
        run_id: str,
        *,
        program_uuid: str,
        program: str,
        account_key: str,
        mode: str,
        config_model: str,
        config_effort: str,
        config_policy: str,
        no_chinese: bool = False,
        hint: str | None = None,
        answer_agent: str | None = None,
        research_agent: str | None = None,
        now: float | None = None,
    ) -> dict:
        """Durably bind an ``operation_id`` to an existing run (e.g. a cached ready answer) in one tx."""
        op_id = (operation_id or "").strip()
        rid = (run_id or "").strip()
        puuid = (program_uuid or "").strip().lower()
        prog = (program or "").strip()
        akey = (account_key or "").strip()
        if not op_id or not rid or not puuid or not prog or not akey:
            raise BoomError("record_operation needs non-empty operation_id, run_id, program_uuid, "
                            "program and account_key")
        req_sha = request_sha256(
            program_uuid=puuid, account_key=akey, mode=mode, hint=hint,
            config_model=config_model, config_effort=config_effort, config_policy=config_policy,
            no_chinese=no_chinese, answer_agent=answer_agent, research_agent=research_agent)
        ts = float(self.clock() if now is None else now)
        with self.store.write("prog") as tx:
            op = self._fetch(tx, "SELECT * FROM prog_boom_operations WHERE operation_id = ?", (op_id,))
            if op is not None:
                if op["request_sha256"] != req_sha or op["program"] != prog:
                    raise OperationConflictError(
                        f"operation_id {op_id!r} already names a different request or program")
                return {"recorded": False, "operation_id": op_id, "run_id": op["run_id"],
                        "request_sha256": op["request_sha256"]}
            run = self._fetch(tx, "SELECT run_id FROM prog_boom_runs WHERE run_id = ?", (rid,))
            if run is None:
                raise BoomError(f"unknown run {rid!r}")
            self._record_operation(tx, op_id, rid, prog, req_sha, ts)
            return {"recorded": True, "operation_id": op_id, "run_id": rid, "request_sha256": req_sha}

    # ------------------------------------------------------------------ owner & stage transitions

    # @beacon[
    #   id=prog-boom@Boom.attach_owner,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=CAS-attach a Boom run owner witness (pid, start_token, boot_id) on a launching run with NULL/same witness, or with replace_dead=True on any unpublished non-terminal run whose existing witness is NULL, identical, or proven dead via proc_witness.witness_matches.,
    # ]
    def attach_owner(self, run_id: str, pid: int, start_token: str, boot_id: str, *,
                     replace_dead: bool = False, now: float | None = None) -> dict:
        """CAS-attach a launched owner (default: ``launching`` with NULL or identical witness).

        With ``replace_dead=True``, also allows attaching to any non-terminal, unpublished run whose owner witness
        is NULL, identical, or proven dead via ``proc_witness.witness_matches`` (never clobbering another live owner).
        """
        ts = float(self.clock() if now is None else now)
        pid_int = int(pid)
        start_str = str(start_token)
        boot_str = str(boot_id)
        with self.store.write("prog") as tx:
            if not replace_dead:
                cursor = tx.execute(
                    "UPDATE prog_boom_runs SET owner_pid=?, owner_start=?, owner_boot_id=?, updated_at=?, "
                    "version=version+1 WHERE run_id=? AND state='launching' "
                    "AND (owner_pid IS NULL OR (owner_pid=? AND owner_start=? AND owner_boot_id=?))",
                    (pid_int, start_str, boot_str, ts, run_id, pid_int, start_str, boot_str))
                row = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
                applied = cursor.rowcount == 1
                return {"applied": applied,
                        "reason": "attached" if applied else "already_abandoned_or_owned",
                        "run": self._run_dict(row)}
            row = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            if row is None or row["state"] in TERMINAL_STATES or row["publication_state"] == "published":
                return {"applied": False, "reason": "already_abandoned_or_owned", "run": self._run_dict(row)}
            same_owner = (row["owner_pid"] == pid_int and row["owner_start"] == start_str
                          and row["owner_boot_id"] == boot_str)
            can_replace = (row["owner_pid"] is None or same_owner)
            if not can_replace:
                from proc_witness import witness_matches
                live = witness_matches(
                    {"pid": row["owner_pid"], "start_ticks": row["owner_start"], "boot_id": row["owner_boot_id"]},
                    current_boot_id=self._current_boot_id())
                can_replace = live is False
            if not can_replace:
                return {"applied": False, "reason": "already_abandoned_or_owned", "run": self._run_dict(row)}
            cursor = tx.execute(
                "UPDATE prog_boom_runs SET owner_pid=?, owner_start=?, owner_boot_id=?, updated_at=?, "
                "version=version+1 WHERE run_id=? AND state NOT IN ('ready','failed','cancelled') "
                "AND publication_state != 'published' AND version=?",
                (pid_int, start_str, boot_str, ts, run_id, row["version"]))
            updated = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            applied = cursor.rowcount == 1
            return {"applied": applied,
                    "reason": "attached" if applied else "already_abandoned_or_owned",
                    "run": self._run_dict(updated)}

    # @beacon[
    #   id=prog-boom@Boom.record_failure,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Commit one terminal failure under strict terminal monotonicity (a published or already-terminal run answers applied=False, reason=already_terminal) with (started_at, run_id) fencing of last_attempt_* and retry_eligible_at and NEVER a published_* mutation; stage-specific gatherer/writer columns are set only for their own failed stage, and a publication failure moves publication_state to 'failed' only when it is permanent (generation_blob_missing/publish_recovery_failed, an incomplete writer, no generation hash, or retries at MAX_PUBLISH_RETRIES) while a transient error on a completed fsynced draft keeps it 'pending' for recovery.,
    # ]
    def record_failure(self, run_id: str, *, failed_stage: str, error_code: str, error_detail: str,
                       set_cooldown: bool = True, quota_refused: bool = False,
                       expect_version: int | None = None, now: float | None = None) -> dict:
        """Mark one run failed; a late older attempt never overwrites a newer published or attempted account."""
        if failed_stage not in FAILED_STAGES:
            raise BoomError(f"unknown failed_stage {failed_stage!r}")
        ts = float(self.clock() if now is None else now)
        retry_at = ts + FAILED_COOLDOWN_SECONDS if set_cooldown else None
        with self.store.write("prog") as tx:
            run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            if run is None:
                raise BoomError(f"unknown run {run_id!r}")
            if run["state"] in TERMINAL_STATES or run["publication_state"] == "published":
                return {"applied": False, "reason": "already_terminal", "run": self._run_dict(run)}
            if expect_version is not None and run["version"] != expect_version:
                raise BoomConflictError(
                    f"run {run_id!r} is at version {run['version']}, expected {expect_version}")
            updates: dict[str, Any] = {
                "state": "failed", "failed_stage": failed_stage, "error_code": error_code,
                "error_detail": error_detail, "quota_refused": 1 if quota_refused else 0,
                "retry_eligible_at": retry_at, "finished_at": ts, "updated_at": ts,
                "version": run["version"] + 1,
            }
            if failed_stage == "writer":
                updates["writer_state"] = "failed"
            elif failed_stage == "gatherer" and run["gatherer_state"] in ("none", "running"):
                updates["gatherer_state"] = "failed"
            elif failed_stage == "publication":
                permanent_pub_failure = (
                    error_code in ("generation_blob_missing", "publish_recovery_failed")
                    or run["writer_state"] != "completed"
                    or run["generation_sha256"] is None
                    or int(run["publish_retries"] or 0) >= MAX_PUBLISH_RETRIES
                )
                if permanent_pub_failure:
                    updates["publication_state"] = "failed"
            cursor = tx.execute(
                "UPDATE prog_boom_runs SET " + ", ".join(f"{name}=?" for name in updates) +
                " WHERE run_id=? AND state NOT IN ('ready','failed','cancelled') "
                "AND publication_state != 'published' AND version=?",
                (*updates.values(), run_id, run["version"]))
            if cursor.rowcount != 1:
                fresh = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
                if fresh is None:
                    raise BoomError(f"unknown run {run_id!r}")
                if fresh["state"] in TERMINAL_STATES or fresh["publication_state"] == "published":
                    return {"applied": False, "reason": "already_terminal", "run": self._run_dict(fresh)}
                raise BoomConflictError(f"run {run_id!r} changed while failing")
            self._fence_account_failure(
                tx, run, failed_stage=failed_stage, error_code=error_code, error_detail=error_detail,
                retry_at=retry_at, ts=ts, last_state="quota_refused" if quota_refused else "failed")
            updated = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            return {"applied": True, "reason": "failed", "run": self._run_dict(updated)}

    def record_stage(self, run_id: str, *, state: str | None = None, route: str | None = None,
                     kind: str | None = None, gatherer_state: str | None = None,
                     gatherer_session: str | None = None, gatherer_socket: str | None = None,
                     gatherer_completed_at: float | None = None, manifest_path: str | None = None,
                     manifest_sha256: str | None = None, manifest_bytes: int | None = None,
                     writer_kind: str | None = None, writer_model: str | None = None,
                     writer_effort: str | None = None, writer_seconds: float | None = None,
                     actual_tokens: int | None = None, writer_state: str | None = None,
                     writer_completed_at: float | None = None, generation_path: str | None = None,
                     generation_sha256: str | None = None, coverage_status: str | None = None,
                     is_partial: bool | None = None, coverage_detail: Mapping[str, Any] | None = None,
                     detail_patch: Mapping[str, Any] | None = None, expect_version: int | None = None,
                     now: float | None = None) -> dict:
        """CAS-update one run's stage columns; terminal runs answer ``already_terminal`` and never move."""
        ts = float(self.clock() if now is None else now)
        supplied = {
            "state": state, "route": route, "kind": kind, "gatherer_state": gatherer_state,
            "gatherer_session": gatherer_session, "gatherer_socket": gatherer_socket,
            "gatherer_completed_at": gatherer_completed_at, "manifest_path": manifest_path,
            "manifest_sha256": manifest_sha256, "manifest_bytes": manifest_bytes,
            "writer_kind": writer_kind, "writer_model": writer_model, "writer_effort": writer_effort,
            "writer_seconds": writer_seconds, "actual_tokens": actual_tokens, "writer_state": writer_state,
            "writer_completed_at": writer_completed_at, "generation_path": generation_path,
            "generation_sha256": generation_sha256, "coverage_status": coverage_status,
        }
        with self.store.write("prog") as tx:
            run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            if run is None:
                raise BoomError(f"unknown run {run_id!r}")
            if run["state"] in TERMINAL_STATES or run["publication_state"] == "published":
                return {"applied": False, "reason": "already_terminal", "run": self._run_dict(run)}
            if expect_version is not None and run["version"] != expect_version:
                raise BoomConflictError(
                    f"run {run_id!r} is at version {run['version']}, expected {expect_version}")
            updates: dict[str, Any] = {name: value for name, value in supplied.items() if value is not None}
            if is_partial is not None:
                updates["is_partial"] = 1 if is_partial else 0
            if coverage_detail is not None:
                updates["coverage_detail_json"] = _dump(dict(coverage_detail))
            if detail_patch:
                detail_now = _json_load(run["detail_json"], {}) or {}
                if not isinstance(detail_now, dict):
                    detail_now = {}
                detail_now.update(dict(detail_patch))
                updates["detail_json"] = _dump(detail_now)
            updates["updated_at"] = ts
            updates["version"] = run["version"] + 1
            cursor = tx.execute(
                "UPDATE prog_boom_runs SET " + ", ".join(f"{name}=?" for name in updates) +
                " WHERE run_id=? AND state NOT IN ('ready','failed','cancelled') "
                "AND publication_state != 'published' AND version=?",
                (*updates.values(), run_id, run["version"]))
            if cursor.rowcount != 1:
                fresh = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
                if fresh is None:
                    raise BoomError(f"unknown run {run_id!r}")
                if fresh["state"] in TERMINAL_STATES or fresh["publication_state"] == "published":
                    return {"applied": False, "reason": "already_terminal", "run": self._run_dict(fresh)}
                raise BoomConflictError(f"run {run_id!r} changed while recording its stage")
            updated = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            return {"applied": True, "reason": "updated", "run": self._run_dict(updated)}

    # @beacon[
    #   id=prog-boom@Boom.finish_no_generation,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Terminal-monotonically commit a clean no-generation probe or unchanged-delta outcome (state='ready', publication_state='not_needed') and fence the account's last_attempt_* and checked_at metadata.,
    # ]
    def finish_no_generation(self, run_id: str, *, reason: str | None = None, checked_at: float | None = None,
                             detail_patch: Mapping[str, Any] | None = None,
                             now: float | None = None) -> dict:
        """Commit a clean no-generation outcome (probe/unchanged delta): ready + not_needed, terminal-monotonically."""
        ts = float(self.clock() if now is None else now)
        with self.store.write("prog") as tx:
            run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            if run is None:
                raise BoomError(f"unknown run {run_id!r}")
            if run["state"] in TERMINAL_STATES or run["publication_state"] == "published":
                return {"applied": False, "reason": "already_terminal", "run": self._run_dict(run)}
            detail_now = _json_load(run["detail_json"], {}) or {}
            if not isinstance(detail_now, dict):
                detail_now = {}
            if detail_patch:
                detail_now.update(dict(detail_patch))
            if reason is not None:
                detail_now["reason"] = reason
            updates = {
                "state": "ready", "no_generation": 1,
                "gatherer_state": "skipped" if run["gatherer_state"] == "none" else run["gatherer_state"],
                "writer_state": "skipped", "publication_state": "not_needed",
                "finished_at": ts, "updated_at": ts, "version": run["version"] + 1,
                "detail_json": _dump(detail_now),
            }
            cursor = tx.execute(
                "UPDATE prog_boom_runs SET " + ", ".join(f"{name}=?" for name in updates) +
                " WHERE run_id=? AND state NOT IN ('ready','failed','cancelled') "
                "AND publication_state != 'published' AND version=?",
                (*updates.values(), run_id, run["version"]))
            if cursor.rowcount != 1:
                fresh = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
                if fresh is None:
                    raise BoomError(f"unknown run {run_id!r}")
                if fresh["state"] in TERMINAL_STATES or fresh["publication_state"] == "published":
                    return {"applied": False, "reason": "already_terminal", "run": self._run_dict(fresh)}
                raise BoomConflictError(f"run {run_id!r} changed while finishing")
            account = self._fetch(
                tx, "SELECT * FROM prog_boom_accounts WHERE program_uuid=? AND account_key=?",
                (run["program_uuid"], run["account_key"]))
            if self._account_should_accept(account, run):
                updates = {"last_attempt_run_id": run["run_id"],
                           "last_attempt_started_at": run["started_at"],
                           "last_attempt_state": "ready", "last_attempt_at": ts,
                           "version": account["version"] + 1}
                if checked_at is not None:
                    account_detail = _json_load(account["detail_json"], {}) or {}
                    if not isinstance(account_detail, dict):
                        account_detail = {}
                    account_detail["checked_at"] = float(checked_at)
                    account_detail["checked_run_id"] = run_id
                    updates["detail_json"] = _dump(account_detail)
                self._update_one(tx, "prog_boom_accounts", ("program_uuid", "account_key"),
                                 (run["program_uuid"], run["account_key"]), updates)
            updated = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            return {"applied": True, "run": self._run_dict(updated)}

    # @beacon[
    #   id=prog-boom@Boom.publish_account,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Publish one run's generated body in ONE BEGIN IMMEDIATE transaction: a stale run whose (started_at, run_id) is not newer than the account's published pair becomes 'superseded' with the account left byte-identical, otherwise the run and every published_* and last_attempt_* account column move atomically (record_id advancing to every non-superseded publication's record_id), retry cooldown clears, and an optional gathering stamp updates the program.,
    # ]
    def publish_account(self, run_id: str, *, body_path: str, body_sha256: str,
                        cut_path: str | None = None, cut_sha256: str | None = None,
                        last_full_at: float | None = None, delta_count: int = 0,
                        published_model: str | None = None, published_effort: str | None = None,
                        published_policy: str | None = None, published_seconds: float | None = None,
                        purpose_fingerprint: str | None = None, coverage_status: str = "unknown",
                        is_partial: bool = False, coverage_detail: Mapping[str, Any] | None = None,
                        record_id: str | None = None, gathering_sha256: str | None = None,
                        gathering_at: float | None = None,
                        account_detail_patch: Mapping[str, Any] | None = None,
                        now: float | None = None) -> dict:
        """Commit publication: a late older run is superseded cleanly; otherwise run + account move together."""
        ts = float(self.clock() if now is None else now)
        with self.store.write("prog") as tx:
            run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            if run is None:
                raise BoomError(f"unknown run {run_id!r}")
            account = self._fetch(
                tx, "SELECT * FROM prog_boom_accounts WHERE program_uuid=? AND account_key=?",
                (run["program_uuid"], run["account_key"]))
            if account is None:
                raise BoomError(f"unknown account for run {run_id!r}")
            published_at = account["published_started_at"]
            published_id = account["published_run_id"]
            if (published_at is not None and published_id is not None and published_id != run_id
                    and (float(published_at), str(published_id)) >= (float(run["started_at"]), run_id)):
                updates = {"publication_state": "superseded", "state": "ready", "finished_at": ts,
                           "updated_at": ts, "version": run["version"] + 1}
                self._update_one(tx, "prog_boom_runs", "run_id", run_id, updates)
                updated = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
                return {"published": False, "publication_state": "superseded", "run": self._run_dict(updated)}
            run_updates = {"publication_state": "published", "state": "ready", "published_at": ts,
                           "finished_at": ts, "updated_at": ts, "version": run["version"] + 1}
            if record_id is not None:
                run_updates["record_id"] = record_id
            self._update_one(tx, "prog_boom_runs", "run_id", run_id, run_updates)
            detail_now = _json_load(account["detail_json"], {}) or {}
            if not isinstance(detail_now, dict):
                detail_now = {}
            if account_detail_patch:
                detail_now.update(dict(account_detail_patch))
            account_updates: dict[str, Any] = {
                "published_run_id": run_id,
                "published_started_at": run["started_at"],
                "published_at": ts,
                "last_full_at": last_full_at,
                "delta_count": int(delta_count),
                "published_model": published_model,
                "published_effort": published_effort,
                "published_policy": published_policy,
                "published_seconds": published_seconds,
                "purpose_fingerprint": purpose_fingerprint,
                "coverage_status": coverage_status,
                "is_partial": 1 if is_partial else 0,
                "coverage_detail_json": _dump(dict(coverage_detail)) if coverage_detail is not None else None,
                "cut_path": cut_path,
                "cut_sha256": cut_sha256,
                "body_path": body_path,
                "body_sha256": body_sha256,
                "last_attempt_run_id": run_id,
                "last_attempt_started_at": run["started_at"],
                "last_attempt_state": "ready",
                "last_attempt_at": ts,
                "last_attempt_failed_stage": None,
                "last_attempt_error_code": None,
                "last_attempt_error": None,
                "retry_eligible_at": None,
                "detail_json": _dump(detail_now),
                "version": account["version"] + 1,
            }
            if record_id is not None:
                account_updates["record_id"] = record_id
            self._update_one(tx, "prog_boom_accounts", ("program_uuid", "account_key"),
                             (run["program_uuid"], run["account_key"]), account_updates)
            if gathering_sha256 is not None or gathering_at is not None:
                tx.execute(
                    "UPDATE prog_boom_programs SET gathering_sha256=COALESCE(?, gathering_sha256), "
                    "gathering_at=COALESCE(?, gathering_at), updated_at=? WHERE program_uuid=?",
                    (gathering_sha256, gathering_at, ts, run["program_uuid"]))
            updated_run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            updated_account = self._fetch(
                tx, "SELECT * FROM prog_boom_accounts WHERE program_uuid=? AND account_key=?",
                (run["program_uuid"], run["account_key"]))
            return {"published": True, "publication_state": "published",
                    "run": self._run_dict(updated_run), "account": dict(updated_account or {})}

    # ------------------------------------------------------------------ touch & waiters

    # @beacon[
    #   id=prog-boom@Boom.touch,
    #   slice_labels=opc-boom,
    #   kind=ast,
    #   comment=Debounced (1 h) last_used_at bump for a non-standing Boom account (never standing accounts), updating prog_boom_accounts and prog_boom_programs.,
    # ]
    def touch(self, program_uuid: str, account_key: str, *, at: float | None = None) -> bool:
        """Debounced (1 h) ``last_used_at`` bump for a non-standing account; a standing account is never touched."""
        ts = float(self.clock() if at is None else at)
        puuid = (program_uuid or "").strip().lower()
        rows = self.store.read(
            "SELECT is_standing, last_used_at FROM prog_boom_accounts WHERE program_uuid = ? AND account_key = ?",
            (puuid, account_key))
        if not rows:
            return False
        if rows[0]["is_standing"] == 1:
            return False
        last = rows[0]["last_used_at"]
        if last is not None and ts - float(last) < TOUCH_DEBOUNCE_SECONDS:
            return False
        with self.store.write("prog") as tx:
            cursor = tx.execute(
                "UPDATE prog_boom_accounts SET last_used_at=?, version=version+1 "
                "WHERE program_uuid=? AND account_key=? AND is_standing=0 "
                "AND (last_used_at IS NULL OR ? - last_used_at >= ?)",
                (ts, puuid, account_key, ts, TOUCH_DEBOUNCE_SECONDS))
            if cursor.rowcount != 1:
                return False
            tx.execute(
                "UPDATE prog_boom_programs SET last_used_at=MAX(COALESCE(last_used_at, 0), ?), updated_at=? "
                "WHERE program_uuid=?", (ts, ts, puuid))
            return True

    def register_waiter(self, run_id: str, pid: int, start_token: str, boot_id: str, *,
                        now: float | None = None) -> bool:
        """Record (idempotently) one live waiter witness for a run."""
        ts = float(self.clock() if now is None else now)
        with self.store.write("prog") as tx:
            tx.execute(
                "INSERT OR REPLACE INTO prog_boom_waiters(run_id, pid, start_token, boot_id, registered_at) "
                "VALUES (?, ?, ?, ?, ?)", (run_id, int(pid), str(start_token), str(boot_id), ts))
        return True

    def unregister_waiter(self, run_id: str, pid: int, start_token: str, boot_id: str) -> bool:
        """Remove one waiter witness; → whether a row was removed."""
        with self.store.write("prog") as tx:
            cursor = tx.execute(
                "DELETE FROM prog_boom_waiters WHERE run_id=? AND pid=? AND start_token=? AND boot_id=?",
                (run_id, int(pid), str(start_token), str(boot_id)))
            return cursor.rowcount > 0

    # @beacon[
    #   id=prog-boom@Boom.step,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=The keeper's zero-disk-I/O Boom pass: scans at most 8 non-terminal runs, CAS-fails a NULL-witness launching run after the 30s start grace, leaves live or unreadable-witness (witness_matches is None, fail-open) owners alone, and for a dead owner either spawns at most ONE detached view_run --publish-only child per pass while publish_retries < 2 (calling attach_owner while swallowing exceptions since the child also attaches on entry), fails it as publish_recovery_failed at the cap, or fails it as owner_died without cooldown; no hashing, fsync, unlink or rmtree ever runs here.,
    # ]
    def step(self, now: float | None = None) -> dict:
        """One bounded owner/publication recovery pass (SQLite + proc_witness only)."""
        ts = float(self.clock() if now is None else now)
        current_boot = self._current_boot_id()
        did: list[str] = []
        errors: list[str] = []
        spawned_publish = 0
        rows = self.store.read(
            "SELECT * FROM prog_boom_runs WHERE state NOT IN ('ready','failed','cancelled') "
            "ORDER BY updated_at ASC, started_at ASC LIMIT ?", (STEP_SCAN_LIMIT,))
        for raw in rows:
            run = dict(raw)
            if run["owner_pid"] is None:
                if run["state"] == "launching" and ts - float(run["started_at"]) >= OWNER_START_GRACE_S:
                    try:
                        with self.store.write("prog") as tx:
                            cursor = tx.execute(
                                "UPDATE prog_boom_runs SET state='failed', failed_stage='owner', "
                                "error_code='owner_launch_abandoned', "
                                "error_detail='Owner process never attached within 30 s start grace.', "
                                "finished_at=?, updated_at=?, version=version+1 "
                                "WHERE run_id=? AND state='launching' AND owner_pid IS NULL AND version=?",
                                (ts, ts, run["run_id"], run["version"]))
                            if cursor.rowcount == 1:
                                self._fence_account_failure(
                                    tx, run, failed_stage="owner", error_code="owner_launch_abandoned",
                                    error_detail="Owner process never attached within 30 s start grace.",
                                    retry_at=None, ts=ts, last_state="failed")
                                did.append(f"{run['run_id']}: owner_launch_abandoned")
                    except Exception as error:  # noqa: BLE001 — one run's failure never stops the pass
                        errors.append(f"{run['run_id']}: {type(error).__name__}: {' '.join(str(error).split())[:200]}")
                continue
            from proc_witness import proc_witness, witness_matches
            match = witness_matches({"pid": run["owner_pid"], "start_ticks": run["owner_start"],
                                     "boot_id": run["owner_boot_id"]}, current_boot_id=current_boot)
            if match is True or match is None:
                continue
            unpublished = (run["writer_state"] == "completed" and run["publication_state"] == "pending"
                           and run["generation_sha256"] is not None)
            if unpublished:
                if run["publish_retries"] < MAX_PUBLISH_RETRIES:
                    if spawned_publish >= 1:
                        continue
                    try:
                        with self.store.write("prog") as tx:
                            cursor = tx.execute(
                                "UPDATE prog_boom_runs SET publish_retries=publish_retries+1, "
                                "state='publishing', updated_at=?, version=version+1 "
                                "WHERE run_id=? AND version=?",
                                (ts, run["run_id"], run["version"]))
                            if cursor.rowcount != 1:
                                continue
                    except Exception as error:  # noqa: BLE001
                        errors.append(f"{run['run_id']}: {type(error).__name__}: {' '.join(str(error).split())[:200]}")
                        continue
                    try:
                        proc = self._spawner(
                            ["bash", str(OC_SH), "view_run", "--publish-only", "--run", run["run_id"]],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
                        spawned_publish += 1
                        pid = getattr(proc, "pid", None)
                        if isinstance(pid, int) and pid > 0:
                            witness = proc_witness(pid, include_boot_id=False)
                            if witness is not None and current_boot is not None:
                                try:
                                    self.attach_owner(
                                        run["run_id"], int(witness["pid"]), str(witness["start_ticks"]),
                                        str(current_boot), replace_dead=True, now=ts)
                                except Exception:  # noqa: BLE001 — child also attaches on entry
                                    pass
                        did.append(f"{run['run_id']}: spawned view_run --publish-only")
                    except Exception as error:  # noqa: BLE001 — the retry is spent, but the keeper continues
                        errors.append(f"{run['run_id']}: publish spawn failed: {type(error).__name__}")
                else:
                    try:
                        self.record_failure(
                            run["run_id"], failed_stage="publication", error_code="publish_recovery_failed",
                            error_detail="Publish recovery exceeded max retries.", set_cooldown=True,
                            expect_version=run["version"], now=ts)
                        did.append(f"{run['run_id']}: publish_recovery_failed")
                    except BoomConflictError:
                        continue
                    except Exception as error:  # noqa: BLE001
                        errors.append(f"{run['run_id']}: {type(error).__name__}: {' '.join(str(error).split())[:200]}")
            else:
                try:
                    self.record_failure(
                        run["run_id"], failed_stage="owner", error_code="owner_died",
                        error_detail="Detached boom owner process exited before completion.",
                        set_cooldown=False, expect_version=run["version"], now=ts)
                    did.append(f"{run['run_id']}: owner_died")
                except BoomConflictError:
                    continue
                except Exception as error:  # noqa: BLE001
                    errors.append(f"{run['run_id']}: {type(error).__name__}: {' '.join(str(error).split())[:200]}")
        return {"did": did, "errors": errors}

    # @beacon[
    #   id=prog-boom@Boom.prune_runs_step,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=One bounded SQLite-only retention step (at most 50 rows) over terminal runs older than 30 days that no account references and no LIVE waiter holds: dead waiter witnesses are pruned via proc_witness, each deleted run's scratch_dir is enqueued into prog_boom_reclaim, and at most one detached oc.sh boom reclaim child is spawned; zero hashing, fsync, unlink or rmtree here.,
    # ]
    def prune_runs_step(self, now: float, after: tuple[float, str] | None = None) -> RetentionStep:
        """Delete one batch of old terminal runs (FK- and waiter-safe), enqueueing their scratch directories."""
        cutoff = float(now) - RUN_RETENTION_SECONDS
        current_boot = self._current_boot_id()
        sql = ("SELECT * FROM prog_boom_runs r WHERE r.state IN ('ready','failed','cancelled') "
               "AND COALESCE(r.finished_at, r.updated_at) <= ? "
               "AND NOT EXISTS (SELECT 1 FROM prog_boom_accounts a WHERE a.published_run_id = r.run_id "
               "OR a.last_attempt_run_id = r.run_id) ")
        args: list[Any] = [cutoff]
        if after is not None:
            sql += ("AND (COALESCE(r.finished_at, r.updated_at) > ? "
                    "OR (COALESCE(r.finished_at, r.updated_at) = ? AND r.run_id > ?)) ")
            args.extend([float(after[0]), float(after[0]), str(after[1])])
        sql += "ORDER BY COALESCE(r.finished_at, r.updated_at) ASC, r.run_id ASC LIMIT ?"
        args.append(PRUNE_BATCH_LIMIT)
        candidates = [dict(row) for row in self.store.read(sql, tuple(args))]
        deleted = 0
        last_cursor: tuple[float, str] | None = None
        with self.store.write("prog") as tx:
            for run in candidates:
                age = float(run["finished_at"] if run["finished_at"] is not None else run["updated_at"])
                last_cursor = (age, run["run_id"])
                live = False
                for waiter in tx.execute("SELECT * FROM prog_boom_waiters WHERE run_id = ?",
                                         (run["run_id"],)).fetchall():
                    from proc_witness import witness_matches
                    waiter_row = dict(waiter)
                    match = witness_matches(
                        {"pid": waiter_row["pid"], "start_ticks": waiter_row["start_token"],
                         "boot_id": waiter_row["boot_id"]}, current_boot_id=current_boot)
                    if match is True:
                        live = True
                    else:
                        tx.execute(
                            "DELETE FROM prog_boom_waiters WHERE run_id=? AND pid=? AND start_token=? AND boot_id=?",
                            (waiter_row["run_id"], waiter_row["pid"], waiter_row["start_token"],
                             waiter_row["boot_id"]))
                if live:
                    continue
                detail = _json_load(run["detail_json"], {}) or {}
                scratch = detail.get("scratch_dir") if isinstance(detail, dict) else None
                if isinstance(scratch, str) and scratch.strip():
                    tx.execute(
                        "INSERT OR IGNORE INTO prog_boom_reclaim(path, kind, program, account_key, record_id, "
                        "queued_at) VALUES (?, 'scratch', ?, ?, ?, ?)",
                        (scratch, run["program_uuid"], run["account_key"], run["record_id"], float(now)))
                tx.execute("DELETE FROM prog_boom_runs WHERE run_id = ?", (run["run_id"],))
                deleted += 1
        if deleted or candidates:
            self._spawn_reclaim_if_queued()
        return RetentionStep(examined=len(candidates), deleted=deleted, cursor=last_cursor,
                             exhausted=len(candidates) < PRUNE_BATCH_LIMIT)

    # @beacon[
    #   id=prog-boom@Boom.sweep_idle_blobs,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=The hourly SQLite-only idle sweep: queues up to 50 non-standing accounts idle >=7 days (no active run, no LIVE waiter witness) as account_idle, plus the disposable gathering.md/gathering.json/threads.json of idle programs as gathering, never touching a standing account and never stat-ing a file; spawns at most one detached oc.sh boom reclaim child.,
    # ]
    def sweep_idle_blobs(self, now: float | None = None) -> dict:
        """Enqueue idle, non-standing account bodies and idle program gathering blobs for off-keeper reclaim."""
        ts = float(self.clock() if now is None else now)
        cutoff = ts - IDLE_SWEEP_SECONDS
        root = self._resolved_root()
        current_boot = self._current_boot_id()
        did: list[str] = []
        with self.store.write("prog") as tx:
            accounts = [dict(row) for row in tx.execute(
                "SELECT * FROM prog_boom_accounts a WHERE a.is_standing = 0 "
                "AND COALESCE(a.last_used_at, a.published_at, a.last_attempt_at, 0) <= ? "
                "AND NOT EXISTS (SELECT 1 FROM prog_boom_runs r WHERE r.program_uuid = a.program_uuid "
                "AND r.account_key = a.account_key AND r.state NOT IN ('ready','failed','cancelled')) "
                "LIMIT ?", (cutoff, PRUNE_BATCH_LIMIT)).fetchall()]
            for account in accounts:
                live = False
                waiters = tx.execute(
                    "SELECT w.* FROM prog_boom_waiters w JOIN prog_boom_runs r ON r.run_id = w.run_id "
                    "WHERE r.program_uuid = ? AND r.account_key = ?",
                    (account["program_uuid"], account["account_key"])).fetchall()
                for waiter in waiters:
                    from proc_witness import witness_matches
                    waiter_row = dict(waiter)
                    match = witness_matches(
                        {"pid": waiter_row["pid"], "start_ticks": waiter_row["start_token"],
                         "boot_id": waiter_row["boot_id"]}, current_boot_id=current_boot)
                    if match is True:
                        live = True
                    else:
                        tx.execute(
                            "DELETE FROM prog_boom_waiters WHERE run_id=? AND pid=? AND start_token=? AND boot_id=?",
                            (waiter_row["run_id"], waiter_row["pid"], waiter_row["start_token"],
                             waiter_row["boot_id"]))
                if live:
                    continue
                path = account["body_path"] or str(
                    root / account["program_uuid"] / "accounts" / account["account_key"])
                tx.execute(
                    "INSERT OR IGNORE INTO prog_boom_reclaim(path, kind, program, account_key, record_id, "
                    "queued_at) VALUES (?, 'account_idle', ?, ?, ?, ?)",
                    (path, account["program_uuid"], account["account_key"],
                     account["record_id"] or account["published_run_id"], ts))
                did.append(f"idle account {account['program_uuid']}/{account['account_key']}")
            programs = [dict(row) for row in tx.execute(
                "SELECT * FROM prog_boom_programs p "
                "WHERE ((p.gathering_at IS NOT NULL AND p.gathering_at <= ?) "
                "OR (p.last_used_at IS NOT NULL AND p.last_used_at <= ?)) "
                "AND NOT EXISTS (SELECT 1 FROM prog_boom_runs r WHERE r.program_uuid = p.program_uuid "
                "AND r.state NOT IN ('ready','failed','cancelled')) LIMIT ?",
                (cutoff, cutoff, PRUNE_BATCH_LIMIT)).fetchall()]
            for program in programs:
                for name in ("gathering.md", "gathering.json", "threads.json"):
                    tx.execute(
                        "INSERT OR IGNORE INTO prog_boom_reclaim(path, kind, program, account_key, record_id, "
                        "queued_at) VALUES (?, 'gathering', ?, NULL, NULL, ?)",
                        (str(root / program["program_uuid"] / name), program["program_uuid"], ts))
                did.append(f"idle gathering {program['program_uuid']}")
        if did:
            self._spawn_reclaim_if_queued()
        return {"done": True, "did": did, "errors": []}

    # @beacon[
    #   id=prog-boom@Boom.reclaim_step,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=The off-keeper reclaim: path-confines every candidate strictly inside the view-summaries and boom-research roots, and for an idle non-standing account re-verifies idleness (past the idle window measured no earlier than the sweep's queued_at, no active run, no live waiter), writes and fsyncs its permanent questions/<record_id>.json, re-checks the account version and idleness so a concurrent touch or new run drops the claim, THEN unlinks confined bodies and deletes the account only through one CAS (version + idle cutoff + NOT EXISTS active run) guarded DELETE (a failed question write keeps everything); scratch/blob/cut/gathering paths are removed idempotently and an outside path is refused without touching the file.,
    # ]
    def reclaim_step(self, *, limit: int = 32, budget_s: float = 10.0, root: Path | None = None,
                     scratch: Path | None = None, now: float | None = None) -> dict:
        """Off-keeper disk reclamation, question durability first, strictly confined to the two content roots."""
        ts = float(self.clock() if now is None else now)
        current_boot = self._current_boot_id()
        conf_root = Path(root or self._resolved_root()).resolve()
        conf_scratch = Path(scratch or self._resolved_scratch()).resolve()
        started = time.monotonic()

        def confined(path: Path) -> bool:
            resolved = path.resolve()
            for base in (conf_root, conf_scratch):
                if resolved == base:
                    return False
                try:
                    resolved.relative_to(base)
                except ValueError:
                    continue
                return True
            return False

        items = [dict(row) for row in self.store.read(
            "SELECT * FROM prog_boom_reclaim ORDER BY queued_at ASC LIMIT ?", (int(limit),))]
        processed = reclaimed = refused = 0
        errors: list[str] = []
        for item in items:
            if time.monotonic() - started >= float(budget_s):
                break
            processed += 1
            kind = item["kind"]
            if kind == "account_idle":
                account = self._fetch_account(item["program"], item["account_key"])
                if account is None:
                    self._drop_reclaim(item["path"])
                    continue
                if account["is_standing"] == 1:
                    refused += 1
                    errors.append(f"refused standing account {account['program_uuid']}/{account['account_key']}")
                    self._drop_reclaim(item["path"])
                    continue
                # Idleness is never measured from a clock running behind the sweep that established it.
                idle_ref = max(ts, float(item["queued_at"] or ts))
                if not self._account_idle_eligible(account, idle_ref, current_boot):
                    self._drop_reclaim(item["path"])
                    continue
                expected_version = account["version"]
                record_id = account["record_id"] or account["published_run_id"] or item["record_id"]
                if record_id:
                    question_path = conf_root / account["program_uuid"] / "questions" / f"{record_id}.json"
                    if not self._question_ready(question_path):
                        try:
                            self._write_question(question_path, account, record_id)
                        except OSError as error:
                            errors.append(f"question write failed for {record_id}: {type(error).__name__}: {error}")
                            continue
                fresh = self._fetch_account(account["program_uuid"], account["account_key"])
                if (fresh is None or fresh["is_standing"] == 1 or fresh["version"] != expected_version
                        or not self._account_idle_eligible(fresh, idle_ref, current_boot)):
                    self._drop_reclaim(item["path"])
                    continue
                blocked = False
                for column in ("body_path", "cut_path"):
                    value = account[column]
                    if not value:
                        continue
                    path = Path(value)
                    if not confined(path):
                        refused += 1
                        errors.append(f"refused outside confined root: {value}")
                        continue
                    if self._account_path_referenced(value, account["program_uuid"], account["account_key"]):
                        continue
                    try:
                        path.unlink(missing_ok=True)
                    except FileNotFoundError:
                        pass
                    except OSError as error:
                        blocked = True
                        errors.append(f"unlink failed for {value}: {type(error).__name__}: {error}")
                if blocked:
                    continue
                cutoff = idle_ref - IDLE_SWEEP_SECONDS
                with self.store.write("prog") as tx:
                    cursor = tx.execute(
                        "DELETE FROM prog_boom_accounts "
                        "WHERE program_uuid=? AND account_key=? AND is_standing=0 AND version=? "
                        "AND COALESCE(last_used_at, published_at, last_attempt_at, 0) <= ? "
                        "AND NOT EXISTS ("
                        "  SELECT 1 FROM prog_boom_runs r "
                        "  WHERE r.program_uuid=prog_boom_accounts.program_uuid "
                        "    AND r.account_key=prog_boom_accounts.account_key "
                        "    AND r.state NOT IN ('ready','failed','cancelled')"
                        ")",
                        (account["program_uuid"], account["account_key"], expected_version, cutoff))
                    tx.execute("DELETE FROM prog_boom_reclaim WHERE path=?", (item["path"],))
                if cursor.rowcount == 1:
                    reclaimed += 1
                continue
            path = Path(item["path"])
            if not confined(path):
                refused += 1
                errors.append(f"refused outside confined root: {item['path']}")
                self._drop_reclaim(item["path"])
                continue
            try:
                if kind == "scratch":
                    if path.is_dir():
                        shutil.rmtree(path, ignore_errors=True)
                    else:
                        path.unlink(missing_ok=True)
                else:
                    path.unlink(missing_ok=True)
            except FileNotFoundError:
                pass
            except OSError as error:
                errors.append(f"{kind} removal failed for {item['path']}: {type(error).__name__}: {error}")
                continue
            self._drop_reclaim(item["path"])
            reclaimed += 1
        return {"ok": not errors, "processed": processed, "reclaimed": reclaimed,
                "refused": refused, "errors": errors}

    # ------------------------------------------------------------------ internals

    @staticmethod
    def _fetch(tx: Tx, sql: str, args: Sequence[Any] = ()) -> dict | None:
        row = tx.execute(sql, args).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def _update_one(tx: Tx, table: str, key: str | tuple[str, ...], key_value: Any,
                    values: Mapping[str, Any]) -> None:
        if isinstance(key, tuple):
            where = " AND ".join(f"{name}=?" for name in key)
            args = (tuple(key_value),) if not isinstance(key_value, tuple) else tuple(key_value)
        else:
            where = f"{key}=?"
            args = (key_value,)
        sql = f"UPDATE {table} SET " + ", ".join(f"{name}=?" for name in values) + f" WHERE {where}"
        tx.execute(sql, (*values.values(), *args))

    def _record_operation(self, tx: Tx, operation_id: str, run_id: str, program: str,
                          req_sha: str, ts: float) -> None:
        tx.execute(
            "INSERT OR IGNORE INTO prog_boom_operations(operation_id, run_id, program, request_sha256, created_at) "
            "VALUES (?, ?, ?, ?, ?)", (operation_id, run_id, program, req_sha, ts))

    def _account_should_accept(self, account: dict | None, run: Mapping[str, Any]) -> bool:
        if account is None:
            return False
        last_at = account["last_attempt_started_at"]
        last_id = account["last_attempt_run_id"]
        if last_at is not None and last_id is not None:
            if (float(run["started_at"]), str(run["run_id"])) < (float(last_at), str(last_id)):
                return False
        pub_at = account["published_started_at"]
        pub_id = account["published_run_id"]
        if pub_at is not None and pub_id is not None:
            if not ((float(run["started_at"]), str(run["run_id"])) > (float(pub_at), str(pub_id))):
                return False
        return True

    def _fence_account_failure(self, tx: Tx, run: Mapping[str, Any], *, failed_stage: str, error_code: str,
                               error_detail: str, retry_at: float | None, ts: float,
                               last_state: str) -> bool:
        account = self._fetch(
            tx, "SELECT * FROM prog_boom_accounts WHERE program_uuid=? AND account_key=?",
            (run["program_uuid"], run["account_key"]))
        if not self._account_should_accept(account, run):
            return False
        self._update_one(tx, "prog_boom_accounts", ("program_uuid", "account_key"),
                         (run["program_uuid"], run["account_key"]), {
                             "last_attempt_run_id": run["run_id"],
                             "last_attempt_started_at": run["started_at"],
                             "last_attempt_state": last_state,
                             "last_attempt_at": ts,
                             "last_attempt_failed_stage": failed_stage,
                             "last_attempt_error_code": error_code,
                             "last_attempt_error": error_detail,
                             "retry_eligible_at": retry_at,
                             "version": account["version"] + 1,
                         })
        return True

    def _fetch_account(self, program_uuid: str | None, account_key: str | None) -> dict | None:
        if account_key is None:
            return None
        if program_uuid:
            rows = self.store.read(
                "SELECT * FROM prog_boom_accounts WHERE program_uuid=? AND account_key=?",
                (program_uuid, account_key))
        else:
            rows = self.store.read(
                "SELECT * FROM prog_boom_accounts WHERE account_key=? AND is_standing=0", (account_key,))
        return dict(rows[0]) if rows else None

    def _drop_reclaim(self, path: str) -> None:
        with self.store.write("prog") as tx:
            tx.execute("DELETE FROM prog_boom_reclaim WHERE path=?", (path,))

    def _account_idle_eligible(self, account: Mapping[str, Any], ts: float,
                               current_boot: str | None) -> bool:
        """Whether one account is still provably idle: non-standing, past the idle window (``ts`` is the idleness
        reference, never earlier than the sweep's enqueue), no active run, no live waiter (dead waiter witnesses are
        pruned here)."""
        if account["is_standing"] != 0:
            return False
        last_activity = account["last_used_at"]
        if last_activity is None:
            last_activity = account["published_at"]
        if last_activity is None:
            last_activity = account["last_attempt_at"]
        if last_activity is None:
            last_activity = 0.0
        if float(last_activity) > ts - IDLE_SWEEP_SECONDS:
            return False
        if self.store.read(
                "SELECT 1 FROM prog_boom_runs WHERE program_uuid=? AND account_key=? "
                "AND state NOT IN ('ready','failed','cancelled') LIMIT 1",
                (account["program_uuid"], account["account_key"])):
            return False
        waiters = self.store.read(
            "SELECT w.* FROM prog_boom_waiters w JOIN prog_boom_runs r ON r.run_id = w.run_id "
            "WHERE r.program_uuid = ? AND r.account_key = ?",
            (account["program_uuid"], account["account_key"]))
        dead: list[dict] = []
        live = False
        for waiter in waiters:
            from proc_witness import witness_matches
            waiter_row = dict(waiter)
            match = witness_matches(
                {"pid": waiter_row["pid"], "start_ticks": waiter_row["start_token"],
                 "boot_id": waiter_row["boot_id"]}, current_boot_id=current_boot)
            if match is True:
                live = True
            else:
                dead.append(waiter_row)
        if dead:
            with self.store.write("prog") as tx:
                for waiter_row in dead:
                    tx.execute(
                        "DELETE FROM prog_boom_waiters WHERE run_id=? AND pid=? AND start_token=? AND boot_id=?",
                        (waiter_row["run_id"], waiter_row["pid"], waiter_row["start_token"],
                         waiter_row["boot_id"]))
        return not live

    @staticmethod
    def _question_ready(question_path: Path) -> bool:
        try:
            value = json.loads(question_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(value, dict) and isinstance(value.get("answer"), str)

    def _write_question(self, question_path: Path, account: Mapping[str, Any], record_id: str) -> None:
        from oc_view_cache import question_record
        detail = _json_load(account["detail_json"], {}) or {}
        record = detail.get("thread_record") if isinstance(detail, dict) else None
        if not isinstance(record, dict) or not isinstance(record.get("answer"), str):
            answer = ""
            body_path = account["body_path"]
            if body_path:
                try:
                    answer = Path(body_path).read_text(encoding="utf-8")
                except OSError:
                    answer = ""
            record = question_record(
                record=record_id, program=account["program"], key=account["account_key"],
                question=account["hint"], answer=answer,
                asked_at=(detail.get("asked_at") or detail.get("askedAt")) if isinstance(detail, dict) else None,
                answered_at=account["published_at"], asker=detail.get("asker") if isinstance(detail, dict) else None,
                partial=bool(account["is_partial"]))
        data = (json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
        question_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = question_path.with_name(f".{question_path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex}")
        try:
            with tmp.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, question_path)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise

    def _account_path_referenced(self, path: str, program_uuid: str, account_key: str) -> bool:
        rows = self.store.read(
            "SELECT program_uuid, account_key FROM prog_boom_accounts WHERE body_path=? OR cut_path=?",
            (path, path))
        return any(not (row["program_uuid"] == program_uuid and row["account_key"] == account_key)
                   for row in rows)

    def _spawn_reclaim_if_queued(self) -> None:
        if not self.store.read("SELECT 1 FROM prog_boom_reclaim LIMIT 1"):
            return
        try:
            self._spawner(list(RECLAIM_COMMAND), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=True)
        except Exception:  # noqa: BLE001 — a reclaim child that cannot start never fails the keeper step
            pass

    def _current_boot_id(self) -> str | None:
        if not self._boot_read:
            from proc_witness import boot_id as _kernel_boot_id
            self._boot_id = _kernel_boot_id()
            self._boot_read = True
        return self._boot_id

    def _resolved_root(self) -> Path:
        if self._root is not None:
            return Path(self._root)
        import oc_view_cache
        return Path(oc_view_cache.ROOT)

    def _resolved_scratch(self) -> Path:
        if self._scratch is not None:
            return Path(self._scratch)
        import oc_view_cache
        return Path(oc_view_cache.SCRATCH)

    @contextmanager
    def _tx(self, tx: Tx | None):
        if tx is not None:
            yield tx
        else:
            with self.store.write("prog") as cur:
                yield cur

    @staticmethod
    def _run_dict(row: Any) -> dict | None:
        if row is None:
            return None
        data = dict(row)
        detail = _json_load(data.get("detail_json"), {}) or {}
        if isinstance(detail, dict):
            for source, target in (("keep_under", "keepUnder"), ("keepUnder", "keepUnder"),
                                   ("human_joined", "humanJoined"), ("humanJoined", "humanJoined"),
                                   ("joined", "joined")):
                if source in detail:
                    data[target] = detail[source]
        return data
