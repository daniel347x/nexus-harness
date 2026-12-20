"""Unit 6 A3 contract test suite (L156 red IDs + F1/R5/R19/L157 proofs).

Real boundaries only (tmp_path, Store.memory(), callable transports, and AST/regex
checks over the repository's A3 production files). Zero live stores, zero live
network, and zero fake modules in sys.modules.
"""
from __future__ import annotations

import ast
import base64
import json
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

from claude_headless import accounts as claude_accounts
from engine.login import schema as login_schema
from engine.store import Store
import oc_usage
import oc_usage_api as api
import oc_usage_cmdcode as cmdcode
import oc_usage_go as go
import oc_usage_grok as grok
import oc_usage_kimi as kimi
import oc_usage_ledger as ledger
import oc_usage_neon as neon
import oc_usage_ollama as ollama
import oc_usage_opendesign as opendesign
import oc_usage_openrouter as openrouter
import oc_usage_zai as zai
import usage_db_store

SCRIPTS_DIR = Path(__file__).resolve().parent
NOW = 1_796_250_000.0

A3_PRODUCTION_FILES = [
    SCRIPTS_DIR / "oc_usage.py",
    SCRIPTS_DIR / "oc_usage_api.py",
    SCRIPTS_DIR / "oc_usage_go.py",
    SCRIPTS_DIR / "oc_usage_ollama.py",
    SCRIPTS_DIR / "oc_usage_cmdcode.py",
    SCRIPTS_DIR / "oc_usage_opendesign.py",
    SCRIPTS_DIR / "oc_usage_kimi.py",
    SCRIPTS_DIR / "oc_usage_zai.py",
    SCRIPTS_DIR / "oc_usage_openrouter.py",
    SCRIPTS_DIR / "oc_usage_grok.py",
    SCRIPTS_DIR / "oc_usage_ledger.py",
    SCRIPTS_DIR / "oc_usage_neon.py",
]

A3_MODULES = [
    oc_usage, api, go, ollama, cmdcode, opendesign, kimi, zai, openrouter, grok, ledger, neon,
]

L157_FORBIDDEN_RE = re.compile(
    r"oc_usage_wake|OC_USAGE_DB|OC_SUBSCRIPTIONS|OC_CHATGPT_ACCOUNTS|CACHE_TTL|BACKOFF_MIN|BACKOFF_MAX|"
    r"_read_locked|fallback_five_hour|CLAUDE_CREDENTIALS|_NATIVE_SCALARS|_TRANSCRIPT_PREFIXES|"
    r"MANUAL_STALE_AFTER|neon-native-quota|neon-manual-calibration|chatgpt-usage-|codex_login|"
    r"_wake_command|save_for_drain|first_read_for_open|signed_in_validation_required|attach_pace|"
    r"OC_USAGE_PACE|def pace_line\b|def balance_pace_line\b|def peak_note\b|_compact_pace|_pace_lines|"
    r"def window_bounds\b|def parse_ledger\b|def _anchor_start\b|_share_used|first_use|"
    r"project_neon_reading|calibrate_reading|_calibration|refresh_native_quota|"
    r"def wake_run\b|def wake_due\b|record_kind|activity-YYYY-MM|ReadOptions|refresh-only|"
    r"email-matched|default_account|cached_quota|removesuffix|spend_cap"
)


def _cred_get_for(integration_id: str, cred_id: str, key: str = "secret-key"):
    def get(route):
        if route == "/api/integration":
            return [{"id": integration_id, "connections": [
                {"id": cred_id, "type": "credential", "label": "Primary", "method": "api"},
            ]}]
        return [{"id": cred_id, "integrationID": integration_id, "active": True, "value": {"key": key}}]
    return get


def _jwt(exp: float) -> str:
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"xx.{body}.yy"


