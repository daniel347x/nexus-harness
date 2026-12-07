"""Offline API-key usage adapters: shape-faithful fixtures, never live network or real credentials."""
import json
import stat
from pathlib import Path

import pytest

import oc_client
import oc_usage
import oc_usage_api as api
import oc_usage_kimi as kimi
import oc_usage_zai as zai

NOW = 1_794_200_000.0


@pytest.fixture(autouse=True)
def empty_subscription_registry(monkeypatch, tmp_path):
    import oc_subscriptions as subs
    registry = subs.Registry([], "compat", str(tmp_path / "absent-subscriptions.json"), None, [])
    monkeypatch.setattr(subs, "_current_registry", lambda path=None, ctx=None: registry)
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])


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
         "stale", "error", "retry_at", "windows", "balances", "banked_resets", "models", "capabilities",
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


def credential_get(route, timeout):
    assert route in {"/api/integration", "/api/credential"} and timeout == api.API_TIMEOUT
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
    assert five["percent_used"] != 1  # computed from counts, not the provider's rounded 1%
    assert five["resets_at"] == 1794200717.399 and five["kind"] == "rolling_5h"
    assert week["kind"] == "weekly" and week["unit"] == "credits"
    assert parsed["provider_data"]["level"] == "max"


def test_zai_first_use_reset_absence_is_unknown_not_zero_or_an_error():
    import copy
    body = copy.deepcopy(ZAI_BODY)
    body["data"]["limits"][0].pop("nextResetTime")
    row = zai.parse_zai(body)["windows"][0]
    assert row["resets_at"] is None
    parsed = zai.parse_zai(body)
    assert parsed["provider_data"]["limit_rows"][0]["window_id"] == "5h"
    assert parsed["notes"] == ["five-hour nextResetTime is absent before first use"]


def test_kimi_live_path_shape_auth_and_no_secret_reaches_output_cache_or_logs(tmp_path, capsys):
    seen = []

    def fetch(url, headers):
        seen.append((url, headers))
        return KIMI_BODY

    reading = kimi.kimi_usage(fetch=fetch, credential_get=credential_get, now=NOW, cache_dir=tmp_path)
    assert reading["ok"] and OUTER <= set(reading) and all(set(w) == WINDOW for w in reading["windows"])
    assert reading["schemaVersion"] == 1 and reading["id"] == "kimi:main"
    assert set(reading["account"]) == {"label", "identity", "active", "binding", "plan", "origin"}
    assert reading["capabilities"]["model_families"] == ["kimi-code-plan-global/"]
    assert reading["capabilities"]["concurrency_limit"] == 4
    assert seen[0][0] == kimi.KIMI_USAGE_URL
    assert seen[0][1]["Authorization"] == f"Bearer {KIMI_KEY}"
    assert seen[0][1]["User-Agent"].startswith("NEXUS-Harness-Usage/")
    rendered = "\n".join(kimi.render_kimi(reading))
    assert "25.65% used" in rendered and "Extra Usage wallet" in rendered
    files = list(tmp_path.iterdir())
    assert files and any(file.suffix == ".json" for file in files)
    haystack = json.dumps(reading) + rendered + capsys.readouterr().out + "".join(
        file.read_text() for file in files)
    assert KIMI_KEY not in haystack and OTHER_SECRET not in haystack
    assert "fixture-private-user-id" not in haystack
    cache = next(file for file in files if file.suffix == ".json")
    assert stat.S_IMODE(cache.stat().st_mode) == 0o600


def test_credential_id_reads_named_saved_key_and_marks_it_inactive(tmp_path):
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
                              credential_get=lambda route, timeout: route_data(rows, route), now=NOW, cache_dir=tmp_path)
    assert reading["ok"] and reading["account"]["identity"] == "cred_named"
    assert reading["account"]["active"] is False and seen == ["Bearer named-secret"]


