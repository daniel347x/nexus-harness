"""Offline Grok meter fixtures: public active selection, OAuth expiry and secret-free output."""
import copy
import json
import stat
import time

import pytest

import oc_client
import oc_usage
import oc_usage_api as api
import oc_usage_grok as grok

NOW = 1_794_200_000.0
ACCESS = "fixture-grok-access-secret"
REFRESH = "fixture-grok-refresh-secret"
OTHER_ACCESS = "fixture-other-access-secret"
API_KEY = "fixture-metered-api-secret"
PRIVATE = "fixture-private-response-secret"
BILLING = {
    "config": {
        "currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY", "start": "2026-11-08T13:53:11.043+00:00",
                          "end": "2026-11-15T13:53:11.043+00:00"},
        "creditUsagePercent": 5.0,
        "productUsage": [{"product": "Api", "usagePercent": 5.0, "token": PRIVATE}],
        "isUnifiedBillingUser": True,
        "prepaidBalance": {"val": 0},
        "topUpMethod": "TOP_UP_METHOD_SAVED_PAYMENT_METHOD",
        "billingPeriodStart": "2026-11-08T13:53:11.043+00:00",
        "billingPeriodEnd": "2026-11-15T13:53:11.043+00:00",
        "email": PRIVATE, "accessToken": PRIVATE,
    },
    "private": PRIVATE,
}
OUTER = {"schemaVersion", "id", "provider", "account", "ok", "status", "source", "observed_at", "age_seconds",
         "stale", "error", "retry_at", "windows", "balances", "banked_resets", "models", "capabilities",
         "provider_data", "notes"}
WINDOW = {"id", "label", "kind", "seconds", "unit", "used", "limit", "remaining", "percent_used",
          "percent_resolution", "resets_at", "reset_semantics", "scope", "model"}
DETAIL = {"product_usage", "unified_billing", "period_start", "period_end", "prepaid_balance_usd",
          "top_up_method", "token_expires_at"}


def fresh_expiry(seconds=10800):
    """A valid expiry on both the fixture clock and the real one the CLI path reads (never time-of-day bound)."""
    return max(NOW, time.time()) + seconds


def oauth(credential_id="cred_active", token=ACCESS, expires=None):
    if expires is None:
        expires = fresh_expiry()
    return {"id": credential_id, "integrationID": "xai", "label": "Fixture subscription",
            "value": {"type": "oauth", "access": token, "refresh": REFRESH,
                      "expires": expires * 1000, "methodID": "device"}}


def connection(credential_id="cred_active", method="oauth"):
    return {"id": credential_id, "type": "credential", "label": "Fixture subscription", "method": method}


def getter(connections=None, credentials=None):
    public = [connection()] if connections is None else connections
    private = [oauth(), {"id": "cred_api", "integrationID": "xai",
                         "value": {"type": "key", "key": API_KEY}}] if credentials is None else credentials
    calls = []

    def get(route, timeout):
        calls.append(route)
        assert timeout == api.API_TIMEOUT
        if route == "/api/integration":
            return [{"id": "xai", "connections": copy.deepcopy(public)}]
        assert route == "/api/credential"  # no activation, refresh, model or write route
        return copy.deepcopy(private)

    get.calls = calls
    return get


@pytest.fixture(autouse=True)
def no_live_network(monkeypatch, tmp_path):
    import oc_subscriptions as subs
    registry = subs.Registry([], "compat", str(tmp_path / "absent-subscriptions.json"), None, [])
    monkeypatch.setattr(subs, "_current_registry", lambda path=None, ctx=None: registry)
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])
    monkeypatch.setattr(api, "STATE_DIR", tmp_path)
    monkeypatch.setattr(oc_client, "oc_get", getter())
    monkeypatch.setattr(oc_usage, "http_json", lambda *a, **kw: pytest.fail("unexpected live provider GET"))


def read(tmp_path, **kwargs):
    options = {"fetch": lambda url, headers: copy.deepcopy(BILLING), "credential_get": getter(),
               "now": NOW, "cache_dir": tmp_path}
    options.update(kwargs)
    return grok.grok_usage(**options)


