"""Offline stateless tests for Command Code's direct fail-closed usage meter."""
import copy
import json

import pytest

import oc_seat_posture as posture
import oc_usage
import oc_usage_api as api
import oc_usage_cmdcode as cmdcode

NOW = 1_796_250_000.0
CMDCODE_KEY = "cc-fixture-secret"

BILLING_BODY = {
    "credits": {"monthlyCredits": 750, "purchasedCredits": 100, "freeCredits": 0},
    "windowLimits": {
        "fiveHour": {"used": 20, "cap": 100, "exceeded": False, "resetAt": 1_796_260_000_000},
        "weekly": {"used": 200, "cap": 500, "exceeded": False, "resetAt": 1_796_800_000_000},
    },
}
SUMMARY_BODY = {"totalMonthlyCredits": 250, "periodStart": "2026-12-01T00:00:00Z"}
SUBSCRIPTION_BODY = {"data": {"currentPeriodEnd": "2027-01-01T00:00:00Z"}}


def _cred_get(route, timeout):
    if route == "/api/integration":
        return [{"id": "commandcode", "connections": [
            {"id": "cred_cc_1", "type": "credential", "label": "Command Code", "method": "key"},
        ]}]
    return [{"id": "cred_cc_1", "integrationID": "commandcode", "active": True,
             "value": {"type": "key", "key": CMDCODE_KEY}}]


def _make_fetch(billing=BILLING_BODY, summary=SUMMARY_BODY, subscription=SUBSCRIPTION_BODY, seen=None):
    def fetch(url, headers):
        if seen is not None:
            seen.append(url)
        if url == cmdcode.CREDITS_URL:
            return billing() if callable(billing) else billing
        if url == cmdcode.SUMMARY_URL:
            return summary() if callable(summary) else summary
        if url == cmdcode.SUBSCRIPTIONS_URL:
            return subscription() if callable(subscription) else subscription
        raise AssertionError(f"unexpected url: {url}")
    return fetch


def test_cmdcode_queries_all_three_endpoints_directly_every_read_and_posture_evaluates():
    seen = []
    first = cmdcode.cmdcode_usage(fetch=_make_fetch(seen=seen), credential_get=_cred_get, now=NOW)
    second = cmdcode.cmdcode_usage(fetch=_make_fetch(seen=seen), credential_get=_cred_get, now=NOW + 5)
    assert seen == [cmdcode.CREDITS_URL, cmdcode.SUMMARY_URL, cmdcode.SUBSCRIPTIONS_URL] * 2
    assert first["ok"] is True and second["ok"] is True
    assert first["id"] == "commandcode:cred_cc_1"
    assert [w["id"] for w in first["windows"]] == ["5h", "weekly", "monthly"]
    standing = posture._evaluate_pool_reading("cmdcode", first)
    assert standing["standing"] == "eligible"
    assert standing["min_remaining_fraction"] == pytest.approx(0.6)
    rendered = "\n".join(cmdcode.render_cmdcode(first))
    assert "cred_cc_1" in rendered and "main" not in rendered and CMDCODE_KEY not in rendered


def test_cmdcode_summary_failure_fails_closed_not_known():
    def fail_summary():
        raise oc_usage.UsageHTTPError(503)

    reading = cmdcode.cmdcode_usage(fetch=_make_fetch(summary=fail_summary), credential_get=_cred_get, now=NOW)
    assert reading["ok"] is False and reading["status"] == "not_known"
    assert "HTTP 503" in reading["error"]
    assert posture._evaluate_pool_reading("cmdcode", reading)["standing"] == "not known"


def test_cmdcode_subscription_failure_is_named_explicitly_not_swallowed():
    def fail_sub():
        raise oc_usage.UsageHTTPError(502)

    reading = cmdcode.cmdcode_usage(fetch=_make_fetch(subscription=fail_sub), credential_get=_cred_get, now=NOW)
    assert reading["ok"] is True
    assert "not known (HTTP 502)" in reading["provider_data"]["subscription_error"]
    assert any("HTTP 502" in note for note in reading["notes"])


@pytest.mark.parametrize("mutator", [
    lambda b, s: b["windowLimits"].pop("fiveHour"),
    lambda b, s: b["windowLimits"].pop("weekly"),
    lambda b, s: b["windowLimits"]["fiveHour"].update(cap=0),
    lambda b, s: b["windowLimits"]["fiveHour"].update(used=True),
    lambda b, s: b["windowLimits"]["weekly"].update(exceeded="no"),
    lambda b, s: b["credits"].pop("monthlyCredits"),
    lambda b, s: s.pop("totalMonthlyCredits"),
    lambda b, s: (b["credits"].update(monthlyCredits=0), s.update(totalMonthlyCredits=0)),
])
def test_parse_cmdcode_fail_closed_on_missing_or_invalid_fields(mutator):
    billing = copy.deepcopy(BILLING_BODY)
    summary = copy.deepcopy(SUMMARY_BODY)
    mutator(billing, summary)
    with pytest.raises(api.ProviderError):
        cmdcode.parse_cmdcode({"billing": billing, "summary": summary, "period_end": 1_800_000_000.0})


def test_cmdcode_exceeded_or_zero_monthly_credits_is_ineligible():
    billing = copy.deepcopy(BILLING_BODY)
    billing["windowLimits"]["fiveHour"]["exceeded"] = True
    reading = cmdcode.cmdcode_usage(fetch=_make_fetch(billing=billing), credential_get=_cred_get, now=NOW)
    assert reading["ok"] is True
    standing = posture._evaluate_pool_reading("cmdcode", reading)
    assert standing["standing"] == "ineligible" and standing["flag"] == "exceeded"

    billing2 = copy.deepcopy(BILLING_BODY)
    billing2["credits"]["monthlyCredits"] = 0
    reading2 = cmdcode.cmdcode_usage(fetch=_make_fetch(billing=billing2), credential_get=_cred_get, now=NOW)
    assert reading2["ok"] is True
    standing2 = posture._evaluate_pool_reading("cmdcode", reading2)
    assert standing2["standing"] == "ineligible" and standing2["flag"] == "pool_exhausted"


def test_cmdcode_403_maps_to_auth_needed_and_never_leaks_key():
    reading = cmdcode.cmdcode_usage(
        fetch=lambda *a: (_ for _ in ()).throw(oc_usage.UsageHTTPError(403)),
        credential_get=_cred_get, now=NOW,
    )
    assert reading["ok"] is False and reading["status"] == "auth_needed"
    assert reading["provider_data"]["error_status"] == 403
    assert "Cloudflare 1010" in "\n".join(cmdcode.render_cmdcode(reading))
    assert CMDCODE_KEY not in json.dumps(reading)
