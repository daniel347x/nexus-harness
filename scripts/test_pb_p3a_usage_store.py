"""Acceptance tests for the usage store's declared v7 schema (AT-PB05, AT-PB06 usage-store core).

Contract: schema v7 is stamped in `PRAGMA user_version` and checked once on every open. A brand-new empty file is
created at v7 atomically; an existing file at any other version is written to by neither a writable nor a read-only
open until `migrate_v7` is run. That explicit one-shot migration is atomic and idempotent: it drops the deprecated
program, line and session columns (`programs.kind`, `session_lines.program_shape`, `session_lines.launched_quick`,
`sessions.folded_through`), adds the v7 finality/order-closure columns and the `ingest_sessions`/`ingest_files`
tables, rebuilds the shared views and stamps user_version = 7. Values in the columns that stay are never rewritten.

The fixture is a ledger as the v6 build left it: v7's own declarations for the tables the two schemas share, the v6
shapes of the tables v7 breaks, the v6-only `turns_ingest_state` table, and no `ingest_sessions`/`ingest_files`."""
from __future__ import annotations

import inspect
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import usage_db_store as store  # noqa: E402

V7_SESSION_ADDED = ("requested_model", "login", "started_at", "close_requested_at")
V7_CALL_ADDED = ("file_path", "message_id", "call_kind", "is_final", "order_closed", "final_reason")
V6_TURNS = {
    "id": "TEXT PRIMARY KEY", "session_id": "TEXT NOT NULL", "at": "REAL NOT NULL", "input_id": "TEXT",
    "kind": "TEXT NOT NULL", "kind_source": "TEXT NOT NULL", "sender": "TEXT", "sender_kind": "TEXT",
    "absorbed": "TEXT NOT NULL", "leg": "INTEGER", "leg_source": "TEXT", "leg_check": "TEXT",
    "stamp_row": "TEXT", "source": "TEXT", "socket": "TEXT", "line": "TEXT",
}
V6_TOOL_CALLS = {
    "id": "TEXT PRIMARY KEY", "session_id": "TEXT NOT NULL", "call_id": "TEXT NOT NULL", "call_row": "TEXT",
    "tool": "TEXT NOT NULL", "input": "TEXT", "started_at": "REAL", "ended_at": "REAL", "background": "INTEGER",
    "run_id": "TEXT", "notice_at": "REAL", "class": "TEXT", "class_rules": "TEXT", "edited_paths": "TEXT",
    "exit_status": "TEXT", "exit_code": "INTEGER", "source": "TEXT", "waits_on_kind": "TEXT", "waits_on": "TEXT",
}
SNAPSHOT_TABLES = ("calls", "sessions", "programs", "session_lines", "turns", "tool_calls", "quota_readings",
                   "tap_observations", "daily")


def _v6_sessions() -> dict:
    columns = {k: v for k, v in store.SESSION_COLUMNS.items() if k not in V7_SESSION_ADDED}
    columns["folded_through"] = "REAL"
    columns["seat_role_source"] = (
        "TEXT CHECK(seat_role_source IS NULL OR seat_role_source IN "
        "('stamp_row','birth_label','legacy_role','backfill_h04'))"
    )
    return columns


def _v6_calls() -> dict:
    return {k: v for k, v in store.CALL_COLUMNS.items() if k not in V7_CALL_ADDED}


def _snapshot(db: sqlite3.Connection) -> dict:
    db.row_factory = sqlite3.Row
    out = {}
    for table in SNAPSHOT_TABLES:
        order = {"daily": " ORDER BY day", "session_lines": " ORDER BY session_id"}.get(table, " ORDER BY id")
        out[table] = [dict(r) for r in db.execute(f"SELECT * FROM {table}{order}")]
    return out


