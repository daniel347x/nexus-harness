"""Offline Command Code billing fixtures; no live key, provider call or account selection.

The bodies are the shapes the live routes answered on 2026-12-05 with every identifier replaced.
"""
import copy
import json
import stat

import pytest

import chatgpt_accounts
from claude_headless import accounts as native
import oc_subscriptions as subs
import oc_usage
import oc_usage_api as api
import oc_usage_cmdcode as cmdcode
import usage_db_quota as quota
import usage_db_store as store

NOW = 1_795_677_349.0            # 2026-11-26T12:15:49Z, inside the billing period the fixtures record
HOUR = 3600.0
KEY = "fixture-commandcode-key-never-exported"
OTHER_KEY = "fixture-other-key-never-exported"
PRIVATE = (KEY, OTHER_KEY, "sub_never_exported", "user_never_exported", "price_never_exported", "individual-goat")
PERIOD_START, PERIOD_END = "2026-11-18T04:06:17.000Z", "2026-12-18T04:06:17.000Z"
CREDITS = {"credits": {"belowThreshold": False, "creditThreshold": 0, "monthlyCredits": 38.84464262,
                       "purchasedCredits": 0, "freeCredits": 0},
           "windowLimits": {"limited": True, "exceeded": None,
                            "fiveHour": {"used": 1.1171601084, "cap": 14, "exceeded": False,
                                         "resetAt": int((NOW + 3 * HOUR) * 1000)},
                            "weekly": {"used": 2.189892537, "cap": 35, "exceeded": False,
                                       "resetAt": int((NOW + 4 * 86400) * 1000)}},
           "sandboxAccess": True,
           "sandboxMinutes": {"usedMinutes": 0, "limitMinutes": 0, "overageUsd": 0, "resetAt": 1798761600000}}
SUMMARY = {"totalCount": 1372, "totalCost": 31.1583922034, "averageCost": 0.02271019839897959,
           "successRate": 100, "completedCount": 1372, "failedCount": 0, "totalTokensIn": 320918023,
           "totalTokensOut": 1997438, "totalTokens": 322915461, "totalCredits": 31.1583922034,
           "totalFreeCredits": 0, "totalMonthlyCredits": 31.1583922034, "totalPurchasedCredits": 0,
           "periodBasis": "billing-period", "periodStart": PERIOD_START, "daily": []}
SUBSCRIPTION = {"success": True, "data": {
    "id": "sub_never_exported", "status": "active", "userId": "user_never_exported", "orgId": None,
    "createdAt": PERIOD_START, "priceId": "price_never_exported", "quantity": 1, "cancelAtPeriodEnd": False,
    "currentPeriodStart": PERIOD_START, "currentPeriodEnd": PERIOD_END, "endedAt": None, "cancelAt": None,
    "canceledAt": None, "planId": "individual-goat", "pendingPhase": None, "renewalPending": None,
    "metadata": {"commandCode": "true", "commandCodeUserId": "user_never_exported"}}}
WINDOW_FIELDS = {"id", "label", "kind", "seconds", "unit", "used", "limit", "remaining", "percent_used",
                 "percent_resolution", "resets_at", "reset_semantics", "scope", "model"}


def credential_get(route, timeout=8):
    if route == "/api/integration":
        return [{"id": "commandcode", "connections": [
            {"id": "cred_cmd", "type": "credential", "label": "Fixture Command Code"},
            {"id": "cred_cmd_two", "type": "credential", "label": "Fixture second Command Code"},
        ]}]
    assert route == "/api/credential"
    return [{"id": "cred_other", "integrationID": "openrouter", "value": {"key": OTHER_KEY}},
            {"id": "cred_cmd", "integrationID": "commandcode", "value": {"key": KEY}},
            {"id": "cred_cmd_two", "integrationID": "commandcode", "value": {"key": "second-fixture-key"}}]


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(native, "account_labels", lambda: [])
    monkeypatch.setattr(chatgpt_accounts, "load_registry", lambda: {})
    monkeypatch.setattr(subs.Context, "integrations", lambda self: credential_get("/api/integration"))
    monkeypatch.setattr(api, "_credential_get", credential_get)
    monkeypatch.setattr(api, "STATE_DIR", tmp_path / "api-cache")
    monkeypatch.setenv("OC_USAGE_DB", str(tmp_path / "no-live-usage.sqlite"))
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(tmp_path / "subscriptions.json"))


