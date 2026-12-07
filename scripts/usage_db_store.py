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
import sqlite3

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
        component_basis TEXT, rules TEXT, labelled_at REAL)""",
    "CREATE INDEX IF NOT EXISTS session_lines_program ON session_lines(program_root, line)",
)


# @beacon[
#   id=usage-db-store@connect,
#   slice_labels=opc-basic,opc-stores,
#   kind=ast,
#   comment=Opens and maintains only the independent ledger, including per-session fold marks and durable call bounds. Adds missing columns and tables and rebuilds query views without touching source databases; writer skip counts are connection-local receipt evidence, never fold progress.,
# ]
def connect(path: Path = DEFAULT_DB) -> sqlite3.Connection:
    path = path.expanduser().resolve()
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
            status TEXT, source TEXT, raw TEXT);
        CREATE TABLE IF NOT EXISTS prices (
            provider TEXT, model TEXT, token_class TEXT, period TEXT,
            context_min INTEGER DEFAULT 0, unit TEXT, per_tokens INTEGER,
            rate REAL, source TEXT, observed_at REAL,
            PRIMARY KEY (provider, model, token_class, period, context_min));
        CREATE TABLE IF NOT EXISTS tap_observations (
            id TEXT PRIMARY KEY, session_id TEXT, timestamp REAL, response_id TEXT,
            service_tier TEXT, model TEXT, payload TEXT, matched_call TEXT);
        CREATE INDEX IF NOT EXISTS calls_timestamp ON calls(timestamp);
        CREATE INDEX IF NOT EXISTS calls_session_time ON calls(session_id, timestamp);
        CREATE INDEX IF NOT EXISTS calls_response ON calls(response_id);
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
    return db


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
    """Add ledger columns a database created before them does not have. Never drops or rewrites a row."""
    for table, columns in (("sessions", SESSION_COLUMNS), ("calls", CALL_COLUMNS), ("refusals", REFUSAL_COLUMNS)):
        have = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for name, decl in columns.items():
            if name not in have:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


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


def upsert_call(db, row):
    if skip_folded(db, "calls", row):
        return 0
    return _upsert(db, "calls", row, CALL_COLUMNS)


def upsert_session(db, row):
    if folded_mark(db, row["id"]) is not None:
        # Source classifiers may supply whole-life bounds derived only from
        # surviving source files. The fold's prefix and merged bounds are ours.
        row = {k: v for k, v in row.items() if k not in (
            "first_call", "last_call", "call_count", "folded_through",
            "folded_first_call", "folded_last_call", "folded_call_count")}
    return _upsert(db, "sessions", row, SESSION_COLUMNS)


def upsert_refusal(db, row):
    if skip_folded(db, "refusals", row):
        return 0
    return _upsert(db, "refusals", row, REFUSAL_COLUMNS)


def update_session_bounds(db):
    """Merge the fold's durable prefix with live suffix bounds, without accumulating twice."""
    db.execute("""WITH pieces AS (
        SELECT c.session_id AS id, min(c.timestamp) AS first_at,
               max(c.timestamp) AS last_at, count(*) AS n
        FROM calls c LEFT JOIN sessions s ON s.id=c.session_id
        WHERE s.folded_through IS NULL OR c.timestamp>=s.folded_through
        GROUP BY c.session_id
        UNION ALL
        SELECT id,folded_first_call,folded_last_call,folded_call_count
        FROM sessions WHERE folded_call_count>0
    ), bounds AS (
        SELECT id,min(first_at) AS first_at,max(last_at) AS last_at,sum(n) AS n
        FROM pieces GROUP BY id
    ) UPDATE sessions SET
        first_call=(SELECT first_at FROM bounds WHERE bounds.id=sessions.id),
        last_call=(SELECT last_at FROM bounds WHERE bounds.id=sessions.id),
        call_count=(SELECT n FROM bounds WHERE bounds.id=sessions.id)
        WHERE id IN (SELECT id FROM bounds)""")