def _create_v6_db(path: Path) -> dict:
    """A ledger as the v6 build left it, with data in every table v7 migrates; returns its pre-migration rows."""
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    # v7's own declarations for the shared tables, then the v6 shapes of the tables v7 breaks.
    store._create_v7_schema(db)
    for view in ("usage_totals", "usage_ledger_calls", "call_details", "session_rows", "refusal_details"):
        db.execute(f"DROP VIEW IF EXISTS {view}")
    db.execute("DROP TABLE ingest_sessions")
    db.execute("DROP TABLE ingest_files")
    db.execute(
        """CREATE TABLE turns_ingest_state (session_id TEXT PRIMARY KEY, source TEXT NOT NULL,
           signature TEXT, built_at REAL, turns INTEGER, tool_calls INTEGER)"""
    )
    store._rebuild_table_dropping(db, "sessions", _v6_sessions())
    store._rebuild_table_dropping(db, "programs", {
        "id": "TEXT PRIMARY KEY", "name": "TEXT", "kind": "TEXT", "attribution": "TEXT",
        "unit_kind": store.PROGRAM_COLUMNS["unit_kind"], "owner_ref": "TEXT",
    })
    store._rebuild_table_dropping(db, "session_lines", {
        "session_id": "TEXT PRIMARY KEY", "program_root": "TEXT", "program_shape": "TEXT",
        "launched_quick": "INTEGER", "line": "TEXT", "line_basis": "TEXT", "serves": "TEXT",
        "kind": "TEXT", "kind_basis": "TEXT", "component": "TEXT", "component_basis": "TEXT",
        "rules": "TEXT", "labelled_at": "REAL", "leg_number": "INTEGER",
    })
    store._rebuild_table_dropping(db, "turns", V6_TURNS)
    store._rebuild_table_dropping(db, "tool_calls", V6_TOOL_CALLS)

    old_day = 1_700_000_000.0 - (1_700_000_000.0 % 86400)
    t_recent = old_day + 40 * 86400 + 3600

    db.executemany("INSERT INTO programs(id, name, kind, attribution, unit_kind, owner_ref) VALUES (?,?,?,?,?,?)",
                   [("[ap:ABC123]", "Demo Program", "program", "Launch stamp program", "program", "[ap:ABC123]"),
                    ("lane:allocator", "Allocator", "lane", "Birth-stamped accounting owner", "lane", "allocator"),
                    ("manager:mgr1", "Manager-Session-100", "manager", "Manager root", "manager", "mgr1")])
    db.executemany(
        "INSERT INTO sessions(id, backend, program_root, seat_role, agent, provider, model, first_call, last_call, "
        "attribution, title, folded_through, folded_call_count, call_count, stamp_v, stamp_row, stamp_program) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("cc-11111111-1111-4111-8111-111111111111", "claude", "[ap:ABC123]", "implementer",
             "quick-opus55-high", "anthropic", "claude-opus-5-5", t_recent, t_recent + 60,
             "Launch stamp program; verified", "Impl Leg 1", t_recent - 500, 2, 1, 1, "IMPL.primary", "[ap:ABC123]"),
            ("ses_go_old", "opencode", "lane:allocator", "quick worker", "quick-ds41go-flash", "opencode-go",
             "deepseek-v4.1-flash", old_day + 100, old_day + 200, "Birth-stamped accounting owner", "Go old",
             t_recent - 900, 1, 2, None, None, None),
        ],
    )
    db.execute(
        "INSERT INTO session_lines(session_id, program_root, program_shape, launched_quick, line, line_basis, "
        "kind, rules) VALUES (?,?,?,?,?,?,?,?)",
        ("ses_go_old", "lane:allocator", "lane", 1, "lane:allocator", "lane: one line", "quick worker", "l1"),
    )
    db.executemany(
        "INSERT INTO calls(id, session_id, timestamp, provider, model, input_uncached, cache_read, cache_write, "
        "output, reasoning, context_tokens, source, billing_account, billing_provider, billing_account_label, "
        "billing_account_kind, billing_evidence, usage_known, api_proxy_usd) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("opencode:c_go_1", "ses_go_old", old_day + 100, "opencode-go", "deepseek-v4.1-flash",
             100, 200, 0, 50, 0, 300, "opencode", "go", "opencode-go", "go", "credential_key",
             "billing-identity", 1, 0.05),
            ("opencode:c_go_2", "ses_go_old", old_day + 150, "opencode-go", "deepseek-v4.1-flash",
             100, 200, 0, 50, 0, 300, "opencode", "cred_go123", "opencode-go", "cred_go123", "credential_key",
             "billing-identity", 1, 0.05),
            ("opencode:c_oai_1", "cc-11111111-1111-4111-8111-111111111111", t_recent, "openai", "gpt-6.2-sol",
             500, 1000, 0, 100, 50, 1500, "opencode", "work", "openai", "work", "multi_login",
             "billing-identity", 1, 0.25),
        ],
    )
    db.executemany(
        "INSERT INTO quota_readings(id, sampled_at, observed_at, provider, account, window, unit, used, "
        "limit_value, remaining, used_percent, resets_at, age_seconds, status, source, raw, meter_kind, window_kind, "
        "parent_window, rollup_kind, window_scope_model, budget_period_kind) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("q_weekly", t_recent, t_recent, "claude", "personal", "weekly", "percent", 20.0, 100.0, 80.0, 20.0,
             t_recent + 86400, 0.0, "ok", "oc.sh usage --json", "{}", "window", "weekly", None, "general", None,
             "weekly"),
            ("q_bal", t_recent, t_recent, "openrouter", "main", "balance:prepaid", "usd", 10.0, 100.0, 90.0, 10.0,
             None, 0.0, "ok", "oc.sh usage --json", "{}", "balance", "prepaid", None, "balance", None, "lifetime"),
        ],
    )
    db.executemany(
        "INSERT INTO tap_observations(id, session_id, timestamp, response_id, service_tier, model, payload, "
        "matched_call, match_kind) VALUES (?,?,?,?,?,?,?,?,?)",
        [("t_unm", "ses_x", t_recent, "resp_unm", None, "gpt-6.2-sol", "{}", None, "unmatched"),
         ("t_sup", "ses_x", t_recent, "resp_sup", None, "gpt-6.2-sol", "{}", "tap:resp_sup", "supplemental")],
    )
    db.execute("INSERT INTO tap_state(path, offset, inode, since, schema_v, updated_at) VALUES (?,?,?,?,?,?)",
               ("/tmp/openai-usage-2026-12-01.jsonl", 512, 9999, t_recent - 100, 3, t_recent))
    db.execute("INSERT INTO session_rows_read(session_id, codebook, code, code_basis, imported_from, imported_at) "
               "VALUES ('ses_go_old', 't3', 'MGR_TOOL', 'rule', 'taxonomy.sqlite', 1.0)")
    db.execute("INSERT INTO daily(day, provider, model, program_root, seat_role, billing_account, calls, "
               "api_proxy_usd) VALUES (?,?,?,?,?,?,?,?)",
               (old_day, "opencode-go", "deepseek-v4.1-flash", "lane:allocator", "quick worker", "go", 3.0, 0.15))
    db.execute("INSERT INTO turns_ingest_state(session_id, source, signature, built_at, turns, tool_calls) "
               "VALUES ('cc-x', 'claude', 'sig', 1.0, 2, 3)")
    db.execute("INSERT INTO turns(id, session_id, at, input_id, kind, kind_source, absorbed, source) "
               "VALUES ('cc-x:turn:0', 'cc-x', ?, 'u1', 'launch', 'structural', 'first', 'live')", (t_recent,))
    db.execute("INSERT INTO tool_calls(id, session_id, call_id, call_row, tool, input, source) "
               "VALUES ('cc-x:tool:t1', 'cc-x', 't1', 'claude:m1', 'Bash', '{}', 'live')")
    db.commit()
    db.execute("PRAGMA user_version = 6")
    store.state_put(db, store.SCHEMA_VERSION_KEY, 6)
    db.commit()
    snap = _snapshot(db)
    db.close()
    return snap


