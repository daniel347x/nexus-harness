"""Offline Ollama Cloud balance adapter: documented body shapes, never a live call or a real credential."""
import copy
import json
import stat

import pytest

import oc_client
import oc_usage
import oc_usage_api as api
import oc_usage_ollama as ollama

NOW = 1_794_200_000.0
OLLAMA_KEY = "ollama-fixture-secret"
OTHER_SECRET = "must-never-leak-other-provider"

BALANCE_BODY = {
    "included": {
        "balance_usd": 72.5,
        "allowance_usd": 100,
        "period": {"from": "2026-11-18T09:30:00Z", "until": "2026-12-18T09:30:00Z"},
    },
    "purchased": {"balance_usd": 25},
}

LEGACY_BODY = {
    "included": {
        "session": {"remaining_percent": 82.5, "resets_at": "2026-11-18T19:30:00Z"},
        "weekly": {"remaining_percent": 64, "resets_at": "2026-11-24T09:30:00Z"},
    },
}

OUTER = {"schemaVersion", "id", "provider", "account", "ok", "status", "source", "observed_at", "age_seconds",
         "stale", "error", "retry_at", "windows", "balances", "banked_resets", "models", "capabilities",
         "provider_data", "notes"}
WINDOW = {"id", "label", "kind", "seconds", "unit", "used", "limit", "remaining", "percent_used",
          "percent_resolution", "resets_at", "reset_semantics", "scope", "model"}


def credentials(credential_id="cred_ollama", key=OLLAMA_KEY, integration="ollama-cloud"):
    return [
        {"id": "cred_other", "integrationID": "openrouter", "active": True,
         "label": "Other", "value": {"type": "key", "key": OTHER_SECRET}},
        {"id": credential_id, "integrationID": integration, "active": True,
         "label": "Fixture Ollama key", "value": {"type": "key", "key": key}},
    ]


def route_data(rows, route):
    if route == "/api/credential":
        return rows
    integrations = []
    for row in rows:
        integration = next((item for item in integrations if item["id"] == row["integrationID"]), None)
        if integration is None:
            integration = {"id": row["integrationID"], "name": row["integrationID"], "connections": []}
            integrations.append(integration)
        integration["connections"].append(
            {"id": row["id"], "type": "credential", "label": row["label"], "method": "key"})
    return integrations


def credential_get(route, timeout):
    assert route in {"/api/integration", "/api/credential"} and timeout == api.API_TIMEOUT
    return route_data(credentials(), route)


def test_monthly_dollar_allowance_and_purchased_credits_are_exact():
    parsed = ollama.parse_ollama(BALANCE_BODY)
    assert [window["id"] for window in parsed["windows"]] == ["monthly"]
    month = parsed["windows"][0]
    assert set(month) == WINDOW
    assert month["kind"] == "monthly" and month["unit"] == "usd" and month["seconds"] is None
    assert month["used"] == 27.5 and month["limit"] == 100 and month["remaining"] == 72.5
    assert month["percent_used"] == 27.5 and month["percent_resolution"] is None
    assert month["resets_at"] == oc_usage._epoch("2026-12-18T09:30:00Z")
    assert month["reset_semantics"] == "timestamp" and month["scope"] == "account" and month["model"] is None
    balance = parsed["balances"][0]
    assert balance["kind"] == "prepaid" and balance["remaining"] == 25 and balance["enabled"] is True
    assert balance["currency"] == "USD"
    assert parsed["provider_data"] == {"allowance_usd": 100, "purchased_usd": 25,
                                       "period": BALANCE_BODY["included"]["period"]}
    assert parsed["wallet_enabled"] is True and parsed["notes"] == []


def test_no_purchased_credits_means_no_balance_and_no_extra_usage():
    body = {"included": {"balance_usd": 100, "allowance_usd": 100,
                         "period": {"from": "2026-11-18T09:30:00Z", "until": "2026-12-18T09:30:00Z"}}}
    parsed = ollama.parse_ollama(body)
    month = parsed["windows"][0]
    assert month["used"] == 0 and month["percent_used"] == 0 and month["remaining"] == 100
    assert parsed["balances"] == [] and parsed["wallet_enabled"] is False
    assert parsed["provider_data"]["purchased_usd"] is None


