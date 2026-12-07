"""S4 fold transactions, retention boundaries and first-live activation proof."""
from datetime import datetime, timezone
import importlib
import io
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import usage_db_store as store
from test_usage_db_totals import BASE, DAY

NOW = BASE + 80 * DAY
CUT = NOW - 30 * DAY


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    db = store.connect(tmp_path / ".local/state/opencode-companion/usage.sqlite")
    store.upsert_session(db, {"id": "s", "provider": "test", "model": "m",
                              "program_root": "[ap:ABC123]", "seat_role": "implementer"})
    store.state_put(db, "allocator:demand_derivation", {"schema": "fixture", "words": {}})
    for ident, at, known in (("old", BASE + 1, 1), ("pending", BASE + 2, 0), ("edge", CUT, 1)):
        store.upsert_call(db, {"id": ident, "session_id": "s", "timestamp": at,
                              "provider": "test", "model": "m", "input_uncached": 10, "output": 20,
                              "usage_known": known, "api_proxy_usd": 2 if known else None})
    db.execute("INSERT INTO turns(id,session_id,at,kind,kind_source,absorbed) "
               "VALUES ('t','s',?,'steer','stamp','first')", (BASE + 1,))
    db.execute("INSERT INTO tool_calls(id,session_id,call_id,tool,started_at) "
               "VALUES ('tool','s','tool','read',?)", (BASE + 1,))
    db.execute("INSERT INTO tap_observations(id,session_id,timestamp) VALUES ('tap','s',?)", (BASE + 1,))
    store.upsert_refusal(db, {"id": "r", "session_id": "s", "timestamp": BASE + 1,
                             "provider": "test", "account": "a", "reason": "quota"})
    store.update_session_bounds(db)
    db.commit()
    yield db
    db.close()


def module(monkeypatch):
    h = importlib.import_module("usage_db_horizon")
    monkeypatch.setattr(h, "_app_has_readers", lambda: True)
    return h


def test_dry_run_reports_every_table_without_changing_the_ledger(ledger, monkeypatch):
    h = module(monkeypatch)
    changes = ledger.total_changes
    plan = h.fold(ledger, now=NOW)
    assert ledger.total_changes == changes
    assert plan["would_fold"] == {"calls": 2, "turns": 1, "tool_calls": 1, "tap_observations": 1, "refusals": 1}
    assert set(plan["would_thin"]) >= {"quota_readings", "quota_samples", "chatgpt_login_observations"}
    assert plan["expected_live_bytes_after"] >= 0
    assert store.state_get(ledger, "horizon_live_at") is None


def test_one_session_commits_aggregates_deletes_and_its_mark_once(ledger, monkeypatch):
    h = module(monkeypatch)
    result = h.fold(ledger, now=NOW, apply=True)
    assert result["folded_sessions"] == 1 and result["folded_rows"] == 6
    assert ledger.execute("SELECT folded_through FROM sessions WHERE id='s'").fetchone()[0] == CUT
    assert [r[0] for r in ledger.execute("SELECT id FROM calls")] == ["edge"]
    assert tuple(ledger.execute("SELECT sum(calls),sum(unknown_usage),sum(unmatched_tap_count) FROM daily").fetchone()) == (2, 1, 1)
    assert tuple(ledger.execute("SELECT first_call,last_call,call_count FROM sessions").fetchone()) == (BASE + 1, CUT, 3)
    again = h.fold(ledger, now=NOW, apply=True)
    assert again["folded_rows"] == 0
    assert ledger.execute("SELECT sum(calls) FROM daily").fetchone()[0] == 2
    assert store.upsert_call(ledger, {"id": "replay", "session_id": "s", "timestamp": BASE + 1}) == 0