class Server:
    """Answers by URL; a route may be replaced by an exception to fail."""

    def __init__(self):
        self.bodies = {cmdcode.CREDITS_URL: copy.deepcopy(CREDITS), cmdcode.SUMMARY_URL: copy.deepcopy(SUMMARY),
                       cmdcode.SUBSCRIPTIONS_URL: copy.deepcopy(SUBSCRIPTION)}
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append(url)
        body = self.bodies[url]
        if isinstance(body, Exception):
            raise body
        return copy.deepcopy(body)


def read(server, tmp_path, at=NOW, **kwargs):
    return cmdcode.cmdcode_usage(fetch=server, credential_get=credential_get, now=at,
                                 cache_dir=tmp_path / "cache", **kwargs)


def windows(reading):
    return {window["id"]: window for window in reading["windows"]}


def test_recorded_response_maps_both_windows_the_month_and_its_end(tmp_path):
    server = Server()
    reading = read(server, tmp_path)
    assert reading["ok"] and reading["provider"] == "commandcode" and reading["notes"] == []
    assert server.calls == [cmdcode.CREDITS_URL, cmdcode.SUMMARY_URL, cmdcode.SUBSCRIPTIONS_URL]
    five, week, month = (windows(reading)[name] for name in ("5h", "weekly", "monthly"))
    for window in (five, week, month):
        assert set(window) == WINDOW_FIELDS and window["unit"] == "credits"
        assert window["scope"] == "account" and window["model"] is None
        assert window["reset_semantics"] == "timestamp"
    assert (five["seconds"], five["kind"]) == (18000, "rolling_5h") and (week["seconds"], week["kind"]) == (604800, "weekly")
    assert (five["used"], five["limit"], week["used"], week["limit"]) == (1.1171601084, 14.0, 2.189892537, 35.0)
    assert five["remaining"] == pytest.approx(14 - 1.1171601084) and five["percent_used"] == pytest.approx(7.98, abs=0.01)
    assert five["resets_at"] == NOW + 3 * HOUR and week["resets_at"] == NOW + 4 * 86400
    # The month is this read's used plus this read's remaining: 70.003 here, never a written-in 70.
    assert (month["used"], month["remaining"]) == (31.1583922034, 38.84464262)
    assert month["limit"] == pytest.approx(70.003, abs=0.001) and month["percent_used"] == pytest.approx(44.51, abs=0.01)
    assert (month["kind"], month["seconds"]) == ("monthly", None)
    assert month["resets_at"] == oc_usage._epoch(PERIOD_END)
    data = reading["provider_data"]
    assert data["window_statuses"] == {"5h": "ok", "weekly": "ok"} and data["period_end"] == month["resets_at"]
    assert data["period_start"] == oc_usage._epoch(PERIOD_START)
    assert (data["purchased_credits"], data["free_credits"]) == (0.0, 0.0)


@pytest.mark.parametrize("used,remaining,limit,percent", [
    (5.0, 10.0, 15.0, 100 * 5 / 15), (0.0, 70.0, 70.0, 0.0), (60.0, 0.0, 60.0, 100.0)])
def test_the_monthly_allowance_follows_what_this_read_reports(tmp_path, used, remaining, limit, percent):
    server = Server()
    server.bodies[cmdcode.SUMMARY_URL]["totalMonthlyCredits"] = used
    server.bodies[cmdcode.CREDITS_URL]["credits"]["monthlyCredits"] = remaining
    month = windows(read(server, tmp_path))["monthly"]
    assert (month["used"], month["remaining"], month["limit"]) == (used, remaining, limit)
    assert month["percent_used"] == pytest.approx(percent)


def test_the_month_never_pairs_a_fresh_value_with_an_old_one(tmp_path):
    server = Server()
    assert "monthly" in windows(read(server, tmp_path))
    server.bodies[cmdcode.SUMMARY_URL] = oc_usage.UsageHTTPError(503)
    later = read(server, tmp_path, at=NOW + 120)
    assert later["ok"] and later["status"] == "ok" and later["observed_at"] == NOW + 120
    assert set(windows(later)) == {"5h", "weekly"}          # the cached month is not reused
    assert windows(later)["5h"]["used"] == 1.1171601084      # the windows stay fresh from the first read
    assert later["notes"] == ["monthly window unknown: usage summary unavailable (HTTP 503)"]
    assert later["provider_data"]["window_statuses"] == {"5h": "ok", "weekly": "ok"}
    # And the reverse: without the first route there is no fresh remaining, so the month goes with it.
    server.bodies[cmdcode.CREDITS_URL] = oc_usage.UsageHTTPError(500)
    stale = read(server, tmp_path, at=NOW + 240)
    assert stale["stale"] and not stale["ok"] and set(windows(stale)) == {"5h", "weekly"}
    assert stale["observed_at"] == NOW + 120 and stale["age_seconds"] == 120


