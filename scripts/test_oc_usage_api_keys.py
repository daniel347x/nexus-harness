"""Offline stateless API-key usage adapter tests: direct reads at the act, zero caches/flocks/wakes."""
import copy
import json

import pytest

import oc_usage_api as api
import oc_usage_kimi as kimi
import oc_usage_zai as zai

NOW = 1_794_200_000.0

KIMI_KEY = "sk-kimi-fixture-secret"
ZAI_KEY = "zai-fixture-secret"
OTHER_SECRET = "must-never-leak-other-provider"

KIMI_BODY = {
    "usages": {
        "limit_5h": {"used_ratio": 0.2565, "reset_time": "2026-11-09T03:57:41Z"},
        "limit_month_total": {"used_ratio": 0.0428, "reset_time": "2026-12-09T00:00:00Z"},
        "limit_month_code": {"used_ratio": 0.0428, "reset_time": "2026-12-09T00:00:00Z"},
    },
    "limits": [{"window": {"duration": 300, "timeUnit": "TIME_UNIT_MINUTE"},
                "detail": {"limit": "100", "used": "26", "remaining": "74",
                           "resetTime": "2026-11-09T03:57:41.946671Z"}}],
    "booster_wallet": {
        "userId": "fixture-private-user-id",
        "balance": {"type": "BOOSTER", "userId": "fixture-private-user-id"},
        "status": "STATUS_DISABLED",
        "allowTopup": True,
        "monthlyChargeLimit": {"currency": "USD", "priceInCents": "10000"},
        "monthlyUsed": {"currency": "USD", "priceInCents": "0"},
    },
}

ZAI_BODY = {
    "code": 200,
    "msg": "Operation successful",
    "success": True,
    "data": {
        "level": "max",
        "limits": [
            {"type": "CREDIT_LIMIT", "unit": 3, "number": 5, "usage": 28000,
             "currentValue": 151, "remaining": 27848, "percentage": 1, "nextResetTime": 1794200717399},
            {"type": "CREDIT_LIMIT", "unit": 6, "number": 1, "usage": 140000,
             "currentValue": 151, "remaining": 139848, "percentage": 1, "nextResetTime": 1794785096998},
        ],
    },
}

OUTER = {"schemaVersion", "id", "provider", "account", "ok", "status", "source", "observed_at", "age_seconds",
         "stale", "error", "windows", "balances", "banked_resets", "models", "capabilities",
         "provider_data", "notes"}
WINDOW = {"id", "label", "kind", "seconds", "unit", "used", "limit", "remaining", "percent_used",
          "percent_resolution", "resets_at", "reset_semantics", "scope", "model"}