def _schema_version(db: sqlite3.Connection) -> int:
    return int(db.execute("PRAGMA user_version").fetchone()[0] or 0)


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


@pytest.fixture
def v6_ledger(tmp_path: Path):
    path = tmp_path / "usage.sqlite"
    return path, _create_v6_db(path)


def test_at_pb05_v7_open_refuses_a_v6_ledger_and_migrate_v7_is_atomic_and_idempotent(v6_ledger, tmp_path,
                                                                                    monkeypatch):
    """AT-PB05 & AT-PB06: an existing ledger at another version is refused until `migrate_v7`; that migration is
    atomic (a mid-transaction crash rolls back completely) and idempotent, drops the deprecated columns, adds the
    v7 finality/order-closure columns and the ingest tables, rebuilds the views, and rewrites no kept value."""
    v6_path, snap = v6_ledger
    for opener in (lambda: store.connect(v6_path), lambda: store.connect(v6_path, readonly=True)):
        with pytest.raises(store.UsageSchemaMismatchError) as refused:
            opener()
        assert "expected user_version=7, found 6" in str(refused.value)

    # 1. Atomicity: a crash after the breaking drops rolls the whole migration back.
    crash_path = tmp_path / "usage_crash.sqlite"
    shutil.copy2(v6_path, crash_path)
    real = store._create_v7_schema

    def boom(db, *args, **kwargs):
        raise RuntimeError("injected mid-tx crash during migrate_v7")

    crash = sqlite3.connect(crash_path)
    monkeypatch.setattr(store, "_create_v7_schema", boom)
    with pytest.raises(RuntimeError, match="injected mid-tx crash"):
        store.migrate_v7(crash)
    monkeypatch.setattr(store, "_create_v7_schema", real)
    assert _schema_version(crash) == 6
    assert "kind" in _columns(crash, "programs"), "aborted migrate_v7 must restore programs.kind"
    assert "program_shape" in _columns(crash, "session_lines")
    assert "ingest_sessions" not in {r[0] for r in crash.execute("SELECT name FROM sqlite_master")}
    assert crash.execute("SELECT count(*) FROM calls").fetchone()[0] == 3
    crash.close()

    # 2. The full migration, then a clean second run.
    db = sqlite3.connect(v6_path)
    db.row_factory = sqlite3.Row
    first = store.migrate_v7(db)
    assert (first["version"], first["migrated"]) == (7, True)
    assert _schema_version(db) == 7
    assert store.migrate_v7(db) == {"version": 7, "migrated": False}
    assert _schema_version(db) == 7

    # 3. The breaking drops are gone and every kept value is untouched.
    dropped = {"programs": ("kind",), "session_lines": ("program_shape", "launched_quick"),
               "sessions": ("folded_through",)}
    for table, gone_columns in dropped.items():
        for gone in gone_columns:
            assert gone not in _columns(db, table), f"{table}.{gone} must be dropped by migrate_v7"
    for before in snap["calls"]:
        after = dict(db.execute("SELECT * FROM calls WHERE id=?", (before["id"],)).fetchone())
        for col, val in before.items():
            assert after[col] == val, f"kept calls.{col} mutated on {before['id']}"
        # The new finality columns default every pre-v7 row to final.
        assert (after["is_final"], after["order_closed"]) == (1, 1)
        assert after["final_reason"] is None and after["file_path"] is None
    for before in snap["sessions"]:
        after = dict(db.execute("SELECT * FROM sessions WHERE id=?", (before["id"],)).fetchone())
        for col, val in before.items():
            if col in after:
                assert after[col] == val, f"kept sessions.{col} mutated on {before['id']}"
        for added in V7_SESSION_ADDED:
            assert added in after and after[added] is None
    for table in ("programs", "quota_readings", "tap_observations", "turns", "tool_calls", "session_lines"):
        key = "session_id" if table == "session_lines" else "id"
        for before in snap[table]:
            after = dict(db.execute(f"SELECT * FROM {table} WHERE {key}=?", (before[key],)).fetchone())
            for col, val in before.items():
                if col in after:
                    assert after[col] == val, f"kept {table}.{col} mutated on {before[key]}"
    assert [tuple(r) for r in db.execute("SELECT * FROM daily")] == [tuple(r.values()) for r in snap["daily"]]
    assert tuple(db.execute("SELECT offset, inode FROM tap_state").fetchone()) == (512, 9999)

    # 4. The v7 tables and views exist, and the read-row view is rebuilt over the imported rows.
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
    assert {"ingest_sessions", "ingest_files"} <= names
    assert {"usage_totals", "usage_ledger_calls", "call_details", "session_rows", "refusal_details"} <= names
    assert {"session_id", "engine", "discovered_at", "settled_at", "mark_message_id", "mark_cursor_next",
            "fold_anchor_id"} <= _columns(db, "ingest_sessions")
    assert {"session_id", "path", "byte_offset", "last_uuid", "updated_at"} <= _columns(db, "ingest_files")
    assert tuple(db.execute("SELECT row_code, row_source FROM session_rows WHERE session_id='ses_go_old'").fetchone()) \
        == ("MGR_TOOL", "read")

    # 5. v7's own CHECKs refuse what they name, and the seat-role source now admits Room.
    db.execute("INSERT INTO sessions(id, backend, seat_role_source) VALUES ('ses_room', 'opencode', 'room')")
    for statement in (
        "INSERT INTO sessions(id, is_subagent) VALUES ('bad_sub', 2)",
        "INSERT INTO sessions(id, work_kind) VALUES ('bad_wk', 'invalid_kind')",
        "INSERT INTO sessions(id, attribution_kind) VALUES ('bad_ak', 'invalid_kind')",
        "INSERT INTO calls(id, session_id, timestamp, billing_account_kind) VALUES ('bad_c', 'ses_go_old', 1.0, 'bogus')",
        "INSERT INTO quota_readings(id, meter_kind) VALUES ('bad_q1', 'bogus')",
        "INSERT INTO quota_readings(id, rollup_kind) VALUES ('bad_q2', 'bogus')",
        "INSERT INTO tap_observations(id, match_kind) VALUES ('bad_t', 'bogus')",
        "INSERT INTO turns(id, session_id, at, kind, kind_source, absorbed, is_final) "
        "VALUES ('bad_turn', 'x', 1.0, 'launch', 'structural', 'first', 2)",
        "INSERT INTO ingest_sessions(session_id, engine, discovered_at) VALUES ('bad_ingest', 'pty', 1.0)",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(statement)
    db.rollback()
    db.close()


def test_at_pb05_readonly_connect_is_v7_only_and_never_writes(v6_ledger, tmp_path):
    """AT-PB05 (C12/C17): a read-only open refuses a non-v7 file without DDL, and a v7 file opens query_only with
    busy_timeout=60000; `usage_db_quota._connect` never migrates and inherits the same timeout."""
    import usage_db_quota as quota

    v6_path, _snap = v6_ledger
    assert "readonly" in inspect.signature(store.connect).parameters
    with pytest.raises(store.UsageSchemaMismatchError):
        quota._connect(v6_path)

    db_path = tmp_path / "live" / "usage.sqlite"
    db_path.parent.mkdir()
    writer = store.connect(db_path)
    try:
        writer.execute("INSERT INTO calls(id, session_id, timestamp) VALUES ('c1', 's1', 1.0)")
        writer.commit()
    finally:
        writer.close()
    c = sqlite3.connect(db_path)
    c.execute("PRAGMA journal_mode=DELETE")
    c.close()

    os.chmod(db_path, 0o444)
    os.chmod(db_path.parent, 0o555)
    try:
        conn = store.connect(db_path, readonly=True)
        try:
            assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
            assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 60000
            assert conn.execute("SELECT count(*) FROM calls").fetchone()[0] == 1
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("CREATE TABLE should_fail(x INT)")
        finally:
            conn.close()
    finally:
        os.chmod(db_path.parent, 0o755)
        os.chmod(db_path, 0o644)

    qconn, owned = quota._connect(db_path)
    try:
        assert owned is True
        assert qconn.execute("PRAGMA busy_timeout").fetchone()[0] == 60000
    finally:
        qconn.close()

    # A brand-new file is created at v7 in one atomic transaction, and a second open is a plain read.
    fresh = tmp_path / "fresh" / "usage.sqlite"
    fresh.parent.mkdir()
    db = store.connect(fresh)
    try:
        assert _schema_version(db) == 7
        assert {"ingest_sessions", "ingest_files", "turns", "tool_calls"} <= {
            r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        db.close()
    store.connect(fresh).close()


def test_at_pb06_typed_quota_rows_tap_state_and_refusal_defaults(tmp_path):
    """AT-PB06 (PB-P3a): _rows_from_reading populates typed quota_readings columns; ingest_tap writes tap_state +
    tap_observations.match_kind; usage_db_refusals uses transport_routes.route_providers()."""
    import allocator_providers as ap
    import transport_routes as tr
    import usage_db_quota as quota
    import usage_db_refusals as refusals
    import usage_db_sources as sources

    reading = {
        "provider": "claude",
        "account": {"label": "personal"},
        "observed_at": "2026-12-11T10:00:00Z",
        "status": "ok",
        "source": "oc.sh usage --json",
        "windows": [
            {"id": "weekly", "kind": "weekly", "scope": "account", "seconds": 604800, "unit": "percent",
             "percent_used": 25.0},
            {"id": "weekly:fable", "kind": "weekly", "scope": "model", "model": "fable", "seconds": 604800,
             "unit": "percent", "percent_used": 12.0},
        ],
        "balances": [
            {"id": "extra", "kind": "prepaid", "currency": "usd", "total": 100.0, "used": 20.0, "remaining": 80.0},
        ],
    }
    rows = quota._rows_from_reading(reading, "oc.sh usage --json", sampled_at=1_797_000_000.0)
    by_w = {r["window"]: r for r in rows}
    assert by_w["weekly"]["meter_kind"] == "window"
    assert by_w["weekly"]["rollup_kind"] == "general"
    assert by_w["weekly"]["budget_period_kind"] == "weekly"
    assert by_w["weekly:fable"]["meter_kind"] == "window"
    assert by_w["weekly:fable"]["rollup_kind"] == "model_scoped"
    assert by_w["weekly:fable"]["parent_window"] == "weekly"
    assert by_w["weekly:fable"]["window_scope_model"] == "fable"
    assert by_w["balance:extra"]["meter_kind"] == "balance"
    assert by_w["balance:extra"]["rollup_kind"] == "balance"

    db_path = tmp_path / "tap_test.sqlite"
    tap_file = tmp_path / "openai-usage-2026-12-11.jsonl"
    now = 1_797_000_000.0
    line = {
        "schema": 2,
        "observed_at_ms": int(now * 1000),
        "session_id": "ses_tap_only",
        "response_id": "resp_tap_01",
        "model": "openai/gpt-6.2-sol",
        "usage": {"input_tokens": 1000, "cached_tokens": 500, "output_tokens": 100, "reasoning_tokens": 20},
    }
    stray = {**line, "response_id": "resp_tap_stray"}
    tap_file.write_text(json.dumps(line) + "\n" + json.dumps(stray) + "\n", encoding="utf-8")
    with store.connect(db_path) as db:
        # The one join v7 allows: an exact calls.response_id, written by the OpenCode source.
        db.execute("INSERT INTO calls(id, session_id, timestamp, source, response_id) VALUES (?,?,?,?,?)",
                   ("opencode:msg_tap", "ses_tap_only", now - 10, "opencode", "resp_tap_01"))
        sources.ingest_tap(db, tap_file, now - 3600, now + 3600)
        db.commit()
        ts = db.execute("SELECT * FROM tap_state WHERE path=?", (str(tap_file),)).fetchone()
        assert ts is not None and ts["offset"] == tap_file.stat().st_size
        obs = {r["response_id"]: dict(r) for r in db.execute("SELECT * FROM tap_observations")}
        assert (obs["resp_tap_01"]["matched_call"], obs["resp_tap_01"]["match_kind"]) == ("opencode:msg_tap", "native")
        assert (obs["resp_tap_stray"]["matched_call"], obs["resp_tap_stray"]["match_kind"]) == (None, "unmatched")

    assert not hasattr(refusals, "SINGLE_ACCOUNT"), "usage_db_refusals.SINGLE_ACCOUNT must be deleted"
    assert refusals.ROUTE_PROVIDER == tr.route_providers()
    assert ap.single_account_map(include_refusal_defaults=True)["opencode-go"] == "main"
