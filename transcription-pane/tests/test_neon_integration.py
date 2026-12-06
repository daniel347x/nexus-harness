"""The real registry-to-App path over offline native quota observations."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import server
import oc_subscriptions as subs
import oc_usage_neon as neon

NOW = 1_800_000_000.0


def quota(fraction):
    return {"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [
        {"window": key, "remaining_fraction": fraction, "reset_time": NOW + seconds}
        for key, seconds in (("5h", 3600), ("weekly", 6 * 86400))]}]}}}


def test_two_manually_declared_accounts_keep_distinct_observations_in_the_real_app_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])
    monkeypatch.setattr(neon, "HOST_DB", tmp_path / "absent-host.sqlite3")
    subs.enroll_neon("neon:home")
    subs.enroll_neon("neon:office")
    subs.declare_neon("neon:home", now=NOW - 10)
    neon.refresh_native_quota(now=NOW, run=lambda: quota(.7))
    subs.declare_neon("neon:office", now=NOW + 3590)
    neon.refresh_native_quota(now=NOW + 3600, run=lambda: quota(.8))
    attempt = neon.native_state()["last_attempt_at"]
    seen = []

    def batch():
        seen.append(1)
        return subs.read_all("neon", renew="never")

    clock = lambda: NOW + 3700
    cache = server.UsageReadings(
        account_reader=lambda: {"label": "office", "identity": "fixture", "epoch": 1},
        label_reader=lambda label: {"label": label, "identity": "fixture", "epoch": 1},
        run_account=lambda label: {"claude": {"ok": True, "account": {"label": label}, "windows": []}},
        run_chatgpt=lambda: {"chatgpt": {"ok": True, "windows": []}},
        run_neon=batch, clock=clock, start=lambda work: work())
    named = cache.snapshot(account="office")
    combined = cache.snapshot()
    assert len(seen) == 1
    assert named["neon"] == combined["neon"]
    accounts = {row["account"]["label"]: row for row in named["neon"]["accounts"]}
    assert set(accounts) == {"home", "office", "host"}
    home, office = accounts["home"], accounts["office"]
    assert home["observed_at"] == NOW and home["age_seconds"] == 3700
    assert home["provider_data"]["observation_state"] == "historical"
    assert home["windows"][0]["remaining"] is None
    assert home["provider_data"]["observed_windows"][0]["remaining"] == 70
    assert office["observed_at"] == NOW + 3600
    assert office["provider_data"]["attribution"]["kind"] == "operator_declared"
    assert office["account"]["active"] is True and home["account"]["active"] is False
    assert office["windows"][1]["remaining"] == 80
    assert neon.native_state()["last_attempt_at"] == attempt
    public = json.dumps(combined["neon"])
    assert str(tmp_path) not in public
    assert "credentials" not in public and "native identity is not verified" in public
