"""Boom's Destination 2 SQLite authority: ``prog_boom_*`` tables (v4), queued/owner-fenced CAS run API,
post-COMMIT ``boom.wake`` doorbell, detail retention, I-9 process liveness, and synchronous ``drive_step``.

``Boom`` is the sole writer of the ``prog.boom`` schema (v4, floors 4/4).  Every state transition is one
``Store.write("prog")`` transaction (``BEGIN IMMEDIATE``) enforcing single-owner execution under I-9
process witnesses, working-states-only owner CHECKs, ``(started_at, run_id)`` publication/failure fencing,
and post-COMMIT 0-byte ``boom.wake`` signalling on every transition into ``TERMINAL_STATES``.  Heavy
content blobs stay on disk referenced by path + SHA-256; ``drive_step`` synchronously awaits every worker
child it starts (nothing detached) and runs detail/waiter/blob/reclaim retention inline.
"""
from __future__ import annotations

from contextlib import contextmanager
import asyncio
import ctypes
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import struct
import sys
import time
from typing import Any, Callable, Mapping, Sequence
import uuid

from ..state.process import read_process
from ..store import ProgError, RetentionStep, Store, Tx

SCHEMA_NAME = "prog.boom"
MAX_PUBLISH_RETRIES = 2
PRUNE_BATCH_LIMIT = 50
RUN_RETENTION_SECONDS = 30 * 86400
IDLE_SWEEP_SECONDS = 7 * 86400
TOUCH_DEBOUNCE_SECONDS = 3600.0
FAILED_COOLDOWN_SECONDS = 3600.0
MAINTENANCE_SECONDS = 60.0
TERMINAL_STATES = frozenset({"ready", "failed", "cancelled"})
WORKING_STATES = frozenset({
    "launching", "gathering", "rendering",
    "summarizing", "generated", "publishing",
})
FAILED_STAGES = frozenset({"launch", "render", "writer", "publication", "owner"})
REPO_ROOT = Path(__file__).resolve().parents[3]
OC_SH = Path(__file__).resolve().parents[2] / "oc.sh"
DEFAULT_BOOM_CONFIG = REPO_ROOT / "config" / "boom.json"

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

# Step 2 (historical additive step, kept so pre-v2 and fresh DBs advance cleanly through Step 3).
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
# legacy column, and installs the working-states-only owner CHECK and retention indexes.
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

# Step 4: six explicit, edge-free copies precede any destructive DDL. Only the
# three cut-state owners are rebuilt; dependent definitions and their indexes stay.
_BOOM_V4_COLUMNS = {
    "programs": "program_uuid, program, last_used_at, updated_at",
    "aliases": "alias_norm, program_uuid, alias_raw, registered_at",
    "runs": (
        "run_id, program_uuid, program, account_key, is_standing, record_id, "
        "request_sha256, mode, kind, route, state, no_generation, publish_retries, "
        "config_model, config_effort, config_policy, refresh, "
        "owner_pid, owner_start, owner_boot_id, attempt_key, "
        "writer_kind, writer_model, writer_effort, writer_seconds, actual_tokens, "
        "writer_state, writer_completed_at, generation_path, generation_sha256, "
        "publication_state, published_at, failed_stage, error_code, error_detail, "
        "coverage_status, is_partial, coverage_detail_json, detail_json, detail_dropped_at, "
        "quota_refused, retry_eligible_at, caller_session, caller_runtime, "
        "started_at, updated_at, finished_at, version"
    ),
    "accounts": (
        "program_uuid, program, account_key, is_standing, hint, record_id, "
        "published_run_id, published_started_at, published_at, "
        "published_model, published_effort, published_policy, published_seconds, "
        "coverage_status, is_partial, coverage_detail_json, body_path, body_sha256, "
        "last_attempt_run_id, last_attempt_started_at, last_attempt_state, last_attempt_at, "
        "last_attempt_failed_stage, last_attempt_error_code, last_attempt_error, "
        "retry_eligible_at, last_used_at, detail_json, version"
    ),
    "operations": "operation_id, run_id, program, request_sha256, created_at",
    "waiters": "run_id, pid, start_token, boot_id, registered_at",
}

BOOM_V4_DDL: tuple[str, ...] = (
    *(f"CREATE TABLE prog_boom_{name}_v4_bak AS SELECT {columns} FROM prog_boom_{name}"
      for name, columns in _BOOM_V4_COLUMNS.items()),
    "DELETE FROM prog_boom_operations",
    "DELETE FROM prog_boom_waiters",
    "DELETE FROM prog_boom_aliases",
    "DELETE FROM prog_boom_accounts",
    "DELETE FROM prog_boom_runs",
    "DROP TABLE prog_boom_accounts",
    "DROP TABLE prog_boom_runs",
    "DROP TABLE prog_boom_programs",
    """CREATE TABLE prog_boom_programs (
    program_uuid TEXT PRIMARY KEY CHECK(length(trim(program_uuid)) > 0 AND program_uuid = lower(program_uuid)),
    program TEXT NOT NULL UNIQUE CHECK(length(trim(program)) > 0),
    last_used_at REAL NULL,
    updated_at REAL NOT NULL
)""",
    """CREATE TABLE prog_boom_runs (
    run_id TEXT PRIMARY KEY CHECK(length(trim(run_id)) > 0),
    program_uuid TEXT NOT NULL REFERENCES prog_boom_programs(program_uuid),
    program TEXT NOT NULL CHECK(length(trim(program)) > 0),
    account_key TEXT NOT NULL CHECK(length(trim(account_key)) > 0),
    is_standing INTEGER NOT NULL CHECK(is_standing IN (0, 1)),
    record_id TEXT NULL,
    request_sha256 TEXT NOT NULL CHECK(length(trim(request_sha256)) > 0),
    mode TEXT NOT NULL CHECK(mode IN ('summary', 'tools')),
    kind TEXT NOT NULL,
    route TEXT NULL,
    state TEXT NOT NULL CHECK(state IN (
        'queued', 'launching', 'gathering', 'rendering', 'summarizing',
        'generated', 'publishing', 'ready', 'failed', 'cancelled'
    )),
    no_generation INTEGER NOT NULL DEFAULT 0 CHECK(no_generation IN (0, 1)),
    publish_retries INTEGER NOT NULL DEFAULT 0 CHECK(publish_retries >= 0),
    config_model TEXT NOT NULL,
    config_effort TEXT NOT NULL,
    config_policy TEXT NOT NULL,
    refresh INTEGER NOT NULL DEFAULT 0 CHECK(refresh IN (0, 1)),
    owner_pid INTEGER NULL,
    owner_start TEXT NULL,
    owner_boot_id TEXT NULL,
    attempt_key TEXT NULL,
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
    failed_stage TEXT NULL,
    error_code TEXT NULL,
    error_detail TEXT NULL,
    coverage_status TEXT NOT NULL DEFAULT 'unknown' CHECK(coverage_status IN ('complete', 'partial', 'unknown')),
    is_partial INTEGER NOT NULL DEFAULT 0 CHECK(is_partial IN (0, 1)),
    coverage_detail_json TEXT NULL CHECK(coverage_detail_json IS NULL OR json_valid(coverage_detail_json)),
    detail_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(detail_json)),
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
)""",
    """CREATE TABLE prog_boom_accounts (
    program_uuid TEXT NOT NULL REFERENCES prog_boom_programs(program_uuid),
    program TEXT NOT NULL CHECK(length(trim(program)) > 0),
    account_key TEXT NOT NULL CHECK(length(trim(account_key)) > 0),
    is_standing INTEGER NOT NULL CHECK(is_standing IN (0, 1)),
    hint TEXT NULL,
    record_id TEXT NULL,
    published_run_id TEXT NULL REFERENCES prog_boom_runs(run_id),
    published_started_at REAL NULL,
    published_at REAL NULL,
    published_model TEXT NULL,
    published_effort TEXT NULL,
    published_policy TEXT NULL,
    published_seconds REAL NULL,
    coverage_status TEXT NOT NULL DEFAULT 'unknown' CHECK(coverage_status IN ('complete', 'partial', 'unknown')),
    is_partial INTEGER NOT NULL DEFAULT 0 CHECK(is_partial IN (0, 1)),
    coverage_detail_json TEXT NULL CHECK(coverage_detail_json IS NULL OR json_valid(coverage_detail_json)),
    body_path TEXT NULL,
    body_sha256 TEXT NULL,
    last_attempt_run_id TEXT NULL REFERENCES prog_boom_runs(run_id),
    last_attempt_started_at REAL NULL,
    last_attempt_state TEXT NULL CHECK(last_attempt_state IS NULL OR last_attempt_state IN ('running', 'ready', 'failed', 'quota_refused', 'cancelled')),
    last_attempt_at REAL NULL,
    last_attempt_failed_stage TEXT NULL,
    last_attempt_error_code TEXT NULL,
    last_attempt_error TEXT NULL,
    retry_eligible_at REAL NULL,
    last_used_at REAL NULL,
    detail_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(detail_json)),
    version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    PRIMARY KEY (program_uuid, account_key)
)""",
    *(f"INSERT INTO prog_boom_{name} ({columns}) SELECT {columns} FROM prog_boom_{name}_v4_bak"
      for name, columns in _BOOM_V4_COLUMNS.items()),
    """CREATE UNIQUE INDEX prog_boom_accounts_standing
    ON prog_boom_accounts(program_uuid) WHERE is_standing = 1""",
    """CREATE INDEX prog_boom_accounts_program_standing
    ON prog_boom_accounts(program, is_standing)""",
    *BOOM_INDEX_DDL,
    """CREATE INDEX prog_boom_runs_program_started
    ON prog_boom_runs(program_uuid, started_at DESC)""",
    """CREATE INDEX prog_boom_runs_account_state
    ON prog_boom_runs(program_uuid, account_key, state)""",
    """CREATE UNIQUE INDEX prog_boom_runs_one_active
    ON prog_boom_runs(program_uuid, account_key, config_model, config_effort, config_policy)
    WHERE state NOT IN ('ready', 'failed', 'cancelled')""",
    """CREATE INDEX prog_boom_runs_account_started
    ON prog_boom_runs(program_uuid, account_key, started_at DESC, run_id DESC)""",
    """CREATE INDEX prog_boom_runs_account_published
    ON prog_boom_runs(program_uuid, account_key, published_at DESC, run_id DESC)
    WHERE publication_state = 'published'""",
    """CREATE INDEX prog_boom_runs_detail_retention
    ON prog_boom_runs(finished_at, run_id)
    WHERE state IN ('ready', 'failed', 'cancelled')
      AND detail_dropped_at IS NULL AND finished_at IS NOT NULL""",
    *(f"DROP TABLE prog_boom_{name}_v4_bak" for name in _BOOM_V4_COLUMNS),
)

BOOM_SCHEMA: list = [BOOM_DDL, BOOM_INDEX_DDL, BOOM_V3_DDL, BOOM_V4_DDL]

__all__ = [
    "AliasConflictError",
    "BOOM_SCHEMA",
    "Boom",
    "BoomAnswerError",
    "BoomConfigError",
    "BoomConflictError",
    "BoomError",
    "BoomWakeSignalError",
    "DEFAULT_BOOM_CONFIG",
    "FAILED_COOLDOWN_SECONDS",
    "FAILED_STAGES",
    "IDLE_SWEEP_SECONDS",
    "MAX_PUBLISH_RETRIES",
    "OC_SH",
    "OperationConflictError",
    "PRUNE_BATCH_LIMIT",
    "RUN_RETENTION_SECONDS",
    "SCHEMA_NAME",
    "TERMINAL_STATES",
    "TOUCH_DEBOUNCE_SECONDS",
    "WORKING_STATES",
    "load_boom_config",
    "read_question_record",
    "request_sha256",
    "verify_question_record",
]


