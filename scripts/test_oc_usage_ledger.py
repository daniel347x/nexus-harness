"""The usage-ledger estimate: window arithmetic, registry validation and its place in readings and the snapshot."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_subscriptions as subs  # noqa: E402
import oc_usage  # noqa: E402,F401  (registers every provider module)
import oc_usage_api as api  # noqa: E402
import oc_usage_ledger as ledger  # noqa: E402
import usage_db_quota  # noqa: E402
import usage_db_store  # noqa: E402

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc).timestamp()
SETTINGS = {
    "providers": ["opencode-go"],
    "limits": {"deepseek-v4.1-flash": 200, "glm-5.3-flash": 100},
    "windows": [
        {"id": "5h", "seconds": 18000, "share": 0.2},
        {"id": "weekly", "seconds": 604800, "share": 0.5},
        {"id": "monthly", "anchor": "2026-11-10T09:00:00+00:00", "share": 1},
    ],
    "concurrency": 10,
}


def _db(tmp_path: Path, calls: list[tuple], built: float | None = NOW - 60) -> Path:
    path = tmp_path / "usage.sqlite"
    db = usage_db_store.connect(path)
    for index, (provider, model, stamp, usd) in enumerate(calls):
        db.execute("INSERT INTO calls (id, session_id, timestamp, provider, model, usage_known, api_proxy_usd) "
                   "VALUES (?, 's', ?, ?, ?, 1, ?)", (f"c{index}", stamp, provider, model, usd))
    if built is not None:
        db.execute("INSERT INTO builds (started_at, completed_at) VALUES (?, ?)", (built - 5, built))
    db.commit()
    db.close()
    return path


def _windows(reading: dict) -> dict:
    return {w["id"]: w for w in reading["windows"]}


def test_windows_weigh_each_model_against_its_own_allowance(tmp_path):
    path = _db(tmp_path, [
        ("opencode-go", "deepseek-v4.1-flash", NOW - 3600, 4.0),        # in all three windows
        ("opencode-go", "glm-5.3-flash", NOW - 3600, 2.0),              # half the DeepSeek dollars, half the limit
        ("opencode-go", "deepseek-v4.1-flash", NOW - 3 * 86400, 20.0),  # weekly and monthly only
        ("opencode-go", "deepseek-v4.1-flash", NOW - 12 * 86400, 50.0),  # before the billing month (11-10 09:00)
        ("openrouter", "deepseek/deepseek-v4.1-flash-1017", NOW - 60, 99.0),  # another provider: never counted
    ])
    reading = ledger.ledger_usage("go", SETTINGS, now=NOW, path=path)
    assert reading["ok"] is True and reading["status"] == "ok"
    windows = _windows(reading)
    # 5 h: (4/200 + 2/100) / 0.2 = 20%; weekly: (24/200 + 2/100) / 0.5 = 28%; monthly: 0.14 / 1 = 14%.
    assert windows["5h"]["percent_used"] == 20.0 and windows["5h"]["kind"] == "rolling_5h"
    assert windows["weekly"]["percent_used"] == 28.0 and windows["weekly"]["resets_at"] is None
    assert windows["monthly"]["percent_used"] == 14.0 and windows["monthly"]["kind"] == "monthly"
    assert windows["monthly"]["resets_at"] == datetime(2026, 12, 10, 9, tzinfo=timezone.utc).timestamp()
    assert reading["observed_at"] == NOW - 60 and 59 <= reading["age_seconds"] <= 61
    assert any("not the provider's meter" in note for note in reading["notes"])


def test_unpriced_and_unlimited_calls_are_named_never_silent(tmp_path):
    path = _db(tmp_path, [
        ("opencode-go", "deepseek-v4.1-flash", NOW - 60, None),   # no price row
        ("opencode-go", "kimi-k3.1", NOW - 60, 5.0),              # no allowance in limits
    ])
    reading = ledger.ledger_usage("go", SETTINGS, now=NOW, path=path)
    assert reading["provider_data"]["unpriced_calls"] == 1
    assert reading["provider_data"]["unlimited_calls"] == 1
    assert any("no price row" in note for note in reading["notes"])
    assert any("no allowance" in note for note in reading["notes"])


def test_past_the_allowance_is_clamped_with_a_note(tmp_path):
    path = _db(tmp_path, [("opencode-go", "deepseek-v4.1-flash", NOW - 60, 100.0)])
    windows = _windows(ledger.ledger_usage("go", SETTINGS, now=NOW, path=path))
    assert windows["5h"]["percent_used"] == 100.0 and windows["5h"]["remaining"] == 0.0


def test_an_old_build_is_stale_and_a_missing_database_unavailable(tmp_path):
    stale = ledger.ledger_usage("go", SETTINGS, now=NOW, path=_db(tmp_path, [], built=NOW - 2 * 3600))
    assert stale["status"] == "stale" and stale["stale"] is True and stale["windows"]
    missing = ledger.ledger_usage("go", SETTINGS, now=NOW, path=tmp_path / "absent.sqlite")
    assert missing["ok"] is False and missing["status"] == "unavailable" and not missing["windows"]


def test_billing_month_clamps_to_short_months():
    start, end = ledger._anchor_start("2026-01-31T09:00:00+00:00", datetime(2026, 2, 15, tzinfo=timezone.utc).timestamp())
    assert start == datetime(2026, 1, 31, 9, tzinfo=timezone.utc).timestamp()
    assert end == datetime(2026, 2, 28, 9, tzinfo=timezone.utc).timestamp()


def _registry_file(tmp_path: Path, settings: dict) -> Path:
    path = tmp_path / "subscriptions.json"
    path.write_text(json.dumps({"schemaVersion": 1, "accounts": [
        {"provider": "ledger", "label": "go", "plan": "Go Plus", "credentials": [{"kind": "ledger"}],
         "settings": settings}]}))
    return path


def test_registry_accepts_a_ledger_account_and_rejects_bad_settings(tmp_path):
    accounts, exists = subs._validate_file(_registry_file(tmp_path, SETTINGS))
    assert exists and accounts[0].id == "ledger:go" and accounts[0].settings["concurrency"] == 10
    for broken, words in (
        ({**SETTINGS, "providers": []}, "providers"),
        ({**SETTINGS, "limits": {"*": 0}}, "limits"),
        ({**SETTINGS, "windows": [{"id": "5h", "share": 0.2}]}, "exactly one of seconds"),
        ({**SETTINGS, "windows": [{"id": "5h", "seconds": 18000, "share": 2}]}, "share"),
        ({**SETTINGS, "windows": [{"id": "m", "anchor": "someday", "share": 1}]}, "anchor"),
        ({**SETTINGS, "region": "global"}, "unknown setting"),
    ):
        with pytest.raises(subs.RegistryError, match=words):
            subs._validate_file(_registry_file(tmp_path, broken))


def test_example_registry_carries_a_valid_ledger_account():
    accounts, _ = subs._validate_file(Path(__file__).resolve().parent.parent / "config/subscriptions.example.json")
    assert [a.id for a in accounts if a.provider == "ledger"] == ["ledger:go"]


def test_ledger_reads_through_the_registry_into_the_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_USAGE_DB", str(_db(tmp_path, [("opencode-go", "deepseek-v4.1-flash", NOW - 60, 4.0)],
                                              built=None)))
    accounts, _ = subs._validate_file(_registry_file(tmp_path, SETTINGS))
    registry = subs.Registry(accounts, "file", str(tmp_path / "subscriptions.json"), None, [])
    readings = subs._read_selected(registry, "ledger")
    assert len(readings) == 1
    reading = readings[0]
    assert reading["id"] == "ledger:go" and reading["provider"] == "ledger" and reading["account"]["plan"] == "Go Plus"
    assert reading["capabilities"]["model_families"] == ["opencode-go/"]
    assert reading["capabilities"]["concurrency_limit"] == 10 and reading["capabilities"]["switch_modes"] == []
    assert set(reading["provider_data"]) <= subs.ALLOWED_PROVIDER_DATA["ledger"]
    assert reading["status"] == "stale"  # no build recorded: as-of unknown, never presented as current
    snapshot = subs._snapshot_from_readings(registry, readings, NOW)
    assert [row["provider"] for row in snapshot["providers"]][-1] == "ledger"
    assert snapshot["providers"][-1]["accounts"] == ["ledger:go"]
    assert any("Usage-ledger estimate" in line for line in oc_usage._render_subscription_blocks(readings, {}))
    assert subs.switch_account.__name__ and "ledger" in subs.UNSUPPORTED_SWITCH_REASONS


def test_ledger_stays_out_of_the_active_credential_readings(monkeypatch):
    called = []
    monkeypatch.setattr(api, "read_provider", lambda name, **kw: called.append(name) or {"provider": name})
    api.read_all()
    assert "ledger" not in called and "ledger" not in api.active_providers()
    assert set(called) == set(api.active_providers())


def test_quota_sampler_never_stores_an_estimate_as_a_meter():
    reading = {"provider": "ledger", "id": "ledger:go", "account": {"label": "go"}, "status": "ok",
               "windows": [{"id": "5h", "percent_used": 20.0, "unit": "percent"}]}
    assert usage_db_quota._rows_from_reading(reading, "oc.sh usage --json") == []