def test_a_failed_session_leaves_no_half_fold_and_records_failure(ledger, monkeypatch, tmp_path):
    h = module(monkeypatch)
    ledger.execute("CREATE TRIGGER fail_fold BEFORE DELETE ON tool_calls "
                   "BEGIN SELECT RAISE(ABORT,'fixture fold failure'); END")
    ledger.commit()
    with pytest.raises(sqlite3.DatabaseError):
        h.fold(ledger, now=NOW, apply=True)
    assert ledger.execute("SELECT count(*) FROM daily").fetchone()[0] == 0
    assert ledger.execute("SELECT count(*) FROM calls").fetchone()[0] == 3
    assert ledger.execute("SELECT folded_through FROM sessions WHERE id='s'").fetchone()[0] is None
    status = json.loads((tmp_path / ".local/state/opencode-companion/usage-horizon/status.json").read_text())
    assert status["ok"] is False and "fixture fold failure" in status["error"]


def test_only_the_first_live_fold_waits_for_the_apps_loaded_commit(ledger, monkeypatch):
    h = module(monkeypatch)
    monkeypatch.setattr(h, "_app_has_readers", lambda: False)
    result = h.fold(ledger, now=NOW, apply=True)
    assert result["applied"] is False and result["folded_rows"] == 0
    monkeypatch.setattr(h, "_app_has_readers", lambda: True)
    assert h.fold(ledger, now=NOW, apply=True)["applied"] is True
    monkeypatch.setattr(h, "_app_has_readers", lambda: (_ for _ in ()).throw(AssertionError("App checked after latch")))
    assert h.fold(ledger, now=NOW + DAY, apply=True)["applied"] is True


def test_reading_cells_keep_recent_rows_and_both_old_cell_edges(ledger, monkeypatch):
    h = module(monkeypatch)
    import usage_db_quota
    usage_db_quota._ensure_schema(ledger)
    old = BASE + 100
    recent = NOW - 44 * DAY
    for n, at in enumerate((old, old + 100, old + 200, recent, recent + 100)):
        ledger.execute("""INSERT INTO quota_readings(id,provider,account,window,observed_at,sampled_at)
                          VALUES (?,'test','a','weekly',?,?)""", (str(n), at, at))
        ledger.execute("""INSERT INTO chatgpt_login_observations(call_id,credential_id,category,observed_at)
                          VALUES (?,'a','success',?)""", (str(n), at))
        ledger.execute("INSERT INTO quota_samples VALUES (?,?,'fixture')", (str(n), at))
    ledger.execute("INSERT INTO quota_samples VALUES ('0',?,'fixture')", (old + 50,))
    ledger.execute("INSERT INTO quota_samples VALUES ('0',?,'fixture')", (old + 70,))
    ledger.commit()
    result = h.fold(ledger, now=NOW, apply=True)
    assert result["thinned_rows"] >= 2
    assert [r[0] for r in ledger.execute("SELECT id FROM quota_readings ORDER BY observed_at")] == ["0", "2", "3", "4"]
    assert [r[0] for r in ledger.execute("SELECT call_id FROM chatgpt_login_observations ORDER BY observed_at")] == ["0", "2", "3", "4"]
    assert {r[0] for r in ledger.execute("SELECT reading_id FROM quota_samples")} == {"0", "2", "3", "4"}
    assert ledger.execute("SELECT count(*) FROM quota_samples WHERE reading_id='0'").fetchone()[0] == 2
    assert ledger.execute("PRAGMA auto_vacuum").fetchone()[0] == 2


def test_status_contract_is_atomic_and_counts_the_run(ledger, monkeypatch, tmp_path):
    h = module(monkeypatch)
    h.fold(ledger, now=NOW, apply=True)
    path = tmp_path / ".local/state/opencode-companion/usage-horizon/status.json"
    status = json.loads(path.read_text())
    assert {"at", "ok", "folded_sessions", "folded_rows", "thinned_rows", "error"} <= set(status)
    assert status["ok"] is True
    assert datetime.fromisoformat(status["at"].replace("Z", "+00:00")).tzinfo == timezone.utc
    assert not list(path.parent.glob("*.tmp"))