class BoomError(ProgError):
    """The base domain error for every Boom operation, said plainly."""

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        if code is not None:
            self.code = code


class BoomWakeSignalError(BoomError, OSError):
    """Post-COMMIT touch of 0-byte ``boom.wake`` failed with ``OSError``; the SQLite terminal row stands."""

    code = "boom_wake_signal_failed"

    def __init__(self, message: str):
        OSError.__init__(self, message)
        self.code = "boom_wake_signal_failed"


class BoomConfigError(BoomError):
    """Missing or invalid ``config/boom.json``; Boom never supplies a silent code default."""

    code = "boom_config_invalid"


class BoomAnswerError(BoomError):
    """A typed answer-read failure; callers use ``code``, never the display message."""

    def __init__(self, code: str, message: str):
        super().__init__(message, code=code)


class OperationConflictError(BoomError):
    """An ``operation_id`` already exists with a different ``request_sha256`` or program."""


class AliasConflictError(BoomError):
    """A program alias is already bound to a different ``program_uuid``."""


class BoomConflictError(BoomError):
    """A compare-and-set ``version`` mismatch, active-run conflict, or invalid state transition."""


def load_boom_config(config_path: Path | str | None = None) -> dict[str, Any]:
    """Read and validate ``config/boom.json`` with zero code default for ``boom_detail_retention_s``."""
    path = Path(DEFAULT_BOOM_CONFIG if config_path is None else config_path)
    try:
        raw_text = path.read_text(encoding="utf-8")
    except FileNotFoundError as err:
        raise BoomConfigError(
            f"boom_retention_unconfigured: missing Boom config {path}",
            code="boom_retention_unconfigured",
        ) from err
    except (OSError, UnicodeError) as err:
        raise BoomConfigError(
            f"boom_config_invalid: unreadable Boom config {path}: {err}",
            code="boom_config_invalid",
        ) from err
    try:
        parsed = json.loads(raw_text)
    except ValueError as err:
        raise BoomConfigError(
            f"boom_config_invalid: invalid JSON in {path}: {err}",
            code="boom_config_invalid",
        ) from err
    if not isinstance(parsed, dict):
        raise BoomConfigError(
            f"boom_config_invalid: {path} must contain a JSON object",
            code="boom_config_invalid",
        )
    if "boom_detail_retention_s" not in parsed or parsed["boom_detail_retention_s"] is None:
        raise BoomConfigError(
            f"boom_retention_unconfigured: {path} missing required 'boom_detail_retention_s'",
            code="boom_retention_unconfigured",
        )
    raw_val = parsed["boom_detail_retention_s"]
    if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
        raise BoomConfigError(
            f"boom_config_invalid: boom_detail_retention_s in {path} must be a positive number, got {raw_val!r}",
            code="boom_config_invalid",
        )
    retention_s = float(raw_val)
    if not math.isfinite(retention_s) or retention_s <= 0:
        raise BoomConfigError(
            f"boom_config_invalid: boom_detail_retention_s in {path} must be finite and > 0, got {raw_val!r}",
            code="boom_config_invalid",
        )
    return {**parsed, "boom_detail_retention_s": retention_s, "config_path": str(path)}


def verify_question_record(record: Any) -> dict:
    """Pure validation of one permanent question and every present, non-empty answer checksum."""
    if not isinstance(record, dict) or not all(
        isinstance(record.get(field), str) for field in ("runId", "question", "answer")
    ):
        raise BoomAnswerError("blob_corrupt", "The stored question record is malformed.")
    try:
        digest = hashlib.sha256(record["answer"].encode("utf-8")).hexdigest()
    except UnicodeError as error:
        raise BoomAnswerError("blob_corrupt", "The stored question answer is not valid UTF-8 text.") from error
    for field in ("sha256", "answerSha256", "answer_sha256"):
        stored = record.get(field)
        if stored is not None and stored != "" and (
            not isinstance(stored, str) or stored.lower() != digest
        ):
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
        not expected_sha256 or hashlib.sha256(raw).hexdigest() != str(expected_sha256).lower()
    ):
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


def request_sha256(
    *,
    program_uuid: str,
    account_key: str,
    mode: str,
    hint: str | None = None,
    config_model: str,
    config_effort: str,
    config_policy: str,
    answer_agent: str | None = None,
    research_agent: str | None = None,
) -> str:
    """The canonical identity of one Boom request: SHA-256 of the compact, sorted UTF-8 JSON payload."""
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
        "answer_agent": answer_agent or None,
        "research_agent": research_agent or None,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _json_load(raw: Any, default: Any = None) -> Any:
    if raw is None or raw == "":
        return default
    return json.loads(raw)


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _validate_owner_witness(owner_witness: Any) -> tuple[int, str, str]:
    """Validate one complete non-null I-9 process witness {pid, pid_start, boot_id}."""
    if not isinstance(owner_witness, Mapping):
        raise ValueError("owner_witness_required: missing I-9 process witness")
    pid = owner_witness.get("pid")
    pid_start = owner_witness.get("pid_start")
    boot_id = owner_witness.get("boot_id")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError("owner_witness_required: pid must be a positive int")
    if pid_start is None or isinstance(pid_start, bool):
        raise ValueError("owner_witness_required: pid_start must be an int or non-empty decimal string")
    if isinstance(pid_start, int):
        if pid_start < 0:
            raise ValueError("owner_witness_required: pid_start must be non-negative")
        start_str = str(pid_start)
    elif isinstance(pid_start, str):
        stripped = pid_start.strip()
        if not stripped:
            raise ValueError("owner_witness_required: pid_start must be non-empty")
        try:
            parsed = int(stripped)
        except ValueError as err:
            raise ValueError(f"owner_witness_required: invalid pid_start {pid_start!r}") from err
        if parsed < 0:
            raise ValueError("owner_witness_required: pid_start must be non-negative")
        start_str = str(parsed)
    else:
        raise ValueError("owner_witness_required: pid_start must be an int or numeric string")
    if not isinstance(boot_id, str) or not boot_id.strip():
        raise ValueError("owner_witness_required: boot_id must be a non-empty string")
    return pid, start_str, boot_id.strip()


def _call_room_reader(fn: Callable[..., Any], handle: str) -> Any:
    sig = inspect.signature(fn)
    if "live" in sig.parameters:
        return fn(handle, live=False)
    return fn(handle)


def _unwrap_room_data(response: Any) -> Mapping[str, Any] | None:
    if not isinstance(response, Mapping):
        return None
    if response.get("ok") is False:
        return None
    data = response.get("data")
    if isinstance(data, Mapping):
        return data
    return response


def _resolve_room_exclusions(
    room: Any,
    *,
    program: str,
    caller_session: str | None,
    no_chinese: bool,
) -> list[str] | None:
    """Resolve model-family exclusions strictly from Room.program(P) or freestanding Room.session(caller)."""
    prog_norm = (program or "").strip()
    is_freestanding = (not prog_norm) or (prog_norm.lower() == "programless")
    if room is not None and not is_freestanding:
        prog_fn = getattr(room, "program", None)
        if callable(prog_fn):
            data = _unwrap_room_data(_call_room_reader(prog_fn, prog_norm))
            if data is not None:
                if "excluded_families" in data and data["excluded_families"] is not None:
                    return [str(item) for item in data["excluded_families"]]
                if "exclusions" in data and data["exclusions"] is not None:
                    return [str(item) for item in data["exclusions"]]
    if room is not None and caller_session:
        sess_fn = getattr(room, "session", None)
        if callable(sess_fn):
            data = _unwrap_room_data(_call_room_reader(sess_fn, str(caller_session)))
            if data is not None and data.get("excluded_families") is not None:
                return [str(item) for item in data["excluded_families"]]
    if is_freestanding and no_chinese:
        raise BoomError(
            "exclusions_require_program: freestanding no-chinese request requires a program or declared session excluded_families",
            code="exclusions_require_program",
        )
    if no_chinese and room is not None:
        raise BoomError(
            f"exclusions_require_program: no Room exclusions recorded for program {prog_norm!r} or caller session {caller_session!r}",
            code="exclusions_require_program",
        )
    return None


# @beacon[
#   id=prog-boom@_watch_boom_wake,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Arm and drain the existing Linux boom.wake notification before queue reads; events are reread hints only, overflow rereads and invalidated watches fail visibly without holding Store locks.,
# ]
@contextmanager
def _watch_boom_wake(store: Store):
    """Yield a nonblocking inotify descriptor and drain function, without a SQLite transaction."""
    if store.path is None:
        yield None, lambda: None
        return
    path = Path(store.path).parent / "boom.wake"
    with path.open("ab"):
        pass
    libc = ctypes.CDLL(None, use_errno=True)
    libc.inotify_init1.argtypes = [ctypes.c_int]
    libc.inotify_init1.restype = ctypes.c_int
    libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    libc.inotify_add_watch.restype = ctypes.c_int
    fd = int(libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK))
    if fd < 0:
        raise OSError(ctypes.get_errno(), "Boom inotify initialization failed")
    try:
        if libc.inotify_add_watch(fd, os.fsencode(path), 0x0004 | 0x0008 | 0x0400 | 0x0800) < 0:
            raise OSError(ctypes.get_errno(), f"Cannot watch {path}")

        def drain():
            while True:
                try:
                    data = os.read(fd, 65536)
                except BlockingIOError:
                    return
                if not data:
                    raise BoomError(f"Boom wake watch returned EOF: {path}")
                offset = 0
                while offset < len(data):
                    _, mask, _, length = struct.unpack_from("iIII", data, offset)
                    offset += 16 + length
                    if mask & (0x0400 | 0x0800 | 0x8000):
                        raise BoomError(f"Boom wake watch was invalidated: {path}")
                    # IN_Q_OVERFLOW is also only a hint to reread authoritative work.

        yield fd, drain
    finally:
        os.close(fd)