def _make_ledger_db(path: Path, rows: list[tuple[str, str, float, float | None, int]], build_at: float | None = NOW - 60) -> Path:
    db = usage_db_store.connect(path)
    try:
        if build_at is not None:
            db.execute(
                "INSERT INTO builds (started_at, completed_at, since, until, program, receipt) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (build_at - 10, build_at, NOW - 3600, build_at, None, "ok"),
            )
        for idx, (prov, model, ts, usd, known) in enumerate(rows, 1):
            db.execute(
                "INSERT INTO calls (id, session_id, timestamp, provider, model, api_proxy_usd, usage_known) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (f"c{idx}", "s1", ts, prov, model, usd, known),
            )
        db.commit()
    finally:
        db.close()
    return path


GO_OK_BODY = {
    "usage": {
        "rolling": {"percent": 15, "status": "ok", "resetsAt": "2026-12-16T05:00:00Z"},
        "weekly": {"percent": 20, "status": "ok", "resetsAt": "2026-12-22T00:00:00Z"},
        "monthly": {"percent": 25, "status": "ok", "resetsAt": "2027-01-01T00:00:00Z"},
    }
}


# ------------------------------------------------------------------------------------ L156 required IDs

def test_no_cache_flock_backoff_or_wake_claim(tmp_path):
    """Every meter read goes directly to the provider with zero caches, locks, backoffs, or wake claims."""
    assert not (SCRIPTS_DIR / "oc_usage_wake.py").exists()
    assert not (SCRIPTS_DIR / "oc_neon_statusline.py").exists()

    for retired_attr in (
        "CACHE_TTL", "BACKOFF_MIN", "BACKOFF_MAX", "STATE_DIR",
        "_read_locked", "_locked", "_save", "_cached", "_fresh", "_read_state",
    ):
        assert not hasattr(api, retired_attr), f"oc_usage_api must not expose {retired_attr}"

    for retired_kw in ("cache_dir", "force", "wake", "renew", "force_refresh"):
        with pytest.raises(TypeError, match="retired"):
            api.read_provider("opencode-go", **{retired_kw: True})

    for spec in api.PROVIDERS.values():
        assert "cache" not in spec and "wake" not in spec

    # Repeated direct reads invoke fetch every time with zero disk state written.
    calls = []

    def fetch(url, headers):
        calls.append(url)
        return GO_OK_BODY

    r1 = api.read_provider("opencode-go", fetch=fetch, credential_get=_cred_get_for("opencode-go", "cred_go"), now=NOW)
    r2 = api.read_provider("opencode-go", fetch=fetch, credential_get=_cred_get_for("opencode-go", "cred_go"), now=NOW + 1)
    assert r1["ok"] is True and r2["ok"] is True
    assert len(calls) == 2
    assert list(tmp_path.iterdir()) == []


def test_failure_named_not_swallowed(tmp_path):
    """Failures across all A3 meters return explicit not_known/auth_needed naming the failure."""
    # 1. Generic API-key meter HTTP failure
    go_fail = api.read_provider(
        "opencode-go",
        fetch=lambda u, h: (_ for _ in ()).throw(api.UsageHTTPError(503)),
        credential_get=_cred_get_for("opencode-go", "cred_go"),
        now=NOW,
    )
    assert go_fail["ok"] is False and go_fail["status"] == "not_known" and "HTTP 503" in go_fail["error"]

    # 2. OpenRouter /credits failure recorded explicitly beside /key facts
    or_res = openrouter._read_endpoints(
        lambda url, headers: (
            {"data": {"label": "k", "usage": 1.0, "limit": 10.0, "limit_remaining": 9.0}}
            if url == openrouter.KEY_URL
            else (_ for _ in ()).throw(api.UsageHTTPError(403))
        ),
        openrouter._headers("secret"),
    )
    assert or_res["credits"] is None and or_res["credits_error"] is not None
    assert or_res["credits_error"]["status"] == 403

    # 3. Open Design SUMMARY_URL failure reports explicit wallet not known
    def od_fetch(url, headers):
        if url == opendesign.CURRENT_URL:
            return {"workspaceId": "ws_1"}
        if "funding-check" in url:
            return {
                "schemaVersion": 1, "modelId": opendesign.MODEL, "generatedAt": "2026-12-15T00:00:00Z",
                "workspaceId": "ws_1", "workspaceMemberId": "wm_1",
                "funding": "coding_plan", "fundingCheck": "available", "modelCovered": True,
                "codingPlan": {
                    "workspaceId": "ws_1", "eligible": True, "tier": "max", "generatedAt": "2026-12-15T00:00:00Z",
                    "windows": [{
                        "policyId": "p1", "durationSeconds": 18000, "resetMode": "activity_triggered",
                        "usedCredits": 10, "remainingCredits": 90, "limitCredits": 100,
                    }],
                },
            }
        raise api.UsageHTTPError(502)

    od_body = opendesign._fetch_billing(od_fetch, {"Authorization": "Bearer k"})
    assert "not known" in od_body["summary_error"] and "HTTP 502" in od_body["summary_error"]

    # 4. Ledger sqlite3.Error fails visibly
    corrupt = tmp_path / "corrupt.sqlite"
    corrupt.write_bytes(b"not a sqlite database")
    led_fail = ledger.ledger_usage("test", {"providers": ["xai"]}, now=NOW, path=corrupt)
    assert led_fail["ok"] is False and led_fail["status"] == "not_known" and "usage ledger read failed" in led_fail["error"]

    # 5. Neon host failure fails visibly as not_known
    neon_fail = neon.neon_usage(
        now=NOW,
        run=lambda: (_ for _ in ()).throw(neon.HostUnavailableError("host down")),
        login_account=lambda: {"identity": None, "label": "neon:unknown"},
    )
    assert neon_fail["ok"] is False and neon_fail["status"] == "not_known" and "host down" in neon_fail["error"]