@pytest.mark.parametrize("shape", [None, [], {}, {"error": {"message": KEY}}, {"credits": [], "windowLimits": {}},
                                   {"credits": {"monthlyCredits": "38"}, "windowLimits": []}])
def test_an_unknown_first_shape_is_a_fixed_secret_free_error(tmp_path, shape):
    server = Server()
    server.bodies[cmdcode.CREDITS_URL] = shape
    with pytest.raises(api.ProviderError, match="unknown response") as caught:
        cmdcode.parse_cmdcode({"billing": shape})
    assert KEY not in str(caught.value)
    reading = read(server, tmp_path)
    assert reading["status"] == "unavailable" and reading["windows"] == [] and KEY not in reading["error"]


@pytest.mark.parametrize("shape", [None, [], "x", {"totalMonthlyCredits": "31"}, {"totalMonthlyCredits": -1},
                                   {"totalMonthlyCredits": True}, {"totalMonthlyCredits": float("nan")}])
def test_an_unknown_summary_shape_leaves_the_month_out_and_the_windows_fresh(shape):
    parsed = cmdcode.parse_cmdcode({"billing": copy.deepcopy(CREDITS), "summary": shape})
    assert [w["id"] for w in parsed["windows"]] == ["5h", "weekly"]
    assert parsed["notes"] == ["monthly window unknown: usage summary returned no monthly credits used"]


@pytest.mark.parametrize("field,value", [("used", "1.1"), ("used", -1), ("cap", 0), ("cap", None), ("used", True)])
def test_a_malformed_window_is_not_dropped_or_zeroed(tmp_path, field, value):
    server = Server()
    server.bodies[cmdcode.CREDITS_URL]["windowLimits"]["fiveHour"][field] = value
    reading = read(server, tmp_path)
    assert not reading["ok"] and reading["windows"] == [] and reading["status"] == "unavailable"
    assert "invalid 5-hour window" in reading["error"]


def test_a_missing_reset_or_window_stays_unknown_with_a_note(tmp_path):
    server = Server()
    limits = server.bodies[cmdcode.CREDITS_URL]["windowLimits"]
    limits["fiveHour"]["resetAt"] = 1796439838          # epoch seconds is not this route's clock
    limits["weekly"].pop("resetAt")
    limits["weekly"]["exceeded"] = True
    reading = read(server, tmp_path)
    five, week = windows(reading)["5h"], windows(reading)["weekly"]
    assert five["resets_at"] is None and five["reset_semantics"] == "unknown" and five["used"] == 1.1171601084
    assert week["resets_at"] is None and week["reset_semantics"] == "unknown"
    assert reading["provider_data"]["window_statuses"] == {"5h": "ok", "weekly": "rate-limited"}
    assert reading["notes"] == ["5-hour: reset time was not reported or was invalid",
                                "weekly: reset time was not reported or was invalid"]
    rendered = "\n".join(cmdcode.render_cmdcode(reading))
    assert "reset not reported" in rendered and "limit reached" in rendered and "credits left" in rendered
    normal = "\n".join(cmdcode.render_cmdcode(read(Server(), tmp_path / "other")))
    assert "resets " in normal and "limit reached" not in normal
    body = {"billing": copy.deepcopy(CREDITS), "summary": copy.deepcopy(SUMMARY)}
    body["billing"]["windowLimits"].pop("weekly")
    parsed = cmdcode.parse_cmdcode(body)
    assert [w["id"] for w in parsed["windows"]] == ["5h", "monthly"]
    assert parsed["notes"] == ["weekly: usage window not reported",
                               "monthly window: period end not reported"]
    with pytest.raises(api.ProviderError, match="no usage windows"):
        cmdcode.parse_cmdcode({"billing": {**copy.deepcopy(CREDITS), "windowLimits": {"fiveHour": None, "weekly": None}}})


