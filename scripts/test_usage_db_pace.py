"""Display-only pace: each window's latest provider-reported percent and reset, plus the peak clocks.

Offline tests only: every database is a temporary file, every clock a fixed stamp.
"""
from __future__ import annotations

import sys
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import usage_db_prices as prices  # noqa: E402
import usage_db_quota as quota  # noqa: E402

NOW = 1_792_200_000.0
HOUR = 3600


def connect(path):
    import usage_db_store
    return usage_db_store.connect(Path(path))


def seed(conn, provider, account, window, points, *, unit="percent", limit=100.0,
         resets=None, status="ok", meter_kind=None, raw="{}"):
    """One window's series: points are (observed_at, percent)."""
    description=json.loads(raw)
    description["account"]={"label":account}
    raw=json.dumps(description)
    for observed, percent in points:
        used = percent if unit == "percent" else (None if percent is None else percent / 100.0 * limit)
        conn.execute(
            "INSERT INTO quota_readings (id, sampled_at, observed_at, provider, account, window, unit,"
            " used, limit_value, remaining, used_percent, resets_at, age_seconds, status, source, raw,"
            " meter_kind)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"{provider}:{account}:{window}:{observed}:{percent}", observed, observed, provider, provider+":"+account,
             window, unit, used, limit, None if limit is None or used is None else limit - used, percent,
              resets, None, status, "test", raw, meter_kind))
        conn.execute("INSERT INTO quota_samples(reading_id,sampled_at,source) VALUES(?,?,?)",
                     (f"{provider}:{account}:{window}:{observed}:{percent}", observed, "test"))
    conn.commit()


def seed_balance(conn, provider, account, balance_id, points, *, limit=26500.0):
    """A balance's series: points are (observed_at, remaining dollars)."""
    for observed, remaining in points:
        conn.execute(
            "INSERT INTO quota_readings (id, sampled_at, observed_at, provider, account, window, unit,"
            " used, limit_value, remaining, used_percent, resets_at, age_seconds, status, source, raw,"
            " meter_kind, rollup_kind, budget_period_kind)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"{provider}:{account}:{balance_id}:{observed}:{remaining}", observed, observed, provider, provider+":"+account,
              "balance:" + balance_id, "usd", None, limit, remaining, None, None, None, "ok", "test", json.dumps({"account":{"label":account}}),
              "balance", "balance", "lifetime"))
        conn.execute("INSERT INTO quota_samples(reading_id,sampled_at,source) VALUES(?,?,?)",
                     (f"{provider}:{account}:{balance_id}:{observed}:{remaining}", observed, "test"))
    conn.commit()


def test_display_pace_returns_the_latest_reading_per_window_and_its_line_to_aim(tmp_path):
    path = tmp_path / "usage.sqlite"
    conn = connect(path)
    seed(conn, "claude", "personal", "weekly", [(NOW - 24 * HOUR, 14.0)], resets=NOW + 84 * HOUR)
    seed(conn, "claude", "personal", "weekly", [(NOW, 18.0)], resets=NOW + 84 * HOUR)
    rows = quota.display_pace(path, now=NOW)
    assert len(rows) == 1
    row = rows[0]
    assert (row["provider"], row["account"], row["window"]) == ("claude", "claude:personal", "weekly")
    assert row["used_percent"] == pytest.approx(18.0)
    assert row["pace"]["status"] == "known"
    assert row["pace"]["aim"] is None
    assert row["pace"]["hours_left"] == pytest.approx(84.0)
    assert row["pace"]["remaining_percent"] == pytest.approx(82.0)
    assert row["pace"]["line_per_hour"] == pytest.approx(round(82 / 84, 4))
    aimed = quota.display_pace(conn, aim=95.0, now=NOW)[0]
    assert aimed["pace"]["remaining_percent"] == pytest.approx(77.0)
    assert aimed["pace"]["line_per_hour"] == pytest.approx(round(77 / 84, 4))


@pytest.mark.parametrize("percent,resets", [(None, NOW + 84 * HOUR), (18.0, None), (None, None)])
def test_display_pace_reports_not_known_without_a_percent_or_a_reset(tmp_path, percent, resets):
    conn = connect(tmp_path / "usage.sqlite")
    seed(conn, "claude", "personal", "weekly", [(NOW, percent)], resets=resets)
    pace = quota.display_pace(conn, now=NOW)[0]["pace"]
    assert pace["status"] == "not known" and pace["line_per_hour"] is None
    assert pace["used_percent"] == percent and pace["resets_at"] == resets


