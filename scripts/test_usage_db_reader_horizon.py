"""Reader fixtures crossing the daily/detail seam; no live sources or services."""
from pathlib import Path
import json
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "transcription-pane"))

import oc_view_usage
import pane_tokens
import usage_db_lines
import usage_db_quota
import usage_db_sources
import usage_db_store as store
from test_usage_db_totals import BASE, DAY, fixture, retire_fixture


def populate(db):
    db.execute("INSERT INTO programs VALUES ('[ap:ABC123]','Fixture','program','fixture')")
    db.execute("""INSERT INTO session_lines(session_id,program_root,program_shape,line,line_basis,kind,rules)
                  VALUES ('s','[ap:ABC123]','full','U1','fixture','implementation','l1')""")
    for ident, at, tokens in (("old", BASE + 10, 30), ("new", BASE + 40 * DAY, 5)):
        store.upsert_call(db, {"id": ident, "session_id": "s", "timestamp": at, "provider": "test", "model": "m",
                              "input_uncached": 10 if ident == "old" else 0, "output": tokens - 10 if ident == "old" else tokens,
                              "usage_known": 1, "billing_account": "a", "api_proxy_usd": 2})
    store.update_session_bounds(db)


def directory(db):
    return pane_tokens.Directory(db, SimpleNamespace(usage=oc_view_usage, lines=usage_db_lines), BASE + 40 * DAY + 1)


def test_pane_lifetime_totals_are_exact_through_the_shared_seam(tmp_path):
    db = fixture(tmp_path)
    try:
        populate(db)
        before = directory(db).life(db)
        retire_fixture(db, [(BASE + 10, 2, 1)], mark=BASE + DAY)
        assert directory(db).life(db) == before
        assert before["[ap:ABC123]"][:2] == [2, 35]
    finally:
        db.close()


def test_pane_account_totals_stay_exact_and_pieces_disclose_daily_history(tmp_path, monkeypatch):
    db = fixture(tmp_path)
    monkeypatch.setattr(oc_view_usage, "point_rates", lambda *a: {})
    monkeypatch.setattr(oc_view_usage, "program_names", lambda *a: {"[ap:ABC123]": "Fixture"})
    try:
        populate(db)
        request = {"schemaVersion": 1, "from": BASE, "to": BASE + 41 * DAY,
                   "programs": ["[ap:ABC123]"], "groupBy": ["account"]}
        before = pane_tokens.compute(db, pane_tokens.plan(request))
        retire_fixture(db, [(BASE + 10, 2, 1)], mark=BASE + DAY)
        after = pane_tokens.compute(db, pane_tokens.plan(request))
        assert after["totals"]["tokens"] == before["totals"]["tokens"] == 35
        assert after["totals"]["trips"] == before["totals"]["trips"] == 2
        assert [(r["key"], r["tokens"], r["usd"]) for r in after["rows"]] == [
            (r["key"], r["tokens"], r["usd"]) for r in before["rows"]]
        assert "past 30 days: daily totals" in after["unavailable"]
        pieces = pane_tokens.compute(db, pane_tokens.plan({**request, "from": BASE + 39 * DAY, "mode": "pieces"}))
        assert pieces["totals"]["tokens"] == 35
        assert "past 30 days: daily totals" in pieces["unavailable"]
    finally:
        db.close()


def test_line_coverage_keeps_program_tokens_and_names_coarser_history(tmp_path):
    db = fixture(tmp_path)
    try:
        populate(db)
        before = usage_db_lines.coverage(db, "[ap:ABC123]")
        retire_fixture(db, [(BASE + 10, 2, 1)], mark=BASE + DAY)
        after = usage_db_lines.coverage(db, "[ap:ABC123]")
        assert after["tokens"] == before["tokens"] == 35
        assert after["history_note"] == "past 30 days: daily totals"
    finally:
        db.close()