def test_kimi_undeclared_window_not_guessed_five_hours():
    """Kimi legacy windows without a provider-declared duration are skipped/rejected, never guessed as 5h."""
    body_undeclared_only = {
        "usage": {"detail": {"used": 40, "limit": 100, "remaining": 60}},
    }
    with pytest.raises(api.ProviderError, match="no recognizable quota windows"):
        kimi.parse_kimi(body_undeclared_only)

    body_with_known_plus_undeclared = {
        "usages": {"limit_7d": {"used_ratio": 0.25, "reset_time": "2026-12-20T00:00:00Z"}},
        "limits": [{"detail": {"used": 40, "limit": 100, "remaining": 60}}],
    }
    parsed = kimi.parse_kimi(body_with_known_plus_undeclared)
    assert [w["id"] for w in parsed["windows"]] == ["weekly"]
    assert any("duration not declared" in note for note in parsed["notes"])


def test_no_attach_pace_or_pace_line_projections():
    """Zero pace_line, balance_pace_line, peak_note, _pace_lines, or attach_pace symbols exist in A3."""
    forbidden = ("pace_line", "balance_pace_line", "peak_note", "_pace_lines", "attach_pace")
    for mod in A3_MODULES:
        for attr in forbidden:
            assert not hasattr(mod, attr), f"{mod.__name__} must not define {attr}"

    reading = api.read_provider(
        "opencode-go",
        fetch=lambda u, h: GO_OK_BODY,
        credential_get=_cred_get_for("opencode-go", "cred_go"),
        now=NOW,
    )
    assert reading["ok"] is True
    assert all("pace" not in w for w in reading["windows"])


def test_ledger_shows_recorded_spend_only_no_first_use_or_percent_synthesis(tmp_path, monkeypatch):
    """Ledger reads usage.sqlite strictly read-only, sums recorded spend only, and ignores OC_USAGE_DB."""
    for retired in ("window_bounds", "parse_ledger", "_anchor_start", "_share_used", "STALE_AFTER", "wake_due", "wake_run"):
        assert not hasattr(ledger, retired), f"oc_usage_ledger must not define {retired}"

    monkeypatch.setenv("OC_USAGE_DB", str(tmp_path / "ignored.sqlite"))
    assert ledger.db_path() == Path.home() / ".local/state/opencode-companion/usage.sqlite"

    db_file = _make_ledger_db(
        tmp_path / "usage.sqlite",
        [
            ("opencode-go", "deepseek-v4.1-flash", NOW - 120, 1.25, 1),
            ("opencode-go", "deepseek-v4.1-flash", NOW - 60, 0.75, 1),
            ("opencode-go", "deepseek-v4.1-flash", NOW - 30, None, 1),
        ],
        build_at=NOW - 10,
    )
    res = ledger.ledger_usage("go-plan", {"providers": ["opencode-go"]}, since=NOW - 300, until=NOW, now=NOW, path=db_file)
    assert res["ok"] is True and res["windows"] == [] and res["balances"] == []
    period = res["provider_data"]["periods"]["range"]
    assert period["total_usd"] == pytest.approx(2.0)
    assert period["total_calls"] == 3
    assert period["unpriced_calls"] == 1
    assert res["provider_data"]["last_build_at"] == NOW - 10
    assert res["stale"] is False