@pytest.mark.parametrize(("value", "expected"), [(0, 0), (0.01, 1), (5.0, 5), (5.01, 6), (99.01, 100), (100, 100)])
def test_whole_point_ceiling_and_resolution(value, expected):
    body = copy.deepcopy(BILLING)
    body["config"]["creditUsagePercent"] = value
    parsed = grok.parse_grok(body)
    window = parsed["windows"][0]
    assert set(window) == WINDOW
    assert window["percent_used"] == window["used"] == expected
    assert window["percent_resolution"] == 1 and window["limit"] == 100
    assert window["remaining"] == 100 - expected
    assert window["id"] == window["kind"] == "weekly" and window["seconds"] == 604800
    assert window["scope"] == "account" and window["model"] is None


@pytest.mark.parametrize("value", [None, True, "invalid", float("nan"), float("inf"), -1])
def test_unreported_or_invalid_percentage_is_unknown_not_zero(value):
    body = copy.deepcopy(BILLING)
    body["config"]["creditUsagePercent"] = value
    window = grok.parse_grok(body)["windows"][0]
    assert window["percent_used"] is window["used"] is window["remaining"] is None
    assert window["limit"] == 100 and window["percent_resolution"] == 1


def test_over_one_hundred_is_exhausted_not_unknown():
    body = copy.deepcopy(BILLING)
    body["config"]["creditUsagePercent"] = 101
    parsed = grok.parse_grok(body)
    window = parsed["windows"][0]
    assert window["percent_used"] == window["used"] == 100 and window["remaining"] == 0
    assert "provider reports over 100%; pool exhausted" in parsed["notes"]


def test_missing_percentage_and_reset_do_not_refuse_other_known_fields():
    parsed = grok.parse_grok({"config": {"isUnifiedBillingUser": True}})
    window = parsed["windows"][0]
    assert window["percent_used"] is None and window["resets_at"] is None
    assert window["reset_semantics"] == "unknown"
    assert parsed["provider_data"]["unified_billing"] is True
    assert any("unknown, not zero" in note for note in parsed["notes"])


def test_billing_end_is_reset_with_current_period_fallback():
    body = copy.deepcopy(BILLING)
    body["config"]["currentPeriod"]["end"] = "2026-11-16T00:00:00Z"
    parsed = grok.parse_grok(body)
    assert parsed["windows"][0]["resets_at"] == pytest.approx(1794750791.043)
    assert parsed["provider_data"]["period_end"] == parsed["windows"][0]["resets_at"]
    body["config"].pop("billingPeriodEnd")
    body["config"].pop("billingPeriodStart")
    fallback = grok.parse_grok(body)
    assert fallback["windows"][0]["resets_at"] == grok._epoch("2026-11-16T00:00:00Z")
    assert fallback["provider_data"]["period_start"] == grok._epoch("2026-11-08T13:53:11.043Z")


def test_prepaid_and_top_up_metadata_never_become_overage(tmp_path):
    body = copy.deepcopy(BILLING)
    body["config"]["prepaidBalance"]["val"] = 500
    reading = read(tmp_path, fetch=lambda u, h: body)
    assert reading["balances"] == [] and reading["capabilities"]["at_limit"] == "stop"
    assert reading["provider_data"]["prepaid_balance_usd"] == 500
    assert set(reading["provider_data"]) == DETAIL
    text = "\n".join(grok.render_grok(reading))
    assert text.count("whole points, rounded up") == 1 and "at 100% Grok refuses (overage off)" in text
    assert "$500" not in text and "top up" not in text.lower()


def test_at_one_hundred_percent_reading_stays_available_without_launch_controls(tmp_path):
    body = copy.deepcopy(BILLING)
    body["config"]["creditUsagePercent"] = 100
    reading = read(tmp_path, fetch=lambda u, h: body)
    assert reading["ok"] and reading["status"] == "ok"
    assert reading["windows"][0]["remaining"] == 0
    assert reading["balances"] == [] and reading["capabilities"]["at_limit"] == "stop"


def test_default_chooses_public_active_oauth_not_first_secret_row(tmp_path):
    get = getter([connection(), connection("cred_old")],
                 [oauth("cred_old", OTHER_ACCESS), oauth()])
    seen = []
    reading = read(tmp_path, credential_get=get, fetch=lambda u, h: seen.append((u, h)) or BILLING)
    assert reading["ok"] and set(reading) == OUTER
    assert reading["id"] == "grok:main" and reading["account"]["identity"] == "cred_active"
    assert reading["account"]["active"] is True
    assert seen[0][0] == grok.GROK_USAGE_URL
    assert seen[0][1]["Authorization"] == f"Bearer {ACCESS}"
    assert seen[0][1]["X-XAI-Token-Auth"] == "xai-grok-cli"
    assert seen[0][1]["Accept"] == "application/json"
    assert seen[0][1]["User-Agent"].startswith("NEXUS-Harness-Usage/")
    assert get.calls == ["/api/integration", "/api/credential"]


