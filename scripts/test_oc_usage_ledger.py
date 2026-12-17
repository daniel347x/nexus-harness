"""Offline read-only tests for oc_usage_ledger: recorded spend only, fixed db_path, zero synthesis."""
import os
import sqlite3
import stat
from datetime import datetime, timezone

import pytest

import oc_usage_ledger as ledger
import usage_db_store

NOW = datetime(2026, 12, 15, 18, 0, 0, tzinfo=timezone.utc).timestamp()
DAY_START = datetime(2026, 12, 15, 0, 0, 0, tzinfo=timezone.utc).timestamp()
MONTH_START = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc).timestamp()


def _make_usage_db(tmp_path, *, build_at=NOW - 7200):
    db_file = tmp_path / "usage.sqlite"
    db = usage_db_store.connect(db_file)
    try:
        if build_at is not None:
            db.execute(
                "INSERT INTO builds (started_at, completed_at, since, until, program, receipt) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (build_at - 10, build_at, MONTH_START, build_at, None, "ok"),
            )
        rows = [
            ("c1", "s1", DAY_START + 3600, "opendesign", "deepseek-v4.1-flash", 1.25, 1),
            ("c2", "s1", DAY_START + 7200, "opendesign", "deepseek-v4.1-flash", None, 1),
            ("c3", "s2", MONTH_START + 86400, "opendesign", "deepseek-v4.1-flash", 4.50, 1),
            ("c4", "s3", DAY_START + 3600, "other-provider", "gpt-x", 99.0, 1),
        ]
        for cid, sid, ts, prov, model, usd, known in rows:
            db.execute(
                "INSERT INTO calls (id, session_id, timestamp, provider, model, api_proxy_usd, usage_known) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (cid, sid, ts, prov, model, usd, known),
            )
        db.commit()
    finally:
        db.close()
    return db_file


def test_db_path_is_fixed_with_zero_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("OC_USAGE_DB", str(tmp_path / "ignored.sqlite"))
    assert ledger.db_path() == ledger.DEFAULT_DB


def test_ledger_reads_readonly_utc_bounds_and_raw_build_timestamp_with_no_stale_or_windows(tmp_path):
    db_file = _make_usage_db(tmp_path, build_at=NOW - 10_000)
    os.chmod(db_file, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    try:
        reading = ledger.ledger_usage("od-ledger", {"providers": ["opendesign"]}, now=NOW, path=db_file)
    finally:
        os.chmod(db_file, stat.S_IRUSR | stat.S_IWUSR)

    assert reading["ok"] is True and reading["status"] == "ok" and reading["stale"] is False
    assert reading["windows"] == [] and reading["balances"] == []
    assert reading["observed_at"] == pytest.approx(NOW - 10_000)
    pdata = reading["provider_data"]
    assert pdata["last_build_at"] == pytest.approx(NOW - 10_000)
    assert pdata["periods"]["utc_day"]["total_usd"] == pytest.approx(1.25)
    assert pdata["periods"]["utc_day"]["total_calls"] == 2
    assert pdata["periods"]["utc_day"]["unpriced_calls"] == 1
    assert pdata["periods"]["utc_month"]["total_usd"] == pytest.approx(5.75)
    assert pdata["periods"]["utc_month"]["total_calls"] == 3
    rendered = "\n".join(ledger.render_ledger(reading))
    assert "$1.25 recorded" in rendered and "$5.75 recorded" in rendered and "%" not in rendered


def test_ledger_explicit_since_until_bounds_and_unlabelled_account(tmp_path):
    db_file = _make_usage_db(tmp_path)
    reading = ledger.ledger_usage(
        None,
        {"providers": ["opendesign"]},
        since=MONTH_START,
        until=DAY_START - 1,
        now=NOW,
        path=db_file,
    )
    assert reading["ok"] is True
    assert reading["account"]["label"] is None
    assert "main" not in reading["id"] and "not recorded" in reading["id"]
    assert reading["provider_data"]["periods"]["range"]["total_usd"] == pytest.approx(4.50)
    assert reading["provider_data"]["periods"]["range"]["total_calls"] == 1


def test_ledger_missing_db_and_sqlite_error_fail_visibly_not_known(tmp_path):
    missing = ledger.ledger_usage("x", {"providers": ["opendesign"]}, now=NOW, path=tmp_path / "nope.sqlite")
    assert missing["ok"] is False and missing["status"] == "not_known"
    assert "usage database not found" in missing["error"]

    broken = tmp_path / "broken.sqlite"
    sqlite3.connect(broken).close()  # empty DB lacking builds / usage_ledger_calls
    failed = ledger.ledger_usage("x", {"providers": ["opendesign"]}, now=NOW, path=broken)
    assert failed["ok"] is False and failed["status"] == "not_known"
    assert "OperationalError" in failed["error"]
