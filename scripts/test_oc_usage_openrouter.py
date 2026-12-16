"""Offline stateless tests for OpenRouter's direct usage meter and A5 preflight helpers."""
import json

import pytest

import oc_usage
import oc_usage_api as api
import oc_usage_openrouter as orouter

NOW = 1_796_250_000.0
OR_KEY = "sk-or-v1-fixture-secret"

KEY_BODY = {
    "data": {
        "name": "harness-key",
        "label": "sk-or-v1-redacted",
        "usage": 12.5,
        "usage_daily": 1.25,
        "usage_weekly": 5.0,
        "usage_monthly": 12.5,
        "byok_usage": 0.0,
        "limit": 100.0,
        "limit_remaining": 87.5,
        "limit_reset": "monthly",
        "is_free_tier": False,
    }
}
CREDITS_BODY = {"data": {"total_credits": 200.0, "total_usage": 160.0}}


def _cred_get(route, timeout):
    if route == "/api/integration":
        return [{"id": "openrouter", "connections": [
            {"id": "cred_or_1", "type": "credential", "label": "OpenRouter", "method": "key"},
        ]}]
    return [{"id": "cred_or_1", "integrationID": "openrouter", "active": True,
             "value": {"type": "key", "key": OR_KEY}}]


def _make_fetch(key_body=KEY_BODY, credits_body=CREDITS_BODY):
    def fetch(url, headers):
        if url == orouter.KEY_URL:
            return key_body() if callable(key_body) else key_body
        if url == orouter.CREDITS_URL:
            return credits_body() if callable(credits_body) else credits_body
        raise AssertionError(f"unexpected url: {url}")
    return fetch


def test_openrouter_direct_read_balances_warning_and_no_main_label():
    reading = orouter.openrouter_usage(fetch=_make_fetch(), credential_get=_cred_get, now=NOW)
    assert reading["ok"] is True and reading["id"] == "openrouter:cred_or_1"
    assert reading["account"]["label"] is None
    prepaid = next(b for b in reading["balances"] if b["kind"] == "prepaid")
    assert prepaid["remaining"] == pytest.approx(40.0)
    assert prepaid["warn_below"] == 50.0 and prepaid["low"] is True
    rendered = "\n".join(orouter.render_openrouter(reading))
    assert "cred_or_1" in rendered and "main" not in rendered and OR_KEY not in rendered

    reading_quiet = orouter.openrouter_usage(fetch=_make_fetch(), credential_get=_cred_get,
                                             now=NOW, warn_below_usd=20.0)
    prepaid_q = next(b for b in reading_quiet["balances"] if b["kind"] == "prepaid")
    assert prepaid_q["warn_below"] == 20.0 and prepaid_q["low"] is False


def test_read_endpoints_a5_contract_preserves_key_and_names_credits_error():
    headers = orouter._headers(OR_KEY)
    assert headers["Authorization"] == f"Bearer {OR_KEY}"

    bundle_ok = orouter._read_endpoints(_make_fetch(), headers)
    assert bundle_ok == {"key": KEY_BODY, "credits": CREDITS_BODY, "credits_error": None}

    def fail_403():
        raise oc_usage.UsageHTTPError(403)

    bundle_403 = orouter._read_endpoints(_make_fetch(credits_body=fail_403), headers)
    assert bundle_403["key"] == KEY_BODY and bundle_403["credits"] is None
    assert bundle_403["credits_error"] == {"status": 403, "detail": "HTTP 403"}

    reading = orouter.openrouter_usage(fetch=_make_fetch(credits_body=fail_403), credential_get=_cred_get, now=NOW)
    assert reading["ok"] is True
    assert reading["provider_data"]["credits_endpoint"] == "forbidden"
    assert any("HTTP 403" in note for note in reading["notes"])

    def fail_key():
        raise oc_usage.UsageHTTPError(500)

    with pytest.raises(oc_usage.UsageHTTPError):
        orouter._read_endpoints(_make_fetch(key_body=fail_key), headers)

    failed_reading = orouter.openrouter_usage(fetch=_make_fetch(key_body=fail_key), credential_get=_cred_get, now=NOW)
    assert failed_reading["ok"] is False and failed_reading["status"] == "not_known"
    assert "HTTP 500" in failed_reading["error"]
    assert OR_KEY not in json.dumps(failed_reading)
