"""Offline OpenRouter usage adapter tests: shape-faithful fixtures, no network or real credentials."""
import copy
import json
import stat

import pytest

import oc_client
import oc_usage
import oc_usage_api as api
import oc_usage_kimi as kimi
import oc_usage_openrouter as openrouter

NOW = 1_794_200_000.0


@pytest.fixture(autouse=True)
def empty_subscription_registry(monkeypatch, tmp_path):
    import oc_subscriptions as subs
    registry = subs.Registry([], "compat", str(tmp_path / "absent-subscriptions.json"), None, [])
    monkeypatch.setattr(subs, "_current_registry", lambda path=None, ctx=None: registry)
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])


OPENROUTER_KEY = "sk-or-v1-fixture-secret"
OTHER_SECRET = "must-never-leak-other-provider"
MASKED_LABEL = "sk-or-v1-masked-label-must-not-leak"

KEY_BODY = {
    "data": {
        "name": "fixture-main",
        "label": MASKED_LABEL,
        "usage": 26084.328135726,
        "usage_daily": 0.020800584,
        "usage_weekly": 0.020800584,
        "usage_monthly": 127.347475267,
        "byok_usage": 286.47269125,
        "limit": None,
        "limit_remaining": None,
        "limit_reset": None,
        "is_free_tier": False,
        "is_management_key": False,
        "creator_user_id": "fixture-private-user",
        "workspace_id": "fixture-private-workspace",
        "budgets": [{"secret_free_but_unallowlisted": True}],
    }
}
CREDITS_BODY = {"data": {"total_credits": 26500.0, "total_usage": 26084.335831938}}
LIMITED_KEY_BODY = {
    "data": {
        **KEY_BODY["data"],
        "name": "limited-fixture",
        "limit": 100.0,
        "limit_remaining": 24.5,
        "limit_reset": "weekly",
    }
}
KIMI_BODY = {"usages": {"limit_5h": {"used_ratio": 0.1, "reset_time": "2026-11-09T03:57:41Z"}}}

OUTER = {"schemaVersion", "id", "provider", "account", "ok", "status", "source", "observed_at", "age_seconds",
         "stale", "error", "retry_at", "windows", "balances", "banked_resets", "models", "capabilities",
         "provider_data", "notes"}
BALANCE = {"id", "label", "kind", "scope", "currency", "total", "used", "remaining", "period",
           "resets_at", "reset_semantics", "enabled", "warn_below", "low"}
KEY = {"name", "usage", "usage_daily", "usage_weekly", "usage_monthly", "byok_usage", "limit",
       "limit_remaining", "limit_reset", "is_free_tier"}


def credentials(rows=None):
    return rows or [
        {"id": "cred_other", "integrationID": "kimi-code-plan-global", "active": True,
         "label": "Other", "value": {"type": "key", "key": OTHER_SECRET}},
        {"id": "cred_openrouter", "integrationID": "openrouter", "active": True,
         "label": "Fixture OpenRouter key", "value": {"type": "key", "key": OPENROUTER_KEY}},
    ]


def route_data(rows, route):
    if route == "/api/credential":
        return rows
    integrations = []
    for row in rows:
        provider = row["integrationID"]
        integration = next((item for item in integrations if item["id"] == provider), None)
        if integration is None:
            integration = {"id": provider, "name": provider, "connections": []}
            integrations.append(integration)
        integration["connections"].append({"id": row["id"], "type": "credential", "label": row["label"], "method": "key"})
    for integration in integrations:
        integration["connections"].sort(key=lambda item: not next(row["active"] for row in rows if row["id"] == item["id"]))
    return integrations


def credential_get(route, timeout):
    assert route in {"/api/integration", "/api/credential"} and timeout == api.API_TIMEOUT
    return route_data(credentials(), route)


def bundle(key=KEY_BODY, credits=CREDITS_BODY, credits_error=None):
    return {"key": copy.deepcopy(key), "credits": copy.deepcopy(credits), "credits_error": credits_error}


def successful_fetch(calls, key=KEY_BODY, credits=CREDITS_BODY):
    def fetch(url, headers, timeout=None):
        calls.append((url, headers))
        if url == openrouter.KEY_URL:
            return copy.deepcopy(key)
        if url == openrouter.CREDITS_URL:
            return copy.deepcopy(credits)
        return pytest.fail(f"unexpected URL {url}")
    return fetch