def test_unmatched_tap_count_includes_the_folded_prefix(tmp_path):
    db = fixture(tmp_path)
    try:
        retire_fixture(db, [(BASE + 10, 2, 1)], mark=BASE + DAY)
        db.execute("UPDATE daily SET unmatched_tap_count=7")
        tap = tmp_path / "tap.jsonl"
        tap.write_text(json.dumps({"time": "2026-12-01T00:00:00Z", "session": "s", "response_id": "unmatched"}) + "\n")
        receipt = usage_db_sources.ingest_tap(db, tap, 0, BASE + 100 * DAY)
        assert receipt["unmatched"] == 8
    finally:
        db.close()


def test_relay_export_returns_daily_history_without_inventing_old_calls(tmp_path):
    import oc_relay
    db = fixture(tmp_path)
    try:
        populate(db)
        retire_fixture(db, [(BASE + 10, 2, 1)], mark=BASE + DAY)
        result = oc_relay.retained_ledger_rows(db, ["s"])
        assert [r["id"] for r in result["calls"]] == ["new"]
        assert result["daily"][0]["calls"] == 1
        assert result["history_note"] == "past 30 days: daily totals"
    finally:
        db.close()


def test_stale_meter_token_estimate_is_exact_when_its_reading_precedes_the_horizon(tmp_path):
    db = fixture(tmp_path)
    try:
        populate(db)
        db.execute("UPDATE calls SET provider='xai'")
        db.execute("""INSERT INTO quota_readings(id,provider,account,window,observed_at,used_percent,status)
                      VALUES ('reading','grok','main','weekly',?,10,'ok')""", (BASE + 5,))
        spec = {"calls_provider": "xai", "tokens_per_point": 1}
        before = usage_db_quota._estimated_series(db, "grok", "main", "weekly", spec, BASE + 41 * DAY)
        retire_fixture(db, [(BASE + 10, 2, 1, 30)], mark=BASE + DAY)
        db.execute("UPDATE daily SET provider='xai'")
        after = usage_db_quota._estimated_series(db, "grok", "main", "weekly", spec, BASE + 41 * DAY)
        assert after == before
        assert after["estimated_percent"] == 45
    finally:
        db.close()


def test_pane_cache_reprojects_when_a_session_fold_mark_moves(tmp_path, monkeypatch):
    db = fixture(tmp_path)
    monkeypatch.setattr(oc_view_usage, "point_rates", lambda *a: {})
    monkeypatch.setattr(oc_view_usage, "program_names", lambda *a: {"[ap:ABC123]": "Fixture"})
    try:
        populate(db)
        request = pane_tokens.plan({"schemaVersion": 1, "from": BASE, "to": BASE + 41 * DAY,
                                    "programs": ["[ap:ABC123]"]})
        cache = pane_tokens.Cache()
        before = pane_tokens.compute(db, request, cache)
        retire_fixture(db, [(BASE + 10, 2, 1)], mark=BASE + DAY)
        after = pane_tokens.compute(db, request, cache)
        assert after["totals"]["tokens"] == before["totals"]["tokens"] == 35
        assert [r["key"] for r in after["rows"]] == ["[ap:ABC123]"]
        assert "past 30 days: daily totals" in after["unavailable"]
    finally:
        db.close()


def test_tool_only_daily_cells_are_not_invented_as_calls(tmp_path):
    db = fixture(tmp_path)
    try:
        populate(db)
        store.upsert_call(db, {"id": "orphan", "session_id": "aaa", "timestamp": BASE + 70 * DAY,
                              "provider": "test", "model": "m", "output": 9, "usage_known": 1})
        before = directory(db).life(db)
        db.execute("""INSERT INTO daily(day,provider,model,program_root,seat_role,tool_calls)
                      VALUES (?,'test','m','[ap:ABC123]','helper',5)""", (BASE,))
        assert directory(db).life(db) == before
    finally:
        db.close()