def test_cmdcode_fetches_subscriptions_without_previous_cache_skip():
    """Command Code fetches /v1/billing/subscriptions directly every time and fails closed without /v1/usage/summary."""
    billing = {
        "credits": {"monthlyCredits": 800, "purchasedCredits": 0, "freeCredits": 0},
        "windowLimits": {
            "fiveHour": {"used": 20, "cap": 100, "exceeded": False, "resetAt": int((NOW + 3600) * 1000)},
            "weekly": {"used": 50, "cap": 500, "exceeded": False, "resetAt": int((NOW + 86400) * 1000)},
        },
    }
    summary = {"totalMonthlyCredits": 200, "periodStart": "2026-12-01T00:00:00Z"}
    subscription = {"data": {"currentPeriodEnd": "2027-01-01T00:00:00Z"}}
    urls_seen: list[str] = []

    def fetch(url, headers):
        urls_seen.append(url)
        if url == cmdcode.CREDITS_URL:
            return billing
        if url == cmdcode.SUMMARY_URL:
            return summary
        if url == cmdcode.SUBSCRIPTIONS_URL:
            return subscription
        raise AssertionError(url)

    r1 = api.read_provider("commandcode", fetch=fetch, credential_get=_cred_get_for("commandcode", "cred_cc"), now=NOW)
    r2 = api.read_provider("commandcode", fetch=fetch, credential_get=_cred_get_for("commandcode", "cred_cc"), now=NOW + 5)
    assert r1["ok"] is True and r2["ok"] is True
    assert urls_seen.count(cmdcode.SUBSCRIPTIONS_URL) == 2
    assert [w["id"] for w in r1["windows"]] == ["5h", "weekly", "monthly"]

    # Missing/failed /v1/usage/summary MUST fail closed (never drop monthly)
    def fetch_no_summary(url, headers):
        if url == cmdcode.CREDITS_URL:
            return billing
        if url == cmdcode.SUMMARY_URL:
            raise api.UsageHTTPError(500)
        return subscription

    r_fail = api.read_provider("commandcode", fetch=fetch_no_summary, credential_get=_cred_get_for("commandcode", "cred_cc"), now=NOW)
    assert r_fail["ok"] is False and r_fail["status"] == "not_known"


def test_neon_no_project_neon_reading_or_calibration():
    """Neon has zero projection, calibration, or local state-file machinery and reads strictly from host quota_read."""
    for retired in (
        "NATIVE_STATE", "NATIVE_INTERVAL", "MIN_WAKE_INTERVAL", "native_state",
        "refresh_native_quota", "save_for_drain", "first_read_for_open",
        "signed_in_validation_required", "project_neon_reading", "MANUAL_STALE_AFTER",
        "import_manual_reading", "calibrate_reading", "_calibration", "parse_neon",
    ):
        assert not hasattr(neon, retired), f"oc_usage_neon must not define {retired}"

    live_payload = {
        "command": {
            "data": {
                "plan_tier": "Ultra",
                "groups": [{
                    "name": "Gemini Models",
                    "buckets": [
                        {"window": "5h", "remaining_fraction": 0.8, "reset_time": "2026-12-16T05:00:00Z"},
                        {"window": "weekly", "remaining_fraction": 0.6, "reset_time": "2026-12-22T00:00:00Z"},
                    ],
                }],
            }
        }
    }
    res = neon.neon_usage(
        now=NOW,
        run=lambda: live_payload,
        login_account=lambda: {"identity": "a" * 16, "label": "neon:personal"},
    )
    assert res["ok"] is True and res["status"] == "ok" and res["stale"] is False
    assert [(w["id"], round(w["percent_used"], 1)) for w in res["windows"]] == [("5h", 20.0), ("weekly", 40.0)]