def test_explicit_credential_id_reads_inactive_subscription(tmp_path):
    get = getter([connection(), connection("cred_other")], [oauth(), oauth("cred_other", OTHER_ACCESS)])
    headers = []
    reading = read(tmp_path, credential_get=get, credential_id="cred_other",
                   fetch=lambda u, h: headers.append(h) or BILLING)
    assert reading["ok"] and reading["account"]["identity"] == "cred_other"
    assert reading["account"]["active"] is False and grok.INACTIVE_NOTE in reading["notes"]
    assert headers[0]["Authorization"] == f"Bearer {OTHER_ACCESS}"


@pytest.mark.parametrize("explicit", [False, True])
def test_metered_key_active_still_reads_subscription_and_marks_inactive(tmp_path, explicit):
    get = getter([connection("cred_api", "key"), connection()])
    reading = read(tmp_path, credential_get=get, **({"credential_id": "cred_active"} if explicit else {}))
    assert reading["ok"] and reading["account"]["active"] is False
    assert reading["account"]["identity"] == "cred_active"
    assert grok.INACTIVE_NOTE in reading["notes"]
    assert grok.INACTIVE_NOTE in "\n".join(grok.render_grok(reading))


def test_several_inactive_oauth_connections_need_an_id_not_first_match(tmp_path):
    get = getter([connection("cred_api", "key"), connection(), connection("cred_other")])
    reading = read(tmp_path, credential_get=get, fetch=lambda *a: pytest.fail("no selected subscription"))
    assert reading["status"] == "auth_needed" and not reading["windows"]
    assert "credential_id" in reading["error"]
    assert get.calls == ["/api/integration"]


@pytest.mark.parametrize("connections", [[], [connection("cred_api", "key")]])
def test_no_oauth_credential_is_auth_needed_without_billing_get(tmp_path, connections):
    reading = read(tmp_path, credential_get=getter(connections), fetch=lambda *a: pytest.fail("no OAuth"))
    assert reading["status"] == "auth_needed" and not reading["stale"] and not reading["windows"]


def test_named_api_key_is_not_used_as_subscription_oauth(tmp_path):
    reading = read(tmp_path, credential_id="cred_api", credential_get=getter([connection("cred_api", "key"), connection()]),
                   fetch=lambda *a: pytest.fail("the billing endpoint needs OAuth"))
    assert reading["status"] == "auth_needed" and reading["observed_at"] is None


def test_expired_token_is_auth_needed_without_refresh_or_billing_get(tmp_path):
    get = getter(credentials=[oauth(expires=NOW)])
    reading = read(tmp_path, credential_get=get, fetch=lambda *a: pytest.fail("expired access token"))
    assert reading["status"] == "auth_needed" and not reading["windows"]
    assert grok.REFRESH_NOTE in reading["error"]
    assert reading["provider_data"]["token_expires_at"] == NOW
    assert get.calls == ["/api/integration", "/api/credential"]


def test_still_valid_near_expiry_token_is_read_not_refused(tmp_path):
    reading = read(tmp_path, credential_get=getter(credentials=[oauth(expires=NOW + 1)]))
    assert reading["ok"] and reading["provider_data"]["token_expires_at"] == NOW + 1


def test_expired_token_retains_only_same_account_last_good(tmp_path):
    read(tmp_path)
    reading = read(tmp_path, now=NOW + 120, credential_get=getter(credentials=[oauth(expires=NOW + 60)]),
                   fetch=lambda *a: pytest.fail("expired token must not be sent"))
    assert reading["status"] == "stale" and reading["stale"] and not reading["ok"]
    assert reading["observed_at"] == NOW and reading["age_seconds"] == 120
    assert reading["windows"][0]["percent_used"] == 5
    assert grok.REFRESH_NOTE in reading["error"]


