"""The usage ledger's single declared SQLite schema (user_version 9) and shared idempotent writes.

Source stores are never opened writable. All clocks here are UTC epoch seconds;
token buckets are disjoint except native Claude output, whose thinking split is
not reported and stays NULL. Missing usage is NULL, never manufactured zero.
Schema version is stamped in PRAGMA user_version and checked once on every open.
"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import time

from usage_db_login import SCHEMA as CHATGPT_LOGIN_SCHEMA

DEFAULT_DB = Path.home() / ".local/state/opencode-companion/usage.sqlite"
SCHEMA_VERSION = 9
SCHEMA_VERSION_KEY = "usage_schema_version"


class UsageSchemaMismatchError(sqlite3.DatabaseError):
    """Raised when an existing usage.sqlite file does not match SCHEMA_VERSION."""

    code = "usage_schema_mismatch"


CALL_COLUMNS = {
    "id": "TEXT PRIMARY KEY",
    "session_id": "TEXT NOT NULL",
    "timestamp": "REAL NOT NULL",
    "step_index": "INTEGER",
    "provider": "TEXT",
    "model": "TEXT",
    "thinking_level": "TEXT",
    "input_uncached": "INTEGER",
    "cache_read": "INTEGER",
    "cache_write": "INTEGER",
    "output": "INTEGER",
    "reasoning": "INTEGER",
    "context_tokens": "INTEGER",
    "tool_count": "INTEGER",
    "tool_names": "TEXT",
    "duration_ms": "REAL",
    "streamed_duration_ms": "REAL",
    "first_output_ms": "REAL",
    "source": "TEXT",
    "response_id": "TEXT",
    "service_tier": "TEXT",
    "billing_account": "TEXT",
    "billing_epoch": "TEXT",
    "billing_evidence": "TEXT",
    "billing_provider": "TEXT",
    "billing_account_label": "TEXT",
    "billing_account_kind": (
        "TEXT CHECK(billing_account_kind IS NULL OR billing_account_kind IN "
        "('multi_login','single_account','credential_key','env_key','unattributed','legacy_raw'))"
    ),
    "finish": "TEXT",
    "error_code": "TEXT",
    "source_cost_usd": "REAL",
    "usage_known": "INTEGER",
    "peak": "INTEGER",
    "glm_credits": "REAL",
    "glm_peak_credits": "REAL",
    "glm_offpeak_credits": "REAL",
    "api_proxy_usd": "REAL",
    "source_updated_at": "REAL",
    "phase": "TEXT",
    "phase_n": "INTEGER",
    "activity": "TEXT",
    "segment_id": "TEXT",
    "model_start": "REAL",
    "model_end": "REAL",
    "file_path": "TEXT",
    "message_id": "TEXT",
    "call_kind": "TEXT",
    "is_final": "INTEGER NOT NULL DEFAULT 1 CHECK(is_final IN (0, 1))",
    "order_closed": "INTEGER NOT NULL DEFAULT 1 CHECK(order_closed IN (0, 1))",
    "final_reason": "TEXT",
}

SESSION_COLUMNS = {
    "id": "TEXT PRIMARY KEY",
    "backend": "TEXT",
    "program_root": "TEXT",
    "conductor_number": "INTEGER",
    "seat_role": "TEXT",
    "agent": "TEXT",
    "provider": "TEXT",
    "model": "TEXT",
    "thinking_level": "TEXT",
    "parent_session": "TEXT",
    "socket": "TEXT",
    "first_call": "REAL",
    "last_call": "REAL",
    "fork_parent": "TEXT",
    "fork_point": "TEXT",
    "billing_account": "TEXT",
    "billing_epoch": "TEXT",
    "attribution": "TEXT",
    "title": "TEXT",
    "metadata": "TEXT",
    "registry_row": "TEXT",
    "role_evidence": "TEXT",
    "loaded_context": "INTEGER",
    "act_kind": "TEXT",
    "phase_flag": "TEXT",
    "stamp_v": "INTEGER",
    "stamp_row": "TEXT",
    "stamp_row_by": "TEXT",
    "stamp_launcher": "TEXT",
    "stamp_program": "TEXT",
    "stamp_socket": "TEXT",
    "folded_first_call": "REAL",
    "folded_last_call": "REAL",
    "folded_call_count": "INTEGER NOT NULL DEFAULT 0",
    "call_count": "INTEGER NOT NULL DEFAULT 0",
    "native_id": "TEXT",
    "is_subagent": "INTEGER NOT NULL DEFAULT 0 CHECK(is_subagent IN (0, 1))",
    "agent_id": "TEXT",
    "seat_role_id": "TEXT",
    "seat_role_source": (
        "TEXT CHECK(seat_role_source IS NULL OR seat_role_source IN "
        "('room','stamp_row','birth_label','legacy_role','backfill_h04'))"
    ),
    "work_kind": (
        "TEXT CHECK(work_kind IS NULL OR work_kind IN "
        "('conductor','spec','implementation','audit','remediation','consolidation','authoring',"
        "'research','prose','sidecar','experiment','manager','helper','other','unknown'))"
    ),
    "attribution_kind": (
        "TEXT CHECK(attribution_kind IS NULL OR attribution_kind IN "
        "('program','lane','manager','job','session','unattributed'))"
    ),
    "attribution_source": (
        "TEXT CHECK(attribution_source IS NULL OR attribution_source IN "
        "('room','stamp_program','birth_accounting_owner','parent_inherited','registry','socket',"
        "'legacy_parsed','unattributed'))"
    ),
    "launched_by": "TEXT",
    "requested_model": "TEXT",
    "login": "TEXT",
    "started_at": "REAL",
    "close_requested_at": "REAL",
}

REFUSAL_COLUMNS = {
    "id": "TEXT PRIMARY KEY",
    "timestamp": "REAL NOT NULL",
    "provider": "TEXT",
    "account": "TEXT",
    "route": "TEXT",
    "http_status": "INTEGER",
    "provider_code": "TEXT",
    "kind": "TEXT",
    "session_id": "TEXT",
    "model": "TEXT",
    "retried": "INTEGER",
    "retry_attempts": "INTEGER",
    "retry_wait_s": "REAL",
    "seat_failed": "INTEGER",
    "source": "TEXT",
    "reason": "TEXT",
    "detail": "TEXT",
}

TURN_COLUMNS = {
    "id": "TEXT PRIMARY KEY",
    "session_id": "TEXT NOT NULL",
    "at": "REAL NOT NULL",
    "input_id": "TEXT",
    "kind": "TEXT NOT NULL",
    "kind_source": "TEXT NOT NULL",
    "sender": "TEXT",
    "sender_kind": "TEXT",
    "absorbed": "TEXT NOT NULL",
    "leg": "INTEGER",
    "leg_source": "TEXT",
    "leg_check": "TEXT",
    "stamp_row": "TEXT",
    "source": "TEXT",
    "socket": "TEXT",
    "line": "TEXT",
    "file_path": "TEXT",
    "message_id": "TEXT",
    "record_uuid": "TEXT",
    "text": "TEXT",
    "ended_at": "REAL",
    "exit_status": "TEXT",
    "exit_code": "INTEGER",
    "is_final": "INTEGER NOT NULL DEFAULT 1 CHECK(is_final IN (0, 1))",
    "order_closed": "INTEGER NOT NULL DEFAULT 1 CHECK(order_closed IN (0, 1))",
    "final_reason": "TEXT",
}

TOOL_CALL_COLUMNS = {
    "id": "TEXT PRIMARY KEY",
    "session_id": "TEXT NOT NULL",
    "call_id": "TEXT NOT NULL",
    "call_row": "TEXT",
    "tool": "TEXT NOT NULL",
    "input": "TEXT",
    "started_at": "REAL",
    "ended_at": "REAL",
    "background": "INTEGER",
    "run_id": "TEXT",
    "notice_at": "REAL",
    "class": "TEXT",
    "class_rules": "TEXT",
    "edited_paths": "TEXT",
    "exit_status": "TEXT",
    "exit_code": "INTEGER",
    "source": "TEXT",
    "waits_on_kind": "TEXT",
    "waits_on": "TEXT",
    "file_path": "TEXT",
    "message_id": "TEXT",
    "is_final": "INTEGER NOT NULL DEFAULT 1 CHECK(is_final IN (0, 1))",
    "order_closed": "INTEGER NOT NULL DEFAULT 1 CHECK(order_closed IN (0, 1))",
    "final_reason": "TEXT",
}

PROGRAM_COLUMNS = {
    "id": "TEXT PRIMARY KEY",
    "name": "TEXT",
    "attribution": "TEXT",
    "unit_kind": (
        "TEXT CHECK(unit_kind IS NULL OR unit_kind IN "
        "('program','lane','manager','job','session','unattributed'))"
    ),
    "owner_ref": "TEXT",
}

SESSION_LINE_COLUMNS = {
    "session_id": "TEXT PRIMARY KEY",
    "program_root": "TEXT",
    "line": "TEXT",
    "line_basis": "TEXT",
    "serves": "TEXT",
    "kind": "TEXT",
    "kind_basis": "TEXT",
    "component": "TEXT",
    "component_basis": "TEXT",
    "rules": "TEXT",
    "labelled_at": "REAL",
    "leg_number": "INTEGER",
}

INGEST_SESSIONS_SQL = """CREATE TABLE IF NOT EXISTS ingest_sessions (
    session_id TEXT PRIMARY KEY,
    engine TEXT NOT NULL CHECK(engine IN ('claude','opencode','antigravity')),
    discovered_at REAL NOT NULL,
    settled_at REAL,
    settlement_reason TEXT,
    transcript_path TEXT,
    engine_session_id TEXT,
    dev INTEGER,
    ino INTEGER,
    byte_offset INTEGER NOT NULL DEFAULT 0,
    last_step_index INTEGER,
    fork_checked INTEGER NOT NULL DEFAULT 0 CHECK(fork_checked IN (0, 1)),
    fork_created_at INTEGER,
    mark_message_id TEXT,
    mark_cursor_next TEXT,
    fold_anchor_id TEXT,
    parked_settled_generation INTEGER
)"""

INGEST_FILES_SQL = """CREATE TABLE IF NOT EXISTS ingest_files (
    session_id TEXT NOT NULL,
    path TEXT NOT NULL,
    is_subagent INTEGER NOT NULL DEFAULT 0 CHECK(is_subagent IN (0, 1)),
    agent_id TEXT,
    dev INTEGER,
    ino INTEGER,
    byte_offset INTEGER NOT NULL DEFAULT 0,
    last_uuid TEXT,
    updated_at REAL NOT NULL,
    PRIMARY KEY (session_id, path)
)"""

TAP_STATE_SQL = """CREATE TABLE IF NOT EXISTS tap_state (
    path TEXT PRIMARY KEY,
    offset INTEGER NOT NULL,
    inode INTEGER NOT NULL,
    since REAL,
    schema_v INTEGER NOT NULL,
    updated_at REAL NOT NULL
)"""

METER_BUILDS_SQL = """CREATE TABLE IF NOT EXISTS meter_builds (
    build_id INTEGER PRIMARY KEY,
    gaps_json TEXT NOT NULL,
    changed INTEGER NOT NULL CHECK(changed IN (0, 1)),
    finished_at REAL NOT NULL
)"""

UNIT_KINDS = ("program", "lane", "manager", "job", "session", "unattributed")

READ_COLUMNS = (
    "backend", "family", "row", "sub_row", "row_code", "sub_code", "area", "rule", "source", "confidence",
    "correction", "seat_role", "window", "first_call", "program", "program_name", "program_kind", "line",
    "line_basis", "parent_session", "parent_row_code", "fork_parent", "fork_kind", "quick", "quick_program",
    "light_worker", "blind", "measurement_helper", "title",
)
READ_TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS session_rows_read (session_id TEXT PRIMARY KEY, codebook TEXT NOT NULL, "
    "code TEXT, code_basis TEXT, "
    + ", ".join(f"t3_{c}" + (" REAL" if c == "first_call" else "") for c in READ_COLUMNS)
    + ", imported_from TEXT, imported_at REAL)"
)

SESSION_ROWS_VIEW = """
    CREATE VIEW session_rows AS
      SELECT s.id AS session_id, s.backend, s.program_root, s.seat_role,
             coalesce(s.stamp_row, r.code) AS row_code,
             CASE WHEN s.stamp_row IS NOT NULL THEN 'stamp' WHEN r.code IS NOT NULL THEN 'read' END AS row_source,
             s.stamp_row, s.stamp_row_by, s.stamp_launcher, r.code AS read_code, r.code_basis AS read_code_basis,
             r.codebook AS read_codebook, r.t3_family AS read_family, r.t3_row AS read_row, r.t3_sub_row AS read_sub_row,
             r.t3_source AS read_source, r.t3_confidence AS read_confidence
      FROM sessions s LEFT JOIN session_rows_read r ON r.session_id = s.id
      UNION ALL
      SELECT r.session_id, r.t3_backend, r.t3_program, r.t3_seat_role, r.code,
             CASE WHEN r.code IS NOT NULL THEN 'read' END, NULL, NULL, NULL, r.code, r.code_basis, r.codebook,
             r.t3_family, r.t3_row, r.t3_sub_row, r.t3_source, r.t3_confidence
      FROM session_rows_read r WHERE NOT EXISTS (SELECT 1 FROM sessions s WHERE s.id = r.session_id)