def test_one_turn_birth_has_no_close_on_done(tmp_path):
    """R19 oc_usage_grok.refresh fails closed without check_in_s, dispatches one rowed worker with close_on_done=0, then reads live."""
    # Fail closed on a private seat_roles.toml omitting "oc_usage_grok.refresh" (zero code default)
    missing_roles = tmp_path / "seat_roles_missing.toml"
    missing_roles.write_text("[check_in_s]\nworker = 3600\n", encoding="utf-8")
    with pytest.raises(api.ProviderError, match="grok_refresh_check_in_s_not_configured"):
        grok.refresh(
            seat_roles_path=missing_roles,
            dispatch=lambda **kw: pytest.fail("must not dispatch without check_in_s"),
        )

    roles = tmp_path / "seat_roles.toml"
    roles.write_text('[check_in_s]\n"oc_usage_grok.refresh" = 300\n', encoding="utf-8")
    dispatched: list[dict] = []

    def fake_dispatch(**kwargs):
        dispatched.append(kwargs)
        return {"session": "ses_r19_1", "message_id": 99, "key": kwargs["m1_key"], "deduped": False}

    def cred_get(route):
        if route == "/api/integration":
            return [{"id": "xai", "connections": [{"id": "cred_xai_1", "type": "credential", "label": "Sub", "method": "oauth"}]}]
        return [{"id": "cred_xai_1", "integrationID": "xai", "value": {"type": "oauth", "access": "tok-xai", "expires": int((NOW + 3600) * 1000)}}]

    res = grok.refresh(
        seat_roles_path=roles,
        dispatch=fake_dispatch,
        fetch=lambda u, h: {"config": {"creditUsagePercent": 12.1, "billingPeriodEnd": "2026-12-20T00:00:00Z"}},
        credential_get=cred_get,
        now=NOW,
    )
    assert len(dispatched) == 1
    call = dispatched[0]
    assert call["engine"] == "opencode" and call["role"] == "worker"
    assert call["close_on_done"] == 0 and call["no_wait"] is True
    assert call["model"] == grok.REFRESH_MODEL and call["requested_model"] == grok.REFRESH_MODEL
    assert call["dispatch_args"] == {"launcher": "oc_usage_grok.refresh", "check_in_s": 300}
    assert res["ok"] is True and res["dispatched_session"] == "ses_r19_1"
    assert res["reading"]["windows"][0]["percent_used"] == 13


def test_no_main_label_for_unlabelled_account():
    """Unlabelled accounts use their credential identity or 'not recorded', never 'main' or 'default'."""
    assert api.account_label({}) == "not recorded"
    assert api.account_label({"label": None, "identity": None}) == "not recorded"
    assert api.account_label({"label": None, "identity": "cred_abc"}) == "cred_abc"
    assert api.account_label({"label": "work", "identity": "cred_abc"}) == "work"

    reading = api.read_provider(
        "opencode-go",
        fetch=lambda u, h: GO_OK_BODY,
        credential_get=_cred_get_for("opencode-go", "cred_go_99"),
        now=NOW,
    )
    assert reading["account"]["label"] is None
    assert reading["id"] == "opencode-go:cred_go_99"
    rendered = "\n".join(go.render_go(reading))
    assert "cred_go_99" in rendered and "main" not in rendered and "default" not in rendered


# ------------------------------------------------------------------------------------ Additional C5 proofs

