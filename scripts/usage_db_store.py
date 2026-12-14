"""The usage ledger's SQLite schema and shared idempotent writes.

Source stores are never opened writable. All clocks here are UTC epoch seconds;
token buckets are disjoint except native Claude output, whose thinking split is
not reported and stays NULL. Missing usage is NULL, never manufactured zero.
"""
from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from usage_db_login import SCHEMA as CHATGPT_LOGIN_SCHEMA

DEFAULT_DB = Path.home() / ".local/state/opencode-companion/usage.sqlite"
CALL_COLUMNS = {
    "id": "TEXT PRIMARY KEY", "session_id": "TEXT NOT NULL", "timestamp": "REAL NOT NULL",
    "step_index": "INTEGER", "provider": "TEXT", "model": "TEXT", "thinking_level": "TEXT",
    "input_uncached": "INTEGER", "cache_read": "INTEGER", "cache_write": "INTEGER",
    "output": "INTEGER", "reasoning": "INTEGER", "context_tokens": "INTEGER",
    "tool_count": "INTEGER", "tool_names": "TEXT", "duration_ms": "REAL",
    "streamed_duration_ms": "REAL", "first_output_ms": "REAL", "source": "TEXT", "response_id": "TEXT",
    "service_tier": "TEXT", "billing_account": "TEXT", "billing_epoch": "TEXT",
    "billing_evidence": "TEXT", "finish": "TEXT", "error_code": "TEXT",
    "source_cost_usd": "REAL", "usage_known": "INTEGER", "peak": "INTEGER",
    "glm_credits": "REAL", "glm_peak_credits": "REAL", "glm_offpeak_credits": "REAL",
    "api_proxy_usd": "REAL", "source_updated_at": "REAL",
    "phase": "TEXT", "phase_n": "INTEGER", "activity": "TEXT", "segment_id": "TEXT",
    "model_start": "REAL", "model_end": "REAL",
}
SESSION_COLUMNS = {
    "id": "TEXT PRIMARY KEY", "backend": "TEXT", "program_root": "TEXT",
    "conductor_number": "INTEGER", "seat_role": "TEXT", "agent": "TEXT", "provider": "TEXT",
    "model": "TEXT", "thinking_level": "TEXT", "parent_session": "TEXT", "socket": "TEXT",
    "first_call": "REAL", "last_call": "REAL", "fork_parent": "TEXT", "fork_point": "TEXT",
    "billing_account": "TEXT", "billing_epoch": "TEXT", "attribution": "TEXT",
    "title": "TEXT", "metadata": "TEXT", "registry_row": "TEXT", "role_evidence": "TEXT",
    "loaded_context": "INTEGER", "act_kind": "TEXT", "phase_flag": "TEXT",
    "stamp_v": "INTEGER", "stamp_row": "TEXT", "stamp_row_by": "TEXT", "stamp_launcher": "TEXT",
    "stamp_program": "TEXT", "stamp_socket": "TEXT",
    # The prefix belongs to the fold; source re-ingest owns only the suffix.
    "folded_through": "REAL", "folded_first_call": "REAL", "folded_last_call": "REAL",
    "folded_call_count": "INTEGER NOT NULL DEFAULT 0", "call_count": "INTEGER NOT NULL DEFAULT 0",
}
REFUSAL_COLUMNS = {
    "id": "TEXT PRIMARY KEY", "timestamp": "REAL NOT NULL", "provider": "TEXT", "account": "TEXT",
    "route": "TEXT", "http_status": "INTEGER", "provider_code": "TEXT", "kind": "TEXT",
    "session_id": "TEXT", "model": "TEXT", "retried": "INTEGER", "retry_attempts": "INTEGER",
    "retry_wait_s": "REAL", "seat_failed": "INTEGER", "source": "TEXT", "reason": "TEXT",
    "detail": "TEXT",
}
# Schema v6 (PB-P3a): the typed columns added additively by one atomic migrate_v6. A database created today carries
# them in its CREATE TABLE; a pre-v6 database gets them only from migrate_v6, never from an ordinary connect().
V6_SESSION_COLUMNS = {
    "native_id": "TEXT",
    "is_subagent": "INTEGER NOT NULL DEFAULT 0 CHECK(is_subagent IN (0, 1))",
    "agent_id": "TEXT",
    "seat_role_id": "TEXT",
    "seat_role_source": "TEXT CHECK(seat_role_source IS NULL OR seat_role_source IN "
                        "('stamp_row','birth_label','legacy_role','backfill_h04'))",
    "work_kind": "TEXT CHECK(work_kind IS NULL OR work_kind IN "
                 "('conductor','spec','implementation','audit','remediation','consolidation','authoring',"
                 "'research','prose','sidecar','experiment','manager','helper','other','unknown'))",
    "attribution_kind": "TEXT CHECK(attribution_kind IS NULL OR attribution_kind IN "
                        "('program','lane','manager','job','session','unattributed'))",
    "attribution_source": "TEXT CHECK(attribution_source IS NULL OR attribution_source IN "
                          "('stamp_program','birth_accounting_owner','parent_inherited','registry','socket',"
                          "'legacy_parsed','unattributed'))",
    "launched_by": "TEXT",
}
V6_PROGRAM_COLUMNS = {
    "unit_kind": "TEXT CHECK(unit_kind IS NULL OR unit_kind IN "
                 "('program','lane','manager','job','session','unattributed'))",
    "owner_ref": "TEXT",
}
V6_CALL_COLUMNS = {
    "billing_provider": "TEXT",
    "billing_account_label": "TEXT",
    "billing_account_kind": "TEXT CHECK(billing_account_kind IS NULL OR billing_account_kind IN "
                            "('multi_login','single_account','credential_key','env_key','unattributed','legacy_raw'))",
}
V6_QUOTA_COLUMNS = {
    "meter_kind": "TEXT CHECK(meter_kind IS NULL OR meter_kind IN ('window','balance'))",
    "window_kind": "TEXT",
    "parent_window": "TEXT",
    "rollup_kind": "TEXT CHECK(rollup_kind IS NULL OR rollup_kind IN "
                   "('general','model_scoped','product_alias','balance'))",
    "window_scope_model": "TEXT",
    "budget_period_kind": "TEXT CHECK(budget_period_kind IS NULL OR budget_period_kind IN "
                          "('5h','daily','weekly','monthly','lifetime','unknown'))",
}
V6_LINE_COLUMNS = {"leg_number": "INTEGER"}
V6_TAP_COLUMNS = {"match_kind": "TEXT CHECK(match_kind IS NULL OR match_kind IN ('unmatched','native','supplemental'))"}
V6_ADDED = {
    "sessions": V6_SESSION_COLUMNS,
    "programs": V6_PROGRAM_COLUMNS,
    "calls": V6_CALL_COLUMNS,
    "quota_readings": V6_QUOTA_COLUMNS,
    "session_lines": V6_LINE_COLUMNS,
    "tap_observations": V6_TAP_COLUMNS,
}
CALL_COLUMNS.update(V6_CALL_COLUMNS)
SESSION_COLUMNS.update(V6_SESSION_COLUMNS)
SCHEMA_VERSION = 6
SCHEMA_VERSION_KEY = "usage_schema_version"
TAP_STATE_SQL = """CREATE TABLE IF NOT EXISTS tap_state (
    path TEXT PRIMARY KEY, offset INTEGER NOT NULL, inode INTEGER NOT NULL, since REAL,
    schema_v INTEGER NOT NULL, updated_at REAL NOT NULL)"""
