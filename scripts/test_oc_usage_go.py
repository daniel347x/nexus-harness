"""Offline Go endpoint fixtures; no live key, provider call or account selection."""
import copy
import json
import stat

import pytest

import chatgpt_accounts
from claude_headless import accounts as native
import oc_subscriptions as subs
import oc_usage
import oc_usage_api as api
import oc_usage_go as go
import usage_db_quota as quota
import usage_db_store as store

NOW = 1_795_677_349.0
KEY = "fixture-go-key-never-exported"
OTHER_KEY = "fixture-other-key-never-exported"
BODY = {"usage": {
    "rolling": {"status": "ok", "percent": 0, "resetsAt": "2026-11-26T12:15:50.125Z"},
    "weekly": {"status": "rate-limited", "percent": 100, "resetsAt": "2026-11-30T00:00:00.000Z"},
    "monthly": {"status": "ok", "percent": 68, "resetsAt": "2026-12-10T18:16:15.000Z"},
}}
WINDOW_FIELDS = {"id", "label", "kind", "seconds", "unit", "used", "limit", "remaining", "percent_used",
                 "percent_resolution", "resets_at", "reset_semantics", "scope", "model"}


def credential_get(route, timeout=8):
    if route == "/api/integration":
        return [{"id": "opencode-go", "connections": [
            {"id": "cred_go", "type": "credential", "label": "Fixture Go"},
            {"id": "cred_go_two", "type": "credential", "label": "Fixture second Go"},
        ]}]
    assert route == "/api/credential"
    return [{"id": "cred_other", "integrationID": "openrouter", "value": {"key": OTHER_KEY}},
            {"id": "cred_go", "integrationID": "opencode-go", "value": {"key": KEY}},
            {"id": "cred_go_two", "integrationID": "opencode-go", "value": {"key": "second-fixture-key"}}]


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(native, "account_labels", lambda: [])
    monkeypatch.setattr(chatgpt_accounts, "load_registry", lambda: {})
    monkeypatch.setattr(subs.Context, "integrations", lambda self: credential_get("/api/integration"))
    monkeypatch.setattr(api, "_credential_get", credential_get)
    monkeypatch.setattr(api, "STATE_DIR", tmp_path / "api-cache")
    monkeypatch.setenv("OC_USAGE_DB", str(tmp_path / "no-live-usage.sqlite"))
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(tmp_path / "subscriptions.json"))


def test_live_fixture_maps_all_three_reported_counters_and_exact_resets():
    parsed = go.parse_go(copy.deepcopy(BODY))
    windows = parsed["windows"]
    assert [w["id"] for w in windows] == ["5h", "weekly", "monthly"]
    assert [w["used"] for w in windows] == [0, 100, 68]
    assert [w["remaining"] for w in windows] == [100, 0, 32]
    assert [w["seconds"] for w in windows] == [18000, 604800, None]
    assert windows[0]["reset_semantics"] == "rolling_after_consumption"
    for window, raw in zip(windows, BODY["usage"].values()):
        assert set(window) == WINDOW_FIELDS
        assert window["unit"] == "percent" and window["limit"] == 100
        assert window["scope"] == "account" and window["model"] is None
        assert window["percent_resolution"] == 1
        assert window["resets_at"] == oc_usage._epoch(raw["resetsAt"])
    assert parsed["provider_data"]["window_statuses"] == {"5h": "ok", "weekly": "rate-limited", "monthly": "ok"}
    assert parsed["plan"] is None and parsed["balances"] == [] and parsed["notes"] == []


@pytest.mark.parametrize("value", [None, True, "68", -1, 101, float("nan"), float("inf")])
def test_missing_or_invalid_percent_is_unknown_not_zero(value):
    body = copy.deepcopy(BODY)
    body["usage"]["monthly"]["percent"] = value
    window = go.parse_go(body)["windows"][2]
    assert window["used"] is None and window["percent_used"] is None and window["remaining"] is None
    assert window["resets_at"] == oc_usage._epoch(BODY["usage"]["monthly"]["resetsAt"])