def test_f1_claude_bound_profile_usage_and_room_login_selection(tmp_path):
    """F1 Claude reads exact same token bytes for profile+usage, verifies scope & Room.login_selection, fails loudly on missing registry."""
    store = Store.memory()
    login_schema.ensure(store)
    with pytest.raises(FileNotFoundError):
        oc_usage.account_usage(None, registry_path=tmp_path / "missing-claude.json", store=store)

    folder = tmp_path / ".claude-work"
    folder.mkdir()
    (folder / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"accessToken": "bound-tok"}}), encoding="utf-8")
    reg_path = tmp_path / "claude-accounts.json"
    reg_path.write_text(json.dumps({
        "emails": {"work": "work@example.test"},
        "directories": [str(folder)],
        "scopes": {"work": "acct-1/org-1"},
        "folders": {"work": str(folder)},
    }), encoding="utf-8")

    def runner(argv, env=None, capture_output=True, text=True):
        return SimpleNamespace(returncode=0, stdout=json.dumps({
            "loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
            "email": "work@example.test", "subscriptionType": "max_20x",
        }), stderr="")

    seen: list[tuple[str, str]] = []

    def fetch_ok(url, headers):
        seen.append((url, headers["Authorization"]))
        if url == claude_accounts.CLAUDE_PROFILE_URL:
            return 200, {"account": {"uuid": "acct-1", "email": "work@example.test"}, "organization": {"uuid": "org-1"}}
        return 200, {"seven_day": {"utilization": 25.0, "resets_at": "2026-12-20T00:00:00Z"}}

    claude_accounts.commit_selection(
        {
            "label": "work",
            "config_dir": str(folder),
            "identity": claude_accounts.email_identity("work@example.test"),
            "scope": "acct-1/org-1",
        },
        expected_version=0,
        store=store,
        registry_file=reg_path,
        auth_reader=lambda cfg: claude_accounts.auth_status(cfg, runner=runner),
        profile_reader=lambda cfg, *, login_expires_at: claude_accounts.read_provider_profile(
            cfg, login_expires_at=login_expires_at, fetch=fetch_ok,
        ),
        now=NOW,
    )
    seen.clear()

    ok_res = oc_usage.account_usage(None, fetch=fetch_ok, now=NOW, registry_path=reg_path, store=store, auth_runner=runner)
    assert ok_res["ok"] is True and ok_res["account"]["label"] == "work" and ok_res["account"]["active"] is True
    assert seen == [
        (claude_accounts.CLAUDE_PROFILE_URL, "Bearer bound-tok"),
        (claude_accounts.CLAUDE_USAGE_URL, "Bearer bound-tok"),
    ]

    # Scope mismatch must fail closed as not_known
    def fetch_bad_scope(url, headers):
        if url == claude_accounts.CLAUDE_PROFILE_URL:
            return 200, {"account": {"uuid": "acct-1", "email": "work@example.test"}, "organization": {"uuid": "org-OTHER"}}
        return 200, {"seven_day": {"utilization": 25.0, "resets_at": "2026-12-20T00:00:00Z"}}

    bad_res = oc_usage.account_usage(None, fetch=fetch_bad_scope, now=NOW, registry_path=reg_path, store=store, auth_runner=runner)
    assert bad_res["ok"] is False and bad_res["status"] == "not_known" and "scope mismatch" in bad_res["error"]
    store.close()