V6_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_sessions_native ON sessions(backend, native_id, is_subagent)",
    "CREATE INDEX IF NOT EXISTS idx_sessions_seat_role_id ON sessions(seat_role_id)",
    "CREATE INDEX IF NOT EXISTS idx_sessions_attribution ON sessions(attribution_kind, program_root)",
    "CREATE INDEX IF NOT EXISTS idx_programs_unit_kind ON programs(unit_kind, owner_ref)",
    "CREATE INDEX IF NOT EXISTS idx_calls_billing ON calls(billing_provider, billing_account_label, timestamp)",
    "CREATE INDEX IF NOT EXISTS idx_tap_observations_match_kind ON tap_observations(match_kind, timestamp)",
    "CREATE INDEX IF NOT EXISTS idx_quota_readings_meter ON quota_readings(provider, account, meter_kind, "
    "rollup_kind, observed_at)",
)
UNIT_KINDS = ("program", "lane", "manager", "job", "session", "unattributed")
# The taxonomy's reading of past sessions (codebook t3, `session_rows_t3`), imported once by `usage_db import_rows`:
# each session's READ row beside its launch stamp, never overwriting it. Every source column is kept as t3_<name>.
READ_COLUMNS = ("backend", "family", "row", "sub_row", "row_code", "sub_code", "area", "rule", "source", "confidence",
                "correction", "seat_role", "window", "first_call", "program", "program_name", "program_kind", "line",
                "line_basis", "parent_session", "parent_row_code", "fork_parent", "fork_kind", "quick", "quick_program",
                "light_worker", "blind", "measurement_helper", "title")
READ_TABLE_SQL = ("CREATE TABLE IF NOT EXISTS session_rows_read (session_id TEXT PRIMARY KEY, codebook TEXT NOT NULL, "
                  "code TEXT, code_basis TEXT, " + ", ".join(f"t3_{c}" + (" REAL" if c == "first_call" else "")
                                                             for c in READ_COLUMNS) +
                  ", imported_from TEXT, imported_at REAL)")
