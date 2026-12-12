"""Ledger snapshots reach posture as estimates, never live meters or calibration data."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import allocator_providers  # noqa: E402
import oc_posture as posture  # noqa: E402
import oc_usage  # noqa: E402,F401
import oc_usage_api as api  # noqa: E402
import oc_usage_ledger as ledger  # noqa: E402
import oc_usage_opendesign as opendesign  # noqa: E402
import oc_subscriptions as subs  # noqa: E402
import usage_db_quota as quota  # noqa: E402
import usage_db_report as report  # noqa: E402
import usage_db_store as store  # noqa: E402

NOW = posture.parse_moment("2026-11-18T21:00:00Z")  # Off peak; no live readings.
HOUR = 3600
POOLS = (("go", "opencode-go", "go"), ("commandcode", "commandcode", "cmdcode"),
         ("opendesign", "opendesign", "opendesign"))


@pytest.fixture(autouse=True)
def private_registry_is_offline(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(tmp_path / "absent-subscriptions.json"))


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


def opendesign_reading():
    """Use the real parser, common envelope and registry normalization, including model coverage."""
    stamp = datetime.fromtimestamp(NOW, timezone.utc).isoformat()
    reset = datetime.fromtimestamp(NOW + 150 * HOUR, timezone.utc).isoformat()
    parsed = opendesign.parse_opendesign({"funding": {
        "schemaVersion": 1, "modelId": opendesign.MODEL, "generatedAt": stamp,
        "funding": "coding_plan", "fundingCheck": "available", "modelCovered": True,
        "codingPlan": {"generatedAt": stamp, "eligible": True, "tier": "max", "windows": [
            {"policyId": "fixture-weekly", "durationSeconds": 604800, "resetMode": "anchored_recurring",
             "usedCredits": "361", "limitCredits": "750000", "remainingCredits": "749639",
             "resetsAt": reset}]},
    }})
    account = subs.Account("opendesign", "main", "opendesign:main", True, "Max",
                           ({"kind": "vela"},), {}, "file")
    return subs.conform(api._success(api.PROVIDERS["opendesign"], api._account(), parsed, NOW), account)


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
    assert allocator_providers.primary_windows()[name] == ("weekly" if name == "opendesign" else "monthly")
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


def test_resampling_keeps_the_source_data_age_and_reads_a_stale_band_as_unknown(tmp_path):
    conn = store.connect(tmp_path / "usage.sqlite")
    stale = reading("go", "opencode-go", at=NOW - 2 * HOUR, status="stale")
    quota.import_reading(conn, stale, "fixture", sampled_at=NOW)
    go = family(build(conn), "go")
    assert go["band"] is None
    assert all(w["stale"] for w in go["windows"])
    assert all(login["age_minutes"] == 120 for w in go["windows"] for login in w["logins"])
    assert all(login["used"] is None and login["line"] is None
               for w in go["windows"] for login in w["logins"])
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


@pytest.mark.parametrize("reader_enabled", [True, False])
def test_configured_real_opendesign_meter_excludes_only_its_retained_and_historical_ledger_rows(
        tmp_path, monkeypatch, reader_enabled):
    conn = store.connect(tmp_path / "usage.sqlite")
    for label, provider, _ in POOLS:
        quota.import_reading(conn, reading(label, provider, at=NOW - HOUR), "fixture", sampled_at=NOW - HOUR)
    real = opendesign_reading()
    assert real["windows"][0]["scope"] == "model" and real["windows"][0]["model"] == opendesign.MODEL
    quota.import_reading(conn, real, "fixture", sampled_at=NOW)
    pace = next(row for row in quota.pace_report(conn, now=NOW) if row["provider"] == "opendesign")
    assert pace["window"] == "weekly" and pace["window_scope"] == "model"
    raw = json.loads(conn.execute("SELECT raw FROM quota_readings WHERE provider='opendesign'").fetchone()[0])
    assert raw["window"]["model"] == opendesign.MODEL and raw["window"]["scope"] == "model"
    path = tmp_path / "subscriptions.json"
    path.write_text(json.dumps({"schemaVersion": 1, "accounts": [
        {"provider": "opendesign", "label": "main", "enabled": reader_enabled,
         "credentials": [{"kind": "vela"}]},
    ]}))
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(path))
    result = build(conn)
    design = family(result, "opendesign")
    providers = {login["provider"] for window in design["windows"] for login in window["logins"]}
    assert providers == ({"opendesign"} if reader_enabled else {"ledger", "opendesign"})
    assert len([row for row in result["families"] if row["family"] == "opendesign"]) == 1
    assert all(login["estimated"] for name in ("go", "cmdcode")
               for window in family(result, name)["windows"] for login in window["logins"])
    if reader_enabled:
        assert design["decided_by"] == "weekly"
        assert len(design["windows"]) == 1 and len(design["windows"][0]["logins"]) == 1
        assert all(not login["estimated"] for window in design["windows"] for login in window["logins"])
        # The historical ledger survives on disk but cannot influence today's real-meter band.
        path.write_text('{"schemaVersion": 1, "accounts": []}')
        restored = family(build(conn), "opendesign")
        assert any(login["provider"] == "ledger" for window in restored["windows"] for login in window["logins"])
    conn.close()


@pytest.mark.parametrize("provider,account_window,model_window", [
    ("claude", {"kind": "weekly_all"}, {"kind": "weekly_scoped", "model": "Fable"}),
    ("chatgpt", {"seconds": 604800, "scope": "account"},
     {"seconds": 604800, "scope": "model", "model": "Codex"}),
])
def test_model_sublimits_stay_out_of_account_capacity(tmp_path, provider, account_window, model_window):
    from allocator_providers import normalize_window_identity
    conn = store.connect(tmp_path / "usage.sqlite")
    windows = [{**normalize_window_identity(provider, raw), "unit": "percent", "used": used,
                "limit": 100, "percent_used": used, "resets_at": NOW + 100 * HOUR}
               for raw, used in ((account_window, 20), (model_window, 90))]
    quota.import_reading(conn, {"provider": provider, "account": {"label": "main"}, "ok": True,
                               "status": "ok", "observed_at": NOW, "windows": windows},
                         "fixture", sampled_at=NOW)
    pace = quota.pace_report(conn, now=NOW)
    scoped = next(row for row in pace if row["window"] != "weekly")
    assert scoped["window_scope"] == "model" and scoped["window"].startswith("weekly:")
    result = family(build(conn), allocator_providers.meter_families()[provider])
    assert [window["window"] for window in result["windows"]] == ["weekly"]
    assert len(result["windows"][0]["logins"]) == 1
    assert result["windows"][0]["logins"][0]["used"] == 20
    conn.close()


@pytest.mark.parametrize("reader_enabled", [True, False])
def test_real_go_meter_replaces_only_go_estimates_without_a_policy_change(tmp_path, monkeypatch, reader_enabled):
    conn = store.connect(tmp_path / "usage.sqlite")
    for label, provider, _ in POOLS:
        quota.import_reading(conn, reading(label, provider), "fixture", sampled_at=NOW)
    real = {"provider": "opencode-go", "account": {"label": "go"}, "status": "ok", "observed_at": NOW,
            "source": "inference/go/v1/usage · OpenCode saved credential",
            "windows": [{"id": window, "unit": "percent", "used": used, "limit": 100,
                         "percent_used": used, "resets_at": reset}
                        for window, used, reset in (("5h", 0, NOW + 5 * HOUR),
                                                   ("weekly", 100, NOW + 100 * HOUR),
                                                   ("monthly", 68, NOW + 600 * HOUR))]}
    quota.import_reading(conn, real, "fixture", sampled_at=NOW)
    registry = tmp_path / "subscriptions.json"
    registry.write_text(json.dumps({"schemaVersion": 1, "accounts": [
        {"provider": "opencode-go", "label": "go", "enabled": reader_enabled,
         "credentials": [{"kind": "opencode", "integration": "opencode-go", "id": None}]},
    ]}))
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(registry))
    result = build(conn)
    go = family(result, "go")
    logins = [login for window in go["windows"] for login in window["logins"]]
    assert {login["provider"] for login in logins} == ({"opencode-go"} if reader_enabled else {"ledger", "opencode-go"})
    assert all(login["estimated"] for name in ("cmdcode", "opendesign")
               for window in family(result, name)["windows"] for login in window["logins"])
    if reader_enabled:
        assert go["band"] == "wall" and go["decided_by"] == "weekly"
        assert len(logins) == 3 and all(not login["estimated"] for login in logins)
        # The old samples remain queryable; the allocator simply does not count them.
        assert conn.execute("SELECT COUNT(*) FROM quota_readings WHERE provider='ledger' AND account='go'").fetchone()[0] == 3
    conn.close()