def test_horizon_cli_defaults_to_a_read_only_plan(ledger, capsys, monkeypatch):
    import oc_usage_db
    monkeypatch.setattr(oc_usage_db.time, "time", lambda: NOW)
    path = ledger.execute("PRAGMA database_list").fetchone()[2]
    assert oc_usage_db.main(["horizon", "--db", path, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["would_fold"]["calls"] == 2
    assert result["applied"] is False
    assert ledger.execute("SELECT count(*) FROM daily").fetchone()[0] == 0


def test_daily_step_runs_once_per_utc_day_after_ingest_commits(ledger, monkeypatch):
    h = module(monkeypatch)
    seen = []
    def fake(db, *, now, apply):
        assert not db.in_transaction
        seen.append((now, apply))
        return {"applied": False, "ok": True}
    monkeypatch.setattr(h, "fold", fake)
    assert h.run_daily(ledger, now=NOW) == {"applied": False, "ok": True}
    assert h.run_daily(ledger, now=NOW + 100) is None
    assert h.run_daily(ledger, now=NOW + DAY) == {"applied": False, "ok": True}
    assert seen == [(NOW, True), (NOW + DAY, True)]


@pytest.mark.parametrize("requested,expected", [(10_000, 1000), (500, 500)])
def test_existing_build_window_assertions_with_the_new_daily_hook(tmp_path, monkeypatch, requested, expected):
    """Reuse every existing interval assertion, adding only an inert daily-boundary witness."""
    import usage_db_horizon
    from test_usage_db_build_window import test_build_uses_one_gap_complete_interval_for_calls_and_enrichment
    seen = []
    def daily(db, *, now):
        seen.append(db.in_transaction)
        return None
    monkeypatch.setattr(usage_db_horizon, "run_daily", daily)
    test_build_uses_one_gap_complete_interval_for_calls_and_enrichment(tmp_path, monkeypatch, requested, expected)
    assert seen == [False]


def test_app_readback_proves_ancestry_of_the_required_reader_commit(monkeypatch):
    h = importlib.import_module("usage_db_horizon")
    import published_source
    loaded = "a" * 40
    monkeypatch.setattr(h, "urlopen", lambda *a, **k: io.BytesIO(
        json.dumps({"companion_source": {"commit": loaded}}).encode()))
    monkeypatch.setattr(published_source, "stable_entry", lambda *a, **k: "/fixture/scripts/oc.sh")
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(h.subprocess, "run", run)
    assert h._app_has_readers() is True
    assert calls[0][-2:] == [h.READER_SEAM_COMMIT, loaded]
    monkeypatch.setattr(h.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1))
    assert h._app_has_readers() is False


def test_unreachable_app_is_a_first_fold_dry_run_not_a_new_failure(monkeypatch):
    h = importlib.import_module("usage_db_horizon")
    monkeypatch.setattr(h, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError("fixture App unavailable")))
    assert h._app_has_readers() is False


def test_compaction_sets_incremental_mode_before_one_vacuum_then_reclaims_each_pass(ledger, monkeypatch):
    h = module(monkeypatch)
    seen = []
    ledger.set_trace_callback(seen.append)
    h.fold(ledger, now=NOW, apply=True)
    h.fold(ledger, now=NOW + DAY, apply=True)
    assert sum(s.upper() == "VACUUM" for s in seen) == 1
    assert seen.index("PRAGMA auto_vacuum=INCREMENTAL") < seen.index("VACUUM")
    assert sum(s.upper() == "PRAGMA INCREMENTAL_VACUUM" for s in seen) == 2