# One query for every session's row: the launch stamp's row when there is one, else the taxonomy's read row.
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
# Per-turn and per-tool-call rows (usage_db_turns): one row per input a session received and per tool call it made.
TURN_TABLE_SQL = (
    """CREATE TABLE IF NOT EXISTS turns (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, at REAL NOT NULL,
        input_id TEXT, kind TEXT NOT NULL, kind_source TEXT NOT NULL, sender TEXT, sender_kind TEXT,
        absorbed TEXT NOT NULL, leg INTEGER, leg_source TEXT, leg_check TEXT, stamp_row TEXT, source TEXT,
        socket TEXT, line TEXT)""",
    "CREATE INDEX IF NOT EXISTS turns_session_time ON turns(session_id, at)",
    """CREATE TABLE IF NOT EXISTS tool_calls (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, call_id TEXT NOT NULL,
        call_row TEXT, tool TEXT NOT NULL, input TEXT, started_at REAL, ended_at REAL, background INTEGER,
        run_id TEXT, notice_at REAL, class TEXT, class_rules TEXT, edited_paths TEXT, exit_status TEXT,
        exit_code INTEGER, source TEXT, waits_on_kind TEXT, waits_on TEXT)""",
    "CREATE INDEX IF NOT EXISTS tool_calls_session_time ON tool_calls(session_id, started_at)",
    """CREATE TABLE IF NOT EXISTS turns_ingest_state (session_id TEXT PRIMARY KEY, source TEXT NOT NULL,
        signature TEXT, built_at REAL, turns INTEGER, tool_calls INTEGER)""",
)
# Every session's program shape, line, kind and component (usage_db_lines): derived from the rows above, relabelled by
# each build and by `usage_db lines`; each label keeps its basis, and an unplaced line stays NULL.
LINES_TABLE_SQL = (
    """CREATE TABLE IF NOT EXISTS session_lines (session_id TEXT PRIMARY KEY, program_root TEXT, program_shape TEXT,
        launched_quick INTEGER, line TEXT, line_basis TEXT, serves TEXT, kind TEXT, kind_basis TEXT, component TEXT,
        component_basis TEXT, rules TEXT, labelled_at REAL, leg_number INTEGER)""",
    "CREATE INDEX IF NOT EXISTS session_lines_program ON session_lines(program_root, line)",
)

# One aggregate table. The narrow quota witnesses have no call ids, tokens or
# content: [timestamp, list-price cost, usage_known, optional token total].
# Token totals are needed only for the existing stale XAI quota estimate.
# They preserve both the
# greedy first-use walk and a quota window cutting through a retired UTC day.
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
    "narrow_calls": "TEXT NOT NULL DEFAULT '[]'", "refusal_counts": "TEXT NOT NULL DEFAULT '{}'",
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


def _totals_views(db):
    """Publish both projections atomically over the actual calls layout, before or after the v6 migration."""
    call_cols = [row[1] for row in db.execute("PRAGMA table_info(calls)")]
    daily = {
        **{key: f"d.{key}" for key in call_cols if key in DAILY_COLUMNS},
        "id": "'daily:'||json_array(" + ",".join(f"d.{key}" for key in DAILY_KEYS) + ")",
        "session_id": "'daily:'||json_array(d.program_root,d.seat_role)",
        "timestamp": "d.day", "tool_count": "d.call_tools", "source": "'daily'",
        "model_start": "d.day", "model_end": "d.last_at",
        "usage_known": "d.unknown_usage=0",
    }
    selected = ",".join(f"{daily.get(key, 'NULL')} AS {key}" for key in call_cols)
    selected += """,d.calls AS call_count,d.reasoning_null,d.unknown_usage,d.unpriced_calls,
        d.context_count,d.no_start,d.long_calls,d.model_seconds,d.first_call,d.last_call,
        d.first_at,d.last_at,1 AS folded,d.program_root AS folded_program_root,d.seat_role AS folded_seat_role"""
    db.execute("SAVEPOINT usage_totals_schema")
    try:
        db.execute("DROP VIEW IF EXISTS usage_totals")
        db.execute(f"""CREATE VIEW usage_totals AS
            {LIVE_TOTALS_SQL} LEFT JOIN sessions s ON s.id=c.session_id
            WHERE s.folded_through IS NULL OR c.timestamp>=s.folded_through
            UNION ALL SELECT {selected} FROM daily d WHERE d.calls>0""")
        db.execute("DROP VIEW IF EXISTS usage_ledger_calls")
        db.execute("""CREATE VIEW usage_ledger_calls AS
            SELECT c.provider,c.model,c.timestamp,c.api_proxy_usd,c.usage_known,
                   coalesce(c.input_uncached,0)+coalesce(c.cache_read,0)+coalesce(c.cache_write,0)
                   +coalesce(c.output,0)+coalesce(c.reasoning,0) AS tokens
            FROM calls c LEFT JOIN sessions s ON s.id=c.session_id
            WHERE s.folded_through IS NULL OR c.timestamp>=s.folded_through
            UNION ALL
            SELECT d.provider,d.model,json_extract(j.value,'$[0]'),json_extract(j.value,'$[1]'),
                   json_extract(j.value,'$[2]'),json_extract(j.value,'$[3]')
            FROM daily d,json_each(d.narrow_calls) j""")
    except Exception:
        db.execute("ROLLBACK TO SAVEPOINT usage_totals_schema")
        db.execute("RELEASE SAVEPOINT usage_totals_schema")
        raise
    db.execute("RELEASE SAVEPOINT usage_totals_schema")


# @beacon[
#   id=usage-db-store@totals_source,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=The one totals seam: immutable daily prefixes plus detail at or after each session mark, with additive counts and honesty metrics. The narrow ledger projection preserves exact first-use times and partial-day quota costs.,
# ]
def totals_source(db, *, ledger=False):
    """A SQL source for totals, or the quota's narrow exact accounting projection."""
    view = "usage_ledger_calls" if ledger else "usage_totals"
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='view' AND name=?", (view,)).fetchone():
        return view
    # A resident reader can encounter the pre-migration file until the next
    # scheduled build. This is the same live source, not another retention path.
    return "calls" if ledger else f"({LIVE_TOTALS_SQL})"