@pytest.mark.parametrize("last_good", [False, True])
def test_401_is_auth_needed_or_stale_with_native_refresh_note(tmp_path, last_good):
    if last_good:
        read(tmp_path)
    get = getter()

    def rejected(*_):
        raise oc_usage.UsageHTTPError(401)

    reading = read(tmp_path, fetch=rejected, credential_get=get, now=NOW + 120)
    assert reading["status"] == "auth_needed"
    assert reading["stale"] is last_good and not reading["ok"]
    assert "HTTP 401" in reading["error"] and grok.REFRESH_NOTE in reading["error"]
    assert get.calls == ["/api/integration", "/api/credential"]
    saved = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert saved["latest"]["status"] == reading["status"]


def test_fresh_cache_and_token_renewal_keep_true_meter_age(tmp_path):
    first = read(tmp_path)
    second = read(tmp_path, now=NOW + 30, credential_get=getter(credentials=[oauth(token=OTHER_ACCESS, expires=NOW + 20000)]),
                  fetch=lambda *a: pytest.fail("fresh cached meter"))
    assert second["ok"] and second["observed_at"] == first["observed_at"] == NOW
    assert second["age_seconds"] == 30 and second["provider_data"]["token_expires_at"] == NOW + 20000


def test_stale_after_network_failure_and_reset_masking(tmp_path):
    body = copy.deepcopy(BILLING)
    body["config"]["billingPeriodEnd"] = oc_usage.datetime.fromtimestamp(NOW + 10, oc_usage.timezone.utc).isoformat()
    read(tmp_path, fetch=lambda u, h: body)

    def failed(*_):
        raise RuntimeError(PRIVATE)

    reading = read(tmp_path, fetch=failed, now=NOW + 120)
    assert reading["status"] == "stale" and reading["observed_at"] == NOW and reading["age_seconds"] == 120
    window = reading["windows"][0]
    assert window["used"] is window["remaining"] is window["percent_used"] is None
    assert "STALE" in "\n".join(grok.render_grok(reading))
    assert PRIVATE not in json.dumps(reading)


def test_retry_after_is_persisted_and_force_never_bypasses_backoff(tmp_path):
    read(tmp_path)

    def limited(*_):
        raise oc_usage.UsageHTTPError(429, retry_after=45)

    limited_reading = read(tmp_path, fetch=limited, now=NOW + 120)
    assert limited_reading["status"] == "rate_limited" and limited_reading["stale"]
    assert limited_reading["retry_at"] == NOW + 165
    backed_off = read(tmp_path, now=NOW + 130, force=True, fetch=lambda *a: pytest.fail("provider backoff"))
    assert backed_off["status"] == "rate_limited" and backed_off["retry_at"] == NOW + 165
    assert backed_off["observed_at"] == NOW and backed_off["age_seconds"] == 130
    resumed = read(tmp_path, now=NOW + 165)
    assert resumed["ok"] and resumed["retry_at"] is None


def test_changed_active_subscription_never_borrows_old_account_cache(tmp_path):
    read(tmp_path)
    get = getter([connection("cred_other")], [oauth("cred_other", OTHER_ACCESS)])

    def failed(*_):
        raise oc_usage.UsageHTTPError(503)

    reading = read(tmp_path, credential_get=get, fetch=failed, now=NOW + 120)
    assert reading["status"] == "unavailable" and not reading["stale"] and reading["windows"] == []
    assert reading["account"]["identity"] == "cred_other"
    assert len(list(tmp_path.glob("*.json"))) == 2


def test_open_code_failure_and_unexpected_body_are_secret_free(tmp_path):
    def down(route, timeout):
        raise RuntimeError(ACCESS + REFRESH)

    reading = read(tmp_path, credential_get=down, fetch=lambda *a: pytest.fail("no server"))
    assert reading["status"] == "unavailable" and reading["error"] == "OpenCode integration read failed (RuntimeError)"
    malformed = read(tmp_path, fetch=lambda u, h: {"message": PRIVATE})
    assert malformed["status"] == "unavailable" and not malformed["windows"]
    assert PRIVATE not in json.dumps(malformed)