"""

DAILY_KEYS = ("day", "provider", "model", "program_root", "seat_role", "billing_account")
DAILY_SUMS = (
    "calls", "turns", "tool_calls", "tap_observations", "refusals", "call_tools",
    "input_uncached", "cache_read", "cache_write", "output", "reasoning",
    "reasoning_null", "unknown_usage", "unpriced_calls", "context_tokens", "context_count",
    "no_start", "long_calls", "model_seconds", "unmatched_tap_count",
)
DAILY_COSTS = ("source_cost_usd", "api_proxy_usd", "glm_credits", "glm_peak_credits", "glm_offpeak_credits")
DAILY_CLOCKS = ("first_call", "last_call", "first_allowance", "last_allowance", "first_at", "last_at")
DAILY_COLUMNS = {
    "day": "REAL NOT NULL",
    **{key: "TEXT NOT NULL DEFAULT ''" for key in DAILY_KEYS[1:]},
    **{key: "REAL NOT NULL DEFAULT 0" for key in DAILY_SUMS},
    **{key: "REAL" for key in DAILY_COSTS + DAILY_CLOCKS},
    "narrow_calls": "TEXT NOT NULL DEFAULT '[]'",
    "refusal_counts": "TEXT NOT NULL DEFAULT '{}'",
}

LIVE_TOTAL_METRICS = """
    1 AS call_count,
    c.reasoning IS NULL AS reasoning_null,
    coalesce(c.usage_known,1)=0 AS unknown_usage,
    c.api_proxy_usd IS NULL AND c.glm_credits IS NULL AS unpriced_calls,
    c.context_tokens IS NOT NULL AS context_count,
    c.model_start IS NULL AS no_start,
    coalesce(c.model_end-c.model_start>900,0) AS long_calls,
    CASE WHEN c.model_end>=c.model_start THEN c.model_end-c.model_start END AS model_seconds,
    c.timestamp AS first_call, c.timestamp AS last_call,
    coalesce(c.model_start,c.timestamp) AS first_at,
    coalesce(c.model_end,c.timestamp) AS last_at,
    0 AS folded, NULL AS folded_program_root, NULL AS folded_seat_role
