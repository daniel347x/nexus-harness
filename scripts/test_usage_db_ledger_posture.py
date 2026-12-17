"""Quota sampling, typed window readings and the ledger's pure display-only pace."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import usage_db_quota as quota  # noqa: E402
import usage_db_report as report  # noqa: E402
import usage_db_store as store  # noqa: E402

NOW = quota_now = 1_792_200_000.0
HOUR = 3600
POOLS = (("go", "opencode-go", "go"), ("commandcode", "commandcode", "cmdcode"),
         ("opendesign", "opendesign", "opendesign"))


def reading(label, provider, *, at=quota_now, percents=None, status="ok"):
    values = {"5h": 10.0, "weekly": 10.0, "monthly": 10.0} if percents is None else percents
    resets = {"5h": at + 2 * HOUR, "weekly": at + 100 * HOUR, "monthly": at + 600 * HOUR}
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


def connect(tmp_path):
    return store.connect(tmp_path / "usage.sqlite")


def test_import_reading_persists_typed_windows_and_repeats_idempotently(tmp_path):
    conn = connect(tmp_path)
    try:
        payload = reading("go", "opencode-go", percents={"5h": 10.0, "weekly": 20.0, "monthly": 30.0})
        assert quota.import_reading(conn, payload, "fixture", sampled_at=quota_now) == 3
        assert quota.import_reading(conn, payload, "fixture", sampled_at=quota_now) == 0
        rows = {r["window"]: dict(r) for r in conn.execute("SELECT * FROM quota_readings ORDER BY window")}
        assert set(rows) == {"5h", "weekly", "monthly"}
        assert {w: r["budget_period_kind"] for w, r in rows.items()} == {
            "5h": "5h", "weekly": "weekly", "monthly": "monthly"}
        assert all(r["meter_kind"] == "window" and r["rollup_kind"] == "general" for r in rows.values())
        assert conn.execute("SELECT count(*) FROM quota_samples").fetchone()[0] == 3
        assert store.state_get(conn, "quota:until") == quota_now
    finally:
        conn.close()


def test_sample_keeps_all_pools_separate_and_old_rows_unchanged(tmp_path, monkeypatch):
    conn = connect(tmp_path)
    try:
        ollama = {"provider": "ollama", "account": {"label": "main"}, "status": "ok", "observed_at": quota_now,
                  "windows": [{"id": "monthly", "unit": "usd", "used": 0, "limit": 300,
                               "percent_used": 0, "resets_at": quota_now + 600 * HOUR}]}
        quota.import_reading(conn, ollama, "fixture", sampled_at=quota_now)
        old = [dict(r) for r in conn.execute("SELECT * FROM quota_readings ORDER BY id")]
        payload = {"subscriptions": {"accounts": [ollama] + [
            reading(label, provider, at=quota_now - 60) for label, provider, _ in POOLS]}}
        launcher = tmp_path / "oc.sh"
        launcher.write_text("# Fixture only.\n")
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            return SimpleNamespace(stdout=json.dumps(payload), stderr="", returncode=0)

        monkeypatch.setattr(quota.subprocess, "run", run)
        monkeypatch.setattr(quota.time, "time", lambda: quota_now)
        result = quota.sample(conn, launcher=launcher)
        assert result["ok"] and result["providers"] == {"ollama": 1, "ledger": 9}
        assert calls == [["bash", str(launcher), "subscriptions", "snapshot"]]
        assert payload["subscriptions"]["accounts"][1]["observed_at"] == quota_now - 60  # No payload mutation.
        assert quota.sample(conn, launcher=launcher)["inserted"] == 0
        assert report.quota_fits(conn, quota_now - HOUR, quota_now + 1) == []  # No circular meter fits.
        now_rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM quota_readings")}
        assert {r["id"] for r in old} <= set(now_rows)
        assert all(now_rows[r["id"]] == r for r in old)   # resampling never rewrites an existing reading
    finally:
        conn.close()


def test_display_pace_reads_only_the_latest_provider_reported_percent_and_reset(tmp_path):
    conn = connect(tmp_path)
    try:
        quota.import_reading(conn, reading("claude", "anthropic", at=quota_now - 6 * HOUR,
                                           percents={"weekly": 10.0}), "fixture", sampled_at=quota_now - 6 * HOUR)
        quota.import_reading(conn, reading("claude", "anthropic", percents={"weekly": 18.0}), "fixture",
                             sampled_at=quota_now)
        rows = quota.display_pace(conn, now=quota_now)
        assert len(rows) == 1
        row = rows[0]
        assert (row["provider"], row["account"], row["window"]) == ("ledger", "claude", "weekly")
        assert row["used_percent"] == pytest.approx(18.0)
        assert row["pace"]["status"] == "known"
        assert row["pace"]["hours_left"] == pytest.approx(100.0)
        assert row["pace"]["remaining_percent"] == pytest.approx(82.0)
        assert row["pace"]["line_per_hour"] == pytest.approx(82 / 100, abs=1e-3)
        assert quota.display_pace(conn, aim=50.0, now=quota_now)[0]["pace"]["line_per_hour"] == pytest.approx(
            32 / 100, abs=1e-3)
        with pytest.raises(ValueError):
            quota.display_pace(conn, aim=0)
    finally:
        conn.close()


def test_display_pace_names_a_missing_percent_or_reset_not_known(tmp_path):
    conn = connect(tmp_path)
    try:
        payload = reading("go", "opencode-go", percents={"5h": 10.0, "weekly": 10.0})
        payload["windows"][1]["percent_used"] = None
        quota.import_reading(conn, payload, "fixture", sampled_at=quota_now)
        rows = {r["window"]: r for r in quota.display_pace(conn, now=quota_now)}
        assert rows["weekly"]["pace"]["status"] == "not known"
        assert rows["weekly"]["pace"]["line_per_hour"] is None
        assert rows["5h"]["pace"]["status"] == "known"
    finally:
        conn.close()


def test_display_pace_until_never_reads_a_reading_after_the_cut(tmp_path):
    conn = connect(tmp_path)
    try:
        cut = quota_now - 10 * HOUR
        quota.import_reading(conn, reading("claude", "anthropic", at=cut - 6 * HOUR, percents={"weekly": 10.0}),
                             "fixture", sampled_at=cut - 6 * HOUR)
        quota.import_reading(conn, reading("claude", "anthropic", at=cut + 2 * HOUR, percents={"weekly": 40.0}),
                             "fixture", sampled_at=cut + 2 * HOUR)
        assert quota.display_pace(conn, now=cut)[0]["used_percent"] == pytest.approx(40.0)
        row = quota.display_pace(conn, now=cut, until=cut)[0]
        assert row["used_percent"] == pytest.approx(10.0)
        assert row["observed_at"] == cut - 6 * HOUR
    finally:
        conn.close()


def test_display_pace_reads_a_balance_separately_from_windows(tmp_path):
    conn = connect(tmp_path)
    try:
        payload = reading("openrouter", "openrouter", percents={})
        payload["balances"] = [{"id": "credits", "label": "prepaid credit", "kind": "prepaid",
                                "currency": "USD", "total": 500.0, "used": 70.0, "remaining": 430.0}]
        quota.import_reading(conn, payload, "fixture", sampled_at=quota_now)
        rows = {r["window"]: r for r in quota.display_pace(conn, now=quota_now)}
        balance = rows["balance:credits"]
        assert (balance["kind"], balance["remaining"], balance["unit"]) == ("balance", 430.0, "usd")
        assert balance["pace"]["status"] == "not known"
    finally:
        conn.close()


def test_a_stale_meter_keeps_its_status_and_reports_no_invented_pace(tmp_path):
    conn = connect(tmp_path)
    try:
        quota.import_reading(conn, reading("go", "opencode-go", at=quota_now - 2 * HOUR, status="stale",
                                           percents={"weekly": None}), "fixture", sampled_at=quota_now)
        row = next(r for r in quota.display_pace(conn, now=quota_now) if r["window"] == "weekly")
        assert row["status"] == "stale"
        assert row["pace"]["status"] == "not known"
        assert row["used_percent"] is None and row["resets_at"] == quota_now - 2 * HOUR + 100 * HOUR
    finally:
        conn.close()


def test_a_model_scoped_sublimit_is_its_own_row(tmp_path):
    from allocator_providers import normalize_window_identity

    conn = connect(tmp_path)
    try:
        raw = {"kind": "weekly_scoped", "seconds": 604800, "scope": "model", "model": "Codex"}
        window = {**normalize_window_identity("chatgpt", raw), "unit": "percent", "used": 90,
                  "limit": 100, "percent_used": 90, "resets_at": quota_now + 100 * HOUR}
        quota.import_reading(conn, {"provider": "chatgpt", "account": {"label": "main"}, "ok": True,
                                    "status": "ok", "observed_at": quota_now, "windows": [window]},
                             "fixture", sampled_at=quota_now)
        row = quota.display_pace(conn, now=quota_now)[0]
        assert row["window_scope"] == "model"
        assert row["window_kind"] == "weekly"
        assert row["window_seconds"] == 604800
    finally:
        conn.close()
