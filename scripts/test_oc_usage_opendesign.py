"""Offline stateless tests for Open Design's direct fail-closed usage meter."""
import copy
import json

import pytest

import oc_seat_posture as posture
import oc_usage_api as api
import oc_usage_opendesign as od

NOW = 1_796_250_000.0
CONTROL_KEY = "vela-control-fixture-secret"

FUNDING_BODY = {
    "schemaVersion": 1,
    "modelId": od.MODEL,
    "workspaceId": "ws_123",
    "workspaceMemberId": "mem_456",
    "generatedAt": "2026-12-03T00:00:00Z",
    "funding": "coding_plan",
    "fundingCheck": "available",
    "modelCovered": True,
    "balanceUsd": "12.50",
    "codingPlan": {
        "workspaceId": "ws_123",
        "generatedAt": "2026-12-03T00:00:00Z",
        "eligible": True,
        "tier": "max",
        "windows": [
            {
                "policyId": "pol_5h",
                "durationSeconds": 18000,
                "resetMode": "activity_triggered",
                "usedCredits": "200",
                "remainingCredits": "800",
                "limitCredits": "1000",
                "windowStart": "2026-12-02T22:00:00Z",
                "resetsAt": "2026-12-03T03:00:00Z",
            },
            {
                "policyId": "pol_wk",
                "durationSeconds": 604800,
                "resetMode": "anchored_recurring",
                "usedCredits": "1000",
                "remainingCredits": "4000",
                "limitCredits": "5000",
                "windowStart": "2026-12-01T00:00:00Z",
                "resetsAt": "2026-12-08T00:00:00Z",
            },
        ],
    },
}

SUMMARY_BODY = {
    "subscriptionCreditsUsd": "10.00",
    "rechargeCreditsUsd": "2.50",
    "subscriptionCurrentPeriodStart": "2026-12-01T00:00:00Z",
    "subscriptionCurrentPeriodEnd": "2027-01-01T00:00:00Z",
}


def _write_config(tmp_path, key=CONTROL_KEY):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"profiles": {"prod": {"controlKey": key}}}), encoding="utf-8")
    return cfg


def _make_fetch(funding=FUNDING_BODY, summary=SUMMARY_BODY, seen=None):
    def fetch(url, headers):
        if seen is not None:
            seen.append((url, headers["Authorization"]))
        if url == od.CURRENT_URL:
            return {"workspaceId": "ws_123"}
        if "/billing/funding-check" in url:
            return funding() if callable(funding) else funding
        if url == od.SUMMARY_URL:
            return summary() if callable(summary) else summary
        raise AssertionError(f"unexpected url: {url}")
    return fetch


def test_opendesign_control_read_is_direct_marks_unbound_to_opencode_key_and_fails_closed_in_posture(tmp_path):
    cfg = _write_config(tmp_path)
    seen = []
    reading = od.opendesign_usage(fetch=_make_fetch(seen=seen), now=NOW, config_path=cfg)
    assert reading["ok"] is True and reading["status"] == "ok"
    assert reading["id"] == "opendesign:local Vela prod profile"
    assert reading["account"]["label"] is None
    assert reading["provider_data"]["bound_to_opencode_key"] is False
    assert len(reading["windows"]) == 2
    assert len(reading["balances"]) == 2
    assert seen[0] == (od.CURRENT_URL, f"Bearer {CONTROL_KEY}")
    standing = posture._evaluate_pool_reading("opendesign", reading)
    assert standing["standing"] == "not known"
    assert "bound to OpenCode's key" in standing["reason"]
    rendered = "\n".join(od.render_opendesign(reading))
    assert CONTROL_KEY not in rendered and "main" not in rendered


def test_opendesign_summary_failure_reports_wallet_not_known_explicitly(tmp_path):
    cfg = _write_config(tmp_path)

    def fail_summary():
        raise api.UsageHTTPError(503)

    reading = od.opendesign_usage(fetch=_make_fetch(summary=fail_summary), now=NOW, config_path=cfg)
    assert reading["ok"] is True
    assert "wallet: not known (HTTP 503)" in reading["provider_data"]["wallet_error"]
    assert any("wallet: not known (HTTP 503)" in note for note in reading["notes"])


@pytest.mark.parametrize("mutator", [
    lambda f: f.update(schemaVersion=2),
    lambda f: f.update(fundingCheck="unknown"),
    lambda f: f.update(modelCovered=None),
    lambda f: f["codingPlan"].update(eligible="yes"),
    lambda f: f.update(funding="other"),
    lambda f: f["codingPlan"].update(windows=[]),
    lambda f: f["codingPlan"]["windows"][0].update(limitCredits="0"),
    lambda f: f["codingPlan"]["windows"][0].update(remainingCredits="1001"),
    lambda f: f["codingPlan"]["windows"][0].update(limitCredits=True),
])
def test_parse_opendesign_fail_closed_on_invalid_fields(mutator):
    funding = copy.deepcopy(FUNDING_BODY)
    mutator(funding)
    with pytest.raises(api.ProviderError):
        od.parse_opendesign({"funding": funding, "summary": SUMMARY_BODY})


