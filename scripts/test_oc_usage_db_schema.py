"""Unit 9 9d locked U9-P10 schema and run_daily tests (strictly tmp_path, zero live state)."""
from __future__ import annotations

import sqlite3

import pytest

import usage_db_horizon
import usage_db_store


def test_fresh_open_stamps_user_version_v9(tmp_path):
    db_path = tmp_path / "fresh.sqlite"
    with usage_db_store.connect(db_path) as db:
        assert usage_db_store.schema_version(db) == 9
        assert db.execute("PRAGMA user_version").fetchone()[0] == 9
        assert usage_db_store.state_get(db, usage_db_store.SCHEMA_VERSION_KEY) == 9
        # Declared v7 tables present, programs.kind & session_lines.program_shape absent.
        prog_cols = [d[0] for d in db.execute("SELECT * FROM programs LIMIT 0").description]
        line_cols = [d[0] for d in db.execute("SELECT * FROM session_lines LIMIT 0").description]
        assert "kind" not in prog_cols
        assert "program_shape" not in line_cols
        assert db.execute("SELECT count(*) FROM ingest_sessions").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM ingest_files").fetchone()[0] == 0


def test_migrate_command_opens_and_closes_a_plain_room(tmp_path, monkeypatch, capsys):
    """`oc.sh usage_db migrate` must work with a Room that is not a context manager."""
    import oc_usage_db

    closed = []

    class PlainRoom:  # deliberately no __enter__/__exit__, like engine.room.Room
        def session(self, *_args, **_kwargs):
            pytest.fail("A fresh database has no ingest rows to reopen.")

        def close(self):
            closed.append(True)

    monkeypatch.setattr(oc_usage_db, "_open_room", PlainRoom)
    db_path = tmp_path / "fresh.sqlite"
    usage_db_store.connect(db_path).close()

    assert oc_usage_db.main(["migrate", "--db", str(db_path)]) == 0
    assert '"version": 9' in capsys.readouterr().out
    assert closed == [True]


def test_mismatched_user_version_refuses_usage_schema_mismatch(tmp_path):
    db_path = tmp_path / "v6.sqlite"
    raw = sqlite3.connect(db_path)
    raw.execute("CREATE TABLE programs (id TEXT PRIMARY KEY, name TEXT, kind TEXT, attribution TEXT)")
    raw.execute("PRAGMA user_version = 6")
    raw.commit()
    raw.close()

    with pytest.raises(usage_db_store.UsageSchemaMismatchError, match="usage_schema_mismatch"):
        usage_db_store.connect(db_path)
    with pytest.raises(usage_db_store.UsageSchemaMismatchError, match="usage_schema_mismatch"):
        usage_db_store.connect(db_path, readonly=True)


def test_migrate_v9_preserves_the_existing_layout_migration_atomically(tmp_path):
    db_path = tmp_path / "pre_v7.sqlite"
    raw = sqlite3.connect(db_path)
    raw.executescript(
        """
        CREATE TABLE programs (id TEXT PRIMARY KEY, name TEXT, kind TEXT, attribution TEXT);
        CREATE TABLE session_lines (
            session_id TEXT PRIMARY KEY, program_root TEXT, program_shape TEXT,
            launched_quick INTEGER, line TEXT, line_basis TEXT, serves TEXT, kind TEXT,
            kind_basis TEXT, component TEXT, component_basis TEXT, rules TEXT, labelled_at REAL
        );
        CREATE TABLE sessions (id TEXT PRIMARY KEY, backend TEXT, folded_through REAL);
        INSERT INTO programs VALUES ('[ap:ABC123]', 'Demo', 'full', 'Room');
        INSERT INTO session_lines VALUES ('s1', '[ap:ABC123]', 'full', 0, 'U1', 'room', NULL, 'worker', 'room', NULL, NULL, 'l1', 100.0);
        INSERT INTO sessions VALUES ('s1', 'claude', 99.0);
        PRAGMA user_version = 6;
        """
    )
    raw.commit()
    raw.close()

    # This old layout has no ingest rows, so the migration needs no session read.
    class EmptyRoom:
        def session(self, *_args, **_kwargs):
            pytest.fail("The empty legacy ingest inventory must not invent a session.")

    receipt = usage_db_store.migrate_v9(db_path, EmptyRoom())
    assert receipt["migrated"] is True
    assert receipt["version"] == 9
    # Second migration call is an idempotent no-op.
    assert usage_db_store.migrate_v9(db_path, EmptyRoom()) == {"version": 9, "migrated": False}

    with usage_db_store.connect(db_path, readonly=True) as db:
        assert usage_db_store.schema_version(db) == 9
        prog_cols = [d[0] for d in db.execute("SELECT * FROM programs LIMIT 0").description]
        line_cols = [d[0] for d in db.execute("SELECT * FROM session_lines LIMIT 0").description]
        sess_cols = [d[0] for d in db.execute("SELECT * FROM sessions LIMIT 0").description]
        assert "kind" not in prog_cols
        assert "program_shape" not in line_cols
        assert "folded_through" not in sess_cols
        row = db.execute("SELECT id, name FROM programs WHERE id='[ap:ABC123]'").fetchone()
        assert row["name"] == "Demo"
        lrow = db.execute("SELECT session_id, line FROM session_lines WHERE session_id='s1'").fetchone()
        assert lrow["line"] == "U1"