def test_legacy_session_and_weekly_percentages_are_windows_with_one_note():
    parsed = ollama.parse_ollama(LEGACY_BODY)
    assert [window["id"] for window in parsed["windows"]] == ["5h", "weekly"]
    session, weekly = parsed["windows"]
    assert session["kind"] == "rolling_5h" and session["seconds"] == 18000 and session["unit"] == "percent"
    assert session["used"] == 17.5 and session["remaining"] == 82.5 and session["limit"] == 100
    assert weekly["kind"] == "weekly" and weekly["seconds"] == 604800 and weekly["used"] == 36
    assert session["resets_at"] == oc_usage._epoch("2026-11-18T19:30:00Z")
    assert parsed["notes"] == [
        "legacy Ollama plan: session and weekly windows, not the monthly dollar allowance"]
    assert parsed["balances"] == [] and parsed["wallet_enabled"] is False


@pytest.mark.parametrize("body", [[], "text", {}, {"included": {}}, {"included": {"period": {"until": "x"}}}])
def test_unrecognizable_bodies_are_fixed_provider_errors(body):
    with pytest.raises(api.ProviderError):
        ollama.parse_ollama(body)


def test_live_path_sends_bearer_key_and_keeps_secrets_and_shape(tmp_path, capsys):
    seen = []

    def fetch(url, headers):
        seen.append((url, headers))
        return copy.deepcopy(BALANCE_BODY)

    reading = ollama.ollama_usage(fetch=fetch, credential_get=credential_get, now=NOW, cache_dir=tmp_path)
    assert reading["ok"] and OUTER <= set(reading) and all(set(window) == WINDOW for window in reading["windows"])
    assert reading["id"] == "ollama:main" and reading["provider"] == "ollama"
    assert reading["account"]["identity"] == "cred_ollama"
    assert reading["capabilities"]["model_families"] == ["ollama-cloud/"]
    assert reading["capabilities"]["concurrency_limit"] == 10
    assert reading["capabilities"]["quota_kind"] == "both"
    assert reading["capabilities"]["at_limit"] == "extra_usage"  # 25 purchased dollars are usable
    assert seen[0][0] == ollama.OLLAMA_BALANCE_URL
    assert seen[0][1]["Authorization"] == f"Bearer {OLLAMA_KEY}"
    assert seen[0][1]["Accept"] == "application/json"
    assert seen[0][1]["User-Agent"].startswith("NEXUS-Harness-Usage/")
    rendered = "\n".join(ollama.render_ollama(reading))
    assert "$27.50 / $100.00 used (27.5%)" in rendered
    assert "$72.50 left" in rendered
    assert "purchased credits: USD 25.00 available · extra usage enabled" in rendered
    files = list(tmp_path.iterdir())
    assert files and any(file.suffix == ".json" for file in files)
    haystack = json.dumps(reading) + rendered + capsys.readouterr().out + "".join(
        file.read_text() for file in files)
    assert OLLAMA_KEY not in haystack and OTHER_SECRET not in haystack
    cache = next(file for file in files if file.suffix == ".json")
    assert stat.S_IMODE(cache.stat().st_mode) == 0o600


def test_missing_saved_credential_is_plain_and_never_calls_the_provider(tmp_path):
    reading = ollama.ollama_usage(fetch=lambda *a: pytest.fail("no saved key, no GET"),
                                  credential_get=lambda route, timeout: [], now=NOW, cache_dir=tmp_path)
    assert not reading["ok"] and reading["status"] == "auth_needed" and not reading["windows"]
    assert "OpenCode lists no saved credentials for ollama-cloud" in reading["error"]
    rendered = "\n".join(ollama.render_ollama(reading))
    assert "no credential saved" in rendered
    assert "opencode auth login ollama-cloud" in rendered
    assert not list(tmp_path.glob("*.json"))


