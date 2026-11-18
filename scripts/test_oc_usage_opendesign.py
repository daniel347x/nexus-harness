"""Offline fixtures from the redacted control probe; no real credentials, network or model calls."""
import copy
import io
import json
import stat
import urllib.error
from pathlib import Path

import pytest

import oc_client
import oc_subscriptions as subs
import oc_usage
import oc_usage_api as api
import oc_usage_opendesign as design
import oc_usage_wake as wake

REAL_GET_JSON = design._get_json
NOW = oc_usage._epoch("2026-11-18T21:31:42Z")
KEY = "fixture-control-secret"
WORKSPACE = "fixture-private-workspace"
MEMBER = "fixture-private-member"
POLICY = "fixture-private-policy"
CURRENT = {"workspaceId": WORKSPACE, "planId": "max", "billingState": "active",
           "userId": "fixture-private-user", "workspaceName": "fixture-private-name"}
FUNDING = {
    "schemaVersion": 1, "workspaceId": WORKSPACE, "workspaceMemberId": MEMBER,
    "modelId": "deepseek-v4.1-flash", "generatedAt": "2026-11-18T21:31:41.885Z",
    "balanceUsd": "300.1000",
    "codingPlan": {
        "workspaceId": WORKSPACE, "generatedAt": "2026-11-18T21:31:41.853Z", "eligible": True, "tier": "max",
        "windows": [{"policyId": POLICY, "durationSeconds": 604800, "resetMode": "anchored_recurring",
                     "usedCredits": "361", "limitCredits": "750000", "remainingCredits": "749639",
                     "windowStart": "2026-11-18T04:00:02.000Z", "resetsAt": "2026-11-25T04:00:02.000Z"}],
    },
    "modelCovered": True, "funding": "coding_plan", "fundingCheck": "available",
    "fundingSnapshot": {"observedAt": "2026-11-18T21:31:41.853Z", "validUntil": "2026-11-18T21:32:41.853Z"},
}
SUMMARY = {
    "balanceUsd": "300.1000", "creditsPerUsd": 10000,
    "balances": {"subscriptionCredits": "3000000", "rechargeCredits": "1000", "totalAvailableCredits": "3001000"},
    "subscriptionCreditsUsd": "300.0000", "rechargeCreditsUsd": "0.1000", "totalAvailableCreditsUsd": "300.1000",
    "subscriptionStatus": "active", "subscriptionCurrentPeriodStart": "2026-11-18T04:00:02.000Z",
    "subscriptionCurrentPeriodEnd": "2026-12-18T04:00:02.000Z",
    "latestPaidSubscriptionInvoiceId": "fixture-private-invoice",
}


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    path = tmp_path / "amr-config.json"
    path.write_text(json.dumps({"profiles": {"prod": {
        "controlKey": KEY, "runtimeKey": "fixture-runtime-secret", "user": {"id": "fixture-private-user"},
    }}}))
    monkeypatch.setattr(design, "CONFIG_PATH", path)
    monkeypatch.setattr(api, "STATE_DIR", tmp_path / "cache")
    monkeypatch.setattr(wake, "WAKE_DIR", tmp_path / "wake")
    monkeypatch.setattr(wake, "_SPAWN", lambda *args, **kwargs: None)
    monkeypatch.setenv(subs.REGISTRY_ENV, str(tmp_path / "absent-subscriptions.json"))
    monkeypatch.setenv("OC_USAGE_DB", str(tmp_path / "absent-usage.sqlite"))
    monkeypatch.setattr(oc_client, "oc_get", lambda *args, **kwargs: pytest.fail("no OpenCode credential call"))
    monkeypatch.setattr(design, "_get_json", lambda *args: pytest.fail("no live billing GET"))
    return path


def payload():
    return {"funding": copy.deepcopy(FUNDING), "summary": copy.deepcopy(SUMMARY)}


def fetcher(calls=None, funding=None, summary=None):
    def fetch(url, headers):
        if calls is not None:
            calls.append((url, headers))
        if url == design.CURRENT_URL:
            return copy.deepcopy(CURRENT)
        if url == design.SUMMARY_URL:
            return copy.deepcopy(SUMMARY if summary is None else summary)
        assert url == (design.ORIGIN + "/api/v1/workspaces/" + WORKSPACE
                       + "/billing/funding-check?modelId=deepseek-v4.1-flash")
        return copy.deepcopy(FUNDING if funding is None else funding)
    return fetch


