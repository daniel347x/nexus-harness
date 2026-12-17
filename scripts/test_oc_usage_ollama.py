"""Offline stateless tests for Ollama Cloud's direct fail-closed usage meter."""
import copy
import json

import pytest

import oc_seat_posture as posture
import oc_usage_api as api
import oc_usage_ollama as ollama

NOW = 1_796_250_000.0
OLLAMA_KEY = "ollama-fixture-secret"

MONTHLY_BODY = {
    "included": {
        "allowance_usd": 200.0,
        "balance_usd": 140.0,
        "period": {"from": "2026-12-01T00:00:00Z", "until": "2027-01-01T00:00:00Z"},
    },
    "purchased": {"balance_usd": 25.0},
}

LEGACY_BODY = {
    "included": {
        "session": {"remaining_percent": 80.0, "resets_at": "2026-12-03T05:00:00Z"},
        "weekly": {"remaining_percent": 50.0, "resets_at": "2026-12-07T00:00:00Z"},
    }
}


def _cred_get(route):
    if route == "/api/integration":
        return [{"id": "ollama-cloud", "connections": [
            {"id": "cred_ol_1", "type": "credential", "label": "Ollama Max", "method": "key"},
        ]}]
    return [{"id": "cred_ol_1", "integrationID": "ollama-cloud", "active": True,
             "value": {"type": "key", "key": OLLAMA_KEY}}]


def test_parse_ollama_monthly_and_separate_purchased_balance():
    reading = ollama.ollama_usage(fetch=lambda u, h: MONTHLY_BODY, credential_get=_cred_get, now=NOW)
    assert reading["ok"] is True and reading["id"] == "ollama:cred_ol_1"
    assert reading["account"]["label"] is None
    assert len(reading["windows"]) == 1 and reading["windows"][0]["id"] == "monthly"
    assert reading["windows"][0]["remaining"] == 140.0 and reading["windows"][0]["limit"] == 200.0
    assert len(reading["balances"]) == 1 and reading["balances"][0]["id"] == "purchased"
    assert reading["provider_data"]["included"] == MONTHLY_BODY["included"]
    assert reading["provider_data"]["raw_included"] == MONTHLY_BODY["included"]
    standing = posture._evaluate_pool_reading("ollama", reading)
    assert standing["standing"] == "eligible"
    assert standing["min_remaining_fraction"] == pytest.approx(0.7)
    rendered = "\n".join(ollama.render_ollama(reading))
    assert "cred_ol_1" in rendered and "main" not in rendered and OLLAMA_KEY not in rendered


def test_parse_ollama_legacy_dual_windows():
    reading = ollama.ollama_usage(fetch=lambda u, h: LEGACY_BODY, credential_get=_cred_get, now=NOW)
    assert reading["ok"] is True
    assert [w["id"] for w in reading["windows"]] == ["5h", "weekly"]
    standing = posture._evaluate_pool_reading("ollama", reading)
    assert standing["standing"] == "eligible"
    assert standing["min_remaining_fraction"] == pytest.approx(0.5)


def test_parse_ollama_exhausted_monthly_is_ineligible_purchased_is_not_room():
    body = copy.deepcopy(MONTHLY_BODY)
    body["included"]["balance_usd"] = 0.0
    reading = ollama.ollama_usage(fetch=lambda u, h: body, credential_get=_cred_get, now=NOW)
    assert reading["ok"] is True
    standing = posture._evaluate_pool_reading("ollama", reading)
    assert standing["standing"] == "ineligible" and standing["flag"] == "pool_exhausted"


@pytest.mark.parametrize("bad_body", [
    {"included": {"allowance_usd": True, "balance_usd": 0.5}},
    {"included": {"allowance_usd": 200, "balance_usd": True}},
    {"included": {"allowance_usd": 0, "balance_usd": 0}},
    {"included": {"allowance_usd": -10, "balance_usd": 0}},
    {"included": {"allowance_usd": 100, "balance_usd": 150}},
    {"included": {"allowance_usd": 100}},
    {"included": {"balance_usd": 50}},
    {"included": {"session": {"remaining_percent": 80}}},
    {"included": {"weekly": {"remaining_percent": 80}}},
    {"included": {"session": None, "weekly": {"remaining_percent": 80}}},
    {"included": {"session": {"remaining_percent": True}, "weekly": {"remaining_percent": 80}}},
    {"included": {"session": {"remaining_percent": -1}, "weekly": {"remaining_percent": 80}}},
    {"included": {"session": {"remaining_percent": 101}, "weekly": {"remaining_percent": 80}}},
    {"included": {}},
])
def test_parse_ollama_rejects_booleans_nulls_partial_legacy_and_out_of_range(bad_body):
    with pytest.raises(api.ProviderError):
        ollama.parse_ollama(bad_body)
    fetch_calls = []

    def fetch(url, headers):
        fetch_calls.append(url)
        return bad_body

    reading = ollama.ollama_usage(fetch=fetch, credential_get=_cred_get, now=NOW)
    assert len(fetch_calls) == 1
    assert reading["ok"] is False and reading["status"] == "not_known"
    assert reading["error"] and "TypeError" not in reading["error"]
    assert posture._evaluate_pool_reading("ollama", reading)["standing"] == "not known"


def test_ollama_missing_credential_and_http_error_are_explicit_and_uncached():
    missing = ollama.ollama_usage(fetch=lambda *a: pytest.fail("no key"), credential_get=lambda route: [], now=NOW)
    assert missing["status"] == "auth_needed"
    assert "no credential saved" in "\n".join(ollama.render_ollama(missing))

    failed = ollama.ollama_usage(fetch=lambda *a: (_ for _ in ()).throw(api.UsageHTTPError(503)),
                                 credential_get=_cred_get, now=NOW)
    assert failed["ok"] is False and failed["status"] == "not_known" and "HTTP 503" in failed["error"]
    assert OLLAMA_KEY not in json.dumps(failed)