def test_partial_meter_keeps_missing_window_identity_without_invented_reset():
    parsed = go.parse_go({"usage": {"weekly": BODY["usage"]["weekly"]}})
    short, weekly, month = parsed["windows"]
    assert short["used"] is None and short["resets_at"] is None
    assert month["used"] is None and month["resets_at"] is None
    assert short["reset_semantics"] == month["reset_semantics"] == "unknown"
    assert weekly["used"] == 100
    body = copy.deepcopy(BODY)
    body["usage"]["monthly"]["resetsAt"] = "2026-12-10T18:16:15"  # No timezone is not the provider's ISO clock.
    assert go.parse_go(body)["windows"][2]["resets_at"] is None


@pytest.mark.parametrize("body", [None, [], {}, {"usage": []}, {"usage": {}}, {"error": {"message": KEY}}])
def test_unrecognized_response_is_a_fixed_secret_free_error(body):
    with pytest.raises(api.ProviderError, match="returned no quota meters") as caught:
        go.parse_go(body)
    assert KEY not in str(caught.value)


def test_saved_bearer_key_is_selected_in_memory_and_never_exported(tmp_path, capsys):
    seen = []
    body = {**copy.deepcopy(BODY), "secret_extra": KEY}

    def fetch(url, headers):
        seen.append((url, headers))
        return body

    reading = go.go_usage(fetch=fetch, credential_get=credential_get, now=NOW, cache_dir=tmp_path / "cache")
    assert reading["ok"] and reading["provider"] == "opencode-go"
    assert reading["account"]["identity"] == "cred_go"
    assert seen[0][0] == go.GO_USAGE_URL
    assert seen[0][1]["Authorization"] == f"Bearer {KEY}"
    assert seen[0][1]["User-Agent"].startswith("NEXUS-Harness-Usage/")
    assert reading["capabilities"]["model_families"] == ["opencode-go/"]
    assert reading["capabilities"]["at_limit"] == "unknown"  # Extra Usage is not in this endpoint.
    rendered = "\n".join(go.render_go(reading))
    assert "100% used" in rendered and "limit reached" in rendered
    assert "68% used" in rendered and "32% left" in rendered
    files = list((tmp_path / "cache").iterdir())
    text = json.dumps(reading) + rendered + capsys.readouterr().out + "".join(p.read_text() for p in files)
    assert KEY not in text and OTHER_KEY not in text and "secret_extra" not in text
    assert stat.S_IMODE(next(p for p in files if p.suffix == ".json").stat().st_mode) == 0o600


def test_explicit_saved_key_reference_wins_over_active_connection(tmp_path):
    headers = []
    reading = go.go_usage(credential_id="cred_go_two", credential_get=credential_get, now=NOW, cache_dir=tmp_path,
                          fetch=lambda u, h: headers.append(h) or BODY)
    assert headers[0]["Authorization"] == "Bearer second-fixture-key"
    assert reading["account"]["identity"] == "cred_go_two" and reading["account"]["active"] is False


def test_missing_credential_does_not_call_the_provider(tmp_path):
    result = go.go_usage(credential_get=lambda *a, **k: [], now=NOW, cache_dir=tmp_path,
                         fetch=lambda *a: pytest.fail("No key must mean no provider request"))
    assert result["status"] == "auth_needed" and result["windows"] == []
    assert "unavailable" in "\n".join(go.render_go(result))


def test_shared_cache_keeps_age_and_failure_history_without_fabricating_zero(tmp_path):
    first = go.go_usage(fetch=lambda *a: BODY, credential_get=credential_get, now=NOW, cache_dir=tmp_path)
    cached = go.go_usage(fetch=lambda *a: pytest.fail("Fresh cache must skip GET"), credential_get=credential_get,
                         now=NOW + 30, cache_dir=tmp_path)
    assert cached["observed_at"] == NOW and cached["age_seconds"] == 30

    def failed(*args):
        raise oc_usage.UsageHTTPError(503)

    stale = go.go_usage(fetch=failed, credential_get=credential_get, now=NOW + 120, cache_dir=tmp_path)
    assert stale["stale"] and stale["status"] == "stale" and stale["observed_at"] == NOW
    assert stale["windows"] == first["windows"] and "STALE" in "\n".join(go.render_go(stale))