def test_actual_weekly_credits_and_provider_reset_not_a_guessed_month_or_dollar_limit():
    parsed = design.parse_opendesign(payload())
    assert len(parsed["windows"]) == 1
    window = parsed["windows"][0]
    assert window["id"] == window["kind"] == "weekly"
    assert window["seconds"] == 604800 and window["unit"] == "credits"
    assert (window["used"], window["limit"], window["remaining"]) == (361, 750000, 749639)
    assert window["percent_used"] == pytest.approx(361 / 750000 * 100)
    assert window["resets_at"] == oc_usage._epoch("2026-11-25T04:00:02Z")
    assert window["reset_semantics"] == "timestamp" and window["model"] == design.MODEL
    assert parsed["provider_data"]["reset_modes"] == [
        {"window": "weekly", "mode": "anchored_recurring",
         "window_start": oc_usage._epoch("2026-11-18T04:00:02Z")}]
    assert parsed["plan"] == "max"
    assert "monthly $600 ledger reading remains an estimate" in parsed["notes"][0]
    assert [(b["id"], b["remaining"]) for b in parsed["balances"]] == [("subscription", 300), ("recharge", 0.1)]
    assert all(b.get("total") is None and b.get("resets_at") is None for b in parsed["balances"])
    encoded = json.dumps(parsed)
    assert all(private not in encoded for private in (WORKSPACE, MEMBER, POLICY, "fixture-private-invoice"))


def test_only_returned_additional_windows_are_reported_and_null_first_use_reset_stays_unknown():
    body = payload()
    extra = copy.deepcopy(body["funding"]["codingPlan"]["windows"][0])
    extra.update(durationSeconds=18000, policyId="fixture-second-policy",
                 resetMode="activity_triggered", windowStart=None, resetsAt=None)
    body["funding"]["codingPlan"]["windows"].append(extra)
    parsed = design.parse_opendesign(body)
    assert [w["id"] for w in parsed["windows"]] == ["weekly", "5h"]
    assert parsed["windows"][1]["resets_at"] is None
    assert parsed["windows"][1]["reset_semantics"] == "rolling_after_consumption"


@pytest.mark.parametrize("field,value", [
    ("usedCredits", None), ("usedCredits", True), ("usedCredits", "NaN"),
    ("remainingCredits", "-1"), ("remainingCredits", "750001"), ("limitCredits", "0"),
    ("durationSeconds", True), ("durationSeconds", -1), ("resetMode", "guessed"),
    ("resetsAt", "bad date"), ("resetsAt", "2026-11-25T04:00:02"), ("policyId", ""),
])
def test_invalid_window_is_not_fabricated_as_zero(field, value):
    body = payload()
    body["funding"]["codingPlan"]["windows"][0][field] = value
    with pytest.raises(api.ProviderError):
        design.parse_opendesign(body)


@pytest.mark.parametrize("body", [None, [], {}, {"funding": {}},
                                {"funding": {**FUNDING, "codingPlan": {**FUNDING["codingPlan"], "windows": []}}},
                                {"funding": {**FUNDING, "modelId": "other-model"}}])
def test_invalid_or_empty_meter_has_a_fixed_error(body):
    with pytest.raises(api.ProviderError):
        design.parse_opendesign(body)


def test_saved_control_login_headers_and_private_projection_through_shared_cache(tmp_path, capsys):
    calls = []
    reading = design.opendesign_usage(fetch=fetcher(calls), now=NOW, force=True)
    assert reading["ok"] and reading["provider"] == "opendesign" and reading["id"] == "opendesign:main"
    assert [url for url, _ in calls] == [
        design.CURRENT_URL, design.ORIGIN + "/api/v1/workspaces/" + WORKSPACE
        + "/billing/funding-check?modelId=deepseek-v4.1-flash", design.SUMMARY_URL]
    assert all(headers == {"Authorization": "Bearer " + KEY, "Accept": "application/json",
                           "User-Agent": design.USER_AGENT} for _, headers in calls)
    assert reading["capabilities"]["model_families"] == ["opendesign/"]
    assert reading["capabilities"]["renew"] == "background"
    assert reading["capabilities"]["concurrency_limit"] == 50
    text = "\n".join(design.render_opendesign(reading))
    assert "361 / 750,000 credits used" in text and "749,639 credits left" in text
    assert "$300.00 left" in text and "$0.10 left" in text
    files = list((tmp_path / "cache").glob("*.json"))
    assert len(files) == 1 and stat.S_IMODE(files[0].stat().st_mode) == 0o600
    output = json.dumps(reading) + text + files[0].read_text() + capsys.readouterr().out
    assert all(private not in output for private in (
        KEY, "fixture-runtime-secret", WORKSPACE, MEMBER, POLICY, "fixture-private-user",
        "fixture-private-name", "fixture-private-invoice"))


