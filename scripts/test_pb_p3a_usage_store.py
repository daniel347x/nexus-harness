"""Immutable acceptance tests for Tail Packet 1 PB-P3a (AT-PB05, AT-PB06 usage-store core).

Contract: LOCKED UnitBrief [ap:98DI74] rev 4 §2 (W6-Usage-Store core schema v6, read-only connect,
busy_timeout=60000, atomic BEGIN IMMEDIATE migrate_v6, pre-cutover B4/horizon immutability,
typed ingest & tap_state).
"""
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


def _create_pre_v6_db(path: Path) -> dict:
    """Create a realistic pre-v6 usage.sqlite fixture (matching v5 schema, zero v6 columns)."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        CREATE TABLE programs (
            id TEXT PRIMARY KEY, name TEXT, kind TEXT, attribution TEXT
        );
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY, backend TEXT, program_root TEXT, conductor_number INTEGER,
            seat_role TEXT, agent TEXT, provider TEXT, model TEXT, thinking_level TEXT,
            parent_session TEXT, socket TEXT, first_call REAL, last_call REAL,
            fork_parent TEXT, fork_point TEXT, billing_account TEXT, billing_epoch TEXT,
            attribution TEXT, title TEXT, metadata TEXT, registry_row TEXT, role_evidence TEXT,
            loaded_context INTEGER, act_kind TEXT, phase_flag TEXT,
            stamp_v INTEGER, stamp_row TEXT, stamp_row_by TEXT, stamp_launcher TEXT,
            stamp_program TEXT, stamp_socket TEXT,
            folded_through REAL, folded_first_call REAL, folded_last_call REAL,
            folded_call_count INTEGER NOT NULL DEFAULT 0, call_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE calls (
            id TEXT PRIMARY KEY, session_id TEXT NOT NULL, timestamp REAL NOT NULL,
            step_index INTEGER, provider TEXT, model TEXT, thinking_level TEXT,
            input_uncached INTEGER, cache_read INTEGER, cache_write INTEGER,
            output INTEGER, reasoning INTEGER, context_tokens INTEGER,
            tool_count INTEGER, tool_names TEXT, duration_ms REAL,
            streamed_duration_ms REAL, first_output_ms REAL, source TEXT, response_id TEXT,
            service_tier TEXT, billing_account TEXT, billing_epoch TEXT,
            billing_evidence TEXT, finish TEXT, error_code TEXT,
            source_cost_usd REAL, usage_known INTEGER, peak INTEGER,
            glm_credits REAL, glm_peak_credits REAL, glm_offpeak_credits REAL,
            api_proxy_usd REAL, source_updated_at REAL,
            phase TEXT, phase_n INTEGER, activity TEXT, segment_id TEXT,
            model_start REAL, model_end REAL
        );
        CREATE TABLE refusals (
            id TEXT PRIMARY KEY, timestamp REAL NOT NULL, provider TEXT, account TEXT,
            route TEXT, http_status INTEGER, provider_code TEXT, kind TEXT,
            session_id TEXT, model TEXT, retried INTEGER, retry_attempts INTEGER,
            retry_wait_s REAL, seat_failed INTEGER, source TEXT, reason TEXT, detail TEXT
        );
        CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE builds (
            id INTEGER PRIMARY KEY, started_at REAL, completed_at REAL, since REAL,
            until REAL, program TEXT, receipt TEXT
        );
        CREATE TABLE quota_readings (
            id TEXT PRIMARY KEY, sampled_at REAL, observed_at REAL, provider TEXT,
            account TEXT, window TEXT, unit TEXT, used REAL, limit_value REAL,
            remaining REAL, used_percent REAL, resets_at REAL, age_seconds REAL,
            status TEXT, source TEXT, raw TEXT
        );
        CREATE TABLE quota_samples (
            reading_id TEXT NOT NULL, sampled_at REAL NOT NULL, source TEXT NOT NULL,
            PRIMARY KEY (reading_id, sampled_at, source)
        );
        CREATE TABLE prices (
            provider TEXT, model TEXT, token_class TEXT, period TEXT,
            context_min INTEGER DEFAULT 0, unit TEXT, per_tokens INTEGER,
            rate REAL, source TEXT, observed_at REAL,
            PRIMARY KEY (provider, model, token_class, period, context_min)
        );
        CREATE TABLE tap_observations (
            id TEXT PRIMARY KEY, session_id TEXT, timestamp REAL, response_id TEXT,
            service_tier TEXT, model TEXT, payload TEXT, matched_call TEXT
        );
        CREATE TABLE session_lines (
            session_id TEXT PRIMARY KEY, program_root TEXT, program_shape TEXT,
            launched_quick INTEGER, line TEXT, line_basis TEXT, serves TEXT,
            kind TEXT, kind_basis TEXT, component TEXT, component_basis TEXT,
            rules TEXT, labelled_at REAL
        );
        CREATE TABLE turns (
            id TEXT PRIMARY KEY, session_id TEXT NOT NULL, at REAL NOT NULL,
            input_id TEXT, kind TEXT NOT NULL, kind_source TEXT NOT NULL,
            sender TEXT, sender_kind TEXT, absorbed TEXT NOT NULL,
            leg INTEGER, leg_source TEXT, leg_check TEXT, stamp_row TEXT,
            source TEXT, socket TEXT, line TEXT
        );
        CREATE TABLE tool_calls (
            id TEXT PRIMARY KEY, session_id TEXT NOT NULL, call_id TEXT NOT NULL,
            call_row TEXT, tool TEXT NOT NULL, input TEXT, started_at REAL,
            ended_at REAL, background INTEGER, run_id TEXT, notice_at REAL,
            class TEXT, class_rules TEXT, edited_paths TEXT, exit_status TEXT,
            exit_code INTEGER, source TEXT, waits_on_kind TEXT, waits_on TEXT
        );
        CREATE TABLE turns_ingest_state (
            session_id TEXT PRIMARY KEY, source TEXT NOT NULL, signature TEXT,
            built_at REAL, turns INTEGER, tool_calls INTEGER
        );
        CREATE TABLE daily (
            day REAL NOT NULL, provider TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
            program_root TEXT NOT NULL DEFAULT '', seat_role TEXT NOT NULL DEFAULT '',
            billing_account TEXT NOT NULL DEFAULT '',
            calls REAL NOT NULL DEFAULT 0, turns REAL NOT NULL DEFAULT 0,
            tool_calls REAL NOT NULL DEFAULT 0, tap_observations REAL NOT NULL DEFAULT 0,
            refusals REAL NOT NULL DEFAULT 0, call_tools REAL NOT NULL DEFAULT 0,
            input_uncached REAL NOT NULL DEFAULT 0, cache_read REAL NOT NULL DEFAULT 0,
            cache_write REAL NOT NULL DEFAULT 0, output REAL NOT NULL DEFAULT 0,
            reasoning REAL NOT NULL DEFAULT 0, reasoning_null REAL NOT NULL DEFAULT 0,
            unknown_usage REAL NOT NULL DEFAULT 0, unpriced_calls REAL NOT NULL DEFAULT 0,
            context_tokens REAL NOT NULL DEFAULT 0, context_count REAL NOT NULL DEFAULT 0,
            no_start REAL NOT NULL DEFAULT 0, long_calls REAL NOT NULL DEFAULT 0,
            model_seconds REAL NOT NULL DEFAULT 0, unmatched_tap_count REAL NOT NULL DEFAULT 0,
            source_cost_usd REAL, api_proxy_usd REAL, glm_credits REAL,
            glm_peak_credits REAL, glm_offpeak_credits REAL,
            first_call REAL, last_call REAL, first_allowance REAL, last_allowance REAL,
            first_at REAL, last_at REAL,
            narrow_calls TEXT NOT NULL DEFAULT '[]', refusal_counts TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY (day, provider, model, program_root, seat_role, billing_account)
        );
        """
    )

    old_day = 1_700_000_000.0 - (1_700_000_000.0 % 86400)
    t_recent = old_day + 40 * 86400 + 3600

    # Programs
    conn.executemany(
        "INSERT INTO programs(id, name, kind, attribution) VALUES (?,?,?,?)",
        [
            ("[ap:ABC123]", "Demo Program", "program", "Launch stamp program"),
            ("lane:allocator", "Allocator", "lane", "Birth-stamped accounting owner"),
            ("manager:mgr1", "Manager-Session-100", "manager", "Manager root"),
        ],
    )

    # Sessions (including subagent, stranded quick_worker, stamped IMPL.primary, metadata launched_by)
    conn.executemany(
        "INSERT INTO sessions("
        "id, backend, program_root, seat_role, agent, provider, model, parent_session, "
        "first_call, last_call, attribution, title, metadata, stamp_v, stamp_row, stamp_program, call_count"
        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            (
                "cc-11111111-1111-4111-8111-111111111111",
                "claude",
                "[ap:ABC123]",
                "implementer",
                "quick-opus55-high",
                "anthropic",
                "claude-opus-5-5",
                None,
                t_recent,
                t_recent + 60,
                "Launch stamp program; verified",
                "Impl Leg 1",
                json.dumps({"launched_by": "ses_fork_42"}),
                1,
                "IMPL.primary",
                "[ap:ABC123]",
                1,
            ),
            (
                "cc-11111111-1111-4111-8111-111111111111/agent-sub9",
                "claude",
                "[ap:ABC123]",
                "quick_worker",
                "quick-haiku55-high",
                "anthropic",
                "claude-haiku-5-5",
                "cc-11111111-1111-4111-8111-111111111111",
                t_recent + 5,
                t_recent + 30,
                "Inherited parent accounting owner",
                "Subagent",
                json.dumps({"agent_id": "sub9"}),
                None,
                None,
                None,
                1,
            ),
            (
                "ses_go_old",
                "opencode",
                "lane:allocator",
                "quick_worker",
                "quick-ds41go-flash",
                "opencode-go",
                "deepseek-v4.1-flash",
                None,
                old_day + 100,
                old_day + 200,
                "Birth-stamped accounting owner",
                "Go old",
                json.dumps({}),
                None,
                None,
                None,
                2,
            ),
        ],
    )

    # Calls (pre-cutover rows with opencode-go 'go' and 'cred_go123' that MUST NOT be rewritten!)
    conn.executemany(
        "INSERT INTO calls("
        "id, session_id, timestamp, provider, model, input_uncached, cache_read, cache_write, "
        "output, reasoning, context_tokens, source, billing_account, billing_evidence, usage_known, api_proxy_usd"
        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("opencode:c_go_1", "ses_go_old", old_day + 100, "opencode-go", "deepseek-v4.1-flash",
             100, 200, 0, 50, 0, 300, "opencode", "go", "billing-identity", 1, 0.05),
            ("opencode:c_go_2", "ses_go_old", old_day + 150, "opencode-go", "deepseek-v4.1-flash",
             100, 200, 0, 50, 0, 300, "opencode", "cred_go123", "billing-identity", 1, 0.05),
            ("opencode:c_oai_1", "cc-11111111-1111-4111-8111-111111111111", t_recent, "openai", "gpt-6.2-sol",
             500, 1000, 0, 100, 50, 1500, "opencode", "work", "billing-identity", 1, 0.25),
            ("opencode:c_zai_1", "cc-11111111-1111-4111-8111-111111111111", t_recent + 10, "zai-coding-plan", "glm-5.3",
             200, 0, 0, 40, 0, 200, "opencode", None, None, 1, 0.02),
            ("opencode:c_oll_1", "cc-11111111-1111-4111-8111-111111111111", t_recent + 20, "ollama-cloud", "deepseek-v4.1-flash",
             200, 0, 0, 40, 0, 200, "opencode", None, None, 1, 0.02),
        ],
    )

    # Quota readings (general window, model-scoped, product alias, balance)
    conn.executemany(
        "INSERT INTO quota_readings("
        "id, sampled_at, observed_at, provider, account, window, unit, used, limit_value, "
        "remaining, used_percent, resets_at, age_seconds, status, source, raw"
        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("q_weekly", t_recent, t_recent, "claude", "personal", "weekly", "percent", 20.0, 100.0, 80.0, 20.0,
             t_recent + 86400, 0.0, "ok", "oc.sh usage --json",
             json.dumps({"row_kind": "window", "window": {"id": "weekly", "kind": "weekly", "scope": "account", "seconds": 604800}})),
            ("q_scoped", t_recent, t_recent, "claude", "personal", "weekly:fable", "percent", 10.0, 100.0, 90.0, 10.0,
             t_recent + 86400, 0.0, "ok", "oc.sh usage --json",
             json.dumps({"row_kind": "window", "window": {"id": "weekly:fable", "kind": "weekly", "scope": "model", "model": "fable", "seconds": 604800}})),
            ("q_product", t_recent, t_recent, "kimi", "main", "monthly:code", "percent", 15.0, 100.0, 85.0, 15.0,
             t_recent + 864000, 0.0, "ok", "oc.sh usage --json",
             json.dumps({"row_kind": "window", "window": {"id": "monthly:code", "kind": "monthly", "scope": "product"}})),
            ("q_bal", t_recent, t_recent, "openrouter", "main", "balance:prepaid", "usd", 10.0, 100.0, 90.0, 10.0,
             None, 0.0, "ok", "oc.sh usage --json",
             json.dumps({"row_kind": "balance", "balance": {"id": "prepaid", "kind": "prepaid", "currency": "usd"}})),
        ],
    )

    # Tap observations (unmatched, supplemental 'tap:...', native 'opencode:...')
    conn.executemany(
        "INSERT INTO tap_observations(id, session_id, timestamp, response_id, service_tier, model, payload, matched_call) "
        "VALUES (?,?,?,?,?,?,?,?)",
        [
            ("t_unm", "ses_x", t_recent, "resp_unm", None, "gpt-6.2-sol", "{}", None),
            ("t_sup", "ses_x", t_recent, "resp_sup", None, "gpt-6.2-sol", "{}", "tap:resp_sup"),
            ("t_nat", "ses_x", t_recent, "resp_nat", None, "gpt-6.2-sol", "{}", "opencode:c_oai_1"),
        ],
    )

    # Legacy state tap:* row
    tap_file_key = "tap:/tmp/openai-usage-2026-12-01.jsonl"
    conn.execute(
        "INSERT INTO state(key, value) VALUES (?, ?)",
        (tap_file_key, json.dumps({"offset": 512, "inode": 9999, "since": t_recent - 100, "schema_v": 2})),
    )

    # Historical daily row (pre-cutover opencode-go 'go' on old_day)
    conn.execute(
        "INSERT INTO daily(day, provider, model, program_root, seat_role, billing_account, calls, api_proxy_usd) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (old_day, "opencode-go", "deepseek-v4.1-flash", "lane:allocator", "quick_worker", "go", 3.0, 0.15),
    )

    conn.commit()
    snapshot = {
        "old_day": old_day,
        "t_recent": t_recent,
        "tap_file_key": tap_file_key,
        "calls": [dict(r) for r in conn.execute("SELECT * FROM calls ORDER BY id")],
        "sessions": [dict(r) for r in conn.execute("SELECT * FROM sessions ORDER BY id")],
        "quota_readings": [dict(r) for r in conn.execute("SELECT * FROM quota_readings ORDER BY id")],
        "daily": [dict(r) for r in conn.execute("SELECT * FROM daily ORDER BY day, provider, billing_account")],
    }
    conn.close()
    return snapshot


