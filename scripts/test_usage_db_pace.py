"""Pace: burn, line, projection, state, peak clocks and the stale-meter estimate, from quota_readings.

Offline tests only: every database is a temporary file, every clock a fixed stamp."""
from __future__ import annotations

import copy
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_usage_api as api  # noqa: E402
import usage_db_prices as prices  # noqa: E402
import usage_db_quota as quota  # noqa: E402

NOW = 1_792_200_000.0
HOUR = 3600
DAY = 86400


def connect(path):
    import usage_db_store
    return usage_db_store.connect(Path(path))


def seed(conn, provider, account, window, points, *, unit="percent", limit=100.0,
         resets=None, status="ok"):
    """One window's series: points are (observed_at, percent)."""
    for observed, percent in points:
        used = percent if unit == "percent" else percent / 100.0 * limit
        conn.execute(
            "INSERT INTO quota_readings (id, sampled_at, observed_at, provider, account, window, unit,"
            " used, limit_value, remaining, used_percent, resets_at, age_seconds, status, source, raw)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"{provider}:{account}:{window}:{observed}", observed, observed, provider, account,
             window, unit, used, limit, None if limit is None else limit - used, percent,
             resets, None, status, "test", "{}"))
    conn.commit()


def seed_balance(conn, provider, account, balance_id, points, *, limit=26500.0):
    """A balance's series: points are (observed_at, remaining dollars)."""
    for observed, remaining in points:
        conn.execute(
            "INSERT INTO quota_readings (id, sampled_at, observed_at, provider, account, window, unit,"
            " used, limit_value, remaining, used_percent, resets_at, age_seconds, status, source, raw)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"{provider}:{account}:{balance_id}:{observed}", observed, observed, provider, account,
             "balance:" + balance_id, "usd", None, limit, remaining, None, None, None, "ok", "test", "{}"))
    conn.commit()


def series(start_percent, hours_back, step_hours=6, step_percent=1.0):
    """A steady climb ending at NOW."""
    points = []
    percent = start_percent
    for hours in range(hours_back, -1, -step_hours):
        points.append((NOW - hours * HOUR, round(percent, 3)))
        percent += step_percent
    return points


def reading(provider, *, label="main", status="ok", windows=(), balances=(), observed=NOW,
            provider_data=None):
    return {"schemaVersion": 1, "id": f"{provider}:{label}", "provider": provider,
            "account": {"label": label, "identity": "cred", "active": True, "binding": "test",
                        "plan": None, "origin": "file"},
            "ok": status == "ok", "status": status, "source": "test", "observed_at": observed,
            "age_seconds": 0, "stale": status != "ok", "error": None, "retry_at": None,
            "windows": [dict(w) for w in windows], "balances": [dict(b) for b in balances],
            "banked_resets": None, "models": None, "capabilities": {}, "notes": [],
            "provider_data": provider_data or {}}


def window(window_id="weekly", *, percent=19.0, resets=None, unit="percent", limit=100.0):
    used = None if percent is None else percent / 100.0 * limit
    return {"id": window_id, "label": window_id, "kind": "weekly", "seconds": None, "unit": unit,
            "used": used, "limit": limit,
            "remaining": None if used is None or limit is None else limit - used, "percent_used": percent,
            "percent_resolution": None, "resets_at": resets, "reset_semantics": "timestamp",
            "scope": "account", "model": None}


# ---------------------------------------------------------------- segmentation

def test_a_falling_reading_starts_a_new_period():
    points = [(NOW - 30 * HOUR, 50.0, None), (NOW - 6 * HOUR, 5.0, None), (NOW, 6.0, None)]
    segments = quota._segments(points)
    assert len(segments) == 2
    assert segments[-1] == [(NOW - 6 * HOUR, 5.0, None), (NOW, 6.0, None)]


def test_a_reset_anchor_jump_of_over_six_hours_starts_a_new_period():
    points = [(NOW - 30 * HOUR, 50.0, NOW + 84 * HOUR), (NOW - 6 * HOUR, 52.0, NOW + 8 * DAY),
              (NOW, 53.0, NOW + 8 * DAY)]   # a banked reset pushes the reset days out
    assert len(quota._segments(points)) == 2


def test_a_small_forward_drift_is_the_same_period():
    points = [(NOW - 30 * HOUR, 50.0, NOW + 84 * HOUR), (NOW - 6 * HOUR, 52.0, NOW + 90 * HOUR),
              (NOW, 53.0, NOW + 96 * HOUR)]
    assert len(quota._segments(points)) == 1


def test_an_expired_reset_before_a_later_reading_starts_a_new_period():
    points = [(NOW - 30 * HOUR, 50.0, NOW - 10 * HOUR),   # the recorded reset passed mid-series
              (NOW - 6 * HOUR, 5.0, NOW + 4 * HOUR)]
    assert len(quota._segments(points)) == 2


def test_sub_second_reset_jitter_is_drift_not_a_new_period():
    points = [(NOW - 30 * HOUR, 50.0, NOW + 84 * HOUR + 0.6), (NOW - 6 * HOUR, 52.0, NOW + 84 * HOUR + 0.1),
              (NOW, 53.0, NOW + 84 * HOUR + 0.7)]
    assert len(quota._segments(points)) == 1


# ---------------------------------------------------------------------- burns

def test_burn_over_a_full_series_measures_the_lookback():
    segment = [(NOW - hours * HOUR, percent, NOW + 84 * HOUR)
               for hours, percent in ((48, 10.0), (42, 11.0), (36, 12.0), (30, 13.0),
                                      (24, 14.0), (18, 15.0), (12, 16.0), (6, 17.0), (0, 18.0))]
    burns = quota._burns(segment)
    assert burns["h24"] == {"rate": pytest.approx(4 / 24, abs=1e-3), "measured_over_hours": 24.0}
    assert burns["h6"] == {"rate": pytest.approx(1 / 6, abs=1e-3), "measured_over_hours": 6.0}
    # the readings are six hours apart, so the one-hour lookback measures over the six-hour baseline
    assert burns["h1"] == {"rate": pytest.approx(1 / 6, abs=1e-3), "measured_over_hours": 6.0}