def test_fresh_cache_skips_network_and_rotated_key_does_not_reuse_old_quota(offline):
    first = design.opendesign_usage(fetch=fetcher(), now=NOW, force=True)
    def failed(*args):
        raise oc_usage.UsageHTTPError(503)
    cached = design.opendesign_usage(fetch=failed, now=NOW + 30, force=True)
    # Force really reads; an unavailable forced result does not make the old sample current.
    assert cached["stale"] and cached["observed_at"] == first["observed_at"]
    fresh = design.opendesign_usage(now=NOW + 31)
    assert fresh["ok"] and fresh["age_seconds"] == 31
    offline.write_text(json.dumps({"profiles": {"prod": {"controlKey": "different-fixture-key"}}}))
    changed = design.opendesign_usage(fetch=failed, now=NOW + 32, force=True)
    assert not changed["ok"] and not changed["windows"] and changed["observed_at"] is None


@pytest.mark.parametrize("state", ["missing file", "pending login", "invalid JSON"])
def test_no_control_key_means_no_get_and_full_sign_in_path(offline, state):
    if state == "missing file":
        offline.unlink()
    elif state == "pending login":
        offline.write_text(json.dumps({"profiles": {"prod": {"pendingLogin": {"code": "private-code"}}}}))
    else:
        offline.write_text("invalid JSON")
    reading = design.opendesign_usage(now=NOW, force=True)
    assert not reading["ok"] and reading["status"] == "auth_needed"
    assert design.SIGN_IN in reading["error"]
    assert ".local/node-v22.23.2-linux-x64/bin/vela" in reading["error"]
    assert "private-code" not in json.dumps(reading)


@pytest.mark.parametrize("status", [401, 403])
def test_revoked_control_key_retains_only_historical_reading_and_never_starts_login(status):
    first = design.opendesign_usage(fetch=fetcher(), now=NOW, force=True)
    def reject(*args):
        raise oc_usage.UsageHTTPError(status)
    failed = design.opendesign_usage(fetch=reject, now=NOW + 120)
    assert failed["status"] == "auth_needed" and failed["stale"] and failed["observed_at"] == NOW
    assert failed["windows"] == first["windows"] and design.SIGN_IN in failed["error"]
    assert "wake" not in failed and design.wake_due(failed, NOW + 120) is None
    assert "STALE" in "\n".join(design.render_opendesign(failed))
    account = subs.Account("opendesign", "main", "opendesign:main", True, "Max",
                           ({"kind": "vela"},), {}, "file")
    normalized = subs.conform(failed, account)
    assert design.LOGIN_COMMAND in normalized["error"]  # The fixed command survives the common text redactor.


def test_http_transport_is_one_get_no_redirects_and_no_error_body(monkeypatch):
    seen = []
    class Opener:
        def open(self, request, timeout):
            seen.append((request, timeout))
            raise urllib.error.HTTPError(request.full_url, 401, "secret reason", {},
                                         io.BytesIO(b"private response and fixture-control-secret"))
    def opener(handler):
        assert isinstance(handler, design._NoRedirect)
        assert handler.redirect_request(None, None, 302, "", {}, "https://elsewhere.invalid") is None
        return Opener()
    monkeypatch.setattr(design.urllib.request, "build_opener", opener)
    with pytest.raises(api.AuthNeededError) as caught:
        REAL_GET_JSON(design.CURRENT_URL, {"Authorization": "Bearer " + KEY})
    assert "HTTP 401" in str(caught.value) and KEY not in str(caught.value)
    assert "private response" not in str(caught.value) and "secret reason" not in str(caught.value)
    assert seen[0][0].get_method() == "GET" and seen[0][1] == 8


def test_summary_failure_does_not_discard_real_windows_or_invent_wallet_breakdown():
    def fetch(url, headers):
        if url == design.SUMMARY_URL:
            raise RuntimeError("private body " + KEY)
        return fetcher()(url, headers)
    reading = design.opendesign_usage(fetch=fetch, now=NOW, force=True)
    assert reading["ok"] and reading["windows"][0]["id"] == "weekly"
    assert [(b["id"], b["remaining"]) for b in reading["balances"]] == [("wallet", 300.1)]
    assert KEY not in json.dumps(reading) and "private body" not in json.dumps(reading)


