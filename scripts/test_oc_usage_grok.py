"""Offline stateless tests for Grok's direct usage meter and R19 explicit refresh."""
import json
from pathlib import Path

import pytest

import oc_usage_api as api
import oc_usage_grok as grok

NOW = 1_796_250_000.0
ACCESS_TOKEN = "xai-oauth-fixture-secret"

GROK_BODY = {
    "config": {
        "creditUsagePercent": 34.2,
        "billingPeriodStart": "2026-12-01T00:00:00Z",
        "billingPeriodEnd": "2026-12-08T00:00:00Z",
        "isUnifiedBillingUser": True,
        "topUpMethod": "none",
        "prepaidBalance": {"val": "0"},
        "productUsage": [{"product": "cli", "usagePercent": 34.2}],
    }
}


def _cred_get(expires_ms=int((NOW + 3600) * 1000), active_oauth=True):
    def get(route, timeout):
        assert timeout == api.API_TIMEOUT
        if route == "/api/integration":
            conns = [{"id": "cred_xai_oauth", "type": "credential", "label": "Grok Sub", "method": "oauth"}]
            if not active_oauth:
                conns.insert(0, {"id": "cred_xai_api", "type": "credential", "label": "API", "method": "key"})
            return [{"id": "xai", "connections": conns}]
        return [{
            "id": "cred_xai_oauth",
            "integrationID": "xai",
            "active": active_oauth,
            "value": {"type": "oauth", "access": ACCESS_TOKEN, "expires": expires_ms},
        }]
    return get


def test_grok_direct_read_coarse_ceiling_and_no_main_or_secret_leak():
    seen = []

    def fetch(url, headers):
        seen.append((url, headers))
        return GROK_BODY

    reading = grok.grok_usage(fetch=fetch, credential_get=_cred_get(), now=NOW)
    assert reading["ok"] is True and reading["status"] == "ok"
    assert reading["id"] == "grok:cred_xai_oauth"
    assert reading["account"]["label"] is None and reading["account"]["identity"] == "cred_xai_oauth"
    win = reading["windows"][0]
    assert win["percent_used"] == 35 and win["remaining"] == 65
    assert seen[0][0] == grok.GROK_USAGE_URL
    assert seen[0][1]["Authorization"] == f"Bearer {ACCESS_TOKEN}"
    assert seen[0][1]["X-XAI-Token-Auth"] == "xai-grok-cli"
    rendered = "\n".join(grok.render_grok(reading))
    assert "cred_xai_oauth" in rendered and "main" not in rendered and ACCESS_TOKEN not in rendered
    assert ACCESS_TOKEN not in json.dumps(reading)


def test_grok_expired_or_rejected_token_returns_auth_needed_with_renew_hint_no_wake():
    expired = grok.grok_usage(
        fetch=lambda *a: pytest.fail("expired token must not fetch"),
        credential_get=_cred_get(expires_ms=int((NOW - 10) * 1000)),
        now=NOW,
    )
    assert expired["ok"] is False and expired["status"] == "auth_needed" and expired["stale"] is False
    assert "--provider grok --renew" in expired["error"]

    rejected = grok.grok_usage(
        fetch=lambda *a: (_ for _ in ()).throw(api.UsageHTTPError(401)),
        credential_get=_cred_get(),
        now=NOW,
    )
    assert rejected["ok"] is False and rejected["status"] == "auth_needed"
    assert "--provider grok --renew" in rejected["error"]


def test_grok_refresh_fails_closed_when_check_in_s_absent_from_seat_roles_toml(tmp_path):
    # Real repo config/seat_roles.toml currently omits "oc_usage_grok.refresh" (Desk D-469).
    called = []
    with pytest.raises(api.ProviderError, match="grok_refresh_check_in_s_not_configured"):
        grok.refresh(
            dispatch=lambda **kw: called.append(kw),
            fetch=lambda *a: pytest.fail("must not read when check_in_s missing"),
        )
    assert called == []

    # Invalid boolean / non-positive value also fails closed.
    bad_toml = tmp_path / "seat_roles.toml"
    bad_toml.write_text('[check_in_s]\nworker = 3600\n"oc_usage_grok.refresh" = 0\n', encoding="utf-8")
    with pytest.raises(api.ProviderError, match="grok_refresh_check_in_s_not_configured"):
        grok.refresh(seat_roles_path=bad_toml, dispatch=lambda **kw: called.append(kw))
    assert called == []


def test_grok_refresh_dispatches_one_rowed_worker_without_close_on_done_then_reads_live(tmp_path):
    roles = tmp_path / "seat_roles.toml"
    roles.write_text('[check_in_s]\n"oc_usage_grok.refresh" = 600\n', encoding="utf-8")
    calls = []

    def fake_dispatch(**kwargs):
        calls.append(kwargs)
        return {"session": "ses_grok_refresh_1", "message_id": 42, "key": kwargs["m1_key"], "deduped": False}

    res = grok.refresh(
        seat_roles_path=roles,
        dispatch=fake_dispatch,
        fetch=lambda u, h: GROK_BODY,
        credential_get=_cred_get(),
        now=NOW,
    )
    assert len(calls) == 1
    d = calls[0]
    assert d["engine"] == "opencode"
    assert d["role"] == "worker"
    assert d["program"] is None and d["socket"] is None
    assert d["model"] == grok.REFRESH_MODEL and d["requested_model"] == grok.REFRESH_MODEL
    assert d["close_on_done"] == 0
    assert d["no_wait"] is True
    assert d["dispatch_args"] == {"launcher": "oc_usage_grok.refresh", "check_in_s": 600}
    assert d["body"] == grok.REFRESH_PROMPT
    assert res["ok"] is True
    assert res["dispatched_session"] == "ses_grok_refresh_1"
    assert res["m1_id"] == 42
    assert res["check_in_s"] == 600
    assert res["reading"]["ok"] is True and res["reading"]["windows"][0]["percent_used"] == 35