def test_a_young_period_measures_only_its_own_span():
    segment = [(NOW - 6 * HOUR, 5.0, NOW + 18 * HOUR), (NOW, 8.0, NOW + 18 * HOUR)]
    burns = quota._burns(segment)
    assert burns["h24"] == {"rate": pytest.approx(3 / 6, abs=1e-3), "measured_over_hours": 6.0}
    assert burns["h1"] == {"rate": pytest.approx(3 / 6, abs=1e-3), "measured_over_hours": 6.0}


def test_a_whole_point_meter_reports_zero_over_a_quiet_hour():
    segment = [(NOW - 3 * HOUR, 13.0, NOW + 69 * HOUR), (NOW - 1 * HOUR, 13.0, NOW + 69 * HOUR),
               (NOW, 13.0, NOW + 69 * HOUR)]
    burns = quota._burns(segment)
    assert burns["h1"] == {"rate": 0.0, "measured_over_hours": 1.0}
    assert burns["h24"]["measured_over_hours"] == 3.0


# -------------------------------------------------------- line, projection, state

def test_line_lands_the_window_on_the_aim():
    segment = [(NOW - 24 * HOUR, 14.0, NOW + 84 * HOUR), (NOW, 18.0, NOW + 84 * HOUR)]
    pace = quota._pace_from_segment(segment, now=NOW, resets_at=NOW + 84 * HOUR,
                                    percent_now=18.0, limit_value=100.0, aim=quota.PACE_AIM_DEFAULT)
    assert pace["hours_left"] == 84.0
    assert pace["line_per_hour"] == pytest.approx((95 - 18) / 84, abs=1e-3)
    assert pace["projected_percent_at_reset"]["h24"] == pytest.approx(18 + (4 / 24) * 84, abs=0.2)
    assert pace["state"] == "cold"
    assert pace["estimated"] is False


def test_credit_windows_project_in_percent_from_credit_burn():
    segment = [(NOW - 24 * HOUR, 1.0, NOW + 60 * HOUR), (NOW, 25.0, NOW + 60 * HOUR)]
    pace = quota._pace_from_segment(segment, now=NOW, resets_at=NOW + 60 * HOUR,
                                    percent_now=25.0, limit_value=140000.0, aim=quota.PACE_AIM_DEFAULT)
    assert pace["line_per_hour"] == pytest.approx((0.95 * 140000 - 0.25 * 140000) / 60, abs=1.0)
    assert pace["burn_per_hour"]["h24"] == {"rate": 1400.0, "measured_over_hours": 24.0}
    assert pace["projected_percent_at_reset"]["h24"] == 85.0
    assert pace["state"] == "on_line"


@pytest.mark.parametrize("limit,percent", [(40.0, 0.6), (140000.0, 0.001), (1_000_000.0, 0.001)])
def test_native_burn_conversion_precedes_rate_rounding(limit, percent):
    # Rounding a tiny points/hour rate first can erase substantial native spend.
    segment = [(NOW - 24 * HOUR, 0.0, NOW + 60 * HOUR),
               (NOW, percent, NOW + 60 * HOUR)]
    pace = quota._pace_from_segment(segment, now=NOW, resets_at=NOW + 60 * HOUR,
                                    percent_now=percent, limit_value=limit, aim=95.0)
    assert pace["burn_per_hour"]["h24"]["rate"] == round(percent * limit / 100 / 24, 3)


@pytest.mark.parametrize("limit,unit", [(140000.0, "credits"), (40.0, "usd"),
                                       (200.0, "points"), (100.0, "percent")])
def test_hot_hour_compares_native_burn_with_native_line(limit, unit):
    # The 24 h trend lands at only 65%; the one-hour burst alone makes it hot.
    # The credit case burns 9,800 credits/h against a 4,083 credits/h line.
    resets = NOW + 12 * HOUR
    segment = [(NOW - 24 * HOUR, 50.0, resets),
               (NOW - HOUR, 53.0, resets), (NOW, 60.0, resets)]
    pace = quota._pace_from_segment(segment, now=NOW, resets_at=resets,
                                    percent_now=60.0, limit_value=limit, aim=95.0)
    assert pace["state"] == "hot", unit
    assert pace["burn_per_hour"]["h1"]["rate"] == round(7 * limit / 100, 3)
    assert pace["line_per_hour"] == round(35 * limit / 100 / 12, 3)
    assert pace["projected_percent_at_reset"]["h24"] == 65.0
    assert pace["burn_per_hour"]["h1"]["rate"] > 2 * pace["line_per_hour"]


def recorded_case(conn, name):
    """Seed exact reduced meter rows; the current live observation stays separate."""
    fixture = json.loads((Path(__file__).parent / "fixtures/usage-pace-0145.json").read_text())
    case = fixture["cases"][name]
    raw = case["window"]
    for index, (observed, used, percent, resets) in enumerate(case["rows"]):
        conn.execute(
            "INSERT INTO quota_readings (id, sampled_at, observed_at, provider, account, window, unit,"
            " used, limit_value, used_percent, resets_at, status, source, raw)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"recorded:{name}:{index}", observed, observed, case["provider"], case["account"],
             raw["id"], raw["unit"], used, raw["limit"], percent, resets, "ok",
             fixture["source"], "{}"))
    conn.commit()
    live = reading(case["provider"], label=case["account"], observed=case["observed_at"],
                   windows=[raw])
    return case, live