def test_rejected_key_maps_to_auth_needed_without_response_body(tmp_path):
    def failed(*args):
        raise oc_usage.UsageHTTPError(403)

    result = go.go_usage(fetch=failed, credential_get=credential_get, now=NOW, cache_dir=tmp_path)
    assert result["status"] == "auth_needed" and result["windows"] == []


def test_registry_snapshot_and_focused_usage_keep_shape_and_disable_old_estimate(tmp_path, monkeypatch, capsys):
    registry = tmp_path / "subscriptions.json"
    registry.write_text(json.dumps({"schemaVersion": 1, "accounts": [
        {"provider": "opencode-go", "label": "go", "plan": "Go Plus",
         "credentials": [{"kind": "opencode", "integration": "opencode-go", "id": None}]},
        {"provider": "ledger", "label": "go", "enabled": False, "credentials": [{"kind": "ledger"}],
         "settings": {"providers": ["opencode-go"], "limits": {"*": 60},
                      "windows": [{"id": "weekly", "seconds": 604800, "share": .5}]}},
    ]}))
    original = go.go_usage
    monkeypatch.setattr(go, "go_usage", lambda **kwargs: original(fetch=lambda *a: BODY, credential_get=credential_get,
                                                                now=NOW, cache_dir=tmp_path / "cache", **kwargs))
    monkeypatch.setattr(subs.Context, "integrations", lambda self: credential_get("/api/integration"))
    assert subs.billing_account("opencode-go", "cred_go") == "opencode-go:go"
    snapshot = subs.snapshot(provider="opencode-go")
    assert snapshot["schemaVersion"] == 1
    reading = snapshot["accounts"][0]
    assert reading["id"] == "opencode-go:go" and reading["account"]["plan"] == "Go Plus"
    assert reading["capabilities"]["model_families"] == ["opencode-go/"]
    assert reading["provider_data"]["window_statuses"]["weekly"] == "rate-limited"
    old = subs.read_usage("ledger:go")
    assert old["status"] == "disabled" and old["windows"] == []
    assert oc_usage.main(["--account", "opencode-go:go", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["subscription"]["id"] == "opencode-go:go"
    assert len(payload["subscription"]["windows"]) == 3
    text = registry.read_text()
    assert KEY not in text


def test_existing_five_minute_sampler_stores_real_go_windows_not_estimates(tmp_path, monkeypatch):
    raw = go.go_usage(fetch=lambda *a: BODY, credential_get=credential_get, now=NOW, cache_dir=tmp_path / "cache")
    conn = store.connect(tmp_path / "sample.sqlite")
    launcher = tmp_path / "oc.sh"
    launcher.write_text("# Fixture only.\n")
    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        return type("Done", (), {"stdout": json.dumps({"subscriptions": {"accounts": [raw]}}),
                                 "stderr": "", "returncode": 0})()

    monkeypatch.setattr(quota.subprocess, "run", run)
    monkeypatch.setattr(quota.time, "time", lambda: NOW)
    result = quota.sample(conn, launcher=launcher)
    assert result["ok"] and result["providers"] == {"opencode-go": 3}
    rows = conn.execute("SELECT provider,window,used_percent,resets_at,raw FROM quota_readings ORDER BY window").fetchall()
    assert {row["window"]: row["used_percent"] for row in rows} == {"5h": 0, "monthly": 68, "weekly": 100}
    assert all(json.loads(row["raw"]).get("estimated") is not True for row in rows)
    assert all(row["resets_at"] is not None for row in rows)
    assert seen == [["bash", str(launcher), "usage", "--json"]]
    assert quota.sample(conn, launcher=launcher)["inserted"] == 0
    conn.close()