def test_workspace_mismatch_never_becomes_a_current_quota():
    funding = copy.deepcopy(FUNDING)
    funding["codingPlan"]["workspaceId"] = "wrong-private-workspace"
    reading = design.opendesign_usage(fetch=fetcher(funding=funding), now=NOW, force=True)
    assert not reading["ok"] and not reading["windows"]
    assert "wrong-private-workspace" not in json.dumps(reading)


def test_unknown_account_never_returns_another_profiles_quota():
    reading = design.opendesign_usage(account="unknown", now=NOW, force=True)
    assert not reading["ok"] and not reading["windows"]
    assert "not configured" in reading["error"]


def test_stale_transient_read_uses_generic_wake_and_429_uses_shared_backoff(monkeypatch):
    design.opendesign_usage(fetch=fetcher(), now=NOW, force=True)
    def failed(*args):
        raise oc_usage.UsageHTTPError(503)
    stale = design.opendesign_usage(fetch=failed, now=NOW + 120)
    assert stale["stale"] and stale["wake"]["status"] == "started"
    monkeypatch.setattr(design, "_get_json", fetcher())
    assert design.wake_run({})["ok"]
    def limited(*args):
        raise oc_usage.UsageHTTPError(429, retry_after=20)
    reading = design.opendesign_usage(fetch=limited, now=NOW + 240, force=True)
    assert reading["status"] == "rate_limited" and reading["retry_at"] == NOW + 260
    assert design.wake_due(reading, NOW + 240) is None


def test_registry_reference_and_normalized_snapshot_remain_schema_version_one(tmp_path, monkeypatch):
    path = tmp_path / "subscriptions.json"
    path.write_text(json.dumps({"schemaVersion": 1, "accounts": [
        {"provider": "opendesign", "label": "main", "plan": "Max", "credentials": [{"kind": "vela"}]},
    ]}))
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])
    monkeypatch.setattr(design, "_get_json", fetcher())
    raw = subs.read_usage("opendesign:main")
    assert raw["schemaVersion"] == 1 and raw["windows"][0]["id"] == "weekly"
    assert raw["account"]["active"] is None and raw["account"]["plan"] == "Max"
    assert raw["capabilities"]["at_limit"] == "extra_usage"
    assert set(raw) - {"peak"} == {
        "schemaVersion", "id", "provider", "account", "ok", "status", "source",
        "observed_at", "age_seconds", "stale", "error", "retry_at", "windows", "balances",
        "banked_resets", "models", "capabilities", "provider_data", "notes"}
    schema = json.loads((Path(__file__).parent.parent / "config/subscriptions.schema.json").read_text())
    import jsonschema
    jsonschema.validate(json.loads(path.read_text()), schema)


def test_missing_control_login_does_not_fail_other_usage_blocks(tmp_path, monkeypatch, capsys, offline):
    offline.unlink()
    path = tmp_path / "subscriptions.json"
    path.write_text(json.dumps({"schemaVersion": 1, "accounts": [
        {"provider": "opendesign", "label": "main", "credentials": [{"kind": "vela"}]},
        {"provider": "kimi", "label": "main",
         "credentials": [{"kind": "opencode", "integration": "kimi-code-plan-global", "id": "cred_fixture"}]},
    ]}))
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])
    from claude_headless import accounts as native
    import chatgpt_accounts
    monkeypatch.setattr(native, "account_labels", lambda: [])
    monkeypatch.setattr(chatgpt_accounts, "load_registry", lambda: {})
    monkeypatch.setattr(api, "read_all", lambda: {})
    monkeypatch.setattr(oc_usage, "claude_usage", lambda **kwargs: {"ok": False, "error": "offline"})
    monkeypatch.setattr(oc_usage, "claude_account_census", lambda *a, **k: [])
    monkeypatch.setattr(oc_usage, "chatgpt_account_usage", lambda **kwargs: {"ok": False, "error": "offline"})
    monkeypatch.setattr(oc_usage, "claude_frame_line", lambda: None)
    kimi = api._success(api.PROVIDERS["kimi"], api._account(), {"windows": [], "balances": []}, NOW)
    monkeypatch.setattr(oc_usage.oc_usage_kimi, "kimi_usage", lambda **kwargs: kimi)
    assert oc_usage.main([]) == 0
    text = capsys.readouterr().out
    assert "🎨 Open Design" in text and design.SIGN_IN in text
    assert "🌙 Kimi Code subscription" in text