@pytest.mark.parametrize("name", ["zai:weekly", "zai:5h"])
def test_recorded_zai_native_burn_and_landing(tmp_path, name):
    from allocator_status import _lands

    path = tmp_path / "usage.sqlite"
    conn = connect(path)
    case, live = recorded_case(conn, name)
    before = copy.deepcopy(live)
    now = case["observed_at"]
    quota.attach_pace(live, db=conn, now=now)
    raw = live["windows"][0]
    pace = raw["pace"]
    # Independently compute native deltas from the percentage series that the
    # existing reader owns. Its two-decimal meter precision is not changed here.
    baseline_times = {"h1": 1794876287.8781924, "h6": 1794858225.0232773,
                      "h24": 1794793359.8941593}
    for key, baseline_time in baseline_times.items():
        baseline = next(row for row in case["rows"] if row[0] == baseline_time)
        hours = (now - baseline_time) / HOUR
        expected_rate = round((raw["percent_used"] - baseline[2]) * raw["limit"] / 100 / hours, 3)
        assert pace["burn_per_hour"][key] == {"rate": expected_rate,
                                             "measured_over_hours": round(hours, 2)}
        assert pace["projected_percent_at_reset"][key] == round(
            raw["percent_used"] + expected_rate / raw["limit"] * 100 * pace["hours_left"], 1)
    assert 900 < pace["burn_per_hour"]["h24"]["rate"] < 1100
    assert 3500 < pace["burn_per_hour"]["h6"]["rate"] < 4500
    assert 2000 < pace["burn_per_hour"]["h1"]["rate"] < 3000
    lands = _lands(raw, now)
    if name == "zai:weekly":
        assert lands[0] > 110 and lands[1] > 400
        assert pace["state"] == "hot"
    else:
        # This short window resets in 0.69 h. Keep the actual projection, not a
        # newly invented wall or a forced state; the account's week is not free.
        assert lands[0] == pytest.approx(86.6, abs=0.1)
        assert lands[1] == pytest.approx(93.8, abs=0.1)
    assert {k: v for k, v in raw.items() if k != "pace"} == before["windows"][0]
    assert "credits/h" in api.pace_line(raw)
    assert f"lands near {pace['projected_percent_at_reset']['h24']:.0f}%" in api.pace_line(raw)
    # The database-only surface and the live-reading surface use the same owner.
    quota.import_reading(conn, before, "recorded current observation", sampled_at=now)
    reported = quota.pace_report(conn, now=now)
    assert len(reported) == 1 and reported[0]["pace"] == pace
    conn.close()


@pytest.mark.parametrize("name", ["claude", "chatgpt", "kimi", "grok", "go"])
def test_recorded_other_provider_pace_is_unchanged(tmp_path, name):
    conn = connect(tmp_path / "usage.sqlite")
    case, live = recorded_case(conn, name)
    before = copy.deepcopy(live)
    quota.attach_pace(live, db=conn, now=case.get("now", case["observed_at"]))
    raw = live["windows"][0]
    assert raw["pace"] == case["expected"]
    assert {k: v for k, v in raw.items() if k != "pace"} == before["windows"][0]
    assert api.pace_line(raw) == api.pace_line({**before["windows"][0], "pace": case["expected"]})
    conn.close()


def test_states_on_line_hot_and_dry():
    def pace_at(percent, h1_rate, hours_left):
        segment = [(NOW - (hours_left + 24) * HOUR, percent - 4.0, NOW + hours_left * HOUR),
                   (NOW - HOUR, percent - h1_rate, NOW + hours_left * HOUR),
                   (NOW, percent, NOW + hours_left * HOUR)]
        return quota._pace_from_segment(segment, now=NOW, resets_at=NOW + hours_left * HOUR,
                                        percent_now=percent, limit_value=100.0, aim=quota.PACE_AIM_DEFAULT)
    assert pace_at(60.0, 0.5, 84.0)["state"] == "cold"          # flat trend projects low
    assert pace_at(80.0, 0.1, 84.0)["state"] == "on_line"       # the design's 86% example family
    assert pace_at(80.0, 2.0, 10.0)["state"] == "on_line"       # below twice the wider 95% line
    assert pace_at(80.0, 3.1, 10.0)["state"] == "hot"           # above twice the line
    assert pace_at(80.0, 0.2, 84.0)["state"] == "on_line"       # below twice the wider 95% line
    assert pace_at(80.0, 0.4, 84.0)["state"] == "hot"           # above twice the line
    assert pace_at(96.0, 0.1, 10.0)["state"] == "dry"


def test_the_design_example_is_on_line():
    # The 95% aim gives line 0.90/h; unchanged burn 0.79/h still lands near 86%.
    segment = [(NOW - 24 * HOUR, 19.0 - 0.79 * 24, NOW + 84 * HOUR), (NOW, 19.0, NOW + 84 * HOUR)]
    pace = quota._pace_from_segment(segment, now=NOW, resets_at=NOW + 84 * HOUR,
                                    percent_now=19.0, limit_value=100.0, aim=quota.PACE_AIM_DEFAULT)
    assert pace["line_per_hour"] == pytest.approx(0.90, abs=0.01)
    assert pace["burn_per_hour"]["h24"]["rate"] == pytest.approx(0.79, abs=0.01)
    assert pace["projected_percent_at_reset"]["h24"] == pytest.approx(86.0, abs=0.8)
    assert pace["state"] == "on_line"


# ------------------------------------------------------------------- balances

def test_balance_rates_over_one_and_seven_days():
    points = [(NOW - 169 * HOUR, 500.0), (NOW - 25 * HOUR, 450.0), (NOW - HOUR, 430.0)]
    pace = quota._balance_pace(points, NOW)
    assert pace["burn_per_day"]["d1"] == {"rate": 20.0, "measured_over_hours": 24.0}
    assert pace["burn_per_day"]["d7"] == {"rate": pytest.approx(10.0, abs=0.01),
                                          "measured_over_hours": 168.0}


def test_a_top_up_starts_a_new_balance_period():
    points = [(NOW - 169 * HOUR, 500.0), (NOW - 73 * HOUR, 430.0), (NOW - 73 * HOUR + 60, 470.0),
              (NOW - HOUR, 430.0)]
    pace = quota._balance_pace(points, NOW)
    assert pace["burn_per_day"]["d7"]["rate"] == pytest.approx(40.0 / 3.0, abs=0.05)
    assert pace["burn_per_day"]["d7"]["measured_over_hours"] == pytest.approx(72.0, abs=0.1)


# ------------------------------------------------------------------ estimates