def _schema_version(db: sqlite3.Connection):
    from usage_db_store import state_get

    val = state_get(db, "usage_schema_version")
    if val is not None:
        return val
    return db.execute("PRAGMA user_version").fetchone()[0]


def test_at_pb05_atomic_idempotent_migrate_v6_b4_and_check_constraints(tmp_path, monkeypatch):
    """AT-PB05 & AT-PB06: migrate_v6 is atomic (mid-tx crash rolls back completely) and
    idempotent (usage_schema_version == 6), keeps pre-cutover existing columns byte-identical,
    preserves daily fold sums without split, backfills v6 typed columns + tap_state, and
    enforces SQLite CHECK constraints."""
    import allocator_providers as ap
    import usage_db_horizon as horizon
    import usage_db_store as store

    assert hasattr(store, "migrate_v6"), "usage_db_store.migrate_v6 must exist"

    db_path = tmp_path / "usage.sqlite"
    snap = _create_pre_v6_db(db_path)

    # 1. Atomicity test (C12/C16): crash mid-transaction leaves pre-v6 copy untouched.
    crash_path = tmp_path / "usage_crash.sqlite"
    shutil.copy2(db_path, crash_path)
    real_norm = ap.normalize_billing_account
    counter = {"n": 0}

    def boom_norm(provider, raw_account, **kwargs):
        counter["n"] += 1
        if counter["n"] >= 2:
            raise RuntimeError("injected mid-tx crash during migrate_v6")
        return real_norm(provider, raw_account, **kwargs)

    monkeypatch.setattr(ap, "normalize_billing_account", boom_norm)
    crash_conn = sqlite3.connect(crash_path)
    crash_conn.row_factory = sqlite3.Row
    with pytest.raises(RuntimeError, match="injected mid-tx crash"):
        store.migrate_v6(crash_conn)
    crash_conn.close()
    monkeypatch.setattr(ap, "normalize_billing_account", real_norm)

    verify_crash = sqlite3.connect(crash_path)
    crash_tables = {r[0] for r in verify_crash.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "tap_state" not in crash_tables, "aborted migrate_v6 must roll back tap_state creation"
    crash_call_cols = {r[1] for r in verify_crash.execute("PRAGMA table_info(calls)")}
    assert "billing_provider" not in crash_call_cols, "aborted migrate_v6 must roll back ALTER TABLE calls"
    verify_crash.close()

    # 2. Full migration via writable connect + migrate_v6, then idempotent second run.
    with store.connect(db_path) as db:
        store.migrate_v6(db)
        assert _schema_version(db) == 6
        # Second invocation is a clean no-op.
        store.migrate_v6(db)
        assert _schema_version(db) == 6

        # 3. Pre-cutover existing columns are byte-identical (Policy 6 / B4 immutability).
        for before in snap["calls"]:
            after = dict(db.execute("SELECT * FROM calls WHERE id=?", (before["id"],)).fetchone())
            for col, val in before.items():
                assert after[col] == val, f"pre-cutover calls.{col} mutated on {before['id']}: {val!r} -> {after[col]!r}"
        for before in snap["sessions"]:
            after = dict(db.execute("SELECT * FROM sessions WHERE id=?", (before["id"],)).fetchone())
            for col, val in before.items():
                assert after[col] == val, f"pre-cutover sessions.{col} mutated on {before['id']}"
        for before in snap["quota_readings"]:
            after = dict(db.execute("SELECT * FROM quota_readings WHERE id=?", (before["id"],)).fetchone())
            for col, val in before.items():
                assert after[col] == val, f"pre-cutover quota_readings.{col} mutated on {before['id']}"

        # Explicitly assert opencode-go 'go' and 'cred_go123' were NEVER rewritten to 'main'.
        go_rows = {
            r["id"]: (r["billing_account"], r["billing_provider"], r["billing_account_label"], r["billing_account_kind"])
            for r in db.execute("SELECT id, billing_account, billing_provider, billing_account_label, billing_account_kind FROM calls")
        }
        assert go_rows["opencode:c_go_1"][:3] == ("go", "opencode-go", "go")
        assert go_rows["opencode:c_go_2"][:4] == ("cred_go123", "opencode-go", "cred_go123", "credential_key")
        assert go_rows["opencode:c_zai_1"][1:4] == ("zai-coding-plan", "main", "single_account")
        assert go_rows["opencode:c_oll_1"][1:4] == ("ollama-cloud", "main", "single_account")

        # call_details view projects all 3 additive billing columns.
        cd_cols = {d[0] for d in db.execute("SELECT * FROM call_details LIMIT 0").description}
        assert {"billing_provider", "billing_account_label", "billing_account_kind"} <= cd_cols

        # 4. Additive typed columns on sessions, programs, quota_readings, session_lines, tap_observations, tap_state.
        main_s = dict(db.execute("SELECT * FROM sessions WHERE id=?", ("cc-11111111-1111-4111-8111-111111111111",)).fetchone())
        sub_s = dict(db.execute("SELECT * FROM sessions WHERE id=?", ("cc-11111111-1111-4111-8111-111111111111/agent-sub9",)).fetchone())
        assert main_s["is_subagent"] == 0 and main_s["agent_id"] is None
        assert main_s["native_id"] == "11111111-1111-4111-8111-111111111111"
        assert main_s["launched_by"] == "ses_fork_42"
        assert main_s["seat_role_id"] is not None
        assert main_s["work_kind"] is not None
        assert main_s["attribution_kind"] == "program"
        assert sub_s["is_subagent"] == 1 and sub_s["agent_id"] in ("sub9", "agent-sub9")
        assert sub_s["native_id"] == "11111111-1111-4111-8111-111111111111"
        assert sub_s["seat_role_id"] is not None

        progs = {r["id"]: dict(r) for r in db.execute("SELECT * FROM programs")}
        assert progs["[ap:ABC123]"]["unit_kind"] == "program" and progs["[ap:ABC123]"]["owner_ref"] == "[ap:ABC123]"
        assert progs["lane:allocator"]["unit_kind"] == "lane" and progs["lane:allocator"]["owner_ref"] == "allocator"
        assert progs["manager:mgr1"]["unit_kind"] == "manager" and progs["manager:mgr1"]["owner_ref"] == "mgr1"

        qrows = {r["id"]: dict(r) for r in db.execute("SELECT * FROM quota_readings")}
        assert qrows["q_weekly"]["meter_kind"] == "window" and qrows["q_weekly"]["rollup_kind"] == "general"
        assert qrows["q_weekly"]["budget_period_kind"] == "weekly"
        assert qrows["q_scoped"]["meter_kind"] == "window" and qrows["q_scoped"]["rollup_kind"] == "model_scoped"
        assert qrows["q_scoped"]["parent_window"] == "weekly" and qrows["q_scoped"]["window_scope_model"] == "fable"
        assert qrows["q_product"]["meter_kind"] == "window" and qrows["q_product"]["rollup_kind"] == "product_alias"
        assert qrows["q_product"]["parent_window"] == "monthly"
        assert qrows["q_bal"]["meter_kind"] == "balance" and qrows["q_bal"]["rollup_kind"] == "balance"

        line_cols = {r[1] for r in db.execute("PRAGMA table_info(session_lines)")}
        assert "leg_number" in line_cols

        taps = {r["id"]: r["match_kind"] for r in db.execute("SELECT id, match_kind FROM tap_observations")}
        assert taps == {"t_unm": "unmatched", "t_sup": "supplemental", "t_nat": "native"}

        # tap_state populated AND legacy state tap:* row retained (C12/C18).
        ts_row = dict(db.execute("SELECT * FROM tap_state WHERE path=?", ("/tmp/openai-usage-2026-12-01.jsonl",)).fetchone())
        assert ts_row["offset"] == 512 and ts_row["inode"] == 9999
        assert db.execute("SELECT value FROM state WHERE key=?", (snap["tap_file_key"],)).fetchone() is not None

        # 5. SQLite CHECK constraints reject invalid enums.
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO sessions(id, is_subagent) VALUES ('bad_sub', 2)")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO sessions(id, work_kind) VALUES ('bad_wk', 'invalid_kind')")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO sessions(id, attribution_kind) VALUES ('bad_ak', 'invalid_kind')")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO calls(id, session_id, timestamp, billing_account_kind) VALUES ('bad_c', 'ses_go_old', 1.0, 'bogus')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO quota_readings(id, meter_kind) VALUES ('bad_q1', 'bogus')")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO quota_readings(id, rollup_kind) VALUES ('bad_q2', 'bogus')")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO tap_observations(id, match_kind) VALUES ('bad_t', 'bogus')")

        # 6. Horizon fold preserves DAILY_KEYS and merges pre-cutover 'go' rows without account split.
        assert store.DAILY_KEYS == ("day", "provider", "model", "program_root", "seat_role", "billing_account")
        fold_now = snap["old_day"] + 45 * 86400
        # Latch reader seam proof in state so fold runs offline without calling live App.
        store.state_put(db, "horizon_reader_commit", horizon.READER_SEAM_COMMIT)
        db.commit()
        res = horizon.fold(db, now=fold_now, apply=True)
        assert res["ok"] is True
        daily_go = db.execute(
            "SELECT billing_account, calls, api_proxy_usd FROM daily WHERE day=? AND provider='opencode-go' ORDER BY billing_account",
            (snap["old_day"],),
        ).fetchall()
        by_acct = {r["billing_account"]: (r["calls"], r["api_proxy_usd"]) for r in daily_go}
        # Original 3 daily calls + 1 folded 'go' call = 4 calls, zero prefix split ('opencode-go:go' absent).
        assert "opencode-go:go" not in by_acct
        assert by_acct["go"][0] == pytest.approx(4.0)
        assert by_acct["go"][1] == pytest.approx(0.20)
        assert by_acct["cred_go123"][0] == pytest.approx(1.0)