def test_parse_opendesign_bound_true_admits_eligible_and_rejects_wallet_funding_in_posture():
    parsed = od.parse_opendesign({"funding": FUNDING_BODY, "summary": SUMMARY_BODY}, bound_to_opencode_key=True)
    reading = {"ok": True, "status": "ok", "stale": False,
               "windows": parsed["windows"], "provider_data": parsed["provider_data"]}
    standing = posture._evaluate_pool_reading("opendesign", reading)
    assert standing["standing"] == "eligible" and standing["min_remaining_fraction"] == pytest.approx(0.8)

    wallet_funding = copy.deepcopy(FUNDING_BODY)
    wallet_funding["funding"] = "wallet"
    parsed_wallet = od.parse_opendesign({"funding": wallet_funding}, bound_to_opencode_key=True)
    reading_w = {"ok": True, "status": "ok", "stale": False,
                 "windows": parsed_wallet["windows"], "provider_data": parsed_wallet["provider_data"]}
    standing_w = posture._evaluate_pool_reading("opendesign", reading_w)
    assert standing_w["standing"] == "ineligible" and standing_w["flag"] == "funding=wallet"


def test_control_key_narrowed_errors_and_missing_file(tmp_path):
    missing = od.opendesign_usage(fetch=lambda *a: pytest.fail("no key"), now=NOW, config_path=tmp_path / "absent.json")
    assert missing["status"] == "auth_needed" and "missing" in missing["error"]

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{bad json", encoding="utf-8")
    unreadable = od.opendesign_usage(fetch=lambda *a: pytest.fail("no key"), now=NOW, config_path=bad_json)
    assert unreadable["status"] == "auth_needed" and "JSONDecodeError" in unreadable["error"]


def test_opendesign_get_json_passes_no_hardcoded_local_timeout(monkeypatch):
    seen_calls: list[tuple[tuple, dict]] = []

    class _Resp:
        def read(self) -> bytes:
            return json.dumps({"workspaceId": "ws_123"}).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class _Opener:
        def open(self, request, *args, **kwargs):
            seen_calls.append(((request.full_url, *args), dict(kwargs)))
            return _Resp()

    monkeypatch.setattr(od.urllib.request, "build_opener", lambda *a: _Opener())
    body = od._get_json(od.CURRENT_URL, {"Authorization": "Bearer test"})
    assert body == {"workspaceId": "ws_123"}
    assert len(seen_calls) == 1
    assert seen_calls[0][0] == (od.CURRENT_URL,)
    assert "timeout" not in seen_calls[0][1]


def test_opendesign_is_in_active_providers_for_default_usage():
    assert "opendesign" in api.active_providers()


def test_parse_opendesign_ineligible_live_shape_fails_closed_with_honest_reason(tmp_path):
    live_ineligible = {
        "schemaVersion": 1,
        "workspaceId": "ws_123",
        "workspaceMemberId": "mem_456",
        "modelId": od.MODEL,
        "generatedAt": "2026-12-18T04:23:00.655Z",
        "balanceUsd": "0.0000",
        "codingPlan": {
            "workspaceId": "ws_123",
            "generatedAt": "2026-12-18T04:23:00.655Z",
            "eligible": False,
            "tier": None,
            "windows": [],
        },
        "modelCovered": None,
        "funding": "gateway",
        "fundingCheck": "insufficient",
        "billingReason": "first_recharge_required",
    }
    with pytest.raises(api.ProviderError) as caught:
        od.parse_opendesign({"funding": live_ineligible, "summary": SUMMARY_BODY})
    msg = str(caught.value)
    assert "eligible=false" in msg
    assert "funding=gateway" in msg
    assert "fundingCheck=insufficient" in msg
    assert "billingReason=first_recharge_required" in msg
    assert "invalid Coding Plan response" not in msg

    # Arbitrary/secret-looking billingReason text is never echoed verbatim.
    unsafe_reason = {**live_ineligible, "billingReason": "secret Bearer tok_123"}
    with pytest.raises(api.ProviderError) as caught_unsafe:
        od.parse_opendesign({"funding": unsafe_reason})
    assert "tok_123" not in str(caught_unsafe.value)
    assert "eligible=false" in str(caught_unsafe.value)

    cfg = _write_config(tmp_path)
    reading = od.opendesign_usage(fetch=_make_fetch(funding=live_ineligible), now=NOW, config_path=cfg)
    assert reading["ok"] is False and reading["status"] == "not_known" and reading["windows"] == []
    assert "eligible=false" in reading["error"] and "billingReason=first_recharge_required" in reading["error"]