def test_a_stale_grok_meter_estimates_from_own_calls(tmp_path):
    conn = connect(tmp_path / "usage.sqlite")
    resets = NOW + 47 * HOUR
    seed(conn, "grok", "main", "weekly", [(NOW - 30 * HOUR, 13.0)], resets=resets, status="ok")
    seed(conn, "grok", "main", "weekly", [(NOW - 2 * HOUR, 13.0)], resets=resets, status="stale")
    for index in range(2):  # 31.2M tokens since the last good reading: 2 points at 15.6M a point
        conn.execute("INSERT INTO calls (id, session_id, timestamp, provider, input_uncached, output)"
                     " VALUES (?, 's', ?, 'xai', ?, ?)",
                     (f"c{index}", NOW - HOUR + index, 15_000_000, 600_000))
    conn.commit()
    stale = reading("grok", status="stale", windows=[window("weekly", percent=None, resets=resets)],
                    observed=NOW - 2 * HOUR)
    result = quota.attach_pace(stale, db=tmp_path / "usage.sqlite", now=NOW)
    pace = result["windows"][0]["pace"]
    assert pace["estimated"] is True
    assert pace["estimated_percent_used"] == pytest.approx(15.0, abs=0.01)
    assert pace["line_per_hour"] == pytest.approx((95 - 15) / 47, abs=0.01)
    assert pace["burn_per_hour"]["h24"]["rate"] == pytest.approx(2.0 / 30.0, abs=1e-3)


def test_a_current_grok_meter_is_not_estimated(tmp_path):
    conn = connect(tmp_path / "usage.sqlite")
    seed(conn, "grok", "main", "weekly", [(NOW - 2 * HOUR, 13.0)], resets=NOW + 166 * HOUR, status="ok")
    current = reading("grok", windows=[window("weekly", percent=14.0, resets=NOW + 166 * HOUR)])
    result = quota.attach_pace(current, db=tmp_path / "usage.sqlite", now=NOW)
    assert result["windows"][0]["pace"]["estimated"] is False


# --------------------------------------------------------------- attach_pace

def test_attach_pace_computes_line_and_burn_from_the_series(tmp_path):
    conn = connect(tmp_path / "usage.sqlite")
    seed(conn, "claude", "personal", "weekly", series(10.0, 48), resets=NOW + 84 * HOUR)
    live = reading("claude", label="personal",
                   windows=[window("weekly", percent=18.0, resets=NOW + 84 * HOUR)])
    result = quota.attach_pace(live, db=tmp_path / "usage.sqlite", now=NOW)
    pace = result["windows"][0]["pace"]
    assert pace["hours_left"] == 84.0
    assert pace["line_per_hour"] == pytest.approx((95 - 18) / 84, abs=1e-3)
    assert pace["state"] == "cold"
    assert pace["burn_per_hour"]["h24"]["rate"] == pytest.approx(4 / 24, abs=1e-3)


def test_current_ledger_pace_is_still_an_estimate_when_stored_for_posture(tmp_path):
    conn = connect(tmp_path / "usage.sqlite")
    live = reading("ledger", label="go", windows=[
        window("5h", percent=12.5), window("monthly", percent=5, resets=NOW + 20 * DAY)])
    quota.attach_pace(live, db=conn, now=NOW)
    assert all(w["pace"]["estimated"] is True for w in live["windows"])
    assert all(w["percent_used"] == p for w, p in zip(live["windows"], (12.5, 5)))
    assert live["windows"][1]["pace"]["line_per_hour"] == pytest.approx((95 - 5) / (20 * 24), abs=1e-3)
    assert quota.import_reading(conn, live, "fixture", sampled_at=NOW) == 2
    assert conn.execute("SELECT count(*) FROM quota_readings WHERE provider='ledger'").fetchone()[0] == 2
    assert all(row["pace"]["estimated"] is True for row in quota.pace_report(conn, now=NOW))


def test_attach_pace_stays_null_without_the_database(tmp_path):
    live = reading("claude", windows=[window("weekly", percent=18.0, resets=NOW + 84 * HOUR)])
    missing = tmp_path / "absent.sqlite"
    result = quota.attach_pace(live, db=missing, now=NOW)
    assert result["windows"][0]["pace"] is None
    assert result["peak"] is None
    assert result["windows"][0]["percent_used"] == 18.0  # the reading is untouched


def test_attach_pace_honours_the_off_switch(tmp_path):
    conn = connect(tmp_path / "usage.sqlite")
    seed(conn, "claude", "personal", "weekly", series(10.0, 48), resets=NOW + 84 * HOUR)
    live = reading("claude", windows=[window("weekly", percent=18.0, resets=NOW + 84 * HOUR)])
    import os
    os.environ["OC_USAGE_PACE"] = "0"
    try:
        result = quota.attach_pace(live, db=tmp_path / "usage.sqlite", now=NOW)
    finally:
        os.environ.pop("OC_USAGE_PACE", None)
    assert result["windows"][0]["pace"] is None


def test_attach_pace_rates_an_openrouter_balance(tmp_path):
    conn = connect(tmp_path / "usage.sqlite")
    seed_balance(conn, "openrouter", "main", "credits",
                 [(NOW - 169 * HOUR, 500.0), (NOW - 25 * HOUR, 450.0), (NOW - HOUR, 430.0)])
    live = reading("openrouter", balances=[{"id": "credits", "label": "prepaid credit", "kind": "prepaid",
                                            "scope": "account", "currency": "USD", "total": 26500.0,
                                            "used": 26070.0, "remaining": 430.0, "period": "lifetime",
                                            "resets_at": None, "reset_semantics": "never",
                                            "enabled": None, "warn_below": 50, "low": False}])
    result = quota.attach_pace(live, db=tmp_path / "usage.sqlite", now=NOW)
    pace = result["balances"][0]["pace"]
    assert pace["burn_per_day"]["d1"]["rate"] == pytest.approx(20.0, abs=0.05)
    assert pace["burn_per_day"]["d7"]["rate"] == pytest.approx(10.0, abs=0.05)


# ---------------------------------------------------------------------- peak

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


# ---------------------------------------------------------------- pace_report