def test_lifetime_balance_key_usage_and_contract_shape_without_private_fields(tmp_path, capsys):
    calls = []
    reading = openrouter.openrouter_usage(fetch=successful_fetch(calls), credential_get=credential_get,
                                          now=NOW, cache_dir=tmp_path)
    assert reading["ok"] and reading["status"] == "ok" and OUTER <= set(reading)
    assert reading["schemaVersion"] == 1 and reading["id"] == "openrouter:main"
    assert reading["windows"] == [] and reading["capabilities"]["quota_kind"] == "balance"
    assert reading["capabilities"]["model_families"] == ["openrouter/"]
    assert "top_up" not in reading["capabilities"]
    balance = reading["balances"][0]
    assert set(balance) == BALANCE and balance["id"] == "credits" and balance["kind"] == "prepaid"
    assert balance["remaining"] == pytest.approx(415.664168062)
    assert balance["total"] == 26500 and balance["period"] == "lifetime"
    assert balance["reset_semantics"] == "never" and balance["resets_at"] is None
    assert balance["warn_below"] == 50 and balance["low"] is False
    key = reading["provider_data"]["keys"][0]
    assert set(key) == KEY and key["name"] == "fixture-main" and key["usage_monthly"] == pytest.approx(127.347475267)
    assert reading["provider_data"]["credits_endpoint"] == "ok"
    assert [call[0] for call in calls] == [openrouter.KEY_URL, openrouter.CREDITS_URL]
    assert all(call[1]["Authorization"] == f"Bearer {OPENROUTER_KEY}" for call in calls)
    assert all(call[1]["Accept"] == "application/json" for call in calls)
    assert all(call[1]["User-Agent"].startswith("NEXUS-Harness-Usage/") for call in calls)
    rendered = "\n".join(openrouter.render_openrouter(reading))
    assert "balance $415.66 of $26,500.00 lifetime credit · no reset" in rendered
    assert "key fixture-main usage:" in rendered and "BYOK $286.47" in rendered
    files = list(tmp_path.iterdir())
    assert files and any(file.suffix == ".json" for file in files)
    haystack = json.dumps(reading) + rendered + capsys.readouterr().out + "".join(file.read_text() for file in files)
    for secret in (OPENROUTER_KEY, OTHER_SECRET, MASKED_LABEL, "fixture-private-user", "fixture-private-workspace"):
        assert secret not in haystack
    cache = next(file for file in files if file.suffix == ".json")
    assert stat.S_IMODE(cache.stat().st_mode) == 0o600


def test_negative_balance_is_real_and_low_not_clamped_to_zero():
    parsed = openrouter.parse_openrouter(bundle(credits={"data": {"total_credits": 10, "total_usage": 12.5}}))
    balance = parsed["balances"][0]
    assert balance["remaining"] == -2.5 and balance["low"] is True
    assert balance["used"] == 12.5 and balance["total"] == 10


def test_key_limit_is_a_separate_resetting_balance_and_renders():
    parsed = openrouter.parse_openrouter(bundle(key=LIMITED_KEY_BODY))
    prepaid, key_limit = parsed["balances"]
    assert prepaid["kind"] == "prepaid"
    assert key_limit["id"] == "key:limited-fixture" and key_limit["kind"] == "key_limit"
    assert key_limit["scope"] == "key" and key_limit["total"] == 100
    assert key_limit["remaining"] == 24.5 and key_limit["used"] == 75.5
    assert key_limit["period"] == "weekly" and key_limit["reset_semantics"] == "unknown"
    reading = {"ok": True, "stale": False, "source": "fixture", "observed_at": NOW,
               "account": {"label": "main", "binding": "fixture"}, "balances": [key_limit],
               "provider_data": parsed["provider_data"], "notes": []}
    text = "\n".join(openrouter.render_openrouter(reading))
    assert "$24.50 left of $100.00 · resets weekly" in text


def test_key_limit_with_no_reset_is_never_not_unknown():
    body = copy.deepcopy(LIMITED_KEY_BODY)
    body["data"]["limit_reset"] = None
    parsed = openrouter.parse_openrouter(bundle(key=body))
    key_limit = parsed["balances"][1]
    assert key_limit["period"] == "lifetime" and key_limit["reset_semantics"] == "never"


def test_credits_403_with_an_unlimited_key_is_a_real_key_reading_not_empty(tmp_path):
    def forbidden(url, headers):
        if url == openrouter.KEY_URL:
            return copy.deepcopy(KEY_BODY)
        raise oc_usage.UsageHTTPError(403)

    reading = openrouter.openrouter_usage(fetch=forbidden, credential_get=credential_get,
                                          now=NOW, cache_dir=tmp_path)
    assert reading["ok"] and reading["status"] == "ok" and reading["error"] is None
    assert reading["balances"] == [] and reading["windows"] == []
    assert reading["provider_data"]["credits_endpoint"] == "forbidden"
    assert reading["provider_data"]["keys"][0]["usage"] == pytest.approx(26084.328135726)
    assert "lifetime balance is not readable with this key" in reading["notes"][0]
    text = "\n".join(openrouter.render_openrouter(reading))
    assert "lifetime balance is not readable with this key" in text and "key fixture-main usage:" in text