def test_no_runtime_schema_probes_on_open_read_write(tmp_path):
    db_path = tmp_path / "trace.sqlite"
    with usage_db_store.connect(db_path) as db:
        db.commit()

    statements: list[str] = []
    with usage_db_store.connect(db_path) as db:
        db.set_trace_callback(statements.append)
        usage_db_store.upsert_session(db, {"id": "s1", "backend": "claude"})
        usage_db_store.upsert_call(
            db,
            {
                "id": "claude:s1:f:m1",
                "session_id": "s1",
                "timestamp": 1700000000.0,
                "provider": "anthropic",
                "model": "claude-sonnet-5-5",
                "input_uncached": 100,
                "output": 50,
                "usage_known": 1,
                "is_final": 1,
                "order_closed": 1,
            },
        )
        usage_db_store.totals_source(db)
        usage_db_store.totals_source(db, ledger=True)
        db.commit()

    joined = "\n".join(statements).lower()
    assert "table_info" not in joined
    assert "sqlite_master" not in joined


def test_totals_source_returns_declared_view_directly(tmp_path):
    db_path = tmp_path / "views.sqlite"
    with usage_db_store.connect(db_path) as db:
        assert usage_db_store.totals_source(db) == "usage_totals"
        assert usage_db_store.totals_source(db, ledger=True) == "usage_ledger_calls"
        # Non-final call is excluded from usage_totals; final call is included.
        usage_db_store.upsert_session(db, {"id": "s1", "backend": "claude"})
        usage_db_store.upsert_call(
            db,
            {
                "id": "c-open",
                "session_id": "s1",
                "timestamp": 1700000000.0,
                "provider": "anthropic",
                "model": "claude-sonnet-5-5",
                "input_uncached": 500,
                "output": 100,
                "usage_known": 1,
                "is_final": 0,
                "order_closed": 0,
            },
        )
        usage_db_store.upsert_call(
            db,
            {
                "id": "c-final",
                "session_id": "s1",
                "timestamp": 1700000010.0,
                "provider": "anthropic",
                "model": "claude-sonnet-5-5",
                "input_uncached": 200,
                "output": 50,
                "usage_known": 1,
                "is_final": 1,
                "order_closed": 1,
            },
        )
        db.commit()
        rows = db.execute(f"SELECT id, input_uncached FROM {usage_db_store.totals_source(db)}").fetchall()
        assert [r["id"] for r in rows] == ["c-final"]


def test_run_daily_folds_aged_final_rows_and_runs_incremental_vacuum(tmp_path):
    db_path = tmp_path / "daily.sqlite"
    now = 1765000000.0
    old_ts = now - 40 * usage_db_horizon.DAY
    recent_ts = now - 5 * usage_db_horizon.DAY
    with usage_db_store.connect(db_path) as db:
        usage_db_store.upsert_session(db, {"id": "s1", "backend": "claude", "program_root": "[ap:PRG111]", "seat_role": "worker"})
        usage_db_store.upsert_call(
            db,
            {
                "id": "c-old-final",
                "session_id": "s1",
                "timestamp": old_ts,
                "provider": "anthropic",
                "model": "claude-sonnet-5-5",
                "input_uncached": 1000,
                "output": 200,
                "usage_known": 1,
                "is_final": 1,
                "order_closed": 1,
            },
        )
        usage_db_store.upsert_call(
            db,
            {
                "id": "c-old-open",
                "session_id": "s1",
                "timestamp": old_ts + 5,
                "provider": "anthropic",
                "model": "claude-sonnet-5-5",
                "input_uncached": 300,
                "output": 40,
                "usage_known": 1,
                "is_final": 0,
                "order_closed": 0,
            },
        )
        usage_db_store.upsert_call(
            db,
            {
                "id": "c-recent",
                "session_id": "s1",
                "timestamp": recent_ts,
                "provider": "anthropic",
                "model": "claude-sonnet-5-5",
                "input_uncached": 500,
                "output": 80,
                "usage_known": 1,
                "is_final": 1,
                "order_closed": 1,
            },
        )
        db.commit()

        result = usage_db_horizon.run_daily(db, now=now)
        assert result is not None and result["ok"] is True and result["applied"] is True
        assert result["rows_folded"] == 1
        assert db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
        remaining = {r["id"] for r in db.execute("SELECT id FROM calls").fetchall()}
        assert remaining == {"c-old-open", "c-recent"}
        daily_calls = db.execute("SELECT sum(calls), sum(input_uncached) FROM daily").fetchone()
        assert daily_calls[0] == 1 and daily_calls[1] == 1000
        # Second call on the same UTC day is a no-op.
        assert usage_db_horizon.run_daily(db, now=now + 60) is None