def test_pace_report_lists_windows_and_balances(tmp_path):
    path = tmp_path / "usage.sqlite"
    conn = connect(path)
    seed(conn, "claude", "personal", "weekly", series(10.0, 48), resets=NOW + 84 * HOUR)
    seed(conn, "zai", "main", "weekly", series(20.0, 48, step_percent=0.5), unit="credits",
         limit=140000.0, resets=NOW + 60 * HOUR)
    seed_balance(conn, "openrouter", "main", "credits",
                 [(NOW - 169 * HOUR, 500.0), (NOW - 25 * HOUR, 450.0), (NOW - HOUR, 430.0)])
    rows = quota.pace_report(path, now=NOW)
    by_key = {(row["provider"], row["account"], row["window"]): row for row in rows}
    claude = by_key[("claude", "personal", "weekly")]
    assert claude["pace"]["state"] == "cold"
    assert claude["peak"] is None
    zai = by_key[("zai", "main", "weekly")]
    assert zai["pace"]["line_per_hour"] == pytest.approx((0.95 - 0.24) * 140000 / 60, abs=10.0)
    assert zai["peak"]["multiplier"] == 2
    balance = by_key[("openrouter", "main", "balance:credits")]
    assert balance["pace"]["burn_per_day"]["d1"]["rate"] == pytest.approx(20.0, abs=0.05)


def test_pace_report_marks_a_stale_grok_window_estimated(tmp_path):
    path = tmp_path / "usage.sqlite"
    conn = connect(path)
    seed(conn, "grok", "main", "weekly", [(NOW - 30 * HOUR, 13.0)], resets=NOW + 47 * HOUR, status="ok")
    seed(conn, "grok", "main", "weekly", [(NOW - 2 * HOUR, 13.0)], resets=NOW + 47 * HOUR, status="stale")
    conn.execute("INSERT INTO calls (id, session_id, timestamp, provider, input_uncached)"
                 " VALUES ('c0', 's', ?, 'xai', 15600000)", (NOW - HOUR,))
    conn.commit()
    rows = quota.pace_report(path, now=NOW)
    pace = rows[0]["pace"]
    assert pace["estimated"] is True
    assert pace["estimated_percent_used"] == pytest.approx(14.0, abs=0.01)


def test_pace_report_until_never_reads_a_reading_after_the_cut(tmp_path):
    """A replay (`oc.sh posture --at`) passes now = until = the moment: nothing after it is read."""
    path = tmp_path / "usage.sqlite"
    conn = connect(path)
    cut = NOW - 10 * HOUR
    resets = NOW + 84 * HOUR
    seed(conn, "claude", "personal", "weekly",
         [(cut - hours * HOUR, 10.0 + (48 - hours) / 6.0) for hours in range(48, -1, -6)], resets=resets)
    seed(conn, "claude", "personal", "weekly", [(cut + 2 * HOUR, 40.0), (NOW, 60.0)], resets=resets)
    seed(conn, "chatgpt", "work", "weekly", [(cut + HOUR, 5.0)], resets=NOW + 100 * HOUR)
    seed_balance(conn, "openrouter", "main", "credits",
                 [(cut - 30 * HOUR, 500.0), (cut - HOUR, 480.0), (cut + HOUR, 100.0)])
    # `now` alone still reads the newest reading, as before (the default is unchanged)
    unbounded = {(r["provider"], r["account"], r["window"]): r for r in quota.pace_report(path, now=cut)}
    assert unbounded[("claude", "personal", "weekly")]["used_percent"] == 60.0
    rows = quota.pace_report(path, now=cut, until=cut)
    by_key = {(row["provider"], row["account"], row["window"]): row for row in rows}
    claude = by_key[("claude", "personal", "weekly")]
    assert claude["used_percent"] == pytest.approx(18.0)
    assert claude["observed_at"] == cut
    assert claude["pace"]["burn_per_hour"]["h6"]["rate"] == pytest.approx(1.0 / 6.0, abs=1e-3)
    assert ("chatgpt", "work", "weekly") not in by_key
    balance = by_key[("openrouter", "main", "balance:credits")]
    assert balance["remaining"] == 480.0


def test_pace_report_until_cuts_a_stale_meter_estimate_at_the_moment(tmp_path):
    """The Grok estimate's last good reading and its calls both stop at `until`."""
    path = tmp_path / "usage.sqlite"
    conn = connect(path)
    cut = NOW - 10 * HOUR
    resets = NOW + 47 * HOUR
    seed(conn, "grok", "main", "weekly", [(cut - 30 * HOUR, 13.0)], resets=resets, status="ok")
    seed(conn, "grok", "main", "weekly", [(cut - 2 * HOUR, 13.0)], resets=resets, status="stale")
    seed(conn, "grok", "main", "weekly", [(cut + HOUR, 50.0)], resets=resets, status="ok")
    conn.execute("INSERT INTO calls (id, session_id, timestamp, provider, input_uncached)"
                 " VALUES ('before', 's', ?, 'xai', 15600000)", (cut - HOUR,))
    conn.execute("INSERT INTO calls (id, session_id, timestamp, provider, input_uncached)"
                 " VALUES ('after', 's', ?, 'xai', 156000000)", (cut + 2 * HOUR,))
    conn.commit()
    rows = quota.pace_report(path, now=cut, until=cut)
    pace = rows[0]["pace"]
    assert rows[0]["status"] == "stale"
    assert pace["estimated"] is True
    assert pace["estimated_percent_used"] == pytest.approx(14.0, abs=0.01)


# ---------------------------------------------------------------- text render

def test_pace_line_renders_the_design_example():
    text = api.pace_line({"unit": "percent",
                          "pace": {"burn_per_hour": {"h24": {"rate": 0.79, "measured_over_hours": 24.0}},
                                    "hours_left": 84.0, "line_per_hour": 0.90,
                                   "projected_percent_at_reset": {"h24": 86.0},
                                   "state": "on_line", "estimated": False}})
    assert text == "line 0.9/h · burn 0.79/h (24 h) · lands near 86%"


def test_pace_line_names_credit_units_and_estimates():
    text = api.pace_line({"unit": "credits",
                          "pace": {"burn_per_hour": {"h24": {"rate": 0.0, "measured_over_hours": 24.0}},
                                   "hours_left": 60.0, "line_per_hour": 967.0,
                                   "projected_percent_at_reset": {"h24": None},
                                   "state": "cold", "estimated": True}})
    assert text == "line 967 credits/h · burn 0 credits/h (24 h) · estimated"