def test_credits_403_with_a_key_limit_omits_only_the_prepaid_row():
    parsed = openrouter.parse_openrouter(bundle(key=LIMITED_KEY_BODY, credits=None,
                                                 credits_error={"status": 403, "detail": "HTTP 403"}))
    assert parsed["provider_data"]["credits_endpoint"] == "forbidden"
    assert [row["kind"] for row in parsed["balances"]] == ["key_limit"]
    assert parsed["provider_data"]["keys"][0]["name"] == "limited-fixture"


def test_other_credits_failure_is_unknown_balance_while_key_still_shows(tmp_path):
    def failed(url, headers):
        if url == openrouter.KEY_URL:
            return copy.deepcopy(KEY_BODY)
        raise oc_usage.UsageHTTPError(503)

    reading = openrouter.openrouter_usage(fetch=failed, credential_get=credential_get,
                                          now=NOW, cache_dir=tmp_path)
    assert reading["ok"] and reading["provider_data"]["credits_endpoint"] == "failed"
    assert reading["balances"] == [] and reading["provider_data"]["keys"]
    assert "HTTP 503" in reading["notes"][0] and "per-key usage remains available" in reading["notes"][0]


def test_credits_transport_failure_uses_shared_safe_error_text(tmp_path):
    def failed(url, headers):
        if url == openrouter.KEY_URL:
            return copy.deepcopy(KEY_BODY)
        raise RuntimeError("request failed (URLError)")

    reading = openrouter.openrouter_usage(fetch=failed, credential_get=credential_get,
                                          now=NOW, cache_dir=tmp_path)
    assert reading["ok"] and reading["provider_data"]["credits_endpoint"] == "failed"
    assert "lifetime balance is unavailable (request failed (URLError))" in reading["notes"][0]
    assert "(RuntimeError)" not in reading["notes"][0]


def test_warn_setting_applies_immediately_even_to_a_fresh_cached_balance(tmp_path):
    calls = []
    first = openrouter.openrouter_usage(fetch=successful_fetch(calls), credential_get=credential_get,
                                        warn_below_usd=500, now=NOW, cache_dir=tmp_path)
    assert first["balances"][0]["remaining"] == pytest.approx(415.664168062)
    assert first["balances"][0]["warn_below"] == 500 and first["balances"][0]["low"] is True
    second = openrouter.openrouter_usage(fetch=lambda *a: pytest.fail("young cache must skip both GETs"),
                                         credential_get=credential_get, warn_below_usd=50,
                                         now=NOW + 30, cache_dir=tmp_path)
    assert second["balances"][0]["warn_below"] == 50 and second["balances"][0]["low"] is False
    assert second["observed_at"] == NOW and second["age_seconds"] == 30
    assert len(calls) == 2


def test_low_balance_warning_uses_the_configured_threshold_and_negative_values(tmp_path):
    body = {"data": {"total_credits": 100, "total_usage": 150}}
    reading = openrouter.openrouter_usage(fetch=successful_fetch([], credits=body), credential_get=credential_get,
                                          warn_below_usd=25, now=NOW, cache_dir=tmp_path)
    assert reading["balances"][0]["remaining"] == -50 and reading["balances"][0]["low"] is True
    text = "\n".join(openrouter.render_openrouter(reading))
    assert "balance -$50.00 of $100.00 lifetime credit · no reset · ⚠️ below $25" in text
    reading["balances"][0]["warn_below"] = 0
    assert "⚠️ below $0" in "\n".join(openrouter.render_openrouter(reading))


def test_key_failure_retains_last_good_then_honours_retry_after(tmp_path):
    openrouter.openrouter_usage(fetch=successful_fetch([]), credential_get=credential_get,
                                now=NOW, cache_dir=tmp_path)

    def limited(url, headers):
        if url == openrouter.KEY_URL:
            raise oc_usage.UsageHTTPError(429, retry_after=45)
        return pytest.fail("a failed /key must not be followed by /credits")

    limited_reading = openrouter.openrouter_usage(fetch=limited, credential_get=credential_get,
                                                  now=NOW + 120, cache_dir=tmp_path)
    assert limited_reading["status"] == "rate_limited" and limited_reading["stale"]
    assert limited_reading["observed_at"] == NOW and limited_reading["age_seconds"] == 120
    assert limited_reading["retry_at"] == NOW + 165 and limited_reading["balances"]
    backed_off = openrouter.openrouter_usage(fetch=lambda *a: pytest.fail("Retry-After must suppress both GETs"),
                                             credential_get=credential_get, now=NOW + 130, cache_dir=tmp_path)
    assert backed_off["status"] == "rate_limited" and backed_off["retry_at"] == NOW + 165
    resumed = openrouter.openrouter_usage(fetch=successful_fetch([]), credential_get=credential_get,
                                          now=NOW + 165, cache_dir=tmp_path)
    assert resumed["ok"] and resumed["retry_at"] is None