def test_the_period_end_is_reread_only_once_it_has_passed(tmp_path):
    server = Server()
    first = windows(read(server, tmp_path))["monthly"]["resets_at"]
    assert len(server.calls) == 3
    server.calls.clear()
    kept = windows(read(server, tmp_path, at=NOW + 120))["monthly"]
    assert server.calls == [cmdcode.CREDITS_URL, cmdcode.SUMMARY_URL] and kept["resets_at"] == first
    # The cached end has passed and the provider has started a new period: one more call, about once a month.
    rolled = oc_usage._epoch("2026-12-18T05:00:00.000Z")
    server.bodies[cmdcode.SUMMARY_URL].update(periodStart="2026-12-18T04:06:17.000Z", totalMonthlyCredits=0.5)
    server.bodies[cmdcode.SUBSCRIPTIONS_URL]["data"]["currentPeriodEnd"] = "2027-01-18T04:06:17.000Z"
    server.calls.clear()
    new = windows(read(server, tmp_path, at=rolled))["monthly"]
    assert server.calls == [cmdcode.CREDITS_URL, cmdcode.SUMMARY_URL, cmdcode.SUBSCRIPTIONS_URL]
    assert new["resets_at"] == oc_usage._epoch("2027-01-18T04:06:17.000Z") and new["used"] == 0.5


def test_a_failed_period_read_leaves_the_month_usable_with_its_reset_unknown(tmp_path):
    server = Server()
    server.bodies[cmdcode.SUBSCRIPTIONS_URL] = RuntimeError("request failed (TimeoutError)")
    reading = read(server, tmp_path)
    month = windows(reading)["monthly"]
    assert reading["ok"] and month["limit"] == pytest.approx(70.003, abs=0.001)
    assert month["resets_at"] is None and month["reset_semantics"] == "unknown"
    assert reading["notes"] == ["monthly window: period end not reported (request failed (TimeoutError))"]
    server.bodies[cmdcode.SUBSCRIPTIONS_URL] = {"success": True, "data": {"status": "active"}}
    other = read(server, tmp_path, at=NOW + 120)
    assert windows(other)["monthly"]["resets_at"] is None
    assert other["notes"] == ["monthly window: period end not reported"]


@pytest.mark.parametrize("failure,status", [
    (oc_usage.UsageHTTPError(403), "auth_needed"),        # Cloudflare's 1010 refusal is an HTTP 403
    (oc_usage.UsageHTTPError(401), "auth_needed"),
    (oc_usage.UsageHTTPError(500), "unavailable"),
    (RuntimeError("request failed (TimeoutError)"), "unavailable")])
def test_a_refused_or_failed_first_read_is_unknown_and_never_zero(tmp_path, failure, status, capsys):
    server = Server()
    server.bodies[cmdcode.CREDITS_URL] = failure
    reading = read(server, tmp_path)
    assert reading["status"] == status and not reading["ok"] and not reading["stale"]
    assert reading["windows"] == [] and reading["balances"] == [] and reading["observed_at"] is None
    rendered = "\n".join(cmdcode.render_cmdcode(reading))
    assert status in rendered and reading["error"] in rendered
    files = list((tmp_path / "cache").glob("*.json"))
    assert KEY not in rendered + json.dumps(reading) + capsys.readouterr().out + "".join(p.read_text() for p in files)


def test_a_later_failure_goes_stale_with_its_true_age_and_never_as_fresh(tmp_path):
    server = Server()
    good = read(server, tmp_path)
    assert good["ok"] and "STALE" not in "\n".join(cmdcode.render_cmdcode(good))
    server.bodies[cmdcode.CREDITS_URL] = oc_usage.UsageHTTPError(403)
    stale = read(server, tmp_path, at=NOW + 120)
    assert stale["stale"] and stale["status"] == "auth_needed" and not stale["ok"]
    assert stale["observed_at"] == NOW and stale["age_seconds"] == 120 and stale["error"] == "HTTP 403"
    assert [w["used"] for w in stale["windows"]] == [w["used"] for w in good["windows"]]
    rendered = "\n".join(cmdcode.render_cmdcode(stale))
    assert "STALE" in rendered and "Cloudflare 1010" in rendered and "current reading unavailable: HTTP 403" in rendered
    # A window whose reset passed while the meter was unread is unknown, not an old percentage that looks current.
    later = read(server, tmp_path, at=NOW + 4 * HOUR)
    five, week = windows(later)["5h"], windows(later)["weekly"]
    assert five["used"] is None and five["percent_used"] is None and five["remaining"] is None
    assert week["used"] == 2.189892537 and later["age_seconds"] == 4 * HOUR