def test_balance_pace_line_renders_dollars_a_day():
    text = api.balance_pace_line({"pace": {"burn_per_day": {"d1": {"rate": 1.55, "measured_over_hours": 24.0},
                                                            "d7": {"rate": 10.84, "measured_over_hours": 168.0}},
                                           "estimated": False}})
    assert text == "burn $1.55/day (1 d) · $10.84/day (7 d)"


def test_render_pace_draws_one_line_per_row():
    import oc_usage_db
    rows = [{"provider": "claude", "account": "personal", "window": "weekly", "unit": "percent",
             "kind": "window", "used_percent": 19.0, "resets_at": NOW + 84 * HOUR,
             "observed_at": NOW, "status": "ok",
             "pace": {"burn_per_hour": {"h24": {"rate": 0.79, "measured_over_hours": 24.0}},
                       "hours_left": 84.0, "line_per_hour": 0.90,
                      "projected_percent_at_reset": {"h24": 86.0}, "state": "on_line", "estimated": False},
             "peak": None}]
    text = oc_usage_db.render_pace(rows)
    assert "claude" in text and "weekly" in text and "line 0.9/h" in text
    assert "burn 0.79/h (24 h)" in text and "lands near 86%" in text


@pytest.mark.parametrize("override,expected", [(None, 95.0), (80.0, 80.0)])
def test_pace_cli_uses_the_shared_default_and_keeps_explicit_overrides(tmp_path, monkeypatch, capsys,
                                                                    override, expected):
    import oc_usage_db
    seen = []

    def report(db, aim):
        seen.append(aim)
        return []

    monkeypatch.setattr(quota, "pace_report", report)
    argv = ["pace", "--db", str(tmp_path / "usage.sqlite"), "--json"]
    if override is not None:
        argv += ["--aim", str(override)]
    assert oc_usage_db.main(argv) == 0
    assert seen == [expected]
    assert capsys.readouterr().out.strip() == "[]"


def test_calibration_rows_use_typed_precision_and_synthetic_reset_not_provenance_words():
    points = [
        {"observed_at": "2026-10-08T12:00:00Z", "percent": 0, "label": "plain wording",
         "precision": 600, "synthetic_reset": True},
        {"observed_at": "2026-10-08T13:00:00Z", "percent": 10, "label": "approximate reset wording",
         "precision": 60, "synthetic_reset": False},
    ]
    rows = quota._rows_from_calibration(points, "calibration:test")
    assert rows[0]["raw"]["clock"]["precision_seconds"] == 600
    assert "Synthetic zero" in (rows[0]["raw"]["note"] or "")
    assert rows[1]["raw"]["clock"]["precision_seconds"] == 60
    assert "Synthetic zero" not in (rows[1]["raw"]["note"] or "")


def test_attach_pace_skips_signed_out_neon_accounts(tmp_path):
    """T3(b): signed-out Neon rows keep pace=None even when historical rows exist in usage.sqlite."""
    conn = connect(tmp_path / "usage.sqlite")
    resets = NOW + 5 * DAY
    seed(conn, "neon", "second", "weekly",
         [(NOW - 12 * HOUR, 10.0), (NOW - 6 * HOUR, 20.0), (NOW - 2 * HOUR, 26.0)], resets=resets)
    seed(conn, "neon", "personal", "weekly",
         [(NOW - 12 * HOUR, 10.0), (NOW - 6 * HOUR, 16.0), (NOW - HOUR, 19.0)], resets=resets)

    signed_out = reading(
        "neon", label="second", status="stale",
        windows=[window("weekly", percent=None, resets=resets)],
        observed=NOW - 2 * HOUR,
        provider_data={"measurement": "native", "signed_in": False},
    )
    quota.attach_pace(signed_out, db=conn, now=NOW)
    assert signed_out["windows"][0]["pace"] is None

    signed_in = reading(
        "neon", label="personal", status="ok",
        windows=[window("weekly", percent=20.0, resets=resets)],
        observed=NOW,
        provider_data={"measurement": "native", "signed_in": True},
    )
    quota.attach_pace(signed_in, db=conn, now=NOW)
    pace = signed_in["windows"][0]["pace"]
    assert pace is not None
    assert pace["burn_per_hour"]["h6"]["rate"] == pytest.approx(4.0 / 6.0, abs=1e-3)
    conn.close()


def test_segments_tolerates_minor_downward_wobble_under_unchanged_reset_and_splits_real_drops():
    """T3(c): under an unchanged unexpired resets_at, <5 pt downward wobble stays in one period (preserving h6 burn
    and clamping wobble h1 burn to 0.0), while >=5 pt drops, missing resets_at, or moved/expired resets still split."""
    resets = NOW + 5 * DAY
    wobble = [
        (NOW - 6 * HOUR, 26.63, resets),
        (NOW - 2 * HOUR, 29.00, resets),
        (NOW - HOUR, 30.00, resets),
        (NOW, 29.18, resets),  # 0.82 pt upward remaining reconciliation by Google
    ]
    segments = quota._segments(wobble)
    assert len(segments) == 1
    pace = quota._pace_from_segment(segments[-1], now=NOW, resets_at=resets,
                                    percent_now=29.18, limit_value=100.0, aim=quota.PACE_AIM_DEFAULT)
    assert pace["burn_per_hour"]["h6"]["rate"] == pytest.approx((29.18 - 26.63) / 6.0, abs=1e-3)
    assert pace["burn_per_hour"]["h1"]["rate"] == 0.0  # clamped to zero, never negative or null
    assert pace["projected_percent_at_reset"]["h1"] >= 29.18

    # Drop >= 5.0 pts under the same resets_at still starts a new period.
    big_drop = [(NOW - 6 * HOUR, 26.63, resets), (NOW - HOUR, 30.00, resets), (NOW, 25.00, resets)]
    assert len(quota._segments(big_drop)) == 2

    # Missing resets_at still splits on any downward drop (even < 5.0 pts).
    no_reset = [(NOW - 6 * HOUR, 26.63, None), (NOW - HOUR, 30.00, None), (NOW, 29.18, None)]
    assert len(quota._segments(no_reset)) == 2

    # Moved resets_at (>6h) still splits even on a tiny drop.
    moved_reset = [(NOW - 6 * HOUR, 30.00, resets), (NOW, 29.50, resets + 7 * DAY)]
    assert len(quota._segments(moved_reset)) == 2

    # Expired resets_at still splits even on a tiny drop.
    expired_reset = [(NOW - 6 * HOUR, 30.00, NOW - HOUR), (NOW, 29.50, resets)]
    assert len(quota._segments(expired_reset)) == 2