"""
LIVE_TOTALS_SQL = f"SELECT c.*, {LIVE_TOTAL_METRICS} FROM calls c"

V7_INDEXES = (
    "CREATE INDEX IF NOT EXISTS calls_timestamp ON calls(timestamp)",
    "CREATE INDEX IF NOT EXISTS calls_session_time ON calls(session_id, timestamp)",
    "CREATE INDEX IF NOT EXISTS calls_session_final ON calls(session_id, is_final, order_closed, timestamp)",
    "CREATE INDEX IF NOT EXISTS calls_response ON calls(response_id)",
    "CREATE INDEX IF NOT EXISTS idx_calls_billing ON calls(billing_provider, billing_account_label, timestamp)",
    "CREATE INDEX IF NOT EXISTS turns_session_time ON turns(session_id, at)",
    "CREATE INDEX IF NOT EXISTS tool_calls_session_time ON tool_calls(session_id, started_at)",
    "CREATE INDEX IF NOT EXISTS session_lines_program ON session_lines(program_root, line)",
    "CREATE INDEX IF NOT EXISTS tap_session_time ON tap_observations(session_id, timestamp)",
    "CREATE INDEX IF NOT EXISTS idx_tap_observations_match_kind ON tap_observations(match_kind, timestamp)",
    "CREATE INDEX IF NOT EXISTS sessions_program ON sessions(program_root, seat_role)",
    "CREATE INDEX IF NOT EXISTS idx_sessions_native ON sessions(backend, native_id, is_subagent)",
    "CREATE INDEX IF NOT EXISTS idx_sessions_seat_role_id ON sessions(seat_role_id)",
    "CREATE INDEX IF NOT EXISTS idx_sessions_attribution ON sessions(attribution_kind, program_root)",
    "CREATE INDEX IF NOT EXISTS idx_programs_unit_kind ON programs(unit_kind, owner_ref)",
    "CREATE INDEX IF NOT EXISTS quota_window_time ON quota_readings(provider, account, window, observed_at)",
    "CREATE INDEX IF NOT EXISTS idx_quota_readings_meter ON quota_readings(provider, account, meter_kind, rollup_kind, observed_at)",
    "CREATE INDEX IF NOT EXISTS quota_samples__sampled_at ON quota_samples(sampled_at)",
    "CREATE INDEX IF NOT EXISTS refusals_timestamp ON refusals(timestamp)",
    "CREATE INDEX IF NOT EXISTS refusals_session_time ON refusals(session_id, timestamp)",
    "CREATE INDEX IF NOT EXISTS refusals_pool_time ON refusals(provider, account, timestamp)",
    "CREATE INDEX IF NOT EXISTS daily_provider_day ON daily(provider, day)",
    "CREATE INDEX IF NOT EXISTS idx_ingest_sessions_open ON ingest_sessions(engine, settled_at) WHERE settled_at IS NULL",
    "CREATE INDEX IF NOT EXISTS idx_ingest_files_session ON ingest_files(session_id)",
    "CREATE INDEX IF NOT EXISTS meter_builds_changed ON meter_builds(build_id) WHERE changed=1",
)

_DAILY_SELECT_MAP = {
    **{key: f"d.{key}" for key in CALL_COLUMNS if key in DAILY_COLUMNS},
    "id": "'daily:'||json_array(" + ",".join(f"d.{key}" for key in DAILY_KEYS) + ")",
    "session_id": "'daily:'||json_array(d.program_root,d.seat_role)",
    "timestamp": "d.day",
    "tool_count": "d.call_tools",
    "source": "'daily'",
    "model_start": "d.day",
    "model_end": "d.last_at",
    "usage_known": "d.unknown_usage=0",
    "is_final": "1",
    "order_closed": "1",
}


def _create_table_sql(name: str, columns: dict[str, str]) -> str:
    return f"CREATE TABLE IF NOT EXISTS {name} (" + ", ".join(f"{k} {v}" for k, v in columns.items()) + ")"


def _totals_views(db: sqlite3.Connection) -> None:
    """Publish usage_totals and usage_ledger_calls over the declared schema (final rows only)."""
    selected = ",".join(f"{_DAILY_SELECT_MAP.get(key, 'NULL')} AS {key}" for key in CALL_COLUMNS)
    selected += (
        ",d.calls AS call_count,d.reasoning_null,d.unknown_usage,d.unpriced_calls,"
        "d.context_count,d.no_start,d.long_calls,d.model_seconds,d.first_call,d.last_call,"
        "d.first_at,d.last_at,1 AS folded,d.program_root AS folded_program_root,d.seat_role AS folded_seat_role"
    )
    db.execute("DROP VIEW IF EXISTS usage_totals")
    db.execute(
        f"CREATE VIEW usage_totals AS "
        f"{LIVE_TOTALS_SQL} WHERE c.is_final=1 "
        f"UNION ALL SELECT {selected} FROM daily d WHERE d.calls>0"
    )
    db.execute("DROP VIEW IF EXISTS usage_ledger_calls")
    db.execute(
        """CREATE VIEW usage_ledger_calls AS
           SELECT c.provider,c.model,c.timestamp,c.api_proxy_usd,c.usage_known,
                  coalesce(c.input_uncached,0)+coalesce(c.cache_read,0)+coalesce(c.cache_write,0)
                  +coalesce(c.output,0)+coalesce(c.reasoning,0) AS tokens
           FROM calls c WHERE c.is_final=1
           UNION ALL
           SELECT d.provider,d.model,json_extract(j.value,'$[0]'),json_extract(j.value,'$[1]'),
                  json_extract(j.value,'$[2]'),json_extract(j.value,'$[3]')
           FROM daily d,json_each(d.narrow_calls) j"""
    )


def _shared_views(db: sqlite3.Connection) -> None:
    """Publish the shared projection views over the declared tables."""
    db.execute("DROP VIEW IF EXISTS call_details")
    db.execute(
        """CREATE VIEW call_details AS
           SELECT c.*, s.program_root, p.name AS program_name,
                  s.seat_role, s.agent, s.conductor_number, s.socket,
                  s.parent_session, s.fork_parent, s.fork_point, s.attribution,
                  s.role_evidence, s.first_call AS session_first_call,
                  s.last_call AS session_last_call, s.title AS session_title
           FROM calls c LEFT JOIN sessions s ON s.id=c.session_id
           LEFT JOIN programs p ON p.id=s.program_root"""
    )
    db.execute("DROP VIEW IF EXISTS session_rows")
    db.execute(SESSION_ROWS_VIEW)
    db.execute("DROP VIEW IF EXISTS refusal_details")
    db.execute(
        """CREATE VIEW refusal_details AS
           SELECT r.*, s.program_root, p.name AS program_name, s.seat_role, s.agent, s.socket,
                  s.title AS session_title
           FROM refusals r LEFT JOIN sessions s ON s.id=r.session_id
           LEFT JOIN programs p ON p.id=s.program_root"""
    )


def _create_schema(db: sqlite3.Connection, *, version: int = SCHEMA_VERSION) -> None:
    """Create the complete declared schema, indexes, and views inside the active transaction."""
    for name, columns in (
        ("sessions", SESSION_COLUMNS),
        ("calls", CALL_COLUMNS),
        ("refusals", REFUSAL_COLUMNS),
        ("turns", TURN_COLUMNS),
        ("tool_calls", TOOL_CALL_COLUMNS),
        ("programs", PROGRAM_COLUMNS),
        ("session_lines", SESSION_LINE_COLUMNS),
    ):
        db.execute(_create_table_sql(name, columns))
    db.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.execute(
        """CREATE TABLE IF NOT EXISTS builds (
            id INTEGER PRIMARY KEY, started_at REAL, completed_at REAL, since REAL,
            until REAL, program TEXT, receipt TEXT)"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS quota_readings (
            id TEXT PRIMARY KEY, sampled_at REAL, observed_at REAL, provider TEXT,
            account TEXT, window TEXT, unit TEXT, used REAL, limit_value REAL,
            remaining REAL, used_percent REAL, resets_at REAL, age_seconds REAL,
            status TEXT, source TEXT, raw TEXT,
            meter_kind TEXT CHECK(meter_kind IS NULL OR meter_kind IN ('window','balance')),
            window_kind TEXT, parent_window TEXT,
            rollup_kind TEXT CHECK(rollup_kind IS NULL OR rollup_kind IN ('general','model_scoped','product_alias','balance')),
            window_scope_model TEXT,
            budget_period_kind TEXT CHECK(budget_period_kind IS NULL OR budget_period_kind IN ('5h','daily','weekly','monthly','lifetime','unknown')))"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS quota_samples (
            reading_id TEXT NOT NULL, sampled_at REAL NOT NULL, source TEXT NOT NULL,
            PRIMARY KEY (reading_id, sampled_at, source))"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS prices (
            provider TEXT, model TEXT, token_class TEXT, period TEXT,
            context_min INTEGER DEFAULT 0, unit TEXT, per_tokens INTEGER,
            rate REAL, source TEXT, observed_at REAL,
            PRIMARY KEY (provider, model, token_class, period, context_min))"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS tap_observations (
            id TEXT PRIMARY KEY, session_id TEXT, timestamp REAL, response_id TEXT,
            service_tier TEXT, model TEXT, payload TEXT, matched_call TEXT,
            match_kind TEXT CHECK(match_kind IS NULL OR match_kind IN ('unmatched','native','supplemental')))"""
    )
    db.execute(TAP_STATE_SQL)
    db.execute(METER_BUILDS_SQL)
    db.execute(INGEST_SESSIONS_SQL)
    db.execute(INGEST_FILES_SQL)
    db.execute(READ_TABLE_SQL)
    db.execute(
        "CREATE TABLE IF NOT EXISTS daily ("
        + ",".join(f"{key} {decl}" for key, decl in DAILY_COLUMNS.items())
        + ",PRIMARY KEY (" + ",".join(DAILY_KEYS) + "))"
    )
    for statement in CHATGPT_LOGIN_SCHEMA:
        db.execute(statement)
    for statement in V7_INDEXES:
        db.execute(statement)
    _totals_views(db)
    _shared_views(db)
    state_put(db, SCHEMA_VERSION_KEY, version)
    db.execute(f"PRAGMA user_version = {version}")


# @beacon[
#   id=usage-db-store@totals_source,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=The one totals seam over the declared schema: returns usage_ledger_calls or usage_totals directly with zero runtime schema probes or view-absent fallbacks.,
# ]
def totals_source(db, *, ledger: bool = False) -> str:
    """Return the declared totals view name directly (usage_ledger_calls or usage_totals)."""
    return "usage_ledger_calls" if ledger else "usage_totals"


def unmatched_tap_count(db) -> int:
    """All-time unmatched witnesses, on both sides of the detail horizon."""
    current = db.execute("SELECT count(*) FROM tap_observations WHERE matched_call IS NULL").fetchone()[0]
    return int(current + db.execute("SELECT coalesce(sum(unmatched_tap_count),0) FROM daily").fetchone()[0])


class LedgerConnection(sqlite3.Connection):
    """Connection subclass for usage.sqlite."""


def schema_version(db: sqlite3.Connection) -> int:
    """Read PRAGMA user_version directly without probing tables."""
    return int(db.execute("PRAGMA user_version").fetchone()[0] or 0)


# @beacon[
#   id=usage-db-store@connect,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Open usage.sqlite at declared version 9 with no runtime layout probes. Fresh files initialize atomically; existing mismatches require the explicit migration; read-only opens use mode ro and query_only without DDL.,
# ]
def connect(path: Path | str = DEFAULT_DB, *, readonly: bool = False) -> sqlite3.Connection:
    """Open usage.sqlite and enforce the declared v9 schema once at open."""
    raw = str(path)
    in_memory = raw == ":memory:"
    resolved = None if in_memory else Path(path).expanduser().resolve()
    if readonly:
        if in_memory or resolved is None:
            raise ValueError("readonly connect requires a filesystem path")
        db = sqlite3.connect(resolved.as_uri() + "?mode=ro", uri=True, timeout=60, factory=LedgerConnection)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA busy_timeout=60000")
        found = schema_version(db)
        if found != SCHEMA_VERSION:
            db.close()
            raise UsageSchemaMismatchError(
                f"usage_schema_mismatch: expected user_version={SCHEMA_VERSION}, found {found}"
            )
        return db

    if in_memory:
        is_new = True
        db = sqlite3.connect(":memory:", timeout=60, factory=LedgerConnection)
    else:
        assert resolved is not None
        resolved.parent.mkdir(parents=True, exist_ok=True)
        is_new = (not resolved.exists()) or (resolved.stat().st_size == 0)
        db = sqlite3.connect(resolved, timeout=60, factory=LedgerConnection)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=60000")
    found = schema_version(db)
    if is_new and found == 0:
        if not in_memory:
            db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
        old_isolation = db.isolation_level
        db.isolation_level = None
        try:
            db.execute("BEGIN IMMEDIATE")
            try:
                _create_schema(db)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        finally:
            db.isolation_level = old_isolation
        return db
    if found != SCHEMA_VERSION:
        db.close()
        raise UsageSchemaMismatchError(
            f"usage_schema_mismatch: expected user_version={SCHEMA_VERSION}, found {found}"
        )
    if not in_memory:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
    return db


def _existing_columns(db: sqlite3.Connection, table: str) -> set[str] | None:
    """Migration-only column inspection via SELECT LIMIT 0 description (never called at runtime)."""
    try:
        cur = db.execute(f"SELECT * FROM {table} LIMIT 0")
    except sqlite3.OperationalError:
        return None
    return {col[0] for col in (cur.description or ())}


def _rebuild_table_dropping(
    db: sqlite3.Connection,
    table: str,
    target_columns: dict[str, str],
) -> None:
    have = _existing_columns(db, table)
    if have is None:
        db.execute(_create_table_sql(table, target_columns))
        return
    if have == set(target_columns):
        return
    temp_name = f"__mig_{table}"
    db.execute(f"DROP TABLE IF EXISTS {temp_name}")
    db.execute(_create_table_sql(temp_name, target_columns))
    common = [c for c in target_columns if c in have]
    if common:
        col_list = ", ".join(common)
        db.execute(f"INSERT INTO {temp_name} ({col_list}) SELECT {col_list} FROM {table}")
    db.execute(f"DROP TABLE {table}")
    db.execute(f"ALTER TABLE {temp_name} RENAME TO {table}")


# @beacon[
#   id=usage-db-store@migrate_v8,
#   slice_labels=opc-stores,opc-usage-store,
#   kind=ast,
#   comment=The retained v8 layout migration drops deprecated columns, adds generation and file read marks, rebuilds views and stamps exactly version 8 atomically. migrate_v9 uses this predecessor for older ledgers before its lifecycle reopen; this is not a runtime compatibility path.,
# ]
def migrate_v8(target: sqlite3.Connection | Path | str) -> dict:
    """Explicit one-shot migration to schema v8; idempotent once PRAGMA user_version == 8."""
    owns_conn = not isinstance(target, sqlite3.Connection)
    if owns_conn:
        db = sqlite3.connect(Path(target).expanduser().resolve(), timeout=60, factory=LedgerConnection)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=60000")
    else:
        db = target
    try:
        found = schema_version(db)
        if found == 8:
            return {"version": 8, "migrated": False}
        if found > 8:
            raise UsageSchemaMismatchError(
                f"usage_schema_mismatch: cannot downgrade user_version={found} to 8"
            )
        started = time.time()
        if db.in_transaction:
            db.commit()
        old_isolation = db.isolation_level
        db.isolation_level = None
        try:
            db.execute("BEGIN IMMEDIATE")
            try:
                for view in ("usage_totals", "usage_ledger_calls", "call_details", "session_rows", "refusal_details"):
                    db.execute(f"DROP VIEW IF EXISTS {view}")
                # Breaking drops: deprecated columns removed from programs, session_lines, and sessions.
                _rebuild_table_dropping(db, "programs", PROGRAM_COLUMNS)
                _rebuild_table_dropping(db, "session_lines", SESSION_LINE_COLUMNS)
                _rebuild_table_dropping(db, "sessions", SESSION_COLUMNS)
                # Ensure all other declared tables and additive columns exist cleanly.
                for table, cols in (
                    ("calls", CALL_COLUMNS),
                    ("turns", TURN_COLUMNS),
                    ("tool_calls", TOOL_CALL_COLUMNS),
                    ("refusals", REFUSAL_COLUMNS),
                ):
                    have = _existing_columns(db, table)
                    if have is None:
                        db.execute(_create_table_sql(table, cols))
                    else:
                        for name, decl in cols.items():
                            if name not in have:
                                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                ingest_have = _existing_columns(db, "ingest_sessions")
                if ingest_have is not None and "parked_settled_generation" not in ingest_have:
                    db.execute("ALTER TABLE ingest_sessions ADD COLUMN parked_settled_generation INTEGER")
                _create_schema(db, version=8)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        finally:
            db.isolation_level = old_isolation
        return {"version": 8, "migrated": True, "seconds": round(time.time() - started, 2)}
    finally:
        if owns_conn:
            db.close()


# @beacon[
#   id=usage-db-store@migrate_v9,
#   slice_labels=opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Explicit activation migration to usage v9: reopen close_and_gone rows unless Room records purged, preserving finalized calls and file marks while marking the current generation read through. Older ledgers first take the existing v8 layout migration; the v9 reopen and version stamp commit together and reruns do nothing.,
# ]
def migrate_v9(target: sqlite3.Connection | Path | str, room) -> dict:
    """Reopen resumable v8 terminal rows without ingesting or finalizing them again."""
    owns_conn = not isinstance(target, sqlite3.Connection)
    db = (
        sqlite3.connect(Path(target).expanduser().resolve(), timeout=60, factory=LedgerConnection)
        if owns_conn else target
    )
    db.row_factory = sqlite3.Row
    try:
        found = schema_version(db)
        if found == SCHEMA_VERSION:
            return {"version": SCHEMA_VERSION, "migrated": False}
        if found > SCHEMA_VERSION:
            raise UsageSchemaMismatchError(
                f"usage_schema_mismatch: cannot downgrade user_version={found} to {SCHEMA_VERSION}"
            )
        if found < 8:
            migrate_v8(db)
        if db.in_transaction:
            db.commit()
        reopened = 0
        with db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT session_id FROM ingest_sessions WHERE settlement_reason='close_and_gone'"
            ).fetchall()
            for row in rows:
                sid = row["session_id"]
                session = room.session(sid, live=False)
                if not session.get("ok"):
                    raise ValueError(f"Room.session({sid}) refused during usage migration: {session.get('error')}")
                purge = room.purge(sid)
                if not purge.get("ok") and (purge.get("code") or (purge.get("error") or {}).get("code")) != "not_found":
                    raise ValueError(f"Room.purge({sid}) refused during usage migration: {purge.get('error')}")
                if purge.get("ok") and purge["data"]["state"] == "purged":
                    continue
                db.execute(
                    "UPDATE ingest_sessions SET settled_at=NULL, settlement_reason=NULL, "
                    "parked_settled_generation=? WHERE session_id=?",
                    (session["data"]["generation"], sid),
                )
                reopened += 1
            state_put(db, SCHEMA_VERSION_KEY, SCHEMA_VERSION)
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        return {"version": SCHEMA_VERSION, "migrated": True, "reopened": reopened}
    finally:
        if owns_conn:
            db.close()


def state_get(db, key: str, default=None):
    row = db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def state_put(db, key: str, value) -> None:
    db.execute(
        "INSERT INTO state VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value, separators=(",", ":"))),
    )


# @beacon[
#   id=usage-db-store@record_meter_build,
#   slice_labels=opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Sole N-5 meter_builds writer called inside usage-db build commit: compares canonical gaps_json strictly against the immediately preceding build row, sets changed=1 iff nonempty and different from predecessor, and writes (build_id, gaps_json, changed, finished_at) in the active transaction.,
# ]
def record_meter_build(
    db: sqlite3.Connection,
    *,
    build_id: int,
    gaps_json: str,
    finished_at: float,
) -> dict:
    """Write one N-5 meter_builds row in the active build transaction (no commit)."""
    if isinstance(build_id, bool) or not isinstance(build_id, int) or build_id <= 0:
        raise ValueError(f"build_id must be a positive integer, got {build_id!r}")
    if not isinstance(gaps_json, str):
        raise ValueError("gaps_json must be a JSON string")
    parsed = json.loads(gaps_json)
    if not isinstance(parsed, list):
        raise ValueError("gaps_json must decode to a JSON array")
    if isinstance(finished_at, bool) or not isinstance(finished_at, (int, float)):
        raise ValueError(f"finished_at must be numeric epoch seconds, got {finished_at!r}")
    prev = db.execute(
        "SELECT gaps_json FROM meter_builds WHERE build_id < ? ORDER BY build_id DESC LIMIT 1",
        (build_id,),
    ).fetchone()
    changed = 1 if (bool(parsed) and (prev is None or prev[0] != gaps_json)) else 0
    finished = float(finished_at)
    db.execute(
        "INSERT INTO meter_builds(build_id, gaps_json, changed, finished_at) VALUES (?, ?, ?, ?)",
        (build_id, gaps_json, changed, finished),
    )
    return {
        "build_id": build_id,
        "gaps_json": gaps_json,
        "changed": changed,
        "finished_at": finished,
    }


# @beacon[
#   id=usage-db-store@meter_builds_after,
#   slice_labels=opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Sole N-5 reader over partial index meter_builds_changed: returns changed=1 builds with after < build_id <= through ordered by build_id ASC bounded by limit.,
# ]
def meter_builds_after(
    db: sqlite3.Connection,
    *,
    after: int,
    limit: int,
    through: int,
) -> list[dict]:
    """Return retained changed meter_builds rows strictly after `after` and at most `through`."""
    if isinstance(after, bool) or not isinstance(after, int) or after < 0:
        raise ValueError(f"after must be a non-negative integer, got {after!r}")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError(f"limit must be a positive integer, got {limit!r}")
    if isinstance(through, bool) or not isinstance(through, int) or through < 0:
        raise ValueError(f"through must be a non-negative integer, got {through!r}")
    rows = db.execute(
        "SELECT build_id, gaps_json, changed, finished_at "
        "FROM meter_builds "
        "WHERE changed = 1 AND build_id > ? AND build_id <= ? "
        "ORDER BY build_id ASC LIMIT ?",
        (after, through, limit),
    ).fetchall()
    return [
        {
            "build_id": int(r[0]),
            "gaps_json": r[1],
            "changed": int(r[2]),
            "finished_at": float(r[3]),
        }
        for r in rows
    ]


def program_unit_fields(program_id, kind=None):
    """(unit_kind, owner_ref) of one program id."""
    text = str(program_id or "")
    fallback = kind if kind in UNIT_KINDS else "unattributed"
    if text.startswith("[ap:"):
        return "program", text
    prefix, sep, rest = text.partition(":")
    if sep:
        return (prefix if prefix in UNIT_KINDS[:-1] else fallback), rest
    return fallback, text


def attribution_kind_of(program_root) -> str:
    """The attribution kind a session's program root names."""
    text = str(program_root or "")
    if text.startswith("[ap:"):
        return "program"
    prefix, sep, _rest = text.partition(":")
    if sep and prefix in ("lane", "manager", "job", "session"):
        return prefix
    return "unattributed"