def unmatched_tap_count(db):
    """All-time unmatched witnesses, on both sides of the detail horizon."""
    current = db.execute("SELECT count(*) FROM tap_observations WHERE matched_call IS NULL").fetchone()[0]
    return int(current + db.execute("SELECT coalesce(sum(unmatched_tap_count),0) FROM daily").fetchone()[0])


# @beacon[
#   id=usage-db-store@connect,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Opens usage.sqlite writable (timeout=60, WAL, synchronous=NORMAL, busy_timeout=60000), ensures every ledger table, legacy column and daily aggregate schema, and refreshes the shared views; a writable open never applies the v6 migration. With readonly=True it opens the file itself ?mode=ro with query_only=ON and busy_timeout=60000, creates nothing and runs no DDL or migration, so a read-only command works on a pre-v6 file.,
# ]
def connect(path: Path = DEFAULT_DB, *, readonly: bool = False) -> sqlite3.Connection:
    path = path.expanduser().resolve()
    if readonly:
        # The read-only seam: no mkdir, no WAL switch, no CREATE, no migrate — a chmod 0444 pre-v6 file stays readable.
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=60, factory=LedgerConnection)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA busy_timeout=60000")
        return db
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=60, factory=LedgerConnection)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("PRAGMA busy_timeout=60000")
    for table, columns in (("sessions", SESSION_COLUMNS), ("calls", CALL_COLUMNS), ("refusals", REFUSAL_COLUMNS)):
        db.execute(f"CREATE TABLE IF NOT EXISTS {table} (" + ",".join(f"{k} {v}" for k, v in columns.items()) + ")")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS programs (
            id TEXT PRIMARY KEY, name TEXT, kind TEXT, attribution TEXT);
        CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS builds (
            id INTEGER PRIMARY KEY, started_at REAL, completed_at REAL, since REAL,
            until REAL, program TEXT, receipt TEXT);
        CREATE TABLE IF NOT EXISTS quota_readings (
            id TEXT PRIMARY KEY, sampled_at REAL, observed_at REAL, provider TEXT,
            account TEXT, window TEXT, unit TEXT, used REAL, limit_value REAL,
            remaining REAL, used_percent REAL, resets_at REAL, age_seconds REAL,
            status TEXT, source TEXT, raw TEXT,
            meter_kind TEXT CHECK(meter_kind IS NULL OR meter_kind IN ('window','balance')),
            window_kind TEXT, parent_window TEXT,
            rollup_kind TEXT CHECK(rollup_kind IS NULL OR rollup_kind IN ('general','model_scoped','product_alias','balance')),
            window_scope_model TEXT,
            budget_period_kind TEXT CHECK(budget_period_kind IS NULL OR budget_period_kind IN ('5h','daily','weekly','monthly','lifetime','unknown')));
        CREATE TABLE IF NOT EXISTS prices (
            provider TEXT, model TEXT, token_class TEXT, period TEXT,
            context_min INTEGER DEFAULT 0, unit TEXT, per_tokens INTEGER,
            rate REAL, source TEXT, observed_at REAL,
            PRIMARY KEY (provider, model, token_class, period, context_min));
        CREATE TABLE IF NOT EXISTS tap_observations (
            id TEXT PRIMARY KEY, session_id TEXT, timestamp REAL, response_id TEXT,
            service_tier TEXT, model TEXT, payload TEXT, matched_call TEXT,
            match_kind TEXT CHECK(match_kind IS NULL OR match_kind IN ('unmatched','native','supplemental')));
        CREATE INDEX IF NOT EXISTS calls_timestamp ON calls(timestamp);
        CREATE INDEX IF NOT EXISTS calls_session_time ON calls(session_id, timestamp);
        CREATE INDEX IF NOT EXISTS calls_response ON calls(response_id);
        CREATE INDEX IF NOT EXISTS tap_session_time ON tap_observations(session_id,timestamp);
        CREATE INDEX IF NOT EXISTS sessions_program ON sessions(program_root, seat_role);
        CREATE INDEX IF NOT EXISTS quota_window_time ON quota_readings(provider,account,window,observed_at);
        CREATE INDEX IF NOT EXISTS refusals_timestamp ON refusals(timestamp);
        CREATE INDEX IF NOT EXISTS refusals_session_time ON refusals(session_id, timestamp);
        CREATE INDEX IF NOT EXISTS refusals_pool_time ON refusals(provider, account, timestamp);
    """)
    for statement in TURN_TABLE_SQL + (READ_TABLE_SQL,) + LINES_TABLE_SQL + CHATGPT_LOGIN_SCHEMA:
        db.execute(statement)
    ensure_turn_columns(db)
    _ensure_columns(db)
    db.execute("CREATE TABLE IF NOT EXISTS daily (" + ",".join(
        f"{key} {decl}" for key, decl in DAILY_COLUMNS.items()) +
        ",PRIMARY KEY (" + ",".join(DAILY_KEYS) + "))")
    db.execute("CREATE INDEX IF NOT EXISTS daily_provider_day ON daily(provider,day)")
    _totals_views(db)
    _shared_views(db)
    return db


def _shared_views(db):
    """Publish the three projection views over the current table columns (a v6 refresh widens call_details)."""
    db.execute("DROP VIEW IF EXISTS call_details")
    db.execute("""
        CREATE VIEW call_details AS
          SELECT c.*, s.program_root, p.name AS program_name, p.kind AS program_kind,
                 s.seat_role, s.agent, s.conductor_number, s.socket,
                 s.parent_session, s.fork_parent, s.fork_point, s.attribution,
                 s.role_evidence, s.first_call AS session_first_call,
                 s.last_call AS session_last_call, s.title AS session_title
          FROM calls c LEFT JOIN sessions s ON s.id=c.session_id
          LEFT JOIN programs p ON p.id=s.program_root
    """)
    db.execute("DROP VIEW IF EXISTS session_rows")
    db.execute(SESSION_ROWS_VIEW)
    db.execute("DROP VIEW IF EXISTS refusal_details")
    db.execute("""
        CREATE VIEW refusal_details AS
          SELECT r.*, s.program_root, p.name AS program_name, s.seat_role, s.agent, s.socket,
                 s.title AS session_title
          FROM refusals r LEFT JOIN sessions s ON s.id=r.session_id
          LEFT JOIN programs p ON p.id=s.program_root
    """)



# Columns added to the turn tables after them: a tool call's wait (launch-stamp Leg 2), and the socket and line a turn's
# send stamp names (engine unit 2 M2: a follow-up that resumed its session onto another socket keeps it).
TURN_ADDED = {"tool_calls": ("waits_on_kind", "waits_on"), "turns": ("socket", "line")}


def ensure_turn_columns(db):
    """Add the turn tables' later columns (TURN_ADDED) to a database created before them. Never drops or rewrites a
    row."""
    for table, names in TURN_ADDED.items():
        have = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for name in names:
            if name not in have:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} TEXT")


def _ensure_columns(db):
    """Add ledger columns a database created before them does not have. Never drops or rewrites a row. The v6 typed
    columns are migrate_v6's alone: an ordinary open of a pre-v6 file leaves it pre-v6."""
    for table, columns in (("sessions", SESSION_COLUMNS), ("calls", CALL_COLUMNS), ("refusals", REFUSAL_COLUMNS)):
        have = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        v6 = V6_ADDED.get(table, {})
        for name, decl in columns.items():
            if name not in have and name not in v6:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def _has_table(db, table) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _table_columns(db, table) -> set:
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def _json_dict(value) -> dict:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return {}
    try:
        decoded = json.loads(value)
    except ValueError:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def schema_version(db) -> int:
    """The stored ledger schema version: the state row first, then PRAGMA user_version (0 when neither is set)."""
    value = state_get(db, SCHEMA_VERSION_KEY)
    if isinstance(value, int):
        return value
    return int(db.execute("PRAGMA user_version").fetchone()[0] or 0)