def test_r5_fail_closed_pool_parsers():
    """R5 DeepSeek pool parsers (go, ollama, cmdcode, opendesign) enforce every locked F3 fail-closed rule."""
    # OpenCode Go: missing/null/unrecognized status or bool/out-of-range percent
    base_go = {
        "rolling": {"percent": 10, "status": "ok"},
        "weekly": {"percent": 20, "status": "ok"},
        "monthly": {"percent": 30, "status": "ok"},
    }
    assert len(go.parse_go({"usage": base_go})["windows"]) == 3
    for bad in (
        {**base_go, "rolling": {"percent": 10}},
        {**base_go, "weekly": {"percent": 20, "status": None}},
        {**base_go, "monthly": {"percent": 30, "status": "mystery"}},
        {**base_go, "rolling": {"percent": True, "status": "ok"}},
        {**base_go, "rolling": {"percent": 101, "status": "ok"}},
    ):
        with pytest.raises(api.ProviderError):
            go.parse_go({"usage": bad})

    # Ollama Cloud: bool, null, half-legacy, balance > allowance, out-of-range percent
    for bad in (
        {"included": {"allowance_usd": True, "balance_usd": 10}},
        {"included": {"allowance_usd": 50, "balance_usd": 60}},
        {"included": {"session": {"remaining_percent": 50}, "weekly": None}},
        {"included": {"session": {"remaining_percent": True}, "weekly": {"remaining_percent": 50}}},
        {"included": {"session": {"remaining_percent": 105}, "weekly": {"remaining_percent": 50}}},
    ):
        with pytest.raises(api.ProviderError):
            ollama.parse_ollama(bad)

    # Command Code: missing summary or bool cap/used
    base_cc = {
        "billing": {
            "credits": {"monthlyCredits": 100},
            "windowLimits": {
                "fiveHour": {"used": 10, "cap": 100, "exceeded": False},
                "weekly": {"used": 20, "cap": 200, "exceeded": False},
            },
        },
        "summary": {"totalMonthlyCredits": 50},
    }
    with pytest.raises(api.ProviderError):
        cmdcode.parse_cmdcode({**base_cc, "summary": None})
    with pytest.raises(api.ProviderError):
        cmdcode.parse_cmdcode({
            **base_cc,
            "billing": {
                "credits": {"monthlyCredits": 100},
                "windowLimits": {
                    "fiveHour": {"used": True, "cap": 100, "exceeded": False},
                    "weekly": {"used": 20, "cap": 200, "exceeded": False},
                },
            },
        })

    # Open Design: bound_to_opencode_key=False default on control-key reads; rejects unknown fundingCheck / null modelCovered / wrong schemaVersion
    valid_od = {
        "funding": {
            "schemaVersion": 1, "modelId": opendesign.MODEL, "generatedAt": "2026-12-15T00:00:00Z",
            "funding": "coding_plan", "fundingCheck": "available", "modelCovered": True,
            "codingPlan": {
                "eligible": True, "tier": "max", "generatedAt": "2026-12-15T00:00:00Z",
                "windows": [{
                    "policyId": "p1", "durationSeconds": 18000, "resetMode": "activity_triggered",
                    "usedCredits": 10, "remainingCredits": 90, "limitCredits": 100,
                }],
            },
        },
    }
    parsed_od = opendesign.parse_opendesign(valid_od)
    assert parsed_od["provider_data"]["bound_to_opencode_key"] is False
    for mut in (
        {"schemaVersion": 2},
        {"fundingCheck": "unknown"},
        {"modelCovered": None},
    ):
        with pytest.raises(api.ProviderError):
            opendesign.parse_opendesign({"funding": {**valid_od["funding"], **mut}})


def test_chatgpt_direct_read_without_codex_login_write(tmp_path):
    """ChatGPT direct read never mutates auth.json or writes lock/journal/cache files."""
    home = tmp_path / "codex-home"
    home.mkdir()
    auth = home / "auth.json"
    auth.write_text(json.dumps({
        "auth_mode": "chatgpt",
        "tokens": {"access_token": _jwt(NOW + 3600), "refresh_token": "never-rotate", "account_id": "acct-1"},
    }), encoding="utf-8")
    before = auth.read_bytes()

    # 401 returns auth_needed cleanly without writing anything to disk
    res = oc_usage.chatgpt_usage(
        fetch=lambda u, h: (_ for _ in ()).throw(oc_usage.UsageHTTPError(401)),
        auth_path=auth,
        now=NOW,
    )
    assert res["ok"] is False and res["status"] == "auth_needed" and "codex login" in res["error"]
    assert auth.read_bytes() == before
    assert list(home.iterdir()) == [auth]


def test_unit6_l157_forbidden_patterns_absent_from_all_a3_files():
    """Verify zero Unit 6 L157 forbidden symbols/patterns across every A3 production file and valid AST."""
    assert not (SCRIPTS_DIR / "oc_usage_wake.py").exists()
    assert not (SCRIPTS_DIR / "oc_neon_statusline.py").exists()

    hits: list[str] = []
    for path in A3_PRODUCTION_FILES:
        text = path.read_text(encoding="utf-8")
        ast.parse(text, filename=str(path))
        for lineno, line in enumerate(text.splitlines(), 1):
            match = L157_FORBIDDEN_RE.search(line)
            if match:
                hits.append(f"{path.name}:{lineno}: {match.group(0)}")
    assert hits == [], f"L157 forbidden patterns found: {hits}"