def test_the_saved_key_is_read_in_memory_and_never_exported(tmp_path, capsys):
    seen = []
    server = Server()
    server.bodies[cmdcode.CREDITS_URL]["secret_extra"] = KEY

    def spy(url, headers):
        seen.append(headers)
        return server(url, headers)

    reading = cmdcode.cmdcode_usage(fetch=spy, credential_get=credential_get, now=NOW, cache_dir=tmp_path / "cache")
    assert reading["account"]["identity"] == "cred_cmd" and reading["account"]["active"] is True
    assert seen[0]["Authorization"] == f"Bearer {KEY}"
    assert seen[0]["User-Agent"].startswith("NEXUS-Harness-Usage/")   # the edge refuses library defaults
    assert reading["capabilities"]["model_families"] == ["commandcode/"]
    assert reading["capabilities"]["at_limit"] == "stop" and reading["capabilities"]["renew"] == "none"
    rendered = "\n".join(cmdcode.render_cmdcode(reading))
    assert "1.12 / 14 credits used" in rendered and "7.98%" in rendered and "31.16 / 70 credits used" in rendered
    files = [p for p in (tmp_path / "cache").iterdir() if p.suffix == ".json"]
    text = json.dumps(reading) + rendered + capsys.readouterr().out + "".join(p.read_text() for p in files)
    assert not any(secret in text for secret in PRIVATE) and "secret_extra" not in text
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
    second = cmdcode.cmdcode_usage(credential_id="cred_cmd_two", credential_get=credential_get, now=NOW,
                                   cache_dir=tmp_path / "cache2", fetch=lambda u, h: server(u, h))
    assert second["account"]["identity"] == "cred_cmd_two" and second["account"]["active"] is False
    missing = cmdcode.cmdcode_usage(credential_get=lambda *a, **k: [], now=NOW, cache_dir=tmp_path / "cache3",
                                    fetch=lambda *a: pytest.fail("No key must mean no provider request"))
    assert missing["status"] == "auth_needed" and missing["windows"] == []


def test_it_reads_no_oftener_than_the_other_readers_and_backs_off_like_them(tmp_path):
    server = Server()
    read(server, tmp_path)
    assert len(server.calls) == 3
    server.calls.clear()
    cached = read(server, tmp_path, at=NOW + 30)
    assert server.calls == [] and cached["ok"] and not cached["stale"]
    assert cached["observed_at"] == NOW and cached["age_seconds"] == 30
    read(server, tmp_path, at=NOW + api.CACHE_TTL + 1)
    assert server.calls == [cmdcode.CREDITS_URL, cmdcode.SUMMARY_URL]
    server.calls.clear()
    server.bodies[cmdcode.SUMMARY_URL] = oc_usage.UsageHTTPError(429, retry_after=120)
    at = NOW + 2 * api.CACHE_TTL + 2
    limited = read(server, tmp_path, at=at)
    assert server.calls == [cmdcode.CREDITS_URL, cmdcode.SUMMARY_URL]
    assert limited["status"] == "rate_limited" and limited["stale"] and limited["retry_at"] == pytest.approx(at + 120)
    server.calls.clear()
    quiet = read(server, tmp_path, at=at + 1)
    assert server.calls == [] and quiet["status"] == "rate_limited"
    assert "provider retry after" in "\n".join(cmdcode.render_cmdcode(quiet))


def write_registry(tmp_path, **changes):
    row = {"provider": "commandcode", "label": "main", "plan": "GOAT",
           "credentials": [{"kind": "opencode", "integration": "commandcode", "id": None}], **changes}
    path = tmp_path / "subscriptions.json"
    path.write_text(json.dumps({"schemaVersion": 1, "accounts": [
        row,
        {"provider": "ledger", "label": "commandcode", "enabled": False, "plan": "GOAT",
         "credentials": [{"kind": "ledger"}],
         "settings": {"providers": ["commandcode"], "limits": {"deepseek/deepseek-v4.1-flash": 100},
                      "windows": [{"id": "5h", "seconds": 18000, "reset": "first_use", "share": .2},
                                  {"id": "weekly", "seconds": 604800, "reset": "first_use", "share": .5},
                                  {"id": "monthly", "anchor": "2026-11-18T04:30:00-05:00", "share": 1}]}}]}))
    return path