def _v6_complete(db) -> bool:
    """Whether every v6 table, column and the stamp are already present (a second migrate_v6 is a no-op)."""
    if schema_version(db) < SCHEMA_VERSION or not _has_table(db, "tap_state"):
        return False
    for table, columns in V6_ADDED.items():
        if not _has_table(db, table):
            return False
        if not set(columns) <= _table_columns(db, table):
            return False
    return True


def decompose_session_id(session_id, backend=None):
    """(native_id, is_subagent, agent part) of one ledger session id.

    Claude's subagent id is ``<parent>/agent-<name>``; the native id drops its backend prefix (``cc-``, ``agy-``)."""
    sid = str(session_id or "")
    base, sep, agent_part = sid.partition("/agent-")
    native_id = base
    if native_id.startswith("cc-"):
        native_id = native_id[3:]
    elif native_id.startswith("agy-"):
        native_id = native_id[4:]
    return native_id, (1 if sep else 0), (agent_part or None)


def program_unit_fields(program_id, kind=None):
    """(unit_kind, owner_ref) of one program id: an AP handle is a program, a ``lane:``/``manager:``/``job:``/
    ``session:`` prefix types the unit and keeps its rest as the owner; anything else keeps its own kind word."""
    text = str(program_id or "")
    fallback = kind if kind in UNIT_KINDS else "unattributed"
    if text.startswith("[ap:"):
        return "program", text
    prefix, sep, rest = text.partition(":")
    if sep:
        return (prefix if prefix in UNIT_KINDS[:-1] else fallback), rest
    return fallback, text


def attribution_kind_of(program_root) -> str:
    """The v6 attribution kind a session's program root names."""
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
#   comment=Derive v6 session attribution_source from stamp_program first, then substring-matching the stored prose attribution string (e.g. 'inherited parent', 'birth-stamped').,
# ]
def attribution_source_of(stamp_program, attribution) -> str:
    """The v6 attribution source: a launch stamp first, then the stored evidence text's own words."""
    text = attribution or ""
    if stamp_program:
        return "stamp_program"
    lowered = text.lower()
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


def _snake_role(text) -> str | None:
    word = re.sub(r"[^a-z0-9]+", "_", str(text or "").strip().lower()).strip("_")
    return word or None