def test_claude_bookkeeping_leaves_live_copies_and_prunes_only_gone_old_files(ledger, monkeypatch, tmp_path):
    h = module(monkeypatch)
    import usage_db_claude
    usage_db_claude._ClaudeIngest(ledger, tmp_path, {}, 0, NOW)
    gone, live = tmp_path / "gone.jsonl", tmp_path / "live.jsonl"
    live.write_text("{}\n")
    for file in (gone, live):
        ledger.execute("INSERT INTO claude_ingest_files(path,mtime_ns) VALUES (?,?)", (str(file), int(BASE * 1e9)))
    for mid in ("gone", "shared"):
        ledger.execute("INSERT INTO claude_ingest_responses(mid,at,first_file) VALUES (?,?,?)", (mid, BASE, str(gone)))
        ledger.execute("INSERT INTO claude_ingest_claims(mid,sid,file) VALUES (?,'s',?)", (mid, str(gone)))
        ledger.execute("INSERT INTO claude_ingest_session_calls VALUES ('s',?,?)", ("claude:" + mid, BASE))
        ledger.execute("INSERT INTO claude_ingest_timings(mid,sid,stopped_at) VALUES (?,'s',?)", (mid, BASE))
    ledger.execute("INSERT INTO claude_ingest_claims(mid,sid,file) VALUES ('shared','copy',?)", (str(live),))
    ledger.commit()
    h.fold(ledger, now=NOW, apply=True)
    assert [r[0] for r in ledger.execute("SELECT mid FROM claude_ingest_responses")] == ["shared"]
    assert [r[0] for r in ledger.execute("SELECT mid FROM claude_ingest_timings")] == ["shared"]
    assert [r[0] for r in ledger.execute("SELECT path FROM claude_ingest_files")] == [str(live)]


def test_fold_selects_indexed_session_ranges_not_a_full_table_for_each_session(ledger, monkeypatch):
    h = module(monkeypatch)
    statements = []
    ledger.set_trace_callback(statements.append)
    for table in h.CLOCKS:
        h._session_rows(ledger, table, "s", None, CUT)
        query = statements[-1]
        plan = [r[3] for r in ledger.execute("EXPLAIN QUERY PLAN " + query)]
        assert not any("SCAN " + table in row for row in plan), (table, plan)


def test_compaction_retry_uses_the_persisted_incremental_mode(ledger, monkeypatch):
    h = module(monkeypatch)
    seen, failed = [], []
    ledger.set_trace_callback(seen.append)
    original = h.state_put
    def interrupted(db, key, value):
        if key == "horizon_compacted_at" and not failed:
            failed.append(True)
            raise RuntimeError("fixture checkpoint failure")
        return original(db, key, value)
    monkeypatch.setattr(h, "state_put", interrupted)
    with pytest.raises(RuntimeError, match="fixture checkpoint failure"):
        h.fold(ledger, now=NOW, apply=True)
    assert ledger.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
    h.fold(ledger, now=NOW, apply=True)
    assert sum(s.upper() == "VACUUM" for s in seen) == 1


def test_old_reading_cells_preserve_the_last_valid_stale_meter_anchor(ledger, monkeypatch):
    h = module(monkeypatch)
    import usage_db_quota
    ledger.execute("UPDATE calls SET provider='xai'")
    for ident, at, used, status in (("first", BASE + 100, 10, "ok"),
                                    ("last-valid", BASE + 200, 20, "ok"),
                                    ("stale", BASE + 300, None, "stale")):
        ledger.execute("""INSERT INTO quota_readings(id,provider,account,window,observed_at,used_percent,status,source,unit)
                          VALUES (?,'grok','a','weekly',?,?,?,'fixture','percent')""", (ident, at, used, status))
    ledger.commit()
    spec = {"calls_provider": "xai", "tokens_per_point": 1}
    before = usage_db_quota._estimated_series(ledger, "grok", "a", "weekly", spec, NOW)
    h.fold(ledger, now=NOW, apply=True)
    assert usage_db_quota._estimated_series(ledger, "grok", "a", "weekly", spec, NOW) == before


def test_unfinished_claude_responses_fold_as_unknown_without_losing_reported_scalars(ledger, monkeypatch):
    h = module(monkeypatch)
    ledger.execute("UPDATE calls SET source='claude',finish=NULL WHERE id='old'")
    ledger.commit()
    h.fold(ledger, now=NOW, apply=True)
    assert ledger.execute("SELECT sum(unknown_usage) FROM daily").fetchone()[0] == 2
    assert ledger.execute("SELECT sum(input_uncached+output) FROM daily").fetchone()[0] == 60
    assert ledger.execute("SELECT min(first_allowance) FROM daily").fetchone()[0] == BASE + 1