def test_cached_window_after_its_reset_is_unknown_not_an_old_percentage(tmp_path):
    import copy
    body = copy.deepcopy(KIMI_BODY)
    body["usages"]["limit_5h"]["reset_time"] = oc_usage.datetime.fromtimestamp(NOW + 10, oc_usage.timezone.utc).isoformat()
    kimi.kimi_usage(fetch=lambda u, h: body, credential_get=credential_get, now=NOW, cache_dir=tmp_path)
    reading = kimi.kimi_usage(fetch=lambda *a: pytest.fail("young cache is used"),
                              credential_get=credential_get, now=NOW + 11, cache_dir=tmp_path)
    five = next(window for window in reading["windows"] if window["id"] == "5h")
    assert five["used"] is five["remaining"] is five["percent_used"] is None
    assert five["limit"] == 100


def test_zai_raw_key_no_bearer_and_english_locale(tmp_path):
    seen = []

    def fetch(url, headers):
        seen.append((url, headers))
        return ZAI_BODY

    def get(route, timeout):
        return route_data(credentials("zai-coding-plan", "cred_zai", ZAI_KEY), route)

    reading = zai.zai_usage(fetch=fetch, credential_get=get, now=NOW, cache_dir=tmp_path)
    assert reading["ok"]
    assert seen[0][1]["Authorization"] == ZAI_KEY
    assert not seen[0][1]["Authorization"].startswith("Bearer")
    assert seen[0][1]["Accept-Language"] == "en-US,en"
    assert "0.54%" in "\n".join(zai.render_zai(reading))


def test_fresh_cache_keeps_true_age_and_skips_provider(tmp_path):
    calls = []
    first = kimi.kimi_usage(fetch=lambda u, h: calls.append(1) or KIMI_BODY,
                            credential_get=credential_get, now=NOW, cache_dir=tmp_path)
    second = kimi.kimi_usage(fetch=lambda *a: pytest.fail("fresh cache must skip GET"),
                             credential_get=credential_get, now=NOW + 30, cache_dir=tmp_path)
    assert calls == [1]
    assert second["ok"] and second["observed_at"] == first["observed_at"] == NOW
    assert second["age_seconds"] == 30 and not second["stale"]


def test_failed_refresh_is_stale_with_original_observation_and_age(tmp_path):
    kimi.kimi_usage(fetch=lambda u, h: KIMI_BODY, credential_get=credential_get, now=NOW, cache_dir=tmp_path)

    def failed(*_):
        raise oc_usage.UsageHTTPError(503)

    reading = kimi.kimi_usage(fetch=failed, credential_get=credential_get, now=NOW + 120, cache_dir=tmp_path)
    assert not reading["ok"] and reading["stale"] and reading["status"] == "stale"
    assert reading["observed_at"] == NOW and reading["age_seconds"] == 120
    assert reading["windows"] and "HTTP 503" in reading["error"]
    assert "STALE" in "\n".join(kimi.render_kimi(reading))


def test_changed_active_credential_never_borrows_last_good(tmp_path):
    kimi.kimi_usage(fetch=lambda u, h: KIMI_BODY, credential_get=credential_get, now=NOW, cache_dir=tmp_path)

    def other(route, timeout):
        return route_data(credentials(credential_id="cred_different", key="different-secret"), route)

    reading = kimi.kimi_usage(fetch=lambda *_: (_ for _ in ()).throw(oc_usage.UsageHTTPError(503)),
                              credential_get=other, now=NOW + 120, cache_dir=tmp_path)
    assert not reading["ok"] and not reading["stale"] and not reading["windows"]
    caches = list(tmp_path.glob("*.json"))
    assert len(caches) == 2  # the new account has its own failed reading, never the old account's windows
    assert all("different-secret" not in path.read_text() for path in caches)
    new_cache = next(json.loads(path.read_text()) for path in caches
                     if json.loads(path.read_text())["latest"]["account"].get("identity") == "cred_different")
    assert not new_cache["latest"]["windows"] and "last_good" not in new_cache