def credentials(provider="kimi-code-plan-global", credential_id="cred_fixture", key=KIMI_KEY):
    return [
        {"id": "cred_other", "integrationID": "openrouter", "active": True,
         "label": "Other", "value": {"type": "key", "key": OTHER_SECRET}},
        {"id": credential_id, "integrationID": provider, "active": True,
         "label": "Fixture subscription key", "value": {"type": "key", "key": key}},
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


def credential_get(route):
    assert route in {"/api/integration", "/api/credential"}
    return route_data(credentials(), route)


def test_kimi_ratio_wallet_and_legacy_duplicate_normalize_without_private_fields():
    parsed = kimi.parse_kimi(KIMI_BODY)
    assert [w["id"] for w in parsed["windows"]] == ["5h", "monthly", "monthly:code"]
    five = parsed["windows"][0]
    assert five["percent_used"] == pytest.approx(25.65)
    assert five["used"] == 25.65 and five["remaining"] == 74.35 and five["limit"] == 100
    assert five["seconds"] == 18000 and five["unit"] == "percent" and five["kind"] == "rolling_5h"
    assert five["resets_at"] == pytest.approx(1794196661.0)
    assert parsed["provider_data"]["windows_ratio"]["5h"] == 0.2565
    wallet = parsed["balances"][0]
    assert wallet["enabled"] is False and wallet["total"] == 100 and wallet["remaining"] == 100
    assert wallet["used"] == 0 and wallet["kind"] == "wallet" and wallet["period"] == "monthly"
    assert wallet["reset_semantics"] == "unknown"
    assert "fixture-private-user-id" not in json.dumps(parsed)


def test_kimi_legacy_percentage_is_not_mislabeled_as_counts():
    body = {"limits": KIMI_BODY["limits"]}
    row = kimi.parse_kimi(body)["windows"][0]
    assert row["percent_used"] == 26 and row["used"] == 26 and row["remaining"] == 74 and row["limit"] == 100
    assert row["unit"] == "percent" and row["percent_resolution"] == 1


def test_zai_counts_exact_percentage_reset_and_level():
    parsed = zai.parse_zai(ZAI_BODY)
    five, week = parsed["windows"]
    assert five["used"] == 151 and five["remaining"] == 27848 and five["limit"] == 28000
    assert five["percent_used"] == pytest.approx(round(151 / 28000 * 100, 2))
    assert five["percent_used"] != 1
    assert five["resets_at"] == 1794200717.399 and five["kind"] == "rolling_5h"
    assert week["kind"] == "weekly" and week["unit"] == "credits"
    assert parsed["provider_data"]["level"] == "max"


def test_zai_first_use_reset_absence_is_unknown_not_zero_or_an_error():
    body = copy.deepcopy(ZAI_BODY)
    body["data"]["limits"][0].pop("nextResetTime")
    row = zai.parse_zai(body)["windows"][0]
    assert row["resets_at"] is None
    parsed = zai.parse_zai(body)
    assert parsed["provider_data"]["limit_rows"][0]["window_id"] == "5h"
    assert parsed["notes"] == ["five-hour nextResetTime is absent before first consumption"]


def test_kimi_direct_read_uses_credential_id_never_main_and_redacts_secrets(capsys):
    seen = []

    def fetch(url, headers):
        seen.append((url, headers))
        return KIMI_BODY

    reading = kimi.kimi_usage(fetch=fetch, credential_get=credential_get, now=NOW)
    assert reading["ok"] and OUTER <= set(reading) and all(set(w) == WINDOW for w in reading["windows"])
    assert "retry_at" not in reading
    assert reading["schemaVersion"] == 1 and reading["id"] == "kimi:cred_fixture"
    assert reading["account"]["label"] is None and reading["account"]["identity"] == "cred_fixture"
    assert set(reading["account"]) == {"label", "identity", "active", "binding", "plan", "origin"}
    assert reading["capabilities"]["model_families"] == ["kimi-code-plan-global/"]
    assert reading["capabilities"]["concurrency_limit"] == 4
    assert seen[0][0] == kimi.KIMI_USAGE_URL
    assert seen[0][1]["Authorization"] == f"Bearer {KIMI_KEY}"
    assert seen[0][1]["User-Agent"].startswith("NEXUS-Harness-Usage/")
    haystack = json.dumps(reading) + capsys.readouterr().out
    assert KIMI_KEY not in haystack and OTHER_SECRET not in haystack
    assert "fixture-private-user-id" not in haystack


def test_credential_id_reads_named_saved_key_and_marks_it_inactive():
    rows = [
        {"id": "cred_active", "integrationID": "kimi-code-plan-global", "active": True,
         "label": "Active", "value": {"type": "key", "key": "active-secret"}},
        {"id": "cred_named", "integrationID": "kimi-code-plan-global", "active": False,
         "label": "Named", "value": {"type": "key", "key": "named-secret"}},
    ]
    seen = []

    def fetch(url, headers):
        seen.append(headers["Authorization"])
        return KIMI_BODY

    reading = kimi.kimi_usage(credential_id="cred_named", fetch=fetch,
                              credential_get=lambda route: route_data(rows, route), now=NOW)
    assert reading["ok"] and reading["account"]["identity"] == "cred_named"
    assert reading["account"]["active"] is False and seen == ["Bearer named-secret"]


def test_zai_raw_key_no_bearer_and_english_locale():
    seen = []

    def fetch(url, headers):
        seen.append((url, headers))
        return ZAI_BODY

    def get(route):
        return route_data(credentials("zai-coding-plan", "cred_zai", ZAI_KEY), route)

    reading = zai.zai_usage(fetch=fetch, credential_get=get, now=NOW)
    assert reading["ok"] and reading["id"] == "zai:cred_zai"
    assert seen[0][1]["Authorization"] == ZAI_KEY
    assert not seen[0][1]["Authorization"].startswith("Bearer")
    assert seen[0][1]["Accept-Language"] == "en-US,en"


def test_every_read_hits_provider_directly_with_zero_cache_or_backoff():
    calls = []

    def fetch(url, headers):
        calls.append(1)
        if len(calls) == 2:
            raise api.UsageHTTPError(503)
        if len(calls) == 3:
            raise api.UsageHTTPError(429, retry_after=45)
        return KIMI_BODY

    first = kimi.kimi_usage(fetch=fetch, credential_get=credential_get, now=NOW)
    second = kimi.kimi_usage(fetch=fetch, credential_get=credential_get, now=NOW + 10)
    third = kimi.kimi_usage(fetch=fetch, credential_get=credential_get, now=NOW + 20)
    fourth = kimi.kimi_usage(fetch=fetch, credential_get=credential_get, now=NOW + 30)

    assert len(calls) == 4
    assert first["ok"] and first["status"] == "ok" and first["observed_at"] == NOW
    assert not second["ok"] and not second["stale"] and second["status"] == "not_known"
    assert "HTTP 503" in second["error"] and second["windows"] == []
    assert not third["ok"] and not third["stale"] and third["status"] == "not_known"
    assert "HTTP 429" in third["error"] and third["provider_data"]["error_status"] == 429
    assert fourth["ok"] and fourth["status"] == "ok" and fourth["observed_at"] == NOW + 30


@pytest.mark.parametrize("retired_kw", ["cache_dir", "force", "wake", "renew", "force_refresh"])
def test_read_provider_refuses_retired_cache_and_wake_kwargs(retired_kw):
    with pytest.raises(TypeError, match="retired"):
        api.read_provider("kimi", **{retired_kw: True})


def test_missing_credential_rejected_key_and_server_failure_are_explicit_and_secret_free():
    missing = kimi.kimi_usage(fetch=lambda *a: pytest.fail("no key, no GET"),
                              credential_get=lambda route: [], now=NOW)
    assert not missing["ok"] and not missing["stale"] and missing["status"] == "auth_needed"
    assert "OpenCode lists no saved credentials" in missing["error"]

    rejected = kimi.kimi_usage(fetch=lambda *a: (_ for _ in ()).throw(api.UsageHTTPError(401)),
                               credential_get=credential_get, now=NOW)
    assert not rejected["ok"] and not rejected["stale"] and rejected["status"] == "auth_needed"
    assert rejected["provider_data"]["error_status"] == 401

    def down(route):
        raise RuntimeError("do not publish sk-server-secret")

    failed = kimi.kimi_usage(fetch=lambda *a: pytest.fail("server down, no GET"),
                             credential_get=down, now=NOW)
    assert failed["status"] == "not_known"
    assert failed["error"] == "OpenCode integration read failed (RuntimeError)"
    assert "sk-server-secret" not in json.dumps(failed)


def test_account_suffix_uses_label_or_identity_or_not_recorded_never_main():
    assert api.account_suffix({"account": {"label": None, "identity": "cred_abc", "active": True}}) == " · cred_abc · active"
    assert api.account_suffix({"account": {"label": None, "identity": None, "active": None}}) == " · not recorded"
    assert api.account_suffix({"account": {"label": "work", "identity": "cred_abc", "active": False}}) == " · work · not active"
    assert "main" not in api.account_suffix({"account": {}})


def test_no_hardcoded_local_http_deadlines_across_usage_api_and_oc_usage(monkeypatch):
    import oc_client
    import oc_usage

    assert not hasattr(api, "API_TIMEOUT")
    assert not hasattr(api, "HTTP_TIMEOUT")
    assert not hasattr(oc_usage, "TIMEOUT")

    seen_open: list[dict] = []

    class _Resp:
        def __init__(self, payload: bytes, status: int = 200):
            self._payload = payload
            self.status = status

        def read(self, _n: int = -1) -> bytes:
            return self._payload

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class _Opener:
        def open(self, req, timeout=None):
            seen_open.append({"url": req.full_url, "timeout": timeout})
            return _Resp(json.dumps(KIMI_BODY).encode("utf-8"))

    monkeypatch.setattr(api.urllib.request, "build_opener", lambda *a: _Opener())

    # _request_json and http_json pass timeout=None by default (zero 8s/20s deadline).
    assert api._request_json("https://example.invalid/a", {}) == KIMI_BODY
    assert api.http_json("https://example.invalid/b", {}) == KIMI_BODY
    assert [row["timeout"] for row in seen_open] == [None, None]

    # active_api_key with default get runs end-to-end through real oc_client.oc_get -> oc_call -> oc_raw
    # and reaches urllib.request.urlopen with timeout=None (never oc_client's 60s default or 8s/20s).
    seen_urlopen: list[dict] = []
    base_url = "http://127.0.0.1:4096"

    def fake_urlopen(req, timeout="UNSET"):
        assert req.full_url.startswith(base_url + "/")
        route = req.full_url[len(base_url):]
        seen_urlopen.append({"url": req.full_url, "route": route, "timeout": timeout})
        payload = json.dumps({"data": route_data(credentials(), route)}).encode("utf-8")
        return _Resp(payload, status=200)

    monkeypatch.setattr(oc_client, "auth_header", lambda **_kw: "Basic b3BlbmNvZGU6dGVzdA==")
    monkeypatch.setattr(oc_client, "_base_url", lambda **_kw: base_url)
    monkeypatch.setattr(oc_client.urllib.request, "urlopen", fake_urlopen)

    key, acct = api.active_api_key("kimi-code-plan-global")
    assert key == KIMI_KEY and acct["identity"] == "cred_fixture"
    assert [(row["route"], row["timeout"]) for row in seen_urlopen] == [
        ("/api/integration", "UNSET"),
        ("/api/credential", "UNSET"),
    ]
    assert all(row["timeout"] == "UNSET" for row in seen_urlopen)

    # active_api_key has one declared 1-arg get(route) interface and zero _call_credential_get probing.
    assert not hasattr(api, "_call_credential_get")
    seen_one_arg: list[str] = []
    key2, _ = api.active_api_key(
        "kimi-code-plan-global",
        get=lambda route: (seen_one_arg.append(route) or route_data(credentials(), route)),
    )
    assert key2 == KIMI_KEY and seen_one_arg == ["/api/integration", "/api/credential"]

    # read_provider default fetch and default credential_get both pass timeout=None end-to-end.
    seen_open.clear()
    seen_urlopen.clear()
    reading = api.read_provider("kimi", now=NOW)
    assert reading["ok"] is True
    assert [(row["route"], row["timeout"]) for row in seen_urlopen] == [
        ("/api/integration", "UNSET"),
        ("/api/credential", "UNSET"),
    ]
    assert all(row["timeout"] == "UNSET" for row in seen_urlopen)
    assert len(seen_open) == 1 and seen_open[0]["timeout"] is None