def test_display_pace_until_never_reads_a_reading_after_the_cut(tmp_path):
    conn = connect(tmp_path / "usage.sqlite")
    cut = NOW - 10 * HOUR
    seed(conn, "claude", "personal", "weekly", [(cut - 6 * HOUR, 10.0)], resets=NOW + 84 * HOUR)
    seed(conn, "claude", "personal", "weekly", [(cut + 2 * HOUR, 40.0), (NOW, 60.0)], resets=NOW + 84 * HOUR)
    assert quota.display_pace(conn, now=cut)[0]["used_percent"] == pytest.approx(60.0)
    row = quota.display_pace(conn, now=cut, until=cut)[0]
    assert row["used_percent"] == pytest.approx(10.0)
    assert row["observed_at"] == cut - 6 * HOUR


def test_display_pace_reads_a_balance_row_without_inventing_a_pace(tmp_path):
    conn = connect(tmp_path / "usage.sqlite")
    seed_balance(conn, "openrouter", "main", "credits", [(NOW - HOUR, 430.0)])
    row = quota.display_pace(conn, now=NOW)[0]
    assert (row["window"], row["kind"], row["unit"]) == ("balance:credits", "balance", "usd")
    assert row["remaining"] == pytest.approx(430.0)
    assert row["pace"]["status"] == "not known" and row["pace"]["line_per_hour"] is None


def test_display_pace_orders_rows_by_pool_and_window(tmp_path):
    conn = connect(tmp_path / "usage.sqlite")
    seed(conn, "zai", "main", "weekly", [(NOW, 20.0)], resets=NOW + 60 * HOUR)
    seed(conn, "claude", "personal", "5h", [(NOW, 5.0)], resets=NOW + 2 * HOUR)
    seed(conn, "claude", "personal", "weekly", [(NOW, 6.0)], resets=NOW + 84 * HOUR)
    assert [(r["provider"], r["account"], r["window"]) for r in quota.display_pace(conn, now=NOW)] == [
        ("claude", "claude:personal", "5h"), ("claude", "claude:personal", "weekly"), ("zai", "zai:main", "weekly")]


@pytest.mark.parametrize("aim", [0.0, -1.0, 100.5])
def test_display_pace_rejects_an_out_of_range_aim(tmp_path, aim):
    conn = connect(tmp_path / "usage.sqlite")
    with pytest.raises(ValueError):
        quota.display_pace(conn, aim=aim, now=NOW)


def test_display_pace_handles_a_window_whose_reading_never_reported_a_reset(tmp_path):
    conn = connect(tmp_path / "usage.sqlite")
    seed(conn, "chatgpt", "work", "weekly", [(NOW, 5.0)], resets=None)
    row = quota.display_pace(conn, now=NOW)[0]
    assert row["resets_at"] is None and row["pace"]["status"] == "not known"


def test_display_pace_maps_the_peak_clock_for_pools_and_leaves_the_rest_none(tmp_path):
    mon_peak = datetime(2026, 11, 16, 7, 30, tzinfo=timezone.utc).timestamp()
    conn = connect(tmp_path / "usage.sqlite")
    seed(conn, "zai", "main", "weekly", [(NOW, 20.0)], resets=NOW + 60 * HOUR)
    seed(conn, "kimi", "main", "weekly", [(NOW, 20.0)], resets=NOW + 60 * HOUR)
    rows = {r["provider"]: r for r in quota.display_pace(conn, now=mon_peak)}
    assert rows["zai"]["peak"]["multiplier"] == 2 and rows["zai"]["peak"]["now"] is True
    assert rows["kimi"]["peak"] is None
    assert quota.peak_for_reading({"provider": "ledger",
                                   "provider_data": {"opencode_providers": ["opencode-go"]}}, mon_peak)["now"] is True


def test_render_pace_draws_one_line_per_display_row():
    import oc_usage_db

    rows = [
        {"provider": "claude", "account": "personal", "window": "weekly", "unit": "percent",
         "kind": "window", "used_percent": 18.0, "resets_at": NOW + 84 * HOUR, "observed_at": NOW,
         "status": "ok",
         "pace": {"status": "known", "aim": None, "used_percent": 18.0, "resets_at": NOW + 84 * HOUR,
                  "hours_left": 84.0, "remaining_percent": 82.0, "line_per_hour": 0.9762},
         "peak": None},
        {"provider": "opencode-go", "account": "go", "window": "monthly", "unit": "percent",
         "kind": "window", "used_percent": None, "resets_at": None, "observed_at": NOW, "status": "stale",
         "pace": {"status": "not known", "hours_left": None, "line_per_hour": None}, "peak": None},
        {"provider": "openrouter", "account": "main", "window": "balance:credits", "unit": "usd",
         "kind": "balance", "remaining": 430.0, "used_percent": None, "resets_at": None,
         "observed_at": NOW, "status": "ok",
         "pace": {"status": "not known", "hours_left": None, "line_per_hour": None}, "peak": None},
    ]
    lines = oc_usage_db.render_pace(rows).splitlines()
    assert len(lines) == 3
    assert "line 0.98%/h" in lines[0] and "84 h left" in lines[0] and "resets" in lines[0]
    assert "not known" in lines[1]
    assert "$430.00 left" in lines[2]