# @beacon[
#   id=usage-db-store@attribution_source_of,
#   slice_labels=opc-usage-store,
#   kind=ast,
#   comment=Derive session attribution_source from declared Room or stamp fields without heuristic fallback.,
# ]
def attribution_source_of(stamp_program, attribution) -> str:
    """Attribution source from declared provenance."""
    text = attribution or ""
    if stamp_program:
        return "stamp_program"
    lowered = text.lower()
    if lowered == "room":
        return "room"
    if "inherited parent" in lowered:
        return "parent_inherited"
    if "birth-stamped" in lowered:
        return "birth_accounting_owner"
    if "launch stamp" in lowered:
        return "stamp_program"
    if "socket" in lowered:
        return "socket"
    if "registry" in lowered:
        return "registry"
    return "legacy_parsed" if text else "unattributed"


def _budget_period_kind(kind, seconds, base="") -> str:
    words = {str(kind or "").lower(), str(base or "").lower()}
    if words & {"rolling_5h", "five_hour", "5h"} or seconds == 18000:
        return "5h"
    if "daily" in words or seconds == 86400:
        return "daily"
    if words & {"weekly", "seven_day", "weekly_all", "weekly_scoped"} or seconds == 604800:
        return "weekly"
    if "monthly" in words:
        return "monthly"
    if "lifetime" in words:
        return "lifetime"
    return "unknown"