def resolve_session_role_fields(stamp_row, seat_role, *, source: str = "legacy_role"):
    """(seat_role_id, seat_role_source, work_kind) from the sole config/stamp_rows.json registry.

    The launch-stamp row wins; else the stored seat role through its row, a legacy alias, or the allocator's own seat
    kind; else a snake-cased role; ``work_kind`` keeps oc_stamp's answer (``unknown`` when nothing names it)."""
    import oc_stamp

    work_kind, _basis = oc_stamp.work_kind(row_code=stamp_row, seat_role=seat_role)
    seat_role_id = oc_stamp.seat_role_id(stamp_row) if isinstance(stamp_row, str) and stamp_row.strip() else None
    if seat_role_id:
        return seat_role_id, "stamp_row", work_kind
    if isinstance(seat_role, str) and seat_role.strip():
        row = oc_stamp.role_row(seat_role)
        seat_role_id = oc_stamp.seat_role_id(row) if row else None
        if seat_role_id is None:
            alias = oc_stamp.resolve_seat_role_alias(seat_role)
            if alias:
                for role in oc_stamp.catalog().values():
                    if role.ledger_seat_role == alias and role.seat_role_id:
                        seat_role_id = role.seat_role_id
                        break
        if seat_role_id is None:
            seat_kind = oc_stamp.allocator_seat_kind(seat_role=seat_role, row=stamp_row)
            if seat_kind:
                for role in oc_stamp.catalog().values():
                    if role.allocator_seat_kind == seat_kind and role.seat_role_id:
                        seat_role_id = role.seat_role_id
                        break
        if seat_role_id is None:
            seat_role_id = _snake_role(seat_role)
        if seat_role_id:
            return seat_role_id, source, work_kind
    return None, None, work_kind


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
#   comment=Classify a quota_readings row into typed meter_kind/window_kind/parent_window/rollup_kind/window_scope_model/budget_period_kind from raw envelope fields plus string partitioning and 'balance:' prefix/seconds slicing on window text.,
# ]
def classify_quota_window(provider, window, raw) -> dict:
    """The one typed reading of a quota row's window id and raw envelope: meter, window kind, parent, rollup and the
    budget period it spends against. A balance is typed from its row_kind/balance envelope, never a string prefix."""
    raw_obj = raw if isinstance(raw, dict) else {}
    text = str(window or "")
    base, sep, suffix = text.partition(":")
    balance = raw_obj.get("balance") if isinstance(raw_obj.get("balance"), dict) else None
    if raw_obj.get("row_kind") == "balance" or balance is not None or text.startswith("balance:"):
        window_kind = str(balance.get("id") or "") if balance else ""
        return {"meter_kind": "balance", "window_kind": window_kind or suffix or "balance", "parent_window": None,
                "rollup_kind": "balance", "window_scope_model": None, "budget_period_kind": "lifetime"}
    raw_window = raw_obj.get("window") if isinstance(raw_obj.get("window"), dict) else {}
    kind = str(raw_window.get("kind") or base or "unknown")
    scope = raw_window.get("scope")
    model = raw_window.get("model")
    budget = _budget_period_kind(kind, raw_window.get("seconds"), base)
    if scope == "model" or kind == "weekly_scoped" or (sep and model):
        return {"meter_kind": "window", "window_kind": kind, "parent_window": base if sep else budget,
                "rollup_kind": "model_scoped", "window_scope_model": model or (suffix if sep else None),
                "budget_period_kind": budget}
    if scope == "product" or (sep and suffix):
        return {"meter_kind": "window", "window_kind": kind, "parent_window": base if sep else budget,
                "rollup_kind": "product_alias", "window_scope_model": None, "budget_period_kind": budget}
    return {"meter_kind": "window", "window_kind": kind, "parent_window": None, "rollup_kind": "general",
            "window_scope_model": None, "budget_period_kind": budget}


