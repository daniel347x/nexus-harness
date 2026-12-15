"""The v7 order-closed detail fold: plan, aggregates, rollback, thinning, status and daily invocation."""
from datetime import datetime, timezone
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import usage_db_store as store
from test_usage_db_totals import BASE, DAY

NOW = BASE + 80 * DAY
CUT = NOW - 30 * DAY


@pytest.fixture
def ledger(tmp_path):
    db = store.connect(tmp_path / "usage.sqlite")
    store.upsert_session(db, {"id": "s", "backend": "claude", "provider": "test", "model": "m",
                              "program_root": "[ap:ABC123]", "seat_role": "implementer"})
    store.upsert_call(db, {"id": "old", "session_id": "s", "timestamp": BASE + 1,
                          "provider": "test", "model": "m", "input_uncached": 10, "output": 20,
                          "usage_known": 1, "api_proxy_usd": 2})
    store.upsert_call(db, {"id": "open", "session_id": "s", "timestamp": BASE + 2, "provider": "test",
                          "model": "m", "input_uncached": 1, "output": 1, "usage_known": 1,
                          "is_final": 0, "order_closed": 0})
    store.upsert_call(db, {"id": "edge", "session_id": "s", "timestamp": CUT, "provider": "test",
                          "model": "m", "input_uncached": 1, "output": 1, "usage_known": 1})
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


def test_dry_run_reports_every_table_without_changing_the_ledger(ledger):
    changes = ledger.total_changes
    plan = ledger_module().fold(ledger, now=NOW)
    assert ledger.total_changes == changes
    assert plan["would_fold"] == {"calls": 1, "turns": 1, "tool_calls": 1, "tap_observations": 1, "refusals": 1}
    assert set(plan["would_thin"]) >= {"quota_readings", "quota_samples", "chatgpt_login_observations"}
    assert plan["applied"] is False
    assert store.state_get(ledger, "horizon_last_day") is None


def ledger_module():
    import usage_db_horizon
    return usage_db_horizon


def test_one_session_commits_aggregates_deletes_and_its_folded_bounds(ledger):
    h = ledger_module()
    result = h.fold(ledger, now=NOW, apply=True)
    assert result["folded_sessions"] == 1 and result["rows_folded"] == 5
    assert [r[0] for r in ledger.execute("SELECT id FROM calls ORDER BY id")] == ["edge", "open"]
    assert tuple(ledger.execute("SELECT sum(calls),sum(unmatched_tap_count) FROM daily").fetchone()) == (1, 1)
    assert tuple(ledger.execute("SELECT folded_first_call,folded_last_call,folded_call_count "
                                "FROM sessions WHERE id='s'").fetchone()) == (BASE + 1, BASE + 1, 1)
    # Two finalized calls: the folded prefix plus the live edge row (the open row never counts).
    assert tuple(ledger.execute("SELECT first_call,last_call,call_count FROM sessions").fetchone()) == (
        BASE + 1, CUT, 2)
    again = h.fold(ledger, now=NOW, apply=True)
    assert again["rows_folded"] == 0
    assert ledger.execute("SELECT sum(calls) FROM daily").fetchone()[0] == 1


def test_a_failed_session_leaves_no_half_fold_and_records_failure(ledger, tmp_path):
    h = ledger_module()
    ledger.execute("CREATE TRIGGER fail_fold BEFORE DELETE ON tool_calls "
                   "BEGIN SELECT RAISE(ABORT,'fixture fold failure'); END")
    ledger.commit()
    with pytest.raises(sqlite3.DatabaseError):
        h.fold(ledger, now=NOW, apply=True)
    assert ledger.execute("SELECT count(*) FROM daily").fetchone()[0] == 0
    assert ledger.execute("SELECT count(*) FROM calls").fetchone()[0] == 3
    assert ledger.execute("SELECT folded_call_count FROM sessions WHERE id='s'").fetchone()[0] == 0
    status = json.loads((tmp_path / "usage-horizon/status.json").read_text())
    assert status["ok"] is False and "fixture fold failure" in status["error"]


def test_reading_cells_keep_recent_rows_and_both_old_cell_edges(ledger):
    h = ledger_module()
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
    assert [r[0] for r in ledger.execute("SELECT call_id FROM chatgpt_login_observations ORDER BY observed_at")] == [
        "0", "2", "3", "4"]
    assert {r[0] for r in ledger.execute("SELECT reading_id FROM quota_samples")} == {"0", "2", "3", "4"}
    assert ledger.execute("SELECT count(*) FROM quota_samples WHERE reading_id='0'").fetchone()[0] == 2
    assert ledger.execute("PRAGMA auto_vacuum").fetchone()[0] == 2