# @beacon[
#   id=usage-db-store@classify_quota_window,
#   slice_labels=opc-usage-store,
#   kind=ast,
#   comment=Classify a quota_readings row into typed meter_kind/window_kind/parent_window/rollup_kind/window_scope_model/budget_period_kind from raw envelope fields.,
# ]
def classify_quota_window(provider, window, raw) -> dict:
    """Classify one quota reading's meter, window kind, parent, rollup, and budget period."""
    raw_obj = raw if isinstance(raw, dict) else {}
    text = str(window or "")
    base, sep, suffix = text.partition(":")
    balance = raw_obj.get("balance") if isinstance(raw_obj.get("balance"), dict) else None
    if raw_obj.get("row_kind") == "balance" or balance is not None or text.startswith("balance:"):
        window_kind = str(balance.get("id") or "") if balance else ""
        return {
            "meter_kind": "balance",
            "window_kind": window_kind or suffix or "balance",
            "parent_window": None,
            "rollup_kind": "balance",
            "window_scope_model": None,
            "budget_period_kind": "lifetime",
        }
    raw_window = raw_obj.get("window") if isinstance(raw_obj.get("window"), dict) else {}
    kind = str(raw_window.get("kind") or base or "unknown")
    scope = raw_window.get("scope")
    model = raw_window.get("model")
    budget = _budget_period_kind(kind, raw_window.get("seconds"), base)
    if scope == "model" or kind == "weekly_scoped" or (sep and model):
        return {
            "meter_kind": "window",
            "window_kind": kind,
            "parent_window": base if sep else budget,
            "rollup_kind": "model_scoped",
            "window_scope_model": model or (suffix if sep else None),
            "budget_period_kind": budget,
        }
    if scope == "product" or (sep and suffix):
        return {
            "meter_kind": "window",
            "window_kind": kind,
            "parent_window": base if sep else budget,
            "rollup_kind": "product_alias",
            "window_scope_model": None,
            "budget_period_kind": budget,
        }
    return {
        "meter_kind": "window",
        "window_kind": kind,
        "parent_window": None,
        "rollup_kind": "general",
        "window_scope_model": None,
        "budget_period_kind": budget,
    }