def test_named_credential_selects_its_own_key_and_marks_it_inactive(tmp_path):
    rows = credentials([
        {"id": "cred_active", "integrationID": "openrouter", "active": True,
         "label": "Active", "value": {"type": "key", "key": "active-secret"}},
        {"id": "cred_named", "integrationID": "openrouter", "active": False,
         "label": "Named", "value": {"type": "key", "key": "named-secret"}},
    ])
    seen = []

    def get(route, timeout):
        return route_data(rows, route)

    def fetch(url, headers):
        seen.append(headers["Authorization"])
        return copy.deepcopy(KEY_BODY if url == openrouter.KEY_URL else CREDITS_BODY)

    reading = openrouter.openrouter_usage(credential_id="cred_named", fetch=fetch, credential_get=get,
                                          now=NOW, cache_dir=tmp_path)
    assert reading["ok"] and reading["account"]["identity"] == "cred_named"
    assert reading["account"]["active"] is False and seen == ["Bearer named-secret"] * 2


def test_existing_single_endpoint_provider_still_uses_the_default_fetch(tmp_path):
    rows = credentials([
        {"id": "cred_kimi", "integrationID": "kimi-code-plan-global", "active": True,
         "label": "Kimi", "value": {"type": "key", "key": "kimi-fixture-secret"}},
    ])
    seen = []

    def get(route, timeout):
        return route_data(rows, route)

    def fetch(url, headers):
        seen.append(url)
        return copy.deepcopy(KIMI_BODY)

    reading = kimi.kimi_usage(fetch=fetch, credential_get=get, now=NOW, cache_dir=tmp_path)
    assert reading["ok"] and seen == [kimi.KIMI_USAGE_URL]
    assert "fetch" not in api.PROVIDERS["kimi"] and not api.PROVIDERS["kimi"].get("allow_empty")


def test_focused_cli_uses_the_two_endpoint_hook_and_additive_json_without_leaks(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(api, "STATE_DIR", tmp_path)
    monkeypatch.setattr(oc_client, "oc_get", lambda route, timeout=10: route_data(credentials(), route))
    import oc_subscriptions as subs
    calls = []
    monkeypatch.setattr(oc_usage, "http_json", successful_fetch(calls))
    normalized = {"id": "openrouter:main", "provider": "openrouter", "ok": True, "status": "ok", "account": {}}
    monkeypatch.setattr(subs, "_read_selected", lambda *args, **kwargs: [normalized])
    assert oc_usage.main(["--provider", "openrouter", "--json"]) == 0
    output = capsys.readouterr().out
    data = json.loads(output)
    assert data["provider"] == "openrouter" and data["account_requested"] is None
    assert data["openrouter"]["ok"] and data["openrouter"]["balances"][0]["kind"] == "prepaid"
    assert "claude" not in data and "chatgpt" not in data
    assert [call[0] for call in calls] == [openrouter.KEY_URL, openrouter.CREDITS_URL]
    assert OPENROUTER_KEY not in output and OTHER_SECRET not in output and MASKED_LABEL not in output


def test_default_cli_includes_openrouter_text_and_json_additively(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(api, "STATE_DIR", tmp_path)
    monkeypatch.setattr(api, "PROVIDERS", {"openrouter": api.PROVIDERS["openrouter"]})
    monkeypatch.setattr(oc_client, "oc_get", lambda route, timeout=10: route_data(credentials(), route))
    monkeypatch.setattr(oc_usage, "http_json", successful_fetch([]))
    monkeypatch.setattr(oc_usage, "claude_usage", lambda **kw: {"ok": False, "error": "fixture Claude unavailable"})
    monkeypatch.setattr(oc_usage, "chatgpt_account_usage", lambda **kw: {"ok": False, "error": "fixture GPT unavailable", "notes": []})
    monkeypatch.setattr(oc_usage, "_claude_host_rows", lambda: [])
    assert oc_usage.main(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"subscriptions"}
    or_row = next(row for row in data["subscriptions"]["accounts"] if row["provider"] == "openrouter")
    assert or_row["provider_data"]["credits_endpoint"] == "ok"
    assert oc_usage.main([]) == 0
    text = capsys.readouterr().out
    assert "openrouter:main" in text and "bal $415.66" in text
    assert OPENROUTER_KEY not in text and MASKED_LABEL not in text
    assert oc_usage.main(["--verbose"]) == 0
    verbose = capsys.readouterr().out
    assert "OpenRouter prepaid credit" in verbose
    assert "balance $415.66 of $26,500.00 lifetime credit · no reset" in verbose
    assert OPENROUTER_KEY not in verbose and MASKED_LABEL not in verbose