# ---------------------------------------------------------------- series memo

def _fresh(path):
    """A connection to a prepared database that has never written: its reads are memoized."""
    return sqlite3.connect(path)


def _sql_series(conn, provider, account, window, since, until=None):
    """The exact query _series_points must reproduce, read straight from the database."""
    cut, args = quota._until_clause("observed_at", until)
    rows = conn.execute(
        "SELECT observed_at, used_percent, resets_at FROM quota_readings "
        "WHERE provider=? AND account=? AND window=? AND used_percent IS NOT NULL "
        "AND observed_at IS NOT NULL AND observed_at>=?" + cut + " ORDER BY observed_at",
        (provider, account, window, since) + args).fetchall()
    return [(float(row[0]), float(row[1]), quota._num(row[2])) for row in rows]


def test_series_memo_reproduces_the_query_under_sliding_bounds(tmp_path):
    path = tmp_path / "usage.sqlite"
    writer = connect(path)
    points = [(NOW - hours * HOUR, 10.0 + (72 - hours) / 6.0) for hours in range(72, -1, -1)]
    seed(writer, "claude", "personal", "weekly", points, resets=NOW + 84 * HOUR)
    writer.commit()
    writer.close()
    reader = _fresh(path)
    since = NOW - 48 * HOUR
    for cut in (None, NOW - 30 * HOUR, NOW - 6 * HOUR + 17, NOW - 100 * HOUR):
        # a live call first, then a tighter cut: both must equal the query read fresh
        assert quota._series_points(reader, "claude", "personal", "weekly", since) == \
            _sql_series(reader, "claude", "personal", "weekly", since)
        assert quota._series_points(reader, "claude", "personal", "weekly", since, cut) == \
            _sql_series(reader, "claude", "personal", "weekly", since, cut)
    assert any(m.conn is reader for m in quota._MEMOS.values())     # the reader was memoized
    # NaN binds as SQL NULL; ±inf remain numeric bounds. Each case must equal the query.
    for since_arg, until_arg in ((float("nan"), None), (since, float("nan")),
                                 (float("-inf"), None), (since, float("inf")),
                                 (float("inf"), None), (since, float("-inf")),
                                 (float("-inf"), float("inf"))):
        rows = _sql_series(reader, "claude", "personal", "weekly", since_arg, until_arg)
        assert quota._series_points(reader, "claude", "personal", "weekly", since_arg, until_arg) == rows
        assert quota._series_last_segment(reader, "claude", "personal", "weekly", since_arg, until_arg) == \
            (quota._segments(rows)[-1] if rows else [])
    reader.close()


def test_series_memo_sees_another_connections_writes_and_a_writer_reads_fresh(tmp_path):
    path = tmp_path / "usage.sqlite"
    writer = connect(path)
    seed(writer, "claude", "personal", "weekly", [(NOW - 6 * HOUR, 20.0)], resets=NOW + 84 * HOUR)
    writer.commit()
    writer.close()
    reader = _fresh(path)
    assert quota._series_points(reader, "claude", "personal", "weekly", NOW - DAY) == \
        [(NOW - 6 * HOUR, 20.0, NOW + 84 * HOUR)]
    other = sqlite3.connect(path, isolation_level=None)
    # another connection's insert, update and delete are each seen by the next read
    other.execute("INSERT INTO quota_readings (id, observed_at, provider, account, window, used_percent, resets_at)"
                  " VALUES ('x1', ?, 'claude', 'personal', 'weekly', 21.0, ?)", (NOW - 5 * HOUR, NOW + 84 * HOUR))
    other.commit()
    assert quota._series_points(reader, "claude", "personal", "weekly", NOW - DAY)[-1][:2] == (NOW - 5 * HOUR, 21.0)
    other.execute("UPDATE quota_readings SET used_percent=22.0 WHERE id='x1'")
    other.commit()
    assert quota._series_points(reader, "claude", "personal", "weekly", NOW - DAY)[-1][:2] == (NOW - 5 * HOUR, 22.0)
    other.execute("DELETE FROM quota_readings WHERE id='x1'")
    other.commit()
    assert quota._series_points(reader, "claude", "personal", "weekly", NOW - DAY) == \
        [(NOW - 6 * HOUR, 20.0, NOW + 84 * HOUR)]
    # a connection that writes is never memoized: its own reads are the SQL reads
    other.execute("INSERT INTO quota_readings (id, observed_at, provider, account, window, used_percent, resets_at)"
                  " VALUES ('x2', ?, 'claude', 'personal', 'weekly', 23.0, ?)", (NOW - 4 * HOUR, NOW + 84 * HOUR))
    assert quota._series_points(other, "claude", "personal", "weekly", NOW - DAY) == \
        _sql_series(other, "claude", "personal", "weekly", NOW - DAY)
    assert not any(m.conn is other for m in quota._MEMOS.values())
    reader.close()
    other.close()