def test_retry_after_is_persisted_and_honoured_before_a_later_success(tmp_path):
    kimi.kimi_usage(fetch=lambda u, h: KIMI_BODY, credential_get=credential_get, now=NOW, cache_dir=tmp_path)

    def limited(*_):
        raise oc_usage.UsageHTTPError(429, retry_after=45)

    limited_reading = kimi.kimi_usage(fetch=limited, credential_get=credential_get, now=NOW + 120, cache_dir=tmp_path)
    assert limited_reading["retry_at"] == NOW + 165 and limited_reading["stale"]
    assert limited_reading["status"] == "rate_limited"
    backed_off = kimi.kimi_usage(fetch=lambda *a: pytest.fail("Retry-After must suppress this GET"),
                                 credential_get=credential_get, now=NOW + 130, cache_dir=tmp_path)
    assert backed_off["retry_at"] == NOW + 165 and backed_off["stale"] and backed_off["status"] == "rate_limited"
    resumed = kimi.kimi_usage(fetch=lambda u, h: KIMI_BODY, credential_get=credential_get,
                              now=NOW + 165, cache_dir=tmp_path)
    assert resumed["ok"] and resumed["retry_at"] is None and not resumed["stale"]


def test_missing_credential_and_server_failure_are_explicit_unknown_without_traces(tmp_path):
    reading = kimi.kimi_usage(fetch=lambda *a: pytest.fail("no key, no GET"),
                              credential_get=lambda route, timeout: [], now=NOW, cache_dir=tmp_path)
    assert not reading["ok"] and not reading["stale"] and reading["observed_at"] is None
    assert reading["status"] == "auth_needed"
    assert "OpenCode lists no saved credentials" in reading["error"]

    def down(route, timeout):
        raise RuntimeError("do not publish sk-server-secret")

    failed = kimi.kimi_usage(fetch=lambda *a: pytest.fail("server down, no GET"),
                             credential_get=down, now=NOW, cache_dir=tmp_path)
    assert failed["error"] == "OpenCode integration read failed (RuntimeError)"
    assert "sk-server-secret" not in json.dumps(failed) and not list(tmp_path.glob("*.json"))


def test_cli_focused_read_uses_real_credential_seam_and_never_prints_key(tmp_path, monkeypatch, capsys):
    import oc_subscriptions as subs
    monkeypatch.setattr(api, "STATE_DIR", tmp_path)
    monkeypatch.setattr(oc_client, "oc_get", lambda route, timeout=10: route_data(credentials(), route))
    monkeypatch.setattr(oc_usage, "http_json", lambda url, headers, timeout=None: KIMI_BODY)
    monkeypatch.setattr(subs, "_read_selected", lambda *args, **kwargs: [_normalized("kimi")])
    assert oc_usage.main(["--provider", "kimi", "--json"]) == 0
    output = capsys.readouterr().out
    data = json.loads(output)
    assert data["provider"] == "kimi" and data["account_requested"] is None and data["kimi"]["ok"]
    assert "claude" not in data and "chatgpt" not in data
    assert KIMI_KEY not in output and OTHER_SECRET not in output


def _normalized(name="kimi", ok=True):
    return {
        "schemaVersion": 1, "id": f"{name}:main", "provider": name,
        "account": {"label": "main", "identity": "cred_fixture", "active": True,
                    "binding": "fixture", "plan": None, "origin": "discovered"},
        "ok": ok, "status": "ok" if ok else "unavailable", "source": "fixture", "observed_at": NOW,
        "age_seconds": 0, "stale": False, "error": None if ok else "HTTP 503", "retry_at": None,
        "windows": [], "balances": [], "banked_resets": None, "models": None,
        "capabilities": {"quota_kind": "windows"}, "provider_data": {}, "notes": [],
    }