def _backfill_v6(db, provider_table) -> dict:
    """The migration's one-time backfill: additive typed values only, never one existing column."""
    counts = Counter()
    now = time.time()
    for row in db.execute("SELECT id, provider, billing_account FROM calls WHERE billing_provider IS NULL").fetchall():
        bp, label, kind = provider_table.normalize_billing_account(row["provider"], row["billing_account"])
        db.execute("UPDATE calls SET billing_provider=?, billing_account_label=?, billing_account_kind=? WHERE id=?",
                   (bp, label, kind, row["id"]))
        counts["calls"] += 1
    for row in db.execute("SELECT id, kind FROM programs WHERE unit_kind IS NULL").fetchall():
        unit_kind, owner_ref = program_unit_fields(row["id"], row["kind"])
        db.execute("UPDATE programs SET unit_kind=?, owner_ref=? WHERE id=?", (unit_kind, owner_ref, row["id"]))
        counts["programs"] += 1
    for row in db.execute("SELECT id, backend, program_root, seat_role, metadata, stamp_row, stamp_program, "
                          "attribution FROM sessions").fetchall():
        md = _json_dict(row["metadata"])
        native_id, is_subagent, agent_part = decompose_session_id(row["id"], row["backend"])
        agent_id = md.get("agent_id") if isinstance(md.get("agent_id"), str) and md.get("agent_id") else agent_part
        seat_role_id, seat_role_source, work_kind = resolve_session_role_fields(
            row["stamp_row"], row["seat_role"], source="backfill_h04")
        launched_by = md.get("launched_by") if isinstance(md.get("launched_by"), str) and md.get("launched_by") else None
        db.execute("UPDATE sessions SET native_id=?, is_subagent=?, agent_id=?, seat_role_id=?, seat_role_source=?, "
                   "work_kind=?, attribution_kind=?, attribution_source=?, launched_by=? WHERE id=?",
                   (native_id, is_subagent, agent_id, seat_role_id, seat_role_source, work_kind,
                    attribution_kind_of(row["program_root"]), attribution_source_of(row["stamp_program"],
                                                                                    row["attribution"]),
                    launched_by, row["id"]))
        counts["sessions"] += 1
    for row in db.execute("SELECT id, provider, window, raw FROM quota_readings").fetchall():
        typed = classify_quota_window(row["provider"], row["window"], _json_dict(row["raw"]))
        db.execute("UPDATE quota_readings SET meter_kind=?, window_kind=?, parent_window=?, rollup_kind=?, "
                   "window_scope_model=?, budget_period_kind=? WHERE id=?",
                   (typed["meter_kind"], typed["window_kind"], typed["parent_window"], typed["rollup_kind"],
                    typed["window_scope_model"], typed["budget_period_kind"], row["id"]))
        counts["quota_readings"] += 1
    counts["tap_observations"] = db.execute(
        "UPDATE tap_observations SET match_kind = CASE WHEN matched_call IS NULL THEN 'unmatched' "
        "WHEN substr(matched_call, 1, 4) = 'tap:' THEN 'supplemental' ELSE 'native' END "
        "WHERE match_kind IS NULL").rowcount
    # Legacy state tap:* cursors move into tap_state and the legacy rows STAY until retire_tap_files deletes their files.
    for row in db.execute("SELECT key, value FROM state WHERE substr(key, 1, 4) = 'tap:'").fetchall():
        data = _json_dict(row["value"])
        try:
            offset = int(data.get("offset") or 0)
            inode = int(data.get("inode") or 0)
            schema_v = int(data.get("schema_v") or data.get("schema") or 3)
        except (TypeError, ValueError):
            continue
        since = data.get("since")
        db.execute("INSERT OR IGNORE INTO tap_state(path, offset, inode, since, schema_v, updated_at) "
                   "VALUES (?,?,?,?,?,?)", (row["key"][4:], offset, inode, since, schema_v, now))
        counts["tap_state"] += 1
    return dict(counts)


# @beacon[
#   id=usage-db-store@migrate_v6,
#   slice_labels=opc-stores,opc-usage-store,
#   kind=ast,
#   comment=The one atomic schema-v6 migration: ONE BEGIN IMMEDIATE transaction adds the typed columns and tap_state, builds their indexes, backfills every pre-cutover row (billing split, program unit kind, session identity/seat role/attribution, quota window typing, tap match kind, legacy tap cursors) without rewriting one existing column, refreshes the shared views and stamps usage_schema_version=6; a mid-transaction failure rolls back every DDL and write, and a second run is a no-op.,
# ]
def migrate_v6(db: sqlite3.Connection) -> dict:
    """Apply the additive v6 schema and its one-time backfill atomically; idempotent once stamped."""
    if _v6_complete(db):
        return {"version": SCHEMA_VERSION, "migrated": False}
    import allocator_providers as provider_table

    started = time.time()
    if db.in_transaction:
        db.commit()          # our own BEGIN IMMEDIATE cannot start inside an implicit one
    old_isolation = db.isolation_level
    db.isolation_level = None
    try:
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute(TAP_STATE_SQL)
            for table, columns in V6_ADDED.items():
                if not _has_table(db, table):
                    continue
                have = _table_columns(db, table)
                for name, decl in columns.items():
                    if name not in have:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
            for statement in V6_INDEXES:
                db.execute(statement)
            counts = _backfill_v6(db, provider_table)
            _totals_views(db)
            _shared_views(db)
            state_put(db, SCHEMA_VERSION_KEY, SCHEMA_VERSION)
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    finally:
        db.isolation_level = old_isolation
    return {"version": SCHEMA_VERSION, "migrated": True, "seconds": round(time.time() - started, 2), **counts}