def test_series_memo_never_keeps_rows_a_rollback_removes(tmp_path):
    """A memo built before an uncommitted write must not survive that write's rollback."""
    path = tmp_path / "usage.sqlite"
    writer = connect(path)
    seed(writer, "claude", "personal", "weekly", [(NOW - 6 * HOUR, 20.0)], resets=NOW + 84 * HOUR)
    writer.commit()
    writer.close()
    reader = _fresh(path)
    assert quota._series_points(reader, "claude", "personal", "weekly", NOW - DAY) == \
        [(NOW - 6 * HOUR, 20.0, NOW + 84 * HOUR)]
    before = reader.total_changes
    reader.execute("INSERT INTO quota_readings (id, observed_at, provider, account, window, used_percent, resets_at)"
                   " VALUES ('rolled', ?, 'claude', 'personal', 'weekly', 21.0, ?)",
                   (NOW - 5 * HOUR, NOW + 84 * HOUR))
    # the uncommitted row is visible (SQL semantics) and must not be memoized past a rollback
    assert quota._series_points(reader, "claude", "personal", "weekly", NOW - DAY) == \
        _sql_series(reader, "claude", "personal", "weekly", NOW - DAY)
    assert len(quota._series_points(reader, "claude", "personal", "weekly", NOW - DAY)) == 2
    reader.rollback()
    assert reader.total_changes > before                                   # rollback does not advance it back
    assert quota._series_points(reader, "claude", "personal", "weekly", NOW - DAY) == \
        [(NOW - 6 * HOUR, 20.0, NOW + 84 * HOUR)]                          # the rolled-back row is gone
    reader.close()


def test_pace_report_memo_matches_a_fresh_connection_across_now_until_and_writes(tmp_path):
    path = tmp_path / "usage.sqlite"
    writer = connect(path)
    seed(writer, "claude", "personal", "weekly", series(10.0, 48), resets=NOW + 84 * HOUR)
    seed(writer, "zai", "main", "weekly", series(20.0, 48, step_percent=0.5), unit="credits",
         limit=140000.0, resets=NOW + 60 * HOUR)
    seed_balance(writer, "openrouter", "main", "credits",
                 [(NOW - 100 * HOUR, 500.0), (NOW - 25 * HOUR, 450.0), (NOW - HOUR, 430.0)])
    writer.commit()
    writer.close()
    reader = _fresh(path)
    assert quota.pace_report(reader, now=NOW) == quota.pace_report(path, now=NOW)
    # a sliding now on the same connection, then a historical replay, each equal to a fresh read
    assert quota.pace_report(reader, now=NOW + 7.0) == quota.pace_report(path, now=NOW + 7.0)
    assert quota.pace_report(reader, now=NOW - 10 * HOUR, until=NOW - 10 * HOUR) == \
        quota.pace_report(path, now=NOW - 10 * HOUR, until=NOW - 10 * HOUR)
    # another connection's new reading is seen by the next memoized report
    other = sqlite3.connect(path, isolation_level=None)
    seed(other, "claude", "personal", "weekly", [(NOW + 30.0, 19.5)], resets=NOW + 84 * HOUR)
    other.close()
    assert quota.pace_report(reader, now=NOW + 30.0) == quota.pace_report(path, now=NOW + 30.0)
    assert any(m.conn is reader for m in quota._MEMOS.values())
    reader.close()


def test_until_never_rereads_and_self_opened_connections_are_not_memoized(tmp_path, monkeypatch):
    path = tmp_path / "usage.sqlite"
    writer = connect(path)
    seed(writer, "claude", "personal", "weekly", series(10.0, 48), resets=NOW + 84 * HOUR)
    writer.commit()
    writer.close()
    reader = _fresh(path)
    calls = []
    original = quota._read_series
    monkeypatch.setattr(quota, "_read_series", lambda *a, **k: calls.append(a) or original(*a, **k))
    quota.pace_report(reader, now=NOW, until=NOW)                # the pane's now == until shape
    warmed = len(calls)
    assert warmed > 0
    quota.pace_report(reader, now=NOW, until=NOW - HOUR)         # a tighter until is only a filter
    quota.pace_report(reader, now=NOW + 60.0, until=NOW + 60.0)   # a later until must not re-read
    assert len(calls) == warmed
    quota.pace_report(reader, now=NOW - 10 * HOUR, until=NOW - 10 * HOUR)   # a floor below it re-reads
    assert len(calls) > warmed
    # a path opens its own connection and closes it: it must not take a memo slot
    quota._MEMOS.clear()
    quota.pace_report(path, now=NOW)
    assert not quota._MEMOS
    live = reading("claude", label="personal", windows=[window("weekly", percent=19.0, resets=NOW + 84 * HOUR)],
                   balances=[{"id": "credits", "remaining": 430.0}])
    quota.attach_pace(live, db=path, now=NOW)
    assert not quota._MEMOS
    reader.close()


def test_last_segment_equals_segments_of_the_filtered_points(tmp_path):
    path = tmp_path / "usage.sqlite"
    resets = NOW + 84 * HOUR
    points = [(NOW - hours * HOUR, 40.0 + (72 - hours) / 6.0) for hours in range(72, 40, -1)]
    points += [(NOW - hours * HOUR, 10.0 + (40 - hours) / 6.0) for hours in range(40, 10, -1)]  # a drop at 40h
    points += [(NOW - hours * HOUR, 2.0 + (10 - hours) / 6.0) for hours in range(10, -1, -1)]    # and at 10h
    writer = connect(path)
    seed(writer, "claude", "personal", "weekly", points, resets=resets)
    seed_balance(writer, "openrouter", "main", "credits",
                 [(NOW - 60 * HOUR, 500.0), (NOW - 40 * HOUR, 450.0), (NOW - 20 * HOUR, 460.0),
                  (NOW - 10 * HOUR, 440.0), (NOW, 430.0)])
    writer.commit()
    writer.close()
    reader = _fresh(path)
    for since in (NOW - 72 * HOUR, NOW - 50 * HOUR, NOW - 30 * HOUR, NOW - 5 * HOUR, NOW - HOUR):
        for until in (None, NOW, NOW - 20 * HOUR, NOW - 41 * HOUR):
            points_now = quota._series_points(reader, "claude", "personal", "weekly", since, until)
            assert quota._series_last_segment(reader, "claude", "personal", "weekly", since, until) == \
                (quota._segments(points_now)[-1] if points_now else [])
            balances = quota._balance_points(reader, "openrouter", "main", "credits", since, until)
            assert quota._balance_last_segment(reader, "openrouter", "main", "credits", since, until) == \
                (quota._balance_segments(balances)[-1] if balances else [])
    reader.close()