def test_legacy_render_states_percent_windows_and_no_credential_line_for_other_failures():
    parsed = ollama.parse_ollama(LEGACY_BODY)
    reading = api._success(api.PROVIDERS["ollama"], api._account(label="main"), parsed, NOW)
    rendered = "\n".join(ollama.render_ollama(reading))
    assert "17.5% used" in rendered and "36% used" in rendered
    assert "82.5% left" in rendered and "64% left" in rendered
    assert "legacy Ollama plan" in rendered
    failed = api._base_reading(api.PROVIDERS["ollama"], api._account(label="main"),
                               "Ollama balance endpoint returned no object", status="unavailable")
    assert "no credential saved" not in "\n".join(ollama.render_ollama(failed))
    assert "unavailable: Ollama balance endpoint returned no object" in "\n".join(ollama.render_ollama(failed))
    unreadable = api._base_reading(api.PROVIDERS["ollama"], api._account(label="main"),
                                   "saved OpenCode credential is unreadable for ollama-cloud: cred_fixture",
                                   status="auth_needed")
    assert "no credential saved" not in "\n".join(ollama.render_ollama(unreadable))
    assert "credential is unreadable" in "\n".join(ollama.render_ollama(unreadable))


def test_fresh_cache_is_reused_then_a_failure_is_stale_with_true_age(tmp_path):
    calls = []
    first = ollama.ollama_usage(fetch=lambda u, h: calls.append(1) or copy.deepcopy(BALANCE_BODY),
                                credential_get=credential_get, now=NOW, cache_dir=tmp_path)
    second = ollama.ollama_usage(fetch=lambda *a: pytest.fail("fresh cache must skip the GET"),
                                 credential_get=credential_get, now=NOW + 30, cache_dir=tmp_path)
    assert calls == [1] and second["ok"] and second["age_seconds"] == 30
    assert second["observed_at"] == first["observed_at"] == NOW

    def failed(*_):
        raise oc_usage.UsageHTTPError(503)

    stale = ollama.ollama_usage(fetch=failed, credential_get=credential_get, now=NOW + 120, cache_dir=tmp_path)
    assert stale["status"] == "stale" and stale["stale"] and stale["observed_at"] == NOW
    assert stale["age_seconds"] == 120 and stale["windows"] == first["windows"]
    assert "STALE" in "\n".join(ollama.render_ollama(stale))


def test_missing_ollama_key_does_not_break_the_whole_usage_command(tmp_path, monkeypatch, capsys):
    import oc_subscriptions as subs

    path = tmp_path / "subscriptions.json"
    path.write_text(json.dumps({"schemaVersion": 1, "accounts": [
        {"provider": "ollama", "label": "main", "plan": "Max",
         "credentials": [{"kind": "opencode", "integration": "ollama-cloud", "id": None}]},
        {"provider": "kimi", "label": "main", "plan": "Ultra",
         "credentials": [{"kind": "opencode", "integration": "kimi-code-plan-global", "id": "cred_kimi"}]},
    ]}), encoding="utf-8")
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    monkeypatch.setenv("OC_USAGE_DB", str(tmp_path / "absent-usage.sqlite"))
    monkeypatch.setattr(api, "STATE_DIR", tmp_path / "api-cache")
    monkeypatch.setattr(oc_client, "oc_get", lambda route, timeout=10: [])
    monkeypatch.setattr(oc_usage, "claude_usage", lambda **kw: {"ok": False, "error": "offline"})
    monkeypatch.setattr(oc_usage, "claude_account_census", lambda *a, **k: [])
    monkeypatch.setattr(oc_usage, "chatgpt_account_usage", lambda **kw: {"ok": False, "error": "offline",
                                                                       "notes": []})
    monkeypatch.setattr(oc_usage, "claude_frame_line", lambda: None)

    def ok_kimi(**kwargs):
        return {"schemaVersion": 1, "id": "kimi:main", "provider": "kimi",
                "account": {"label": "main", "identity": "cred_kimi", "active": True, "binding": "fixture",
                            "plan": "Ultra", "origin": "file"},
                "ok": True, "status": "ok", "source": "fixture", "observed_at": NOW, "age_seconds": 0,
                "stale": False, "error": None, "retry_at": None, "windows": [], "balances": [],
                "banked_resets": None, "models": None, "capabilities": {}, "provider_data": {}, "notes": []}

    monkeypatch.setattr(oc_usage.oc_usage_kimi, "kimi_usage", ok_kimi)
    assert oc_usage.main([]) == 0
    text = capsys.readouterr().out
    assert "🦙 Ollama Cloud" in text and "no credential saved" in text
    assert "opencode auth login ollama-cloud" in text
    assert "🌙 Kimi Code subscription" in text