def _upsert(db, table: str, row: dict, columns: dict[str, str]) -> int:
    filtered = {k: v for k, v in row.items() if k in columns}
    keys = list(filtered)
    changed = [k for k in keys if k != "id"]
    if not changed:
        return db.execute(f"INSERT OR IGNORE INTO {table}(id) VALUES (?)", (filtered["id"],)).rowcount
    sql = (
        f"INSERT INTO {table}({','.join(keys)}) VALUES ({','.join('?' for _ in keys)}) "
        "ON CONFLICT(id) DO UPDATE SET "
        + ",".join(f"{k}=excluded.{k}" for k in changed)
        + " WHERE "
        + " OR ".join(f"{table}.{k} IS NOT excluded.{k}" for k in changed)
    )
    return db.execute(sql, [filtered[k] for k in keys]).rowcount


# @beacon[
#   id=usage-db-store@upsert_call,
#   slice_labels=opc-stores,opc-provider-billing,opc-usage-store,
#   kind=ast,
#   comment=Idempotent call write seam: writes finalized/open call rows with zero schema probes and never synthesizes a default billing_account when none was recorded.,
# ]
def upsert_call(db, row: dict) -> int:
    """Write call row into the calls table without synthesizing unrecorded billing accounts."""
    data = dict(row)
    raw_acct = data.get("billing_account")
    if isinstance(raw_acct, str) and raw_acct.strip():
        acct = raw_acct.strip()
        if any(k not in data for k in ("billing_provider", "billing_account_label", "billing_account_kind")):
            import allocator_providers

            bp, label, kind = allocator_providers.normalize_billing_account(data.get("provider"), acct)
            data.setdefault("billing_provider", bp)
            data.setdefault("billing_account_label", label)
            data.setdefault("billing_account_kind", kind)
        data["billing_account"] = data.get("billing_account_label") or acct
    elif "billing_account" in data and raw_acct is None:
        data.setdefault("billing_provider", data.get("provider"))
        data.setdefault("billing_account_label", None)
        data.setdefault("billing_account_kind", "unattributed")
    elif "provider" in data and "billing_provider" not in data:
        data["billing_provider"] = data["provider"]
    return _upsert(db, "calls", data, CALL_COLUMNS)