def test_credentials_and_extra_body_fields_never_reach_output_cache_or_logs(tmp_path, monkeypatch, capsys, caplog):
    reading = read(tmp_path)
    text = "\n".join(grok.render_grok(reading))
    assert "5% used" in text and "95% left" in text
    assert set(reading["provider_data"]) == DETAIL
    assert reading["provider_data"]["product_usage"] == [{"product": "Api", "usage_percent": 5.0}]
    import oc_subscriptions as subs
    monkeypatch.setattr(subs, "_read_selected", lambda *args, **kwargs: [reading])
    monkeypatch.setattr(oc_usage, "http_json", lambda *a, **kw: BILLING)
    assert oc_usage.main(["--provider", "grok", "--json"]) == 0
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    assert set(output) == {"provider", "account_requested", "grok", "subscriptions"}
    assert output["provider"] == "grok" and output["grok"]["ok"]
    assert captured.err == "" and caplog.text == ""
    files = list(tmp_path.iterdir())
    haystack = json.dumps(reading) + text + captured.out + captured.err + caplog.text + "".join(p.read_text() for p in files)
    for secret in (ACCESS, REFRESH, OTHER_ACCESS, API_KEY, PRIVATE):
        assert secret not in haystack
    assert stat.S_IMODE(next(tmp_path.glob("*.json")).stat().st_mode) == 0o600


def test_default_cli_adds_grok_without_changing_legacy_readings(monkeypatch, capsys):
    from claude_headless import accounts

    claude = {"ok": False, "error": "fixture Claude unavailable",
              "account": {"label": "default", "epoch": 0, "identity": None}}
    login = {"label": "default", "state": "signed_out", "message": "Fixture Claude is signed out"}
    chatgpt = {"ok": False, "error": "fixture ChatGPT unavailable", "notes": []}
    monkeypatch.setattr(accounts, "account_labels", lambda: ["default"])
    monkeypatch.setattr(accounts, "login_rows", lambda *, now: [{"label": "default", "login": login}])
    monkeypatch.setattr(oc_usage, "claude_usage", lambda **kw: claude)
    monkeypatch.setattr(oc_usage, "chatgpt_account_usage", lambda **kw: chatgpt)
    monkeypatch.setattr(oc_usage, "http_json", lambda *a, **kw: BILLING)
    assert oc_usage.main(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert ({"claude", "chatgpt", "claude_frame_line", "claude_accounts", "kimi", "zai", "grok", "subscriptions"}
            | set(api.active_providers())) == set(data)
    assert data["claude"] == {**claude, "login": login}
    assert data["chatgpt"] == chatgpt and data["claude_frame_line"] is None
    assert data["grok"]["ok"] and data["grok"]["capabilities"]["at_limit"] == "stop"
    assert oc_usage.main([]) == 0
    text = capsys.readouterr().out
    assert "🛸 Grok subscription" in text and "at 100% Grok refuses (overage off)" in text


def test_focused_cli_failure_exit_and_help(monkeypatch, capsys):
    monkeypatch.setattr(oc_client, "oc_get", getter([]))
    assert oc_usage.main(["--provider", "grok", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["grok"]["status"] == "auth_needed"
    with pytest.raises(SystemExit) as caught:
        oc_usage.main(["--help"])
    assert caught.value.code == 0 and "grok" in capsys.readouterr().out


def test_api_key_provider_without_custom_reader_still_uses_active_api_key(tmp_path, monkeypatch):
    calls = []

    def key(integration_id, credential_id, get):
        calls.append((integration_id, credential_id, get))
        return API_KEY, api._account(identity="cred_zai", active=True)

    monkeypatch.setattr(api, "active_api_key", key)
    assert "read" not in api.PROVIDERS["zai"]
    reading = api.read_provider("zai", credential_id="cred_zai", credential_get=getter(), now=NOW,
                                cache_dir=tmp_path, fetch=lambda u, h: {
                                    "code": 200, "success": True, "data": {"limits": [
                                        {"type": "CREDIT_LIMIT", "unit": 3, "number": 5,
                                         "usage": 100, "currentValue": 10, "remaining": 90}]}})
    assert reading["ok"] and reading["windows"][0]["percent_used"] == 10
    assert len(calls) == 1 and calls[0][:2] == ("zai-coding-plan", "cred_zai")


def test_wake_due_uses_typed_auth_needed_status_not_rejected_error_words():
    active = {"active": True}
    assert grok.wake_due({"account": active, "status": "auth_needed", "error": "completely reworded 401"}, now=NOW) == "Grok OAuth token rejected"
    assert grok.wake_due({"account": active, "status": "ok", "error": grok.REJECTED,
                          "provider_data": {"token_expires_at": NOW + grok.RENEW_MARGIN + 60}}, now=NOW) is None
    assert grok.wake_due({"account": active, "status": "ok",
                          "provider_data": {"token_expires_at": NOW + 60}}, now=NOW) == "Grok OAuth token expires within 5 minutes"
