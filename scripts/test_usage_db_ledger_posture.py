"""Ledger snapshots reach posture as estimates, never live meters or calibration data."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_posture as posture  # noqa: E402
import oc_usage  # noqa: E402,F401
import oc_usage_ledger as ledger  # noqa: E402
import usage_db_quota as quota  # noqa: E402
import usage_db_report as report  # noqa: E402
import usage_db_store as store  # noqa: E402

NOW = posture.parse_moment("2026-11-18T21:00:00Z")  # Off peak; no live readings.
HOUR = 3600
POOLS = (("go", "opencode-go", "go"), ("commandcode", "commandcode", "cmdcode"),
         ("opendesign", "opendesign", "opendesign"))


def reading(label, provider, *, at=NOW, percents=None, status="ok"):
    values = {"5h": 10.0, "weekly": 10.0, "monthly": 10.0} if percents is None else percents
    resets = {"5h": NOW + 2 * HOUR, "weekly": NOW + 100 * HOUR, "monthly": NOW + 600 * HOUR}
    return {
        "schemaVersion": 1, "id": f"ledger:{label}", "provider": "ledger",
        "account": {"label": label}, "observed_at": at, "status": status, "ok": status == "ok",
        "source": "usage ledger estimate", "provider_data": {"opencode_providers": [provider]},
        "windows": [
            {"id": name, "unit": "percent", "used": used, "limit": 100,
             "percent_used": used, "resets_at": resets[name]}
            for name, used in values.items()
        ],
    }


def build(conn, *, now=NOW):
    return posture.build_posture(conn, now=now, replay=True, queue=None, queue_source="fixture",
                                 queue_error=None, view=None, view_error=None, seals=set())


def family(result, name):
    return next(row for row in result["families"] if row["family"] == name)


@pytest.mark.parametrize("label,provider,name", POOLS)
@pytest.mark.parametrize("hot_window", ["5h", "weekly", "monthly"])
def test_each_pool_bands_by_its_worst_window(tmp_path, label, provider, name, hot_window):
    conn = store.connect(tmp_path / "usage.sqlite")
    before = reading(label, provider, at=NOW - 6 * HOUR)
    current = reading(label, provider)
    current["windows"] = [dict(w, used=20.0, percent_used=20.0) if w["id"] == hot_window else w
                          for w in current["windows"]]
    quota.import_reading(conn, before, "fixture", sampled_at=NOW - 6 * HOUR)
    quota.import_reading(conn, current, "fixture", sampled_at=NOW)
    result = family(build(conn), name)
    # A short window's line is wider, so use a wall there; the long windows'
    # rising series alone exceeds 1.3 times their line.
    if hot_window == "5h":
        current["windows"][0].update(used=100.0, percent_used=100.0)
        quota.import_reading(conn, current, "fixture", sampled_at=NOW + 1)
        result = family(build(conn, now=NOW + 1), name)
        assert result["band"] == "wall"
    else:
        assert result["band"] == "hot"
    assert result["decided_by"] == hot_window
    assert all(login["estimated"] for w in result["windows"] for login in w["logins"])
    assert posture.PRIMARY_WINDOW[name] == "monthly"
    if name == "go":
        assert "no meter in the ledger" not in posture.render(build(conn, now=NOW + 1))
    conn.close()


def test_sampler_keeps_all_pools_separate_and_old_posture_rows_unchanged(tmp_path, monkeypatch):
    conn = store.connect(tmp_path / "usage.sqlite")
    ollama = {"provider": "ollama", "account": {"label": "main"}, "status": "ok", "observed_at": NOW,
              "windows": [{"id": "monthly", "unit": "usd", "used": 0, "limit": 300,
                           "percent_used": 0, "resets_at": NOW + 600 * HOUR}]}
    quota.import_reading(conn, ollama, "fixture", sampled_at=NOW)
    old = copy.deepcopy(build(conn)["families"])
    payload = {"subscriptions": {"accounts": [ollama] + [
        reading(label, provider, at=NOW - 60) for label, provider, _ in POOLS]}}
    launcher = tmp_path / "oc.sh"
    launcher.write_text("# Fixture only.\n")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(stdout=json.dumps(payload), stderr="", returncode=0)

    monkeypatch.setattr(quota.subprocess, "run", run)
    monkeypatch.setattr(quota.time, "time", lambda: NOW)
    result = quota.sample(conn, launcher=launcher)
    assert result["ok"] and result["providers"] == {"ollama": 1, "ledger": 9}
    assert calls == [["bash", str(launcher), "usage", "--json"]]
    current = build(conn)
    assert current["schema"] == "oc-posture/1"
    assert [f for f in current["families"] if f["family"] == "ollama"] == old
    assert {f["family"]: f["band"] for f in current["families"]} == {
        "ollama": "cold", "go": "cold", "cmdcode": "cold", "opendesign": "cold"}
    assert payload["subscriptions"]["accounts"][1]["observed_at"] == NOW - 60  # No payload mutation.
    assert quota.sample(conn, launcher=launcher)["inserted"] == 0
    assert report.quota_fits(conn, NOW - HOUR, NOW + 1) == []  # No circular meter fits.
    conn.close()


def test_resampling_keeps_the_source_data_age_and_does_not_hide_a_stale_band(tmp_path):
    conn = store.connect(tmp_path / "usage.sqlite")
    stale = reading("go", "opencode-go", at=NOW - 2 * HOUR, status="stale")
    quota.import_reading(conn, stale, "fixture", sampled_at=NOW)
    go = family(build(conn), "go")
    assert go["band"] == "cold"
    assert all(w["stale"] for w in go["windows"])
    assert all(login["age_minutes"] == 120 for w in go["windows"] for login in w["logins"])
    assert "STALE 120.0 min" in posture.render(build(conn))
    conn.close()


def test_a_failed_ledger_read_is_unknown_not_zero_or_the_last_good_value(tmp_path):
    conn = store.connect(tmp_path / "usage.sqlite")
    good = reading("go", "opencode-go", at=NOW - 60)
    quota.import_reading(conn, good, "fixture", sampled_at=NOW - 60)
    settings = {"providers": ["opencode-go"], "windows": [
        {"id": "monthly", "anchor": "2026-11-10T00:00:00Z", "share": 1}]}
    failed = ledger.ledger_usage("go", settings, path=tmp_path / "missing.sqlite", now=NOW)
    quota.import_reading(conn, failed, "fixture", sampled_at=NOW)
    row = next(w for w in family(build(conn), "go")["windows"] if w["window"] == "monthly")
    assert row["band"] is None and row["stale"]
    assert row["logins"][0]["used"] is None and row["logins"][0]["estimated"]
    assert row["logins"][0]["age_minutes"] is None
    # With no earlier good snapshot, the configured failed window still appears.
    blank = store.connect(tmp_path / "blank.sqlite")
    quota.import_reading(blank, failed, "fixture", sampled_at=NOW)
    unknown = family(build(blank), "go")
    assert unknown["band"] is None and unknown["windows"][0]["stale"]
    conn.close()
    blank.close()


def test_estimate_samples_replay_at_the_sample_clock_not_the_earlier_data_clock(tmp_path):
    conn = store.connect(tmp_path / "usage.sqlite")
    baseline = reading("go", "opencode-go", at=NOW - 600, percents={"monthly": 10})
    later = reading("go", "opencode-go", at=NOW - 600, percents={"monthly": 20})
    quota.import_reading(conn, baseline, "fixture", sampled_at=NOW - 300)
    quota.import_reading(conn, later, "fixture", sampled_at=NOW + 300)
    result = family(build(conn), "go")["windows"][0]["logins"][0]
    assert result["used"] == 10 and result["age_minutes"] == 10
    assert result["estimated"]
    conn.close()


def test_a_rolling_week_keeps_its_unknown_reset_and_a_month_still_bands(tmp_path):
    conn = store.connect(tmp_path / "usage.sqlite")
    current = reading("opendesign", "opendesign", percents={"weekly": 10, "monthly": 5})
    current["windows"][0]["resets_at"] = None
    quota.import_reading(conn, current, "fixture", sampled_at=NOW)
    result = family(build(conn), "opendesign")
    weekly = next(w for w in result["windows"] if w["window"] == "weekly")
    assert weekly["line"] is None and weekly["logins"][0]["resets_at"] is None
    assert result["band"] == "cold" and result["decided_by"] == "monthly"
    conn.close()