@pytest.mark.parametrize("argv,expected", [([], None), (["--aim", "80"], 80.0)])
def test_pace_cli_reads_display_pace_with_the_optional_aim(tmp_path, monkeypatch, capsys, argv, expected):
    import oc_usage_db

    seen = []

    def display(db, *, aim=None, now=None, until=None):
        seen.append(aim)
        return []

    monkeypatch.setattr(quota, "display_pace", display)
    assert oc_usage_db.main(["pace", "--db", str(tmp_path / "usage.sqlite"), "--json", *argv]) == 0
    assert seen == [expected]
    assert capsys.readouterr().out.strip() == "[]"


def test_pace_cli_rejects_an_aim_outside_the_percent_range(tmp_path):
    import oc_usage_db

    with pytest.raises(SystemExit):
        oc_usage_db.main(["pace", "--db", str(tmp_path / "usage.sqlite"), "--aim", "0"])


# ---------------------------------------------------------------------- peak clocks

MON_0730 = datetime(2026, 11, 16, 7, 30, tzinfo=timezone.utc).timestamp()   # SGT 15:30, z.ai peak, Go peak
MON_0500 = datetime(2026, 11, 16, 5, 0, tzinfo=timezone.utc).timestamp()    # Go: between its windows
MON_NOON = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc).timestamp()   # SGT 20:00, past both Go windows
SAT_0730 = datetime(2026, 11, 14, 7, 30, tzinfo=timezone.utc).timestamp()   # Saturday: no clock anywhere
FRI_1100 = datetime(2026, 11, 20, 11, 0, tzinfo=timezone.utc).timestamp()   # Friday, past both Go windows


def test_peak_clock_zai_singapore_weekdays():
    peak = prices.peak_clock("zai", MON_0730)
    assert peak["now"] is True and peak["multiplier"] == 2
    assert peak["next_end"] == datetime(2026, 11, 16, 10, 0, tzinfo=timezone.utc).timestamp()
    assert peak["next_start"] == datetime(2026, 11, 17, 6, 0, tzinfo=timezone.utc).timestamp()
    later = prices.peak_clock("zai", MON_NOON)
    assert later["now"] is False
    assert later["next_start"] == datetime(2026, 11, 17, 6, 0, tzinfo=timezone.utc).timestamp()
    weekend = prices.peak_clock("zai", SAT_0730)
    assert weekend["now"] is False
    assert weekend["next_start"] == datetime(2026, 11, 16, 6, 0, tzinfo=timezone.utc).timestamp()


def test_peak_clock_go_deepseek_utc_windows():
    peak = prices.peak_clock("opencode-go", MON_0730)
    assert peak["now"] is True
    assert peak["next_end"] == datetime(2026, 11, 16, 10, 0, tzinfo=timezone.utc).timestamp()
    assert peak["next_start"] == datetime(2026, 11, 17, 1, 0, tzinfo=timezone.utc).timestamp()
    gap = prices.peak_clock("opencode-go", MON_0500)
    assert gap["now"] is False
    assert gap["next_start"] == datetime(2026, 11, 16, 6, 0, tzinfo=timezone.utc).timestamp()
    assert gap["next_end"] == datetime(2026, 11, 16, 10, 0, tzinfo=timezone.utc).timestamp()
    week_end = prices.peak_clock("opencode-go", FRI_1100)
    assert week_end["now"] is False
    assert week_end["next_start"] == datetime(2026, 11, 23, 1, 0, tzinfo=timezone.utc).timestamp()


def test_peak_clock_agrees_with_the_price_predicates():
    for stamp in (MON_0730, MON_0500, MON_NOON, SAT_0730, FRI_1100):
        assert bool(prices.is_peak(stamp)) is prices.peak_clock("zai", stamp)["now"]
        assert bool(prices.is_go_peak(stamp)) is prices.peak_clock("opencode-go", stamp)["now"]


def test_peak_for_reading_maps_pools_and_leaves_the_rest_none():
    assert quota.peak_for_reading({"provider": "zai"}, MON_0730)["multiplier"] == 2
    go_ledger = quota.peak_for_reading({"provider": "ledger",
                                        "provider_data": {"opencode_providers": ["opencode-go"]}}, MON_0730)
    assert go_ledger["now"] is True
    assert quota.peak_for_reading({"provider": "kimi"}, MON_0730) is None
    assert quota.peak_for_reading({"provider": "claude"}, MON_0730) is None
    assert quota.peak_for_reading({"provider": "ledger",
                                   "provider_data": {"opencode_providers": ["openrouter"]}}, MON_0730) is None