# @beacon[
#   id=prog-boom@Boom,
#   slice_labels=opc-boom,opc-engine,
#   kind=ast,
#   comment=Boom's SQLite authority at v4 with floors 4/4: dependency-safe cut-state cleanup, queued own-witness claims, fenced publication, exact permanent answers, post-COMMIT wake, owned worker lanes and confined I-9 retention.,
# ]
class Boom:
    """One store's Destination 2 Boom authority, with SQLite-only metadata and off-lock content verification."""

    def __init__(
        self,
        store: Store,
        *,
        clock: Callable[[], float] = time.time,
        root: Path | None = None,
        scratch: Path | None = None,
        worker_runner: Callable[[list[str]], Any] | None = None,
        process_reader: Callable[..., str] | None = None,
        wake_hook: Callable[[Path | None], None] | None = None,
    ):
        self.store = store
        self.clock = clock
        self._root = Path(root) if root is not None else None
        self._scratch = Path(scratch) if scratch is not None else None
        self._worker_runner = worker_runner
        self._process_reader = process_reader
        self._wake_hook = wake_hook

    # ------------------------------------------------------------------ schema

    @classmethod
    def ensure_with_report(cls, store: Store) -> dict[str, int]:
        """Apply the ordinary v4 cleanup with floors 4/4; retain the historical C7 report."""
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
            min_writer_version=4,
            min_reader_version=4,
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
        """Apply ``prog.boom`` through the ordinary v4 step with floors 4/4."""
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
                (norm, norm),
            )
        compact = norm.replace("-", "")
        if not rows and 8 <= len(compact) <= 32 and all(c in "0123456789abcdef" for c in compact):
            rows = store.read(
                "SELECT program_uuid FROM prog_boom_programs WHERE replace(program_uuid, '-', '') LIKE ?",
                (compact + "%",),
            )
        ids = {row["program_uuid"] for row in rows}
        if len(ids) > 1:
            raise BoomAnswerError("ambiguous_boom_answer_key", f"More than one Boom program matches {program!r}.")
        if not ids:
            raise BoomAnswerError("boom_answer_not_found", f"No registered Boom program matches {program!r}.")
        return ids.pop()

    @staticmethod
    def _answer_meta(account: dict | None, run: dict | None, key: str) -> dict:
        """Detach plain answer metadata from SQLite rows; no content read occurs."""
        source = run or account
        assert source is not None
        record_id = run.get("record_id") if run is not None else (account or {}).get("record_id")
        return {
            "program_uuid": source["program_uuid"],
            "program": source["program"],
            "account_key": source["account_key"],
            "is_standing": int(source["is_standing"]),
            "key": key,
            "record_id": record_id,
            "run_id": (run or {}).get("run_id"),
            "published_run_id": (account or {}).get("published_run_id"),
            "effective_record_id": record_id or key,
            "body_path": (account or {}).get("body_path"),
            "body_sha256": (account or {}).get("body_sha256"),
            "last_used_at": (account or {}).get("last_used_at"),
            "account_row": account,
            "run_row": run,
        }

    # @beacon[
    #   id=prog-boom@Boom.read_account_meta,
    #   slice_labels=opc-boom,opc-room-api,
    #   kind=ast,
    #   comment=Detach exact indexed answer identity without redirecting an older run to its latest account; pruned records retain the actual registered program inventory for off-snapshot lookup.,
    # ]
    @staticmethod
    def read_account_meta(store: Any, program: str | None, key: str) -> dict:
        """Resolve an answer with three indexed key arms; safe inside a SQLite snapshot or Hub I/O lock."""
        programs = (
            [Boom._answer_program(store, program)]
            if program is not None
            else [row["program_uuid"] for row in store.read("SELECT program_uuid FROM prog_boom_programs")]
        )
        matches: dict[tuple[str, str], dict] = {}
        for puuid in programs:
            rows = store.read(
                "SELECT * FROM prog_boom_accounts INDEXED BY prog_boom_accounts_record_id "
                "WHERE program_uuid = ? AND record_id = ? UNION "
                "SELECT * FROM prog_boom_accounts INDEXED BY prog_boom_accounts_published_run "
                "WHERE program_uuid = ? AND published_run_id = ?",
                (puuid, key, puuid, key),
            )
            for row in rows:
                account = dict(row)
                matches[(puuid, account["account_key"])] = account
        if len(matches) > 1:
            raise BoomAnswerError("ambiguous_boom_answer_key", f"More than one Boom account matches {key!r}.")
        if matches:
            account = next(iter(matches.values()))
            run = Boom.read_run(store, account["published_run_id"]) if account["published_run_id"] else None
            return Boom._answer_meta(account, run, key)
        run = Boom.read_run(store, key)
        if run is not None and run["program_uuid"] in programs:
            rows = store.read(
                "SELECT * FROM prog_boom_accounts WHERE program_uuid = ? AND account_key = ?",
                (run["program_uuid"], run["account_key"]),
            )
            return Boom._answer_meta(dict(rows[0]) if rows else None, run, key)
        return {
            "key": key, "effective_record_id": key,
            "candidates": [
                dict(row) for puuid in programs for row in store.read(
                    "SELECT program_uuid, program FROM prog_boom_programs WHERE program_uuid = ?", (puuid,),
                )
            ],
        }

    # @beacon[
    #   id=prog-boom@Boom.verify_and_load_answer,
    #   slice_labels=opc-boom,opc-room-api,
    #   kind=ast,
    #   comment=One off-snapshot verifier for standing body SHA-256 and exact permanent questions, including pruned records in the registered inventory; preserve missing, corrupt and checksum errors.,
    # ]
    @staticmethod
    def verify_and_load_answer(meta: dict, *, root: Path | None = None) -> dict:
        """Load only verified content, strictly after the caller has released its snapshot and Hub I/O lock."""
        if meta.get("is_standing"):
            raw = _answer_bytes(meta.get("body_path"), meta.get("body_sha256") or "")
            try:
                text = raw.decode("utf-8")
                return {**meta, "text": text, "body": text}
            except (UnicodeError, ValueError) as error:
                raise BoomAnswerError("blob_corrupt", "The stored answer body is malformed.") from error
        import oc_view_cache

        record_id = meta["effective_record_id"]
        candidates = meta.get("candidates")
        if candidates is not None:
            if not oc_view_cache.RECORD_ID.fullmatch(str(record_id or "")):
                raise BoomAnswerError("boom_answer_not_found", f"No stored Boom answer matches {record_id!r}.")
            found = []
            for candidate in candidates:
                path = Path(oc_view_cache.ROOT if root is None else root) / candidate["program_uuid"] / "questions" / f"{record_id}.json"
                try:
                    record = read_question_record(path)
                except BoomAnswerError as error:
                    if error.code == "blob_missing":
                        continue
                    raise
                found.append({
                    **candidate, "key": record_id, "account_key": record.get("key"),
                    "is_standing": 0, "record_id": record_id, "effective_record_id": record_id,
                    "run_id": None, "published_run_id": None, "account_row": None, "run_row": None,
                    "last_used_at": None, "body_path": None, "body_sha256": None, "record": record,
                })
            if len(found) > 1:
                raise BoomAnswerError("ambiguous_boom_answer_key", f"More than one stored Boom answer matches {record_id!r}.")
            if not found:
                raise BoomAnswerError("boom_answer_not_found", f"No stored Boom answer matches {record_id!r}.")
            return found[0]
        if not oc_view_cache.RECORD_ID.fullmatch(str(record_id or "")):
            raise BoomAnswerError("blob_corrupt", "The stored question record id is malformed.")
        path = Path(oc_view_cache.ROOT if root is None else root) / meta["program_uuid"] / "questions" / f"{record_id}.json"
        return {**meta, "record": read_question_record(path)}

    @staticmethod
    def read_run(store: Any, run_id: str) -> dict | None:
        """SQLite-only run by primary key, preserving all typed columns including attempt_key and detail_dropped_at."""
        rows = store.read("SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
        return dict(rows[0]) if rows else None

    def get_run(self, run_id: str) -> dict | None:
        """Read one run by primary key with decoded detail conveniences."""
        rows = self.store.read("SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
        return self._run_dict(rows[0]) if rows else None

    @staticmethod
    def list_recent_runs(
        store: Any,
        program_uuid: str,
        account_key: str | None = None,
        *,
        limit: int = 20,
    ) -> list[dict]:
        """SQLite-only recent runs in total publication order for one program or account."""
        where, args = "program_uuid = ?", [program_uuid]
        if account_key is not None:
            where += " AND account_key = ?"
            args.append(account_key)
        return [
            dict(row)
            for row in store.read(
                "SELECT * FROM prog_boom_runs WHERE " + where + " ORDER BY started_at DESC, run_id DESC LIMIT ?",
                (*args, limit),
            )
        ]

    # ------------------------------------------------------------------ identity

    # @beacon[
    #   id=prog-boom@Boom.register_program,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Register one canonical lowercase Boom key and its aliases atomically, preserving visible alias conflicts and cascading renames; add a short alias only for an actual UUID key.,
    # ]
    def register_program(
        self,
        program_uuid: str,
        program: str,
        *,
        aliases: Sequence[str] = (),
        now: float | None = None,
        tx: Tx | None = None,
    ) -> dict:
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
                        f"alias {text!r} is already registered to program {row['program_uuid']}"
                    )
            try:
                short = uuid.UUID(puuid).hex[:8]
            except ValueError:
                short = ""
            if short:
                row = self._fetch(cur, "SELECT program_uuid FROM prog_boom_aliases WHERE alias_norm = ?", (short,))
                if row is None or row["program_uuid"] == puuid:
                    add(short)
            existing = self._fetch(cur, "SELECT * FROM prog_boom_programs WHERE program_uuid = ?", (puuid,))
            cur.execute(
                "INSERT INTO prog_boom_programs(program_uuid, program, last_used_at, updated_at) "
                "VALUES (?, ?, NULL, ?) ON CONFLICT(program_uuid) DO UPDATE SET "
                "program=excluded.program, updated_at=excluded.updated_at",
                (puuid, prog, ts),
            )
            if existing is not None and existing["program"] != prog:
                cur.execute("UPDATE prog_boom_accounts SET program=? WHERE program_uuid=?", (prog, puuid))
                cur.execute("UPDATE prog_boom_runs SET program=? WHERE program_uuid=?", (prog, puuid))
                cur.execute(
                    "UPDATE prog_boom_operations SET program=? "
                    "WHERE run_id IN (SELECT run_id FROM prog_boom_runs WHERE program_uuid=?)",
                    (prog, puuid),
                )
            for norm, text in candidates:
                cur.execute(
                    "INSERT OR IGNORE INTO prog_boom_aliases(alias_norm, program_uuid, alias_raw, registered_at) "
                    "VALUES (?, ?, ?, ?)",
                    (norm, puuid, text, ts),
                )
            row = self._fetch(cur, "SELECT * FROM prog_boom_programs WHERE program_uuid = ?", (puuid,))
            aliases_now = [
                item["alias_norm"]
                for item in cur.execute(
                    "SELECT alias_norm FROM prog_boom_aliases WHERE program_uuid = ? ORDER BY alias_norm",
                    (puuid,),
                ).fetchall()
            ]
            result = dict(row) if row is not None else {}
            result["aliases"] = aliases_now
            return result

    # ------------------------------------------------------------------ queue & single-owner CAS claim

    # @beacon[
    #   id=prog-boom@Boom.enqueue_run,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Register a resolved identity and enqueue null-owner work in one existing transaction after Room scope reads; preserve operation deduplication, active-run conflicts and cooldown, then ring boom.wake only after commit.,
    # ]
    def enqueue_run(
        self,
        *,
        program_uuid: str,
        program: str,
        account_key: str,
        is_standing: bool,
        mode: str,
        kind: str,
        config_model: str,
        config_effort: str,
        config_policy: str,
        refresh: bool = False,
        hint: str | None = None,
        record_id: str | None = None,
        answer_agent: str | None = None,
        research_agent: str | None = None,
        operation_id: str | None = None,
        caller_session: str | None = None,
        caller_runtime: str | None = None,
        detail: Mapping[str, Any] | None = None,
        run_id: str | None = None,
        now: float | None = None,
        no_chinese: bool = False,
        room: Any = None,
    ) -> dict[str, Any]:
        """Write one ``state='queued'`` run with null owner fields; never joins an already-active run."""
        ts = float(self.clock() if now is None else now)
        puuid = (program_uuid or "").strip().lower()
        prog = (program or "").strip()
        if not puuid or not prog or not account_key or not str(account_key).strip():
            raise BoomError("enqueue_run needs a non-empty program_uuid, program and account_key")
        resolved_exclusions = _resolve_room_exclusions(
            room, program=prog, caller_session=caller_session, no_chinese=bool(no_chinese)
        )
        req_sha = request_sha256(
            program_uuid=puuid,
            account_key=account_key,
            mode=mode,
            hint=hint,
            config_model=config_model,
            config_effort=config_effort,
            config_policy=config_policy,
            answer_agent=answer_agent,
            research_agent=research_agent,
        )
        standing_int = 1 if is_standing else 0
        detail_payload = dict(detail or {})
        if resolved_exclusions is not None and "exclusions" not in detail_payload:
            detail_payload["exclusions"] = list(resolved_exclusions)
        with self.store.write("prog") as tx:
            if operation_id:
                op = self._fetch(tx, "SELECT * FROM prog_boom_operations WHERE operation_id = ?", (operation_id,))
                if op is not None:
                    if op["request_sha256"] != req_sha or op["program"] != prog:
                        raise OperationConflictError(
                            f"operation_id {operation_id!r} already names a different request or program"
                        )
                    existing_run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (op["run_id"],))
                    return {"action": "existing", "run": self._run_dict(existing_run)}
            account = self._fetch(
                tx,
                "SELECT * FROM prog_boom_accounts WHERE program_uuid = ? AND account_key = ?",
                (puuid, account_key),
            )
            if (
                account is not None
                and not refresh
                and account["retry_eligible_at"] is not None
                and ts < float(account["retry_eligible_at"])
            ):
                return {
                    "action": "cooldown",
                    "retry_eligible_at": account["retry_eligible_at"],
                    "account": dict(account),
                    "run": None,
                }
            active = self._fetch(
                tx,
                "SELECT run_id, state FROM prog_boom_runs "
                "WHERE program_uuid = ? AND account_key = ? "
                "  AND config_model = ? AND config_effort = ? AND config_policy = ? "
                "  AND state NOT IN ('ready', 'failed', 'cancelled') "
                "LIMIT 1",
                (puuid, account_key, config_model, config_effort, config_policy),
            )
            if active is not None:
                raise BoomConflictError(
                    f"active_run_exists: active run {active['run_id']!r} ({active['state']}) "
                    f"already exists for {prog}/{account_key}",
                    code="active_run_exists",
                )
            if self._fetch(tx, "SELECT program_uuid FROM prog_boom_programs WHERE program_uuid = ?", (puuid,)) is None:
                self.register_program(puuid, prog, now=ts, tx=tx)
            rid = run_id or uuid.uuid4().hex
            tx.execute(
                "INSERT INTO prog_boom_runs("
                "run_id, program_uuid, program, account_key, is_standing, record_id, "
                "request_sha256, mode, kind, state, config_model, config_effort, config_policy, "
                "refresh, owner_pid, owner_start, owner_boot_id, attempt_key, publication_state, "
                "caller_session, caller_runtime, detail_json, detail_dropped_at, started_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, NULL, NULL, NULL, NULL, 'pending', ?, ?, ?, NULL, ?, ?)",
                (
                    rid,
                    puuid,
                    prog,
                    account_key,
                    standing_int,
                    record_id,
                    req_sha,
                    mode,
                    kind,
                    config_model,
                    config_effort,
                    config_policy,
                    1 if refresh else 0,
                    caller_session,
                    caller_runtime,
                    _dump(detail_payload),
                    ts,
                    ts,
                ),
            )
            if account is None:
                tx.execute(
                    "INSERT INTO prog_boom_accounts("
                    "program_uuid, program, account_key, is_standing, hint, record_id, "
                    "last_attempt_run_id, last_attempt_started_at, last_attempt_state, last_attempt_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'running', ?)",
                    (puuid, prog, account_key, standing_int, hint, record_id, rid, ts, ts),
                )
            else:
                updates: dict[str, Any] = {
                    "program": prog,
                    "is_standing": standing_int,
                    "last_attempt_at": ts,
                    "version": account["version"] + 1,
                }
                if account["hint"] is None and hint is not None:
                    updates["hint"] = hint
                if account["record_id"] is None and record_id is not None:
                    updates["record_id"] = record_id
                newest = account["last_attempt_started_at"] is None or account["last_attempt_run_id"] is None
                if not newest:
                    newest = (ts, rid) >= (
                        float(account["last_attempt_started_at"]),
                        str(account["last_attempt_run_id"]),
                    )
                if newest:
                    updates.update(
                        last_attempt_run_id=rid,
                        last_attempt_started_at=ts,
                        last_attempt_state="running",
                    )
                self._update_one(
                    tx,
                    "prog_boom_accounts",
                    ("program_uuid", "account_key"),
                    (puuid, account_key),
                    updates,
                )
            if operation_id:
                self._record_operation(tx, operation_id, rid, prog, req_sha, ts)
            row = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (rid,))
            result: dict[str, Any] = {"action": "queued", "run": self._run_dict(row)}
            if resolved_exclusions is not None:
                result["exclusions"] = list(resolved_exclusions)
        self._touch_boom_wake()
        return result

    # @beacon[
    #   id=prog-boom@Boom.claim_run,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Single-owner two-form CAS claim under the claimer's own I-9 witness (refusing missing/invalid witness): Form 1 queued->launching (execute) and Form 2 failed+completed+pending+generation_sha256->publishing (recover_publish, leaving publication_state='pending' untouched). Refuses already_claimed on working runs and not_claimable otherwise; never joins an active run.,
    # ]
    def claim_run(
        self,
        run_id: str,
        owner_witness: Mapping[str, Any] | None,
        *,
        now: float | None = None,
        room: Any = None,
    ) -> dict[str, Any]:
        """Atomically claim one run under ``owner_witness`` via Form 1 (execute) or Form 2 (recover_publish)."""
        pid, start_str, boot_str = _validate_owner_witness(owner_witness)
        ts = float(self.clock() if now is None else now)
        with self.store.write("prog") as tx:
            # Form 1: queued -> launching (writes caller's I-9 witness in the same UPDATE)
            cur = tx.execute(
                "UPDATE prog_boom_runs "
                "SET state = 'launching', owner_pid = ?, owner_start = ?, owner_boot_id = ?, "
                "    updated_at = ?, version = version + 1 "
                "WHERE run_id = ? AND state = 'queued' "
                "  AND owner_pid IS NULL AND owner_start IS NULL AND owner_boot_id IS NULL",
                (pid, start_str, boot_str, ts, run_id),
            )
            if cur.rowcount == 1:
                row = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
                result: dict[str, Any] = {"status": "claimed", "form": "execute", "run": self._run_dict(row)}
                if room is not None and row is not None:
                    exclusions = _resolve_room_exclusions(
                        room, program=row["program"], caller_session=row["caller_session"], no_chinese=False
                    )
                    if exclusions is not None:
                        result["exclusions"] = exclusions
                return result
            # Form 2: recover_publish (failed + completed writer + pending pub + generation_sha256 -> publishing)
            cur = tx.execute(
                "UPDATE prog_boom_runs "
                "SET state = 'publishing', owner_pid = ?, owner_start = ?, owner_boot_id = ?, "
                "    publish_retries = publish_retries + 1, "
                "    failed_stage = NULL, error_code = NULL, error_detail = NULL, finished_at = NULL, "
                "    updated_at = ?, version = version + 1 "
                "WHERE run_id = ? AND state = 'failed' "
                "  AND writer_state = 'completed' AND publication_state = 'pending' "
                "  AND generation_sha256 IS NOT NULL "
                "  AND NOT EXISTS ("
                "      SELECT 1 FROM prog_boom_runs a "
                "      WHERE a.program_uuid = prog_boom_runs.program_uuid "
                "        AND a.account_key = prog_boom_runs.account_key "
                "        AND a.config_model = prog_boom_runs.config_model "
                "        AND a.config_effort = prog_boom_runs.config_effort "
                "        AND a.config_policy = prog_boom_runs.config_policy "
                "        AND a.state NOT IN ('ready', 'failed', 'cancelled')"
                "  )",
                (pid, start_str, boot_str, ts, run_id),
            )
            if cur.rowcount == 1:
                row = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
                return {"status": "claimed", "form": "recover_publish", "run": self._run_dict(row)}
            row = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            if row is None:
                return {"status": "not_claimable", "run": None}
            if row["state"] in WORKING_STATES:
                return {"status": "already_claimed", "run": self._run_dict(row)}
            return {"status": "not_claimable", "run": self._run_dict(row)}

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
            raise BoomError(
                "record_operation needs non-empty operation_id, run_id, program_uuid, program and account_key"
            )
        req_sha = request_sha256(
            program_uuid=puuid,
            account_key=akey,
            mode=mode,
            hint=hint,
            config_model=config_model,
            config_effort=config_effort,
            config_policy=config_policy,
            answer_agent=answer_agent,
            research_agent=research_agent,
        )
        ts = float(self.clock() if now is None else now)
        with self.store.write("prog") as tx:
            op = self._fetch(tx, "SELECT * FROM prog_boom_operations WHERE operation_id = ?", (op_id,))
            if op is not None:
                if op["request_sha256"] != req_sha or op["program"] != prog:
                    raise OperationConflictError(
                        f"operation_id {op_id!r} already names a different request or program"
                    )
                return {
                    "recorded": False,
                    "operation_id": op_id,
                    "run_id": op["run_id"],
                    "request_sha256": op["request_sha256"],
                }
            run = self._fetch(tx, "SELECT run_id FROM prog_boom_runs WHERE run_id = ?", (rid,))
            if run is None:
                raise BoomError(f"unknown run {rid!r}")
            self._record_operation(tx, op_id, rid, prog, req_sha, ts)
            return {"recorded": True, "operation_id": op_id, "run_id": rid, "request_sha256": req_sha}

    # ------------------------------------------------------------------ owner-fenced effects & cancellation

    # @beacon[
    #   id=prog-boom@Boom.fail_run,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Owner-fenced terminal failure commit refusing owner_lost or already_terminal with zero writes; fences account last_attempt_* and retry_eligible_at without touching published_*, preserves publication_state='pending' on transient publication errors for completed drafts, and touches 0-byte boom.wake strictly post-COMMIT.,
    # ]
    def fail_run(
        self,
        run_id: str,
        *,
        owner_witness: Mapping[str, Any],
        failed_stage: str,
        error_code: str,
        error_detail: str,
        set_cooldown: bool = True,
        quota_refused: bool = False,
        expect_version: int | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Owner-fenced terminal failure transition; rings ``boom.wake`` strictly after SQLite COMMIT."""
        if failed_stage not in FAILED_STAGES:
            raise BoomError(f"unknown failed_stage {failed_stage!r}")
        witness = _validate_owner_witness(owner_witness)
        pid, start_str, boot_str = witness
        ts = float(self.clock() if now is None else now)
        retry_at = ts + FAILED_COOLDOWN_SECONDS if set_cooldown else None
        result: dict[str, Any]
        committed = False
        with self.store.write("prog") as tx:
            run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            if run is None:
                raise BoomError(f"unknown run {run_id!r}")
            refusal = self._check_owner_fence(run, witness)
            if refusal is not None:
                return refusal
            if expect_version is not None and run["version"] != expect_version:
                raise BoomConflictError(
                    f"run {run_id!r} is at version {run['version']}, expected {expect_version}"
                )
            updates: dict[str, Any] = {
                "state": "failed",
                "failed_stage": failed_stage,
                "error_code": error_code,
                "error_detail": error_detail,
                "quota_refused": 1 if quota_refused else 0,
                "retry_eligible_at": retry_at,
                "finished_at": ts,
                "updated_at": ts,
                "version": run["version"] + 1,
            }
            if failed_stage == "writer":
                updates["writer_state"] = "failed"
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
                "UPDATE prog_boom_runs SET "
                + ", ".join(f"{name}=?" for name in updates)
                + " WHERE run_id=? AND owner_pid=? AND owner_start=? AND owner_boot_id=?"
                " AND state NOT IN ('ready','failed','cancelled')"
                " AND publication_state != 'published' AND version=?",
                (*updates.values(), run_id, pid, start_str, boot_str, run["version"]),
            )
            if cursor.rowcount != 1:
                fresh = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
                if fresh is None:
                    raise BoomError(f"unknown run {run_id!r}")
                fresh_refusal = self._check_owner_fence(fresh, witness)
                if fresh_refusal is not None:
                    return fresh_refusal
                raise BoomConflictError(f"run {run_id!r} changed while failing")
            self._fence_account_failure(
                tx,
                run,
                failed_stage=failed_stage,
                error_code=error_code,
                error_detail=error_detail,
                retry_at=retry_at,
                ts=ts,
                last_state="quota_refused" if quota_refused else "failed",
            )
            updated = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            result = {"status": "ok", "applied": True, "reason": "failed", "run": self._run_dict(updated)}
            committed = True
        if committed:
            self._touch_boom_wake()
        return result

    def record_failure(
        self,
        run_id: str,
        *,
        owner_witness: Mapping[str, Any],
        failed_stage: str,
        error_code: str,
        error_detail: str,
        set_cooldown: bool = True,
        quota_refused: bool = False,
        expect_version: int | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Alias of owner-fenced ``fail_run``."""
        return self.fail_run(
            run_id,
            owner_witness=owner_witness,
            failed_stage=failed_stage,
            error_code=error_code,
            error_detail=error_detail,
            set_cooldown=set_cooldown,
            quota_refused=quota_refused,
            expect_version=expect_version,
            now=now,
        )

    # @beacon[
    #   id=prog-boom@Boom.record_stage,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Owner-fenced CAS update of Boom run stage columns including typed top-level attempt_key (never stored in detail_json); refuses owner_lost or already_terminal with zero writes.,
    # ]
    def record_stage(
        self,
        run_id: str,
        *,
        owner_witness: Mapping[str, Any],
        state: str | None = None,
        route: str | None = None,
        kind: str | None = None,
        attempt_key: str | None = None,
        writer_kind: str | None = None,
        writer_model: str | None = None,
        writer_effort: str | None = None,
        writer_seconds: float | None = None,
        actual_tokens: int | None = None,
        writer_state: str | None = None,
        writer_completed_at: float | None = None,
        generation_path: str | None = None,
        generation_sha256: str | None = None,
        coverage_status: str | None = None,
        is_partial: bool | None = None,
        coverage_detail: Mapping[str, Any] | None = None,
        detail_patch: Mapping[str, Any] | None = None,
        expect_version: int | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Owner-fenced CAS update of stage columns (including top-level ``attempt_key``)."""
        witness = _validate_owner_witness(owner_witness)
        pid, start_str, boot_str = witness
        if state is not None and (state in TERMINAL_STATES or state == "queued"):
            raise BoomConflictError(f"record_stage cannot transition run {run_id!r} to {state!r}")
        ts = float(self.clock() if now is None else now)
        supplied = {
            "state": state,
            "route": route,
            "kind": kind,
            "attempt_key": attempt_key,
            "writer_kind": writer_kind,
            "writer_model": writer_model,
            "writer_effort": writer_effort,
            "writer_seconds": writer_seconds,
            "actual_tokens": actual_tokens,
            "writer_state": writer_state,
            "writer_completed_at": writer_completed_at,
            "generation_path": generation_path,
            "generation_sha256": generation_sha256,
            "coverage_status": coverage_status,
        }
        with self.store.write("prog") as tx:
            run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            if run is None:
                raise BoomError(f"unknown run {run_id!r}")
            refusal = self._check_owner_fence(run, witness)
            if refusal is not None:
                return refusal
            if expect_version is not None and run["version"] != expect_version:
                raise BoomConflictError(
                    f"run {run_id!r} is at version {run['version']}, expected {expect_version}"
                )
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
                "UPDATE prog_boom_runs SET "
                + ", ".join(f"{name}=?" for name in updates)
                + " WHERE run_id=? AND owner_pid=? AND owner_start=? AND owner_boot_id=?"
                " AND state NOT IN ('ready','failed','cancelled')"
                " AND publication_state != 'published' AND version=?",
                (*updates.values(), run_id, pid, start_str, boot_str, run["version"]),
            )
            if cursor.rowcount != 1:
                fresh = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
                if fresh is None:
                    raise BoomError(f"unknown run {run_id!r}")
                fresh_refusal = self._check_owner_fence(fresh, witness)
                if fresh_refusal is not None:
                    return fresh_refusal
                raise BoomConflictError(f"run {run_id!r} changed while recording its stage")
            updated = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            return {"status": "ok", "applied": True, "reason": "updated", "run": self._run_dict(updated)}

    # @beacon[
    #   id=prog-boom@Boom.finish_no_generation,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Preserve fenced no-generation completion and historical provenance with strictly post-COMMIT wake; this owner performs no cut-stage planning.,
    # ]
    def finish_no_generation(
        self,
        run_id: str,
        *,
        owner_witness: Mapping[str, Any],
        reason: str | None = None,
        checked_at: float | None = None,
        detail_patch: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Owner-fenced no-generation completion; rings ``boom.wake`` strictly post-COMMIT."""
        witness = _validate_owner_witness(owner_witness)
        pid, start_str, boot_str = witness
        ts = float(self.clock() if now is None else now)
        committed = False
        with self.store.write("prog") as tx:
            run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            if run is None:
                raise BoomError(f"unknown run {run_id!r}")
            refusal = self._check_owner_fence(run, witness)
            if refusal is not None:
                return refusal
            detail_now = _json_load(run["detail_json"], {}) or {}
            if not isinstance(detail_now, dict):
                detail_now = {}
            if detail_patch:
                detail_now.update(dict(detail_patch))
            if reason is not None:
                detail_now["reason"] = reason
            updates = {
                "state": "ready",
                "no_generation": 1,
                "writer_state": "skipped",
                "publication_state": "not_needed",
                "finished_at": ts,
                "updated_at": ts,
                "version": run["version"] + 1,
                "detail_json": _dump(detail_now),
            }
            cursor = tx.execute(
                "UPDATE prog_boom_runs SET "
                + ", ".join(f"{name}=?" for name in updates)
                + " WHERE run_id=? AND owner_pid=? AND owner_start=? AND owner_boot_id=?"
                " AND state NOT IN ('ready','failed','cancelled')"
                " AND publication_state != 'published' AND version=?",
                (*updates.values(), run_id, pid, start_str, boot_str, run["version"]),
            )
            if cursor.rowcount != 1:
                fresh = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
                if fresh is None:
                    raise BoomError(f"unknown run {run_id!r}")
                fresh_refusal = self._check_owner_fence(fresh, witness)
                if fresh_refusal is not None:
                    return fresh_refusal
                raise BoomConflictError(f"run {run_id!r} changed while finishing")
            account = self._fetch(
                tx,
                "SELECT * FROM prog_boom_accounts WHERE program_uuid=? AND account_key=?",
                (run["program_uuid"], run["account_key"]),
            )
            if self._account_should_accept(account, run):
                acct_updates: dict[str, Any] = {
                    "last_attempt_run_id": run["run_id"],
                    "last_attempt_started_at": run["started_at"],
                    "last_attempt_state": "ready",
                    "last_attempt_at": ts,
                    "version": account["version"] + 1,
                }
                if checked_at is not None:
                    account_detail = _json_load(account["detail_json"], {}) or {}
                    if not isinstance(account_detail, dict):
                        account_detail = {}
                    account_detail["checked_at"] = float(checked_at)
                    account_detail["checked_run_id"] = run_id
                    acct_updates["detail_json"] = _dump(account_detail)
                self._update_one(
                    tx,
                    "prog_boom_accounts",
                    ("program_uuid", "account_key"),
                    (run["program_uuid"], run["account_key"]),
                    acct_updates,
                )
            updated = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            result = {"status": "ok", "applied": True, "run": self._run_dict(updated)}
            committed = True
        if committed:
            self._touch_boom_wake()
        return result

    # @beacon[
    #   id=prog-boom@Boom.publish_account,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Owner-fenced publication commit in ONE BEGIN IMMEDIATE transaction (converging cleanly on recover_publish repeat): refuses owner_lost or already_terminal, supersedes older runs without mutating the account, otherwise moves run and account atomically to state='ready'/publication_state='published' and touches 0-byte boom.wake strictly post-COMMIT.,
    # ]
    def publish_account(
        self,
        run_id: str,
        *,
        owner_witness: Mapping[str, Any],
        body_path: str,
        body_sha256: str,
        published_model: str | None = None,
        published_effort: str | None = None,
        published_policy: str | None = None,
        published_seconds: float | None = None,
        coverage_status: str = "unknown",
        is_partial: bool = False,
        coverage_detail: Mapping[str, Any] | None = None,
        record_id: str | None = None,
        account_detail_patch: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Owner-fenced publication commit; converges on ``recover_publish`` and rings ``boom.wake`` post-COMMIT."""
        witness = _validate_owner_witness(owner_witness)
        ts = float(self.clock() if now is None else now)
        committed = False
        result: dict[str, Any]
        with self.store.write("prog") as tx:
            run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            if run is None:
                raise BoomError(f"unknown run {run_id!r}")
            refusal = self._check_owner_fence(run, witness)
            if refusal is not None:
                return refusal
            account = self._fetch(
                tx,
                "SELECT * FROM prog_boom_accounts WHERE program_uuid=? AND account_key=?",
                (run["program_uuid"], run["account_key"]),
            )
            if account is None:
                raise BoomError(f"unknown account for run {run_id!r}")
            published_at = account["published_started_at"]
            published_id = account["published_run_id"]
            if (
                published_at is not None
                and published_id is not None
                and published_id != run_id
                and (float(published_at), str(published_id)) >= (float(run["started_at"]), run_id)
            ):
                updates = {
                    "publication_state": "superseded",
                    "state": "ready",
                    "failed_stage": None,
                    "error_code": None,
                    "error_detail": None,
                    "finished_at": ts,
                    "updated_at": ts,
                    "version": run["version"] + 1,
                }
                self._update_one(tx, "prog_boom_runs", "run_id", run_id, updates)
                updated = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
                result = {
                    "status": "ok",
                    "published": False,
                    "publication_state": "superseded",
                    "run": self._run_dict(updated),
                }
                committed = True
            else:
                run_updates: dict[str, Any] = {
                    "publication_state": "published",
                    "state": "ready",
                    "published_at": ts,
                    "failed_stage": None,
                    "error_code": None,
                    "error_detail": None,
                    "finished_at": ts,
                    "updated_at": ts,
                    "version": run["version"] + 1,
                }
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
                    "published_model": published_model,
                    "published_effort": published_effort,
                    "published_policy": published_policy,
                    "published_seconds": published_seconds,
                    "coverage_status": coverage_status,
                    "is_partial": 1 if is_partial else 0,
                    "coverage_detail_json": _dump(dict(coverage_detail)) if coverage_detail is not None else None,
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
                self._update_one(
                    tx,
                    "prog_boom_accounts",
                    ("program_uuid", "account_key"),
                    (run["program_uuid"], run["account_key"]),
                    account_updates,
                )
                updated_run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
                updated_account = self._fetch(
                    tx,
                    "SELECT * FROM prog_boom_accounts WHERE program_uuid=? AND account_key=?",
                    (run["program_uuid"], run["account_key"]),
                )
                result = {
                    "status": "ok",
                    "published": True,
                    "publication_state": "published",
                    "run": self._run_dict(updated_run),
                    "account": dict(updated_account or {}),
                }
                committed = True
        if committed:
            self._touch_boom_wake()
        return result

    def cancel_run(self, run_id: str, *, reason: str | None = None, now: float | None = None) -> dict[str, Any]:
        """Unfenced cancellation into ``state='cancelled'``; rings ``boom.wake`` strictly post-COMMIT."""
        ts = float(self.clock() if now is None else now)
        committed = False
        with self.store.write("prog") as tx:
            run = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            if run is None:
                raise BoomError(f"unknown run {run_id!r}")
            if run["state"] in TERMINAL_STATES or run["publication_state"] == "published":
                return {
                    "status": "already_terminal",
                    "applied": False,
                    "reason": "already_terminal",
                    "run": self._run_dict(run),
                }
            updates: dict[str, Any] = {
                "state": "cancelled",
                "finished_at": ts,
                "updated_at": ts,
                "version": run["version"] + 1,
            }
            if reason is not None:
                detail_now = _json_load(run["detail_json"], {}) or {}
                if not isinstance(detail_now, dict):
                    detail_now = {}
                detail_now["cancel_reason"] = reason
                updates["detail_json"] = _dump(detail_now)
            cursor = tx.execute(
                "UPDATE prog_boom_runs SET "
                + ", ".join(f"{name}=?" for name in updates)
                + " WHERE run_id=? AND state NOT IN ('ready','failed','cancelled')"
                " AND publication_state != 'published' AND version=?",
                (*updates.values(), run_id, run["version"]),
            )
            if cursor.rowcount != 1:
                fresh = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
                if fresh is None:
                    raise BoomError(f"unknown run {run_id!r}")
                if fresh["state"] in TERMINAL_STATES or fresh["publication_state"] == "published":
                    return {
                        "status": "already_terminal",
                        "applied": False,
                        "reason": "already_terminal",
                        "run": self._run_dict(fresh),
                    }
                raise BoomConflictError(f"run {run_id!r} changed while cancelling")
            account = self._fetch(
                tx,
                "SELECT * FROM prog_boom_accounts WHERE program_uuid=? AND account_key=?",
                (run["program_uuid"], run["account_key"]),
            )
            if self._account_should_accept(account, run):
                self._update_one(
                    tx,
                    "prog_boom_accounts",
                    ("program_uuid", "account_key"),
                    (run["program_uuid"], run["account_key"]),
                    {
                        "last_attempt_run_id": run["run_id"],
                        "last_attempt_started_at": run["started_at"],
                        "last_attempt_state": "cancelled",
                        "last_attempt_at": ts,
                        "version": account["version"] + 1,
                    },
                )
            updated = self._fetch(tx, "SELECT * FROM prog_boom_runs WHERE run_id = ?", (run_id,))
            result = {"status": "ok", "applied": True, "reason": "cancelled", "run": self._run_dict(updated)}
            committed = True
        if committed:
            self._touch_boom_wake()
        return result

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
            (puuid, account_key),
        )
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
                (ts, puuid, account_key, ts, TOUCH_DEBOUNCE_SECONDS),
            )
            if cursor.rowcount != 1:
                return False
            tx.execute(
                "UPDATE prog_boom_programs SET last_used_at=MAX(COALESCE(last_used_at, 0), ?), updated_at=? "
                "WHERE program_uuid=?",
                (ts, ts, puuid),
            )
            return True

    def register_waiter(
        self,
        run_id: str,
        pid: int,
        start_token: str,
        boot_id: str,
        *,
        now: float | None = None,
    ) -> bool:
        """Record (idempotently) one live waiter witness for a run."""
        ts = float(self.clock() if now is None else now)
        with self.store.write("prog") as tx:
            tx.execute(
                "INSERT OR REPLACE INTO prog_boom_waiters(run_id, pid, start_token, boot_id, registered_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (run_id, int(pid), str(start_token), str(boot_id), ts),
            )
        return True

    def unregister_waiter(self, run_id: str, pid: int, start_token: str, boot_id: str) -> bool:
        """Remove one waiter witness; returns whether a row was removed."""
        with self.store.write("prog") as tx:
            cursor = tx.execute(
                "DELETE FROM prog_boom_waiters WHERE run_id=? AND pid=? AND start_token=? AND boot_id=?",
                (run_id, int(pid), str(start_token), str(boot_id)),
            )
            return cursor.rowcount > 0

    # ------------------------------------------------------------------ service step & retention

    # @beacon[
    #   id=prog-boom@Boom.drop_expired_details,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Detail retention step (config/boom.json boom_detail_retention_s, zero code default): clears detail_json='{}' and coverage_detail_json=NULL and writes detail_dropped_at on terminal runs strictly older than the horizon while preserving each account's newest published run and newest run via indexed reads (preserving attempt_key and typed metadata).,
    # ]
    def drop_expired_details(
        self,
        *,
        now: float | None = None,
        config_path: Path | str | None = None,
    ) -> dict[str, Any]:
        """Clear ``detail_json``/``coverage_detail_json`` on expired terminal runs, keeping newest published & newest."""
        cfg = load_boom_config(config_path)
        retention_s = float(cfg["boom_detail_retention_s"])
        ts = float(self.clock() if now is None else now)
        cutoff = ts - retention_s
        candidates = [
            dict(row)
            for row in self.store.read(
                "SELECT run_id, program_uuid, account_key, version, finished_at "
                "FROM prog_boom_runs "
                "WHERE state IN ('ready', 'failed', 'cancelled') "
                "  AND detail_dropped_at IS NULL "
                "  AND finished_at IS NOT NULL "
                "  AND finished_at < ? "
                "ORDER BY finished_at ASC, run_id ASC",
                (cutoff,),
            )
        ]
        if not candidates:
            return {"examined": 0, "dropped": 0, "kept_protected": 0, "retention_s": retention_s}
        dropped = 0
        kept_protected = 0
        with self.store.write("prog") as tx:
            protected_by_account: dict[tuple[str, str], set[str]] = {}
            for row in candidates:
                key = (row["program_uuid"], row["account_key"])
                if key not in protected_by_account:
                    keep: set[str] = set()
                    pub = tx.execute(
                        "SELECT run_id FROM prog_boom_runs "
                        "WHERE program_uuid = ? AND account_key = ? AND publication_state = 'published' "
                        "ORDER BY published_at DESC, run_id DESC LIMIT 1",
                        key,
                    ).fetchone()
                    if pub is not None:
                        keep.add(str(pub["run_id"]))
                    newest = tx.execute(
                        "SELECT run_id FROM prog_boom_runs "
                        "WHERE program_uuid = ? AND account_key = ? "
                        "ORDER BY started_at DESC, run_id DESC LIMIT 1",
                        key,
                    ).fetchone()
                    if newest is not None:
                        keep.add(str(newest["run_id"]))
                    protected_by_account[key] = keep
                if row["run_id"] in protected_by_account[key]:
                    kept_protected += 1
                    continue
                cur = tx.execute(
                    "UPDATE prog_boom_runs "
                    "SET detail_json = '{}', coverage_detail_json = NULL, "
                    "    detail_dropped_at = ?, updated_at = ?, version = version + 1 "
                    "WHERE run_id = ? AND state IN ('ready', 'failed', 'cancelled') "
                    "  AND detail_dropped_at IS NULL AND version = ?",
                    (ts, ts, row["run_id"], row["version"]),
                )
                if cur.rowcount == 1:
                    dropped += 1
        return {
            "examined": len(candidates),
            "dropped": dropped,
            "kept_protected": kept_protected,
            "retention_s": retention_s,
        }

    # @beacon[
    #   id=prog-boom@Boom.drive_step,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Own one standing and one question child lane with actual waits, one spawn per run/form, repeated I-9 reconciliation, publication-only recovery, bounded minute maintenance and a finite drained exit; no process fact is inferred from map removal.,
    # ]
    def drive_step(
        self,
        *,
        now: float | None = None,
        config_path: Path | str | None = None,
        worker_runner: Callable[[list[str]], Any] | None = None,
        process_reader: Callable[..., str] | None = None,
        run_retention: bool = True,
        root: Path | None = None,
        scratch: Path | None = None,
    ) -> dict[str, Any]:
        """Run the existing oneshot with two owned lanes and no lock across a child or event wait."""
        reader = process_reader or self._process_reader or read_process
        runner = worker_runner or self._worker_runner
        did: list[str] = []
        errors: list[str] = []
        failed_dead_owners: list[str] = []
        held_owners: list[dict[str, str]] = []
        workers: list[dict[str, Any]] = []
        detail_res: dict[str, Any] | None = None
        prune_summary: dict[str, Any] | None = None
        sweep_res: dict[str, Any] | None = None
        reclaim_res: dict[str, Any] | None = None

        def timestamp():
            return float(self.clock() if now is None else now)

        def reconcile():
            nonlocal held_owners
            held_owners = []
            for row in self.store.read(
                "SELECT * FROM prog_boom_runs WHERE state NOT IN ('queued', 'ready', 'failed', 'cancelled') "
                "ORDER BY updated_at ASC, started_at ASC",
            ):
                run = dict(row)
                status = reader(run["owner_pid"], run["owner_start"], run["owner_boot_id"])
                if status != "gone":
                    held_owners.append({"run_id": run["run_id"], "process": str(status)})
                    continue
                ts = timestamp()
                transitioned = False
                with self.store.write("prog") as tx:
                    cursor = tx.execute(
                        "UPDATE prog_boom_runs SET state='failed', failed_stage='owner', error_code='owner_died', "
                        "error_detail='Boom owner process exited before completion.', "
                        "finished_at=?, updated_at=?, version=version+1 WHERE run_id=? AND state=? AND version=?",
                        (ts, ts, run["run_id"], run["state"], run["version"]),
                    )
                    if cursor.rowcount == 1:
                        self._fence_account_failure(
                            tx, run, failed_stage="owner", error_code="owner_died",
                            error_detail="Boom owner process exited before completion.",
                            retry_at=None, ts=ts, last_state="failed",
                        )
                        transitioned = True
                if transitioned:
                    failed_dead_owners.append(run["run_id"])
                    did.append(f"{run['run_id']}: owner_died")
                    self._touch_boom_wake()

        def maintenance():
            nonlocal detail_res, prune_summary, sweep_res, reclaim_res
            if not run_retention:
                return
            ts = timestamp()
            detail_res = self.drop_expired_details(now=ts, config_path=config_path)
            if detail_res["dropped"]:
                did.append(f"detail_retention: dropped {detail_res['dropped']}")
            prune_res = self.prune_runs_step(now=ts, process_reader=reader)
            prune_summary = {
                "examined": prune_res.examined,
                "deleted": prune_res.deleted,
                "exhausted": prune_res.exhausted,
            }
            if prune_res.deleted:
                did.append(f"prune_runs: deleted {prune_res.deleted}")
            sweep_res = self.sweep_idle_blobs(now=ts, process_reader=reader)
            if sweep_res.get("did"):
                did.extend(sweep_res["did"])
            reclaim_res = self.reclaim_step(root=root, scratch=scratch, now=ts, process_reader=reader)
            if reclaim_res.get("reclaimed"):
                did.append(f"reclaim: reclaimed {reclaim_res['reclaimed']}")
            if reclaim_res.get("errors"):
                errors.extend(reclaim_res["errors"])

        attempted: set[tuple[str, str]] = set()

        def eligible():
            return [
                dict(row) for row in self.store.read(
                    "SELECT r.run_id, r.is_standing, r.started_at, "
                    "CASE WHEN r.state='queued' THEN 'execute' ELSE 'recover_publish' END AS form "
                    "FROM prog_boom_runs r WHERE "
                    "(r.state='queued' AND r.owner_pid IS NULL AND r.owner_start IS NULL AND r.owner_boot_id IS NULL) "
                    "OR (r.state='failed' AND r.writer_state='completed' AND r.publication_state='pending' "
                    "AND r.generation_sha256 IS NOT NULL AND NOT EXISTS ("
                    "SELECT 1 FROM prog_boom_runs a WHERE a.program_uuid=r.program_uuid AND a.account_key=r.account_key "
                    "AND a.config_model=r.config_model AND a.config_effort=r.config_effort "
                    "AND a.config_policy=r.config_policy AND a.state NOT IN ('ready','failed','cancelled'))) "
                    "ORDER BY r.started_at ASC, r.run_id ASC",
                )
                if (str(row["run_id"]), str(row["form"])) not in attempted
            ]

        def wait_child(child):
            wait = getattr(child, "wait", None)
            if callable(wait):
                return int(wait())
            if isinstance(child, int):
                return child
            if getattr(child, "returncode", None) is not None:
                return int(child.returncode)
            raise BoomError("The Boom worker starter returned no process or completed return code")

        async def drive():
            loop = asyncio.get_running_loop()
            wake = asyncio.Event()
            children: dict[bool, dict[str, Any]] = {}
            next_maintenance = loop.time()
            with _watch_boom_wake(self.store) as (fd, drain):
                if fd is not None:
                    loop.add_reader(fd, wake.set)
                try:
                    while True:
                        drain()
                        wake.clear()
                        # A wait result is consumed before releasing its actual owned lane.
                        for lane, owned in list(children.items()):
                            if not owned["wait"].done():
                                continue
                            row = owned["row"]
                            try:
                                row["returncode"] = await owned["wait"]
                            except Exception as error:
                                row["error"] = f"{type(error).__name__}: {error}"
                                errors.append(f"{row['run_id']}: worker wait failed: {row['error']}")
                            else:
                                rc = row["returncode"]
                                if rc:
                                    errors.append(f"{row['run_id']}: worker ({row['form']}) exited {rc}")
                                else:
                                    did.append(f"{row['run_id']}: worker ({row['form']}) exit 0")
                            del children[lane]
                        reconcile()
                        if loop.time() >= next_maintenance:
                            maintenance()
                            next_maintenance = loop.time() + MAINTENANCE_SECONDS
                        for work in eligible():
                            lane = bool(work["is_standing"])
                            rid, form = str(work["run_id"]), str(work["form"])
                            if lane in children or any(o["row"]["run_id"] == rid for o in children.values()):
                                continue
                            cmd = ["bash", str(OC_SH), "view_run", "--run", rid]
                            row = {"run_id": rid, "form": form, "cmd": cmd, "returncode": None}
                            attempted.add((rid, form))
                            workers.append(row)
                            try:
                                child = runner(cmd) if runner is not None else subprocess.Popen(
                                    cmd, stdin=subprocess.DEVNULL,
                                )
                            except OSError as error:
                                row["error"] = f"{type(error).__name__}: {error}"
                                errors.append(f"{rid}: worker spawn failed: {row['error']}")
                                continue
                            children[lane] = {
                                "process": child, "row": row,
                                "wait": asyncio.create_task(asyncio.to_thread(wait_child, child)),
                            }
                        if not children:
                            # The doorbell stays armed through final reconciliation, maintenance and read.
                            reconcile()
                            maintenance()
                            if eligible():
                                continue
                            break
                        wake_wait = asyncio.create_task(wake.wait())
                        try:
                            await asyncio.wait(
                                [wake_wait, *(o["wait"] for o in children.values())],
                                timeout=max(0.0, next_maintenance - loop.time()),
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                        finally:
                            wake_wait.cancel()
                            await asyncio.gather(wake_wait, return_exceptions=True)
                finally:
                    if fd is not None:
                        loop.remove_reader(fd)
                    # An observation or maintenance error never abandons an actual owned child.
                    if children:
                        await asyncio.gather(*(o["wait"] for o in children.values()), return_exceptions=True)

        asyncio.run(drive())
        return {
            "ok": not errors,
            "did": did,
            "errors": errors,
            "failed_dead_owners": failed_dead_owners,
            "held_owners": held_owners,
            "workers": workers,
            "detail_retention": detail_res,
            "prune": prune_summary,
            "sweep": sweep_res,
            "reclaim": reclaim_res,
        }

    # @beacon[
    #   id=prog-boom@Boom.prune_runs_step,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=One bounded retention step (at most 50 rows) over terminal runs older than 30 days unreferenced by any account and free of live/unknown waiters: checks waiter witnesses strictly via I-9 read_process (deleting a waiter only on gone, holding on alive and not known), enqueues scratch dirs into prog_boom_reclaim, with zero detached spawn.,
    # ]
    def prune_runs_step(
        self,
        now: float,
        after: tuple[float, str] | None = None,
        *,
        process_reader: Callable[..., str] | None = None,
    ) -> RetentionStep:
        """Delete one batch of old terminal runs (FK- and I-9 waiter-safe), enqueueing scratch directories."""
        cutoff = float(now) - RUN_RETENTION_SECONDS
        reader = process_reader or self._process_reader or read_process
        sql = (
            "SELECT * FROM prog_boom_runs r WHERE r.state IN ('ready','failed','cancelled') "
            "AND COALESCE(r.finished_at, r.updated_at) <= ? "
            "AND NOT EXISTS (SELECT 1 FROM prog_boom_accounts a WHERE a.published_run_id = r.run_id "
            "OR a.last_attempt_run_id = r.run_id) "
        )
        args: list[Any] = [cutoff]
        if after is not None:
            sql += (
                "AND (COALESCE(r.finished_at, r.updated_at) > ? "
                "OR (COALESCE(r.finished_at, r.updated_at) = ? AND r.run_id > ?)) "
            )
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
                hold = False
                for waiter in tx.execute(
                    "SELECT * FROM prog_boom_waiters WHERE run_id = ?", (run["run_id"],)
                ).fetchall():
                    waiter_row = dict(waiter)
                    status = reader(waiter_row["pid"], waiter_row["start_token"], waiter_row["boot_id"])
                    if status == "gone":
                        tx.execute(
                            "DELETE FROM prog_boom_waiters WHERE run_id=? AND pid=? AND start_token=? AND boot_id=?",
                            (
                                waiter_row["run_id"],
                                waiter_row["pid"],
                                waiter_row["start_token"],
                                waiter_row["boot_id"],
                            ),
                        )
                    else:
                        hold = True
                if hold:
                    continue
                detail = _json_load(run["detail_json"], {}) or {}
                scratch = detail.get("scratch_dir") if isinstance(detail, dict) else None
                if isinstance(scratch, str) and scratch.strip():
                    tx.execute(
                        "INSERT OR IGNORE INTO prog_boom_reclaim(path, kind, program, account_key, record_id, "
                        "queued_at) VALUES (?, 'scratch', ?, ?, ?, ?)",
                        (scratch, run["program_uuid"], run["account_key"], run["record_id"], float(now)),
                    )
                tx.execute("DELETE FROM prog_boom_runs WHERE run_id = ?", (run["run_id"],))
                deleted += 1
        return RetentionStep(
            examined=len(candidates),
            deleted=deleted,
            cursor=last_cursor,
            exhausted=len(candidates) < PRUNE_BATCH_LIMIT,
        )

    # @beacon[
    #   id=prog-boom@Boom.sweep_idle_blobs,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Confined idle cleanup from actual use, publication and attempt stamps; I-9 waiters hold on alive or not known, permanent questions are excluded and retired artifacts use the existing reclaim queue.,
    # ]
    def sweep_idle_blobs(
        self,
        now: float | None = None,
        *,
        process_reader: Callable[..., str] | None = None,
    ) -> dict[str, Any]:
        """Enqueue idle account bodies and retired disposable artifacts from Boom's own stamps."""
        ts = float(self.clock() if now is None else now)
        cutoff = ts - IDLE_SWEEP_SECONDS
        root = self._resolved_root()
        reader = process_reader or self._process_reader or read_process
        did: list[str] = []
        with self.store.write("prog") as tx:
            accounts = [
                dict(row)
                for row in tx.execute(
                    "SELECT * FROM prog_boom_accounts a WHERE a.is_standing = 0 "
                    "AND COALESCE(a.last_used_at, a.published_at, a.last_attempt_at, 0) <= ? "
                    "AND NOT EXISTS (SELECT 1 FROM prog_boom_runs r WHERE r.program_uuid = a.program_uuid "
                    "AND r.account_key = a.account_key AND r.state NOT IN ('ready','failed','cancelled')) "
                    "LIMIT ?",
                    (cutoff, PRUNE_BATCH_LIMIT),
                ).fetchall()
            ]
            for account in accounts:
                hold = False
                waiters = tx.execute(
                    "SELECT w.* FROM prog_boom_waiters w JOIN prog_boom_runs r ON r.run_id = w.run_id "
                    "WHERE r.program_uuid = ? AND r.account_key = ?",
                    (account["program_uuid"], account["account_key"]),
                ).fetchall()
                for waiter in waiters:
                    waiter_row = dict(waiter)
                    status = reader(waiter_row["pid"], waiter_row["start_token"], waiter_row["boot_id"])
                    if status == "gone":
                        tx.execute(
                            "DELETE FROM prog_boom_waiters WHERE run_id=? AND pid=? AND start_token=? AND boot_id=?",
                            (
                                waiter_row["run_id"],
                                waiter_row["pid"],
                                waiter_row["start_token"],
                                waiter_row["boot_id"],
                            ),
                        )
                    else:
                        hold = True
                if hold:
                    continue
                path = account["body_path"] or str(
                    root / account["program_uuid"] / "accounts" / account["account_key"]
                )
                tx.execute(
                    "INSERT OR IGNORE INTO prog_boom_reclaim(path, kind, program, account_key, record_id, "
                    "queued_at) VALUES (?, 'account_idle', ?, ?, ?, ?)",
                    (
                        path,
                        account["program_uuid"],
                        account["account_key"],
                        account["record_id"] or account["published_run_id"],
                        ts,
                    ),
                )
                did.append(f"idle account {account['program_uuid']}/{account['account_key']}")
            programs = [
                dict(row)
                for row in tx.execute(
                    "SELECT * FROM prog_boom_programs p "
                    "WHERE p.last_used_at IS NOT NULL AND p.last_used_at <= ? "
                    "AND NOT EXISTS (SELECT 1 FROM prog_boom_runs r WHERE r.program_uuid = p.program_uuid "
                    "AND r.state NOT IN ('ready','failed','cancelled')) LIMIT ?",
                    (cutoff, PRUNE_BATCH_LIMIT),
                ).fetchall()
            ]
            for program in programs:
                waiters = tx.execute(
                    "SELECT w.* FROM prog_boom_waiters w JOIN prog_boom_runs r ON r.run_id=w.run_id "
                    "WHERE r.program_uuid=?", (program["program_uuid"],),
                ).fetchall()
                if any(reader(w["pid"], w["start_token"], w["boot_id"]) != "gone" for w in waiters):
                    continue
                for name in ("gathering.md", "gathering.json", "threads.json", "cuts"):
                    tx.execute(
                        "INSERT OR IGNORE INTO prog_boom_reclaim(path, kind, program, account_key, record_id, "
                        "queued_at) VALUES (?, ?, ?, NULL, NULL, ?)",
                        (str(root / program["program_uuid"] / name), "scratch" if name == "cuts" else "gathering",
                         program["program_uuid"], ts),
                    )
                did.append(f"idle gathering {program['program_uuid']}")
        return {"done": True, "did": did, "errors": []}

    # @beacon[
    #   id=prog-boom@Boom.reclaim_step,
    #   slice_labels=opc-boom,opc-engine,
    #   kind=ast,
    #   comment=Inline disk reclamation confined strictly inside the view-summaries and boom-research roots: verifies idleness and I-9 waiter status (holding alive/not known), persists fsynced permanent question records without swallowing corrupt JSON or unreadable bodies, then removes confined files and CAS-deletes idle accounts.,
    # ]
    def reclaim_step(
        self,
        *,
        limit: int = 32,
        root: Path | None = None,
        scratch: Path | None = None,
        now: float | None = None,
        process_reader: Callable[..., str] | None = None,
    ) -> dict[str, Any]:
        """Confined disk reclamation, question durability first, strictly inside the two content roots."""
        ts = float(self.clock() if now is None else now)
        reader = process_reader or self._process_reader or read_process
        conf_root = Path(root or self._resolved_root()).resolve()
        conf_scratch = Path(scratch or self._resolved_scratch()).resolve()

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

        items = [
            dict(row)
            for row in self.store.read(
                "SELECT * FROM prog_boom_reclaim ORDER BY queued_at ASC LIMIT ?", (int(limit),)
            )
        ]
        processed = reclaimed = refused = 0
        errors: list[str] = []
        for item in items:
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
                idle_ref = max(ts, float(item["queued_at"] or ts))
                if not self._account_idle_eligible(account, idle_ref, process_reader=reader):
                    self._drop_reclaim(item["path"])
                    continue
                expected_version = account["version"]
                record_id = account["record_id"] or account["published_run_id"] or item["record_id"]
                if record_id:
                    question_path = conf_root / account["program_uuid"] / "questions" / f"{record_id}.json"
                    try:
                        ready = self._question_ready(question_path)
                    except (OSError, ValueError, BoomAnswerError) as error:
                        errors.append(
                            f"question check failed for {record_id}: {type(error).__name__}: {error}"
                        )
                        continue
                    if not ready:
                        try:
                            self._write_question(question_path, account, record_id)
                        except (OSError, ValueError, UnicodeError) as error:
                            errors.append(
                                f"question write failed for {record_id}: {type(error).__name__}: {error}"
                            )
                            continue
                fresh = self._fetch_account(account["program_uuid"], account["account_key"])
                if (
                    fresh is None
                    or fresh["is_standing"] == 1
                    or fresh["version"] != expected_version
                    or not self._account_idle_eligible(fresh, idle_ref, process_reader=reader)
                ):
                    self._drop_reclaim(item["path"])
                    continue
                blocked = False
                for column in ("body_path",):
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
                        (account["program_uuid"], account["account_key"], expected_version, cutoff),
                    )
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
                        shutil.rmtree(path)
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
        return {
            "ok": not errors,
            "processed": processed,
            "reclaimed": reclaimed,
            "refused": refused,
            "errors": errors,
        }

    # ------------------------------------------------------------------ internals

    def _touch_boom_wake(self) -> None:
        """Touch 0-byte ``<store_dir>/boom.wake`` strictly post-COMMIT (IN_ATTRIB); raise on OSError."""
        if self._wake_hook is not None:
            try:
                self._wake_hook(self.store.path)
            except BoomWakeSignalError:
                raise
            except OSError as err:
                wake_label = (
                    str(Path(self.store.path).parent / "boom.wake")
                    if self.store.path is not None
                    else "boom.wake"
                )
                raise BoomWakeSignalError(f"boom_wake_signal_failed: {wake_label}: {err}") from err
            return
        if self.store.path is None:
            return
        wake_path = Path(self.store.path).parent / "boom.wake"
        try:
            wake_fd = os.open(wake_path, os.O_CREAT | os.O_WRONLY | os.O_CLOEXEC, 0o644)
            try:
                os.utime(wake_fd, None)
            finally:
                os.close(wake_fd)
        except OSError as err:
            raise BoomWakeSignalError(f"boom_wake_signal_failed: {wake_path}: {err}") from err

    def _check_owner_fence(
        self, run: Mapping[str, Any], witness: tuple[int, str, str]
    ) -> dict[str, Any] | None:
        """In-transaction owner fence check: refuse already_terminal or owner_lost with zero writes."""
        if run["state"] in TERMINAL_STATES or run["publication_state"] == "published":
            return {
                "status": "already_terminal",
                "applied": False,
                "reason": "already_terminal",
                "run": self._run_dict(run),
            }
        pid, start_str, boot_str = witness
        if (
            run["owner_pid"] != pid
            or str(run["owner_start"] or "") != start_str
            or str(run["owner_boot_id"] or "") != boot_str
        ):
            return {
                "status": "owner_lost",
                "applied": False,
                "reason": "owner_lost",
                "run": self._run_dict(run),
            }
        return None

    @staticmethod
    def _fetch(tx: Tx, sql: str, args: Sequence[Any] = ()) -> dict | None:
        row = tx.execute(sql, args).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def _update_one(
        tx: Tx,
        table: str,
        key: str | tuple[str, ...],
        key_value: Any,
        values: Mapping[str, Any],
    ) -> None:
        if isinstance(key, tuple):
            where = " AND ".join(f"{name}=?" for name in key)
            args = (tuple(key_value),) if not isinstance(key_value, tuple) else tuple(key_value)
        else:
            where = f"{key}=?"
            args = (key_value,)
        sql = f"UPDATE {table} SET " + ", ".join(f"{name}=?" for name in values) + f" WHERE {where}"
        tx.execute(sql, (*values.values(), *args))

    def _record_operation(
        self,
        tx: Tx,
        operation_id: str,
        run_id: str,
        program: str,
        req_sha: str,
        ts: float,
    ) -> None:
        tx.execute(
            "INSERT OR IGNORE INTO prog_boom_operations(operation_id, run_id, program, request_sha256, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (operation_id, run_id, program, req_sha, ts),
        )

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

    def _fence_account_failure(
        self,
        tx: Tx,
        run: Mapping[str, Any],
        *,
        failed_stage: str,
        error_code: str,
        error_detail: str,
        retry_at: float | None,
        ts: float,
        last_state: str,
    ) -> bool:
        account = self._fetch(
            tx,
            "SELECT * FROM prog_boom_accounts WHERE program_uuid=? AND account_key=?",
            (run["program_uuid"], run["account_key"]),
        )
        if not self._account_should_accept(account, run):
            return False
        self._update_one(
            tx,
            "prog_boom_accounts",
            ("program_uuid", "account_key"),
            (run["program_uuid"], run["account_key"]),
            {
                "last_attempt_run_id": run["run_id"],
                "last_attempt_started_at": run["started_at"],
                "last_attempt_state": last_state,
                "last_attempt_at": ts,
                "last_attempt_failed_stage": failed_stage,
                "last_attempt_error_code": error_code,
                "last_attempt_error": error_detail,
                "retry_eligible_at": retry_at,
                "version": account["version"] + 1,
            },
        )
        return True

    def _fetch_account(self, program_uuid: str | None, account_key: str | None) -> dict | None:
        if account_key is None:
            return None
        if program_uuid:
            rows = self.store.read(
                "SELECT * FROM prog_boom_accounts WHERE program_uuid=? AND account_key=?",
                (program_uuid, account_key),
            )
        else:
            rows = self.store.read(
                "SELECT * FROM prog_boom_accounts WHERE account_key=? AND is_standing=0", (account_key,)
            )
        return dict(rows[0]) if rows else None

    def _drop_reclaim(self, path: str) -> None:
        with self.store.write("prog") as tx:
            tx.execute("DELETE FROM prog_boom_reclaim WHERE path=?", (path,))

    def _account_idle_eligible(
        self,
        account: Mapping[str, Any],
        ts: float,
        *,
        process_reader: Callable[..., str] | None = None,
    ) -> bool:
        """Whether one non-standing account is provably idle via Boom's own stamps and I-9 waiter liveness."""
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
            (account["program_uuid"], account["account_key"]),
        ):
            return False
        waiters = self.store.read(
            "SELECT w.* FROM prog_boom_waiters w JOIN prog_boom_runs r ON r.run_id = w.run_id "
            "WHERE r.program_uuid = ? AND r.account_key = ?",
            (account["program_uuid"], account["account_key"]),
        )
        reader = process_reader or self._process_reader or read_process
        dead: list[dict] = []
        hold = False
        for waiter in waiters:
            waiter_row = dict(waiter)
            status = reader(waiter_row["pid"], waiter_row["start_token"], waiter_row["boot_id"])
            if status == "gone":
                dead.append(waiter_row)
            else:
                hold = True
        if dead:
            with self.store.write("prog") as tx:
                for waiter_row in dead:
                    tx.execute(
                        "DELETE FROM prog_boom_waiters WHERE run_id=? AND pid=? AND start_token=? AND boot_id=?",
                        (
                            waiter_row["run_id"],
                            waiter_row["pid"],
                            waiter_row["start_token"],
                            waiter_row["boot_id"],
                        ),
                    )
        return not hold

    @staticmethod
    def _question_ready(question_path: Path) -> bool:
        """Return False ONLY when the question file is absent; raise loudly on corrupt JSON or OSError."""
        try:
            raw = question_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return False
        value = json.loads(raw)
        if not isinstance(value, dict) or not isinstance(value.get("answer"), str):
            raise BoomAnswerError("blob_corrupt", f"The stored question JSON is malformed: {question_path}")
        return True

    def _write_question(self, question_path: Path, account: Mapping[str, Any], record_id: str) -> None:
        """Persist and fsync one permanent question record; never coerce an unreadable body_path to ''."""
        from oc_view_cache import question_record

        detail = _json_load(account["detail_json"], {}) or {}
        record = detail.get("thread_record") if isinstance(detail, dict) else None
        if not isinstance(record, dict) or not isinstance(record.get("answer"), str):
            answer = ""
            body_path = account["body_path"]
            if body_path:
                answer = Path(body_path).read_text(encoding="utf-8")
            record = question_record(
                record=record_id,
                program=account["program"],
                key=account["account_key"],
                question=account["hint"],
                answer=answer,
                asked_at=(detail.get("asked_at") or detail.get("askedAt")) if isinstance(detail, dict) else None,
                answered_at=account["published_at"],
                asker=detail.get("asker") if isinstance(detail, dict) else None,
                partial=bool(account["is_partial"]),
            )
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
            tmp.unlink(missing_ok=True)
            raise

    def _account_path_referenced(self, path: str, program_uuid: str, account_key: str) -> bool:
        rows = self.store.read(
            "SELECT program_uuid, account_key FROM prog_boom_accounts WHERE body_path=?",
            (path,),
        )
        return any(
            not (row["program_uuid"] == program_uuid and row["account_key"] == account_key) for row in rows
        )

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
            for source, target in (
                ("keep_under", "keepUnder"),
                ("keepUnder", "keepUnder"),
                ("human_joined", "humanJoined"),
                ("humanJoined", "humanJoined"),
                ("joined", "joined"),
            ):
                if source in detail:
                    data[target] = detail[source]
        return data