def state_get(db, key, default=None):
    row = db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def state_put(db, key, value):
    db.execute("INSERT INTO state VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, json.dumps(value, separators=(",", ":"))))


class LedgerConnection(sqlite3.Connection):
    """In-memory writer skip counts for receipts, not a second retention marker."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.folded_skips = Counter()


def fold_skip_counts(db):
    """A snapshot, so one build reports only its own skips on a reused connection."""
    return Counter(getattr(db, "folded_skips", {}))


def count_fold_skip(db, table, count=1):
    counts = getattr(db, "folded_skips", None)
    if counts is not None:
        counts[table] += count


def folded_mark(db, session_id):
    # History's facts writer also supports a turns-only fixture without sessions.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='sessions' AND type='table'").fetchone():
        return None
    session_id = "unattributed:usage" if session_id is None else session_id
    row = db.execute("SELECT folded_through FROM sessions WHERE id=?", (session_id,)).fetchone()
    return row[0] if row else None


def skip_folded(db, table, row, clock="timestamp"):
    """Leave both a retired source row and a retired existing identity untouched.

    Claude's call id is global, not session-scoped: a late fork claim or clock
    correction must not replace a protected row through a different owner.
    The selected clock is also the fold's selection clock for this table.
    """
    mark = folded_mark(db, row.get("session_id"))
    at = row.get(clock)
    retired = mark is not None and at is not None and at < mark
    if not retired:
        retired = db.execute(
            f"SELECT 1 FROM {table} r JOIN sessions s ON s.id=r.session_id "
            f"WHERE r.id=? AND r.{clock}<s.folded_through", (row["id"],)).fetchone() is not None
    if retired:
        count_fold_skip(db, table)
    return retired


def _upsert(db, table, row, columns):
    row = {k: v for k, v in row.items() if k in columns}
    keys = list(row)
    changed = [k for k in keys if k != "id"]
    if not changed:
        return db.execute(f"INSERT OR IGNORE INTO {table}(id) VALUES (?)", (row["id"],)).rowcount
    sql = (f"INSERT INTO {table}({','.join(keys)}) VALUES ({','.join('?' for _ in keys)}) "
           "ON CONFLICT(id) DO UPDATE SET " + ",".join(f"{k}=excluded.{k}" for k in changed) +
           " WHERE " + " OR ".join(f"{table}.{k} IS NOT excluded.{k}" for k in changed))
    return db.execute(sql, [row[k] for k in keys]).rowcount


# @beacon[
#   id=usage-db-store@upsert_call,
#   slice_labels=opc-stores,opc-provider-billing,opc-usage-store,
#   kind=ast,
#   comment=The shared call-write seam preserves folded rows and normalizes missing v6 billing fields through allocator_providers; a source revisit that omits billing_account fills only the provider and never erases the billing writer's account attribution, while pre-v6 calls tables remain supported.,
# ]
def upsert_call(db, row):
    """Write mutable call fields, filling v6 billing metadata only where the source supplies its account."""
    if skip_folded(db, "calls", row):
        return 0
    if "billing_provider" in _table_columns(db, "calls"):
        import allocator_providers

        row = dict(row)
        if "billing_account" in row:
            if any(key not in row for key in V6_CALL_COLUMNS):
                normalized = allocator_providers.normalize_billing_account(row.get("provider"), row["billing_account"])
                for key, value in zip(V6_CALL_COLUMNS, normalized):
                    row.setdefault(key, value)
            if row["billing_account"] is not None:
                row["billing_account"] = row["billing_account_label"]
        elif "provider" in row and "billing_provider" not in row:
            row["billing_provider"] = allocator_providers.normalize_billing_account(row["provider"], None)[0]
    return _upsert(db, "calls", row, CALL_COLUMNS)


def upsert_session(db, row):
    row = dict(row)
    if folded_mark(db, row["id"]) is not None:
        # Source classifiers may supply whole-life bounds derived only from
        # surviving source files. The fold's prefix and merged bounds are ours.
        row = {k: v for k, v in row.items() if k not in (
            "first_call", "last_call", "call_count", "folded_through",
            "folded_first_call", "folded_last_call", "folded_call_count")}
    if "native_id" not in row and row.get("id") is not None:
        # Every writer gets the typed identity from the id itself, so a later classify pass reads is_subagent
        # instead of scanning ids.
        native_id, is_subagent, agent_part = decompose_session_id(row["id"], row.get("backend"))
        row["native_id"] = native_id
        row["is_subagent"] = is_subagent
        if agent_part and not row.get("agent_id"):
            row["agent_id"] = agent_part
    return _upsert(db, "sessions", row, SESSION_COLUMNS)


def upsert_refusal(db, row):
    if skip_folded(db, "refusals", row):
        return 0
    return _upsert(db, "refusals", row, REFUSAL_COLUMNS)


def update_session_bounds(db, session_id=None):
    """Merge the fold's durable prefix with live suffix bounds, without accumulating twice."""
    suffix = " AND c.session_id=?" if session_id is not None else ""
    prefix = " AND id=?" if session_id is not None else ""
    db.execute("""WITH pieces AS (
        SELECT c.session_id AS id, min(c.timestamp) AS first_at,
               max(c.timestamp) AS last_at, count(*) AS n
        FROM calls c LEFT JOIN sessions s ON s.id=c.session_id
        WHERE (s.folded_through IS NULL OR c.timestamp>=s.folded_through)""" + suffix + """
        GROUP BY c.session_id
        UNION ALL
        SELECT id,folded_first_call,folded_last_call,folded_call_count
        FROM sessions WHERE folded_call_count>0""" + prefix + """
    ), bounds AS (
        SELECT id,min(first_at) AS first_at,max(last_at) AS last_at,sum(n) AS n
        FROM pieces GROUP BY id
    ) UPDATE sessions SET
        first_call=(SELECT first_at FROM bounds WHERE bounds.id=sessions.id),
        last_call=(SELECT last_at FROM bounds WHERE bounds.id=sessions.id),
        call_count=(SELECT n FROM bounds WHERE bounds.id=sessions.id)
        WHERE id IN (SELECT id FROM bounds)""", (session_id, session_id) if session_id is not None else ())
