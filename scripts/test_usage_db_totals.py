"""The one totals seam: declared v7 views over live final detail plus folded daily history."""
from datetime import datetime, timezone
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import usage_db_store as store

DAY = 86400
BASE = datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp()


def fixture(tmp_path):
    db = store.connect(tmp_path / "usage.sqlite")
    store.upsert_session(db, {"id": "s", "program_root": "[ap:ABC123]", "seat_role": "implementer"})
    return db


def test_totals_source_names_the_two_declared_views(tmp_path):
    db = fixture(tmp_path)
    try:
        assert store.totals_source(db) == "usage_totals"
        assert store.totals_source(db, ledger=True) == "usage_ledger_calls"
        views = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='view'")}
        assert {"usage_totals", "usage_ledger_calls", "call_details", "session_rows", "refusal_details"} <= views
        columns = {r[1] for r in db.execute("PRAGMA table_info(usage_totals)")}
        assert {"call_count", "folded", "folded_program_root", "first_at", "last_at"} <= columns
    finally:
        db.close()


def test_daily_key_keeps_accounts_separate_and_the_seam_adds_only_the_live_suffix(tmp_path):
    db = fixture(tmp_path)
    try:
        db.execute("INSERT INTO daily(day,provider,model,program_root,seat_role,billing_account,"
                   "calls,input_uncached,output,api_proxy_usd,first_call,last_call)"
                   " VALUES (?,'test','m','[ap:ABC123]','implementer','a',2,10,20,3,?,?)",
                   (BASE, BASE + 1, BASE + 2))
        db.execute("INSERT INTO daily(day,provider,model,program_root,seat_role,billing_account,calls,output) "
                   "VALUES (?,'test','m','[ap:ABC123]','implementer','b',1,7)", (BASE,))
        store.upsert_call(db, {"id": "new", "session_id": "s", "timestamp": BASE + DAY,
                              "provider": "test", "model": "m", "output": 4, "usage_known": 1})
        source = store.totals_source(db)
        assert tuple(db.execute(f"SELECT sum(call_count),sum(output) FROM {source}").fetchone()) == (4, 31)
        assert db.execute("SELECT count(*) FROM daily").fetchone()[0] == 2
        # A non-final row is still-detail and never a second authority beside its folded day.
        store.upsert_call(db, {"id": "open", "session_id": "s", "timestamp": BASE + 2, "output": 100,
                              "is_final": 0})
        assert db.execute(f"SELECT sum(output) FROM {source}").fetchone()[0] == 31
    finally:
        db.close()


def test_tool_only_daily_cells_are_not_counted_as_calls(tmp_path):
    db = fixture(tmp_path)
    try:
        db.execute("INSERT INTO daily(day,provider,model,program_root,seat_role,billing_account,tool_calls) "
                   "VALUES (?,'test','m','[ap:ABC123]','helper','a',5)", (BASE,))
        store.upsert_call(db, {"id": "one", "session_id": "s", "timestamp": BASE + DAY,
                              "provider": "test", "model": "m", "output": 3, "usage_known": 1})
        assert db.execute("SELECT sum(call_count) FROM usage_totals").fetchone()[0] == 1
    finally:
        db.close()


def test_usage_ledger_calls_sums_detail_and_folded_narrow_calls(tmp_path):
    db = fixture(tmp_path)
    try:
        store.upsert_call(db, {"id": "live", "session_id": "s", "timestamp": BASE + DAY,
                              "provider": "test", "model": "m", "input_uncached": 10, "cache_read": 10,
                              "cache_write": 10, "output": 10, "reasoning": 5, "usage_known": 1})
        db.execute("INSERT INTO daily(day,provider,model,program_root,seat_role,billing_account,calls,"
                   "narrow_calls) VALUES (?,'xai','grok','[ap:ABC123]','implementer','a',1,?)",
                   (BASE, json.dumps([[BASE, 0.5, 1, 30]])))
        assert db.execute("SELECT sum(tokens) FROM usage_ledger_calls").fetchone()[0] == 75
        assert db.execute("SELECT count(*) FROM usage_ledger_calls").fetchone()[0] == 2
    finally:
        db.close()


def test_tap_cursors_live_only_in_tap_state(tmp_path):
    import usage_db_sources as sources

    db = fixture(tmp_path)
    try:
        path = tmp_path / "tap.jsonl"
        sources._tap_cursor_put(db, path, offset=100, inode=200, since=300)
        assert store.state_get(db, "tap:" + str(path)) is None          # no legacy state row
        assert tuple(db.execute("SELECT offset,inode,since,schema_v FROM tap_state WHERE path=?",
                                (str(path),)).fetchone()) == (100, 200, 300, 3)
        assert sources._tap_cursor_get(db, path) == {"offset": 100, "inode": 200, "since": 300, "schema": 3}
        sources._tap_cursor_delete(db, path)
        assert sources._tap_cursor_get(db, path) == {}
        assert db.execute("SELECT count(*) FROM tap_state WHERE path=?", (str(path),)).fetchone()[0] == 0
    finally:
        db.close()


def test_a_legacy_state_cursor_is_never_read_or_fallen_back_to(tmp_path):
    import usage_db_sources as sources

    db = fixture(tmp_path)
    try:
        path = tmp_path / "tap.jsonl"
        store.state_put(db, "tap:" + str(path), {"offset": 10, "inode": 20, "since": 30, "schema": 3})
        assert sources._tap_cursor_get(db, path) == {}
        sources._tap_cursor_put(db, path, offset=40, inode=50, since=60)
        assert sources._tap_cursor_get(db, path)["offset"] == 40
        assert store.state_get(db, "tap:" + str(path))["offset"] == 10  # the legacy row is untouched, not a fallback
    finally:
        db.close()


def test_the_views_can_be_republished_without_losing_rows(tmp_path):
    db = fixture(tmp_path)
    try:
        store.upsert_call(db, {"id": "one", "session_id": "s", "timestamp": BASE,
                              "provider": "test", "model": "m", "output": 3, "usage_known": 1})
        db.execute("INSERT INTO daily(day,provider,model,program_root,seat_role,billing_account,calls,output) "
                   "VALUES (?,'test','m','','','',1,2)", (BASE - DAY,))
        db.commit()
        store._totals_views(db)
        assert tuple(db.execute("SELECT count(*),sum(output) FROM usage_totals").fetchone()) == (2, 5)
        assert db.execute("SELECT sum(tokens) FROM usage_ledger_calls").fetchone()[0] == 3
    finally:
        db.close()