def test_status_is_written_only_on_apply_and_counts_the_run(ledger, tmp_path):
    h = ledger_module()
    assert not (tmp_path / "usage-horizon/status.json").exists()
    h.fold(ledger, now=NOW)
    assert not (tmp_path / "usage-horizon/status.json").exists()
    h.fold(ledger, now=NOW, apply=True)
    path = tmp_path / "usage-horizon/status.json"
    status = json.loads(path.read_text())
    assert {"at", "ok", "folded_sessions", "rows_folded", "thinned_rows", "error"} <= set(status)
    assert status["ok"] is True and status["rows_folded"] == 5
    assert datetime.fromisoformat(status["at"].replace("Z", "+00:00")).tzinfo == timezone.utc
    assert not list(path.parent.glob("*.tmp"))


def test_horizon_cli_defaults_to_a_read_only_plan(ledger, capsys, monkeypatch):
    import oc_usage_db
    monkeypatch.setattr(oc_usage_db.time, "time", lambda: NOW)
    path = ledger.execute("PRAGMA database_list").fetchone()[2]
    assert oc_usage_db.main(["horizon", "--db", path, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["would_fold"]["calls"] == 1
    assert result["applied"] is False
    assert ledger.execute("SELECT count(*) FROM daily").fetchone()[0] == 0


def test_daily_step_runs_once_per_utc_day_after_ingest_commits(ledger, monkeypatch):
    h = ledger_module()
    seen = []

    def fake(db, *, now, apply):
        assert not db.in_transaction
        seen.append((now, apply))
        store.state_put(db, "horizon_last_day", datetime.fromtimestamp(now, timezone.utc).date().isoformat())
        db.commit()
        return {"applied": False, "ok": True}

    monkeypatch.setattr(h, "fold", fake)
    assert h.run_daily(ledger, now=NOW) == {"applied": False, "ok": True}
    assert h.run_daily(ledger, now=NOW + 100) is None
    assert h.run_daily(ledger, now=NOW + DAY) == {"applied": False, "ok": True}
    assert seen == [(NOW, True), (NOW + DAY, True)]


def test_existing_build_window_assertions_with_the_new_daily_hook(tmp_path, monkeypatch):
    """Reuse every existing interval assertion, adding only an inert daily-boundary witness."""
    import usage_db_horizon
    from test_usage_db_build_window import test_build_uses_one_gap_complete_interval_for_every_seam
    seen = []

    def daily(db, *, now):
        seen.append(db.in_transaction)
        return None

    monkeypatch.setattr(usage_db_horizon, "run_daily", daily)
    test_build_uses_one_gap_complete_interval_for_every_seam(tmp_path, monkeypatch, 10_000, 1000)
    assert seen == [False]


def test_compaction_reclaims_each_pass_without_re_vacuuming(ledger):
    h = ledger_module()
    seen = []
    ledger.set_trace_callback(seen.append)
    h.fold(ledger, now=NOW, apply=True)
    h.fold(ledger, now=NOW + DAY, apply=True)
    assert sum(s.upper() == "VACUUM" for s in seen) == 0
    assert sum(s.upper() == "PRAGMA INCREMENTAL_VACUUM" for s in seen) == 2


def test_an_unreported_call_folds_as_unknown_without_losing_reported_scalars(tmp_path):
    db = store.connect(tmp_path / "usage.sqlite")
    try:
        store.upsert_session(db, {"id": "u", "backend": "claude"})
        store.upsert_call(db, {"id": "known", "session_id": "u", "timestamp": BASE + 1, "provider": "test",
                              "input_uncached": 10, "output": 20, "usage_known": 1, "reasoning": None})
        store.upsert_call(db, {"id": "unknown", "session_id": "u", "timestamp": BASE + 2, "provider": "test",
                              "input_uncached": 30, "output": 40, "usage_known": 0, "reasoning": None})
        db.commit()
        result = ledger_module().fold(db, now=NOW, apply=True)
        assert result["rows_folded"] == 2
        assert db.execute("SELECT sum(unknown_usage),sum(reasoning_null) FROM daily").fetchone()[:] == (1, 2)
        assert db.execute("SELECT sum(input_uncached+output) FROM daily").fetchone()[0] == 100
        assert db.execute("SELECT min(first_allowance) FROM daily").fetchone()[0] == BASE + 1
    finally:
        db.close()