def test_the_registry_snapshot_and_focused_usage_take_the_real_meter_and_retire_the_estimate(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(subs.REGISTRY_ENV, str(write_registry(tmp_path)))
    original = cmdcode.cmdcode_usage
    monkeypatch.setattr(cmdcode, "cmdcode_usage", lambda **kwargs: original(
        fetch=Server(), credential_get=credential_get, now=NOW, cache_dir=tmp_path / "cache", **kwargs))
    assert subs.billing_account("commandcode", "cred_cmd") == "commandcode:main"
    snapshot = subs.snapshot(provider="commandcode")
    reading = snapshot["accounts"][0]
    assert reading["id"] == "commandcode:main" and reading["account"]["plan"] == "GOAT"
    assert reading["ok"] and reading["capabilities"]["model_families"] == ["commandcode/"]
    assert reading["capabilities"]["read_usage"] is True and reading["capabilities"]["quota_kind"] == "windows"
    assert reading["provider_data"]["window_statuses"] == {"5h": "ok", "weekly": "ok"}
    assert [w["id"] for w in reading["windows"]] == ["5h", "weekly", "monthly"]
    old = subs.read_usage("ledger:commandcode")
    assert old["status"] == "disabled" and old["windows"] == []
    assert oc_usage.main(["--account", "commandcode:main", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["subscription"]["id"] == "commandcode:main"
    assert [w["id"] for w in payload["subscription"]["windows"]] == ["5h", "weekly", "monthly"]
    assert KEY not in (tmp_path / "subscriptions.json").read_text()


def test_a_failed_meter_never_falls_back_to_the_estimate_that_read_twice_as_used(tmp_path, monkeypatch):
    monkeypatch.setenv(subs.REGISTRY_ENV, str(write_registry(tmp_path)))
    server = Server()
    server.bodies[cmdcode.CREDITS_URL] = oc_usage.UsageHTTPError(403)
    original = cmdcode.cmdcode_usage
    monkeypatch.setattr(cmdcode, "cmdcode_usage", lambda **kwargs: original(
        fetch=server, credential_get=credential_get, now=NOW, cache_dir=tmp_path / "cache", **kwargs))
    reading = subs.read_usage("commandcode:main")
    assert reading["status"] == "auth_needed" and reading["ok"] is False and reading["stale"] is False
    assert reading["windows"] == [] and reading["provider_data"] == {"error_status": 403}
    # A 401 whose prose happens to mention "403" does not trigger the Cloudflare 1010 note.
    fake_401 = {**reading, "error": "HTTP 401 (not 403)", "provider_data": {"error_status": 401}}
    assert "Cloudflare 1010" not in "\n".join(cmdcode.render_cmdcode(fake_401))
    assert reading["capabilities"]["model_families"] == ["commandcode/"]
    assert subs.read_usage("ledger:commandcode")["status"] == "disabled"


def test_the_existing_five_minute_sampler_stores_the_real_windows_not_estimates(tmp_path, monkeypatch):
    raw = read(Server(), tmp_path)
    conn = store.connect(tmp_path / "sample.sqlite")
    launcher = tmp_path / "oc.sh"
    launcher.write_text("# Fixture only.\n")

    def run(argv, **kwargs):
        return type("Done", (), {"stdout": json.dumps({"subscriptions": {"accounts": [raw]}}),
                                 "stderr": "", "returncode": 0})()

    monkeypatch.setattr(quota.subprocess, "run", run)
    monkeypatch.setattr(quota.time, "time", lambda: NOW)
    assert quota.sample(conn, launcher=launcher)["providers"] == {"commandcode": 3}
    rows = conn.execute("SELECT window,unit,used,limit_value,used_percent,resets_at,raw FROM quota_readings "
                        "ORDER BY window").fetchall()
    assert [row["window"] for row in rows] == ["5h", "monthly", "weekly"]
    by = {row["window"]: row for row in rows}
    assert by["5h"]["unit"] == "credits" and by["5h"]["limit_value"] == 14.0
    assert by["monthly"]["used_percent"] == pytest.approx(44.51, abs=0.01) and by["monthly"]["resets_at"] is not None
    assert all(json.loads(row["raw"]).get("estimated") is not True for row in rows)
    conn.close()
