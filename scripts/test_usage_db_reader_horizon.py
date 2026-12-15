"""Reader fixtures crossing the daily/detail seam; no live sources or services."""
from datetime import datetime, timezone
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import usage_db_lines
import usage_db_sources
import usage_db_store as store

BASE = datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp()
DAY = 86400


def fixture(tmp_path):
    db = store.connect(tmp_path / "usage.sqlite")
    store.upsert_session(db, {"id": "s", "program_root": "[ap:ABC123]", "seat_role": "implementer"})
    return db


def populate(db):
    db.execute("INSERT INTO programs(id, name, unit_kind) VALUES ('[ap:ABC123]','Fixture','program')")
    db.execute("""INSERT INTO session_lines(session_id,program_root,line,line_basis,kind,rules)
                  VALUES ('s','[ap:ABC123]','U1','fixture','implementation','l2')""")
    store.upsert_call(db, {"id": "old", "session_id": "s", "timestamp": BASE + 10, "provider": "test",
                          "model": "m", "input_uncached": 10, "output": 20, "usage_known": 1,
                          "billing_account": "a", "api_proxy_usd": 2})
    store.update_session_bounds(db)


def test_line_coverage_keeps_program_tokens_and_names_coarser_history(tmp_path):
    db = fixture(tmp_path)
    try:
        populate(db)
        before = usage_db_lines.coverage(db, "[ap:ABC123]")
        db.execute("INSERT INTO daily(day,provider,model,program_root,seat_role,billing_account,calls,"
                   "input_uncached) VALUES (0,'test','m','[ap:ABC123]','implementer','a',1,5)")
        after = usage_db_lines.coverage(db, "[ap:ABC123]")
        assert before["tokens"] == 30
        assert after["tokens"] == 35
        assert after["history_note"] == "past 30 days: daily totals"
    finally:
        db.close()


def test_unmatched_tap_count_includes_the_folded_prefix(tmp_path):
    db = fixture(tmp_path)
    try:
        db.execute("INSERT INTO daily(day,provider,model,program_root,seat_role,billing_account,"
                   "unmatched_tap_count) VALUES (0,'test','m','[ap:ABC123]','implementer','a',7)")
        tap = tmp_path / "openai-usage-2026-12-01.jsonl"
        tap.write_text(json.dumps({"time": "2026-12-01T00:00:00Z", "session": "s",
                                   "response_id": "unmatched"}) + "\n")
        receipt = usage_db_sources.ingest_tap(db, tmp_path, 0, BASE + 100 * DAY)
        assert receipt["unmatched"] == 8
        assert store.unmatched_tap_count(db) == 8
    finally:
        db.close()


def test_totals_source_reads_folded_daily_and_live_detail(tmp_path):
    db = fixture(tmp_path)
    try:
        populate(db)
        db.execute("INSERT INTO daily(day,provider,model,program_root,seat_role,billing_account,calls,output) "
                   "VALUES (0,'test','m','[ap:ABC123]','implementer','a',2,20)")
        assert store.totals_source(db) == "usage_totals"
        assert tuple(db.execute("SELECT sum(call_count),sum(output) FROM usage_totals").fetchone()) == (3, 40)
        assert db.execute("SELECT sum(tokens) FROM usage_ledger_calls").fetchone()[0] == 30
    finally:
        db.close()


def test_tool_only_daily_cells_are_not_invented_as_calls(tmp_path):
    db = fixture(tmp_path)
    try:
        populate(db)
        db.execute("INSERT INTO daily(day,provider,model,program_root,seat_role,billing_account,tool_calls) "
                   "VALUES (0,'test','m','[ap:ABC123]','helper','a',5)")
        assert db.execute("SELECT sum(call_count) FROM usage_totals").fetchone()[0] == 1
    finally:
        db.close()