def upsert_session(db, row: dict) -> int:
    """Write session metadata row directly into the sessions table."""
    return _upsert(db, "sessions", dict(row), SESSION_COLUMNS)


def upsert_refusal(db, row: dict) -> int:
    """Write refusal event row directly into the refusals table."""
    return _upsert(db, "refusals", dict(row), REFUSAL_COLUMNS)


def upsert_turn(db, row: dict) -> int:
    """Write turn / Claude record-text row directly into the turns table."""
    return _upsert(db, "turns", dict(row), TURN_COLUMNS)


def upsert_tool_call(db, row: dict) -> int:
    """Write tool call row directly into the tool_calls table."""
    return _upsert(db, "tool_calls", dict(row), TOOL_CALL_COLUMNS)


def update_session_bounds(db, session_id: str | None = None) -> None:
    """Merge folded prefix bounds with live finalized calls without any time-mark hack."""
    suffix = " AND c.session_id=?" if session_id is not None else ""
    prefix = " AND id=?" if session_id is not None else ""
    db.execute(
        """WITH pieces AS (
            SELECT c.session_id AS id, min(c.timestamp) AS first_at,
                   max(c.timestamp) AS last_at, count(*) AS n
            FROM calls c
            WHERE c.is_final=1""" + suffix + """
            GROUP BY c.session_id
            UNION ALL
            SELECT id, folded_first_call, folded_last_call, folded_call_count
            FROM sessions WHERE folded_call_count>0""" + prefix + """
        ), bounds AS (
            SELECT id, min(first_at) AS first_at, max(last_at) AS last_at, sum(n) AS n
            FROM pieces GROUP BY id
        ) UPDATE sessions SET
            first_call=(SELECT first_at FROM bounds WHERE bounds.id=sessions.id),
            last_call=(SELECT last_at FROM bounds WHERE bounds.id=sessions.id),
            call_count=(SELECT n FROM bounds WHERE bounds.id=sessions.id)
          WHERE id IN (SELECT id FROM bounds)""",
        (session_id, session_id) if session_id is not None else (),
    )