def test_default_json_is_additive_and_text_keeps_existing_prefix(monkeypatch, capsys):
    account = {"label": "work", "epoch": 3, "identity": "fixture-login"}
    claude = {"ok": False, "error": "old Claude failure", "account": account}
    chatgpt = {"ok": False, "error": "old ChatGPT failure", "notes": []}
    monkeypatch.setattr(oc_usage.oc_backend, "selected_account", lambda: account)
    monkeypatch.setattr(oc_usage, "claude_usage", lambda **kw: claude)
    monkeypatch.setattr(oc_usage, "chatgpt_account_usage", lambda **kw: chatgpt)
    monkeypatch.setattr(oc_usage, "claude_account_census", lambda *a, **k: [])
    monkeypatch.setattr(api, "read_all", lambda: {"kimi": _normalized("kimi"), "zai": _normalized("zai")})
    baseline = oc_usage.render(claude, chatgpt, None)
    extended = oc_usage.render(claude, chatgpt, None, {"kimi": _normalized("kimi"), "zai": _normalized("zai")})
    assert extended[:len(baseline)] == baseline
    assert oc_usage.main(["--json"]) == 0  # the new provider answered even though both legacy readings failed
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"subscriptions"}
    by_id = {row["id"]: row for row in data["subscriptions"]["accounts"]}
    assert by_id["kimi:main"]["ok"] and by_id["zai:main"]["ok"]
    assert not any(k in data for k in ("claude", "chatgpt", "claude_frame_line", "claude_accounts", "kimi", "zai"))

    # Focused --provider claude --json still carries claude and claude_frame_line for the Manager App.
    monkeypatch.setattr(oc_usage, "_claude_host_rows", lambda: [])
    assert oc_usage.main(["--provider", "claude", "--json"]) == 1
    line = json.loads(capsys.readouterr().out)["claude_frame_line"]
    assert "no rate-limit frame for this account on the host yet" in line and "account work" in line


def test_legacy_focused_modes_never_touch_api_provider_registry(monkeypatch, capsys):
    monkeypatch.setattr(api, "read_all", lambda: pytest.fail("Claude-only must not read API providers"))
    monkeypatch.setattr(oc_usage, "claude_usage", lambda **kw: {"ok": False, "error": "x"})
    monkeypatch.setattr(oc_usage, "_claude_host_rows", lambda: [])
    monkeypatch.setattr(oc_usage, "claude_account_census", lambda *a, **k: [])
    assert oc_usage.main(["--provider", "claude", "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"claude", "chatgpt", "claude_frame_line", "claude_accounts", "subscriptions"}


def test_fresh_and_stale_cache_hits_keep_provider_plan(tmp_path):
    import copy
    body = copy.deepcopy(KIMI_BODY)
    body["user"] = {"user_level_name": "LEVEL_ULTRA"}
    first = kimi.kimi_usage(fetch=lambda u, h: body, credential_get=credential_get, now=NOW, cache_dir=tmp_path)
    assert first["account"]["plan"] == "Ultra"
    fresh = kimi.kimi_usage(fetch=lambda *a: pytest.fail("fresh cache"), credential_get=credential_get,
                            now=NOW + 30, cache_dir=tmp_path)
    assert fresh["account"]["plan"] == "Ultra"
    stale = kimi.kimi_usage(fetch=lambda *a: (_ for _ in ()).throw(oc_usage.UsageHTTPError(503)),
                            credential_get=credential_get, now=NOW + 120, cache_dir=tmp_path)
    assert stale["status"] == "stale" and stale["account"]["plan"] == "Ultra"


@pytest.mark.parametrize("last_good", [False, True])
def test_rejected_key_is_auth_needed_with_historical_data_when_available(tmp_path, last_good):
    if last_good:
        kimi.kimi_usage(fetch=lambda u, h: KIMI_BODY, credential_get=credential_get, now=NOW, cache_dir=tmp_path)
    reading = kimi.kimi_usage(fetch=lambda *a: (_ for _ in ()).throw(oc_usage.UsageHTTPError(401)),
                              credential_get=credential_get, now=NOW + 120, cache_dir=tmp_path)
    assert reading["status"] == "auth_needed" and reading["stale"] is last_good


def test_lock_admission_failure_with_last_good_is_stale(tmp_path, monkeypatch):
    kimi.kimi_usage(fetch=lambda u, h: KIMI_BODY, credential_get=credential_get, now=NOW, cache_dir=tmp_path)
    monkeypatch.setattr(api, "_locked", lambda path: (_ for _ in ()).throw(api.ProviderError("reader in progress")))
    reading = kimi.kimi_usage(fetch=lambda *a: pytest.fail("lock admission failed"), credential_get=credential_get,
                              now=NOW + 120, cache_dir=tmp_path)
    assert reading["status"] == "stale" and reading["observed_at"] == NOW


def test_argparse_help_lists_new_providers(capsys):
    with pytest.raises(SystemExit) as caught:
        oc_usage.main(["--help"])
    assert caught.value.code == 0
    output = capsys.readouterr().out
    assert "kimi" in output and "zai" in output and "default: Claude, ChatGPT" in output