def test_at_pb05_readonly_connect_zero_ddl_and_quota_busy_timeout(tmp_path):
    """AT-PB05 (C12/C17): usage_db_store.connect(path, readonly=True) succeeds on a read-only
    pre-v6 DB without DDL/migration writes, sets query_only=ON & busy_timeout=60000;
    usage_db_quota._connect sets busy_timeout=60000 and never runs migrate_v6."""
    import oc_usage_db
    import usage_db_quota as quota
    import usage_db_store as store

    sig = inspect.signature(store.connect)
    assert "readonly" in sig.parameters, "usage_db_store.connect must accept readonly=True"

    ro_dir = tmp_path / "ro_fixture"
    ro_dir.mkdir()
    db_path = ro_dir / "usage.sqlite"
    _create_pre_v6_db(db_path)
    # Force rollback journal checkpoint and close WAL files so chmod 0444 truly forbids writes.
    c = sqlite3.connect(db_path)
    c.execute("PRAGMA journal_mode=DELETE")
    c.close()

    os.chmod(db_path, 0o444)
    os.chmod(ro_dir, 0o555)
    try:
        conn = store.connect(db_path, readonly=True)
        try:
            assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
            assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 60000
            assert conn.execute("SELECT count(*) FROM calls").fetchone()[0] == 5
            # Must still be pre-v6 (no DDL attempted).
            cols = {r[1] for r in conn.execute("PRAGMA table_info(calls)")}
            assert "billing_provider" not in cols
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("CREATE TABLE should_fail(x INT)")
        finally:
            conn.close()

        # Read-only CLI subcommand `pace --json` succeeds on read-only DB without writing/migrating.
        rc = oc_usage_db.main(["--db", str(db_path), "pace", "--json"])
        assert rc == 0
    finally:
        os.chmod(ro_dir, 0o755)
        os.chmod(db_path, 0o644)

    # usage_db_quota._connect sets PRAGMA busy_timeout=60000 and never runs migrate_v6.
    q_db = tmp_path / "quota_pre_v6.sqlite"
    _create_pre_v6_db(q_db)
    qconn, owned = quota._connect(q_db)
    try:
        assert owned is True
        assert qconn.execute("PRAGMA busy_timeout").fetchone()[0] == 60000
        q_tables = {r[0] for r in qconn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "tap_state" not in q_tables, "usage_db_quota._connect must never execute migrate_v6"
    finally:
        qconn.close()


def test_at_pb06_typed_quota_rows_tap_state_and_refusal_defaults(tmp_path):
    """AT-PB06 (PB-P3a): _rows_from_reading populates typed quota_readings columns;
    ingest_tap writes tap_state + tap_observations.match_kind; usage_db_refusals uses
    allocator_providers.single_account_map(include_refusal_defaults=True) and transport_routes."""
    import allocator_providers as ap
    import transport_routes as tr
    import usage_db_quota as quota
    import usage_db_refusals as refusals
    import usage_db_sources as sources
    import usage_db_store as store

    # 1. Typed quota_readings columns populated by _rows_from_reading.
    reading = {
        "provider": "claude",
        "account": {"label": "personal"},
        "observed_at": "2026-12-11T10:00:00Z",
        "status": "ok",
        "source": "oc.sh usage --json",
        "windows": [
            {"id": "weekly", "kind": "weekly", "scope": "account", "seconds": 604800, "unit": "percent", "percent_used": 25.0},
            {"id": "weekly:fable", "kind": "weekly", "scope": "model", "model": "fable", "seconds": 604800, "unit": "percent", "percent_used": 12.0},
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

    # 2. ingest_tap writes tap_state and sets tap_observations.match_kind.
    db_path = tmp_path / "tap_test.sqlite"
    tap_file = tmp_path / "openai-usage-2026-12-11.jsonl"
    now = 1_797_000_000.0
    tap_file.write_text(
        json.dumps(
            {
                "schema": 2,
                "observed_at_ms": int(now * 1000),
                "session_id": "ses_tap_only",
                "response_id": "resp_tap_01",
                "model": "openai/gpt-6.2-sol",
                "usage": {
                    "input_tokens": 1000,
                    "cached_tokens": 500,
                    "output_tokens": 100,
                    "reasoning_tokens": 20,
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    with store.connect(db_path) as db:
        store.migrate_v6(db)
        sources.ingest_tap(db, tap_file, now - 3600, now + 3600)
        db.commit()
        ts = db.execute("SELECT * FROM tap_state WHERE path=?", (str(tap_file),)).fetchone()
        assert ts is not None and ts["offset"] == tap_file.stat().st_size
        obs = db.execute("SELECT matched_call, match_kind FROM tap_observations WHERE response_id='resp_tap_01'").fetchone()
        assert obs is not None
        assert obs["matched_call"] == "tap:resp_tap_01"
        assert obs["match_kind"] == "supplemental"

    # 3. usage_db_refusals deletes hardcoded SINGLE_ACCOUNT and uses transport_routes.route_providers().
    assert not hasattr(refusals, "SINGLE_ACCOUNT"), "usage_db_refusals.SINGLE_ACCOUNT must be deleted"
    assert refusals.ROUTE_PROVIDER == tr.route_providers()
    assert ap.single_account_map(include_refusal_defaults=True)["opencode-go"] == "main"
