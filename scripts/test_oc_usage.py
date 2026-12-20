"""Offline stateless tests for rebuilt oc_usage.py (F1 Claude, direct ChatGPT, clean CLI).

Zero network, zero live stores, zero sys.modules fakes: uses tmp_path, Store.memory(),
callable transports, and a test-named ChatGPT registry double (Wave 21 seam before A4 join).
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import io
import json
from pathlib import Path
from types import SimpleNamespace
import urllib.error

import pytest

from claude_headless import accounts as claude_accounts
from engine.login import schema as login_schema
from engine.room import Room
from engine.store import Store
import oc_usage

NOW = 1_792_200_000.0
SECRET_CLAUDE_TOKEN = "sk-ant-oat-fixture-secret-token"
SECRET_CODEX_TOKEN = "codex-fixture-secret-token"

CLAUDE_PAYLOAD = {
    "seven_day": {"utilization": 53.0, "resets_at": "2026-10-18T21:00:00+00:00"},
    "seven_day_opus": None,
    "extra_usage": {"is_enabled": False},
    "limits": [
        {"kind": "weekly_all", "percent": 53, "resets_at": "2026-10-18T21:00:00+00:00", "scope": None},
        {
            "kind": "weekly_scoped",
            "percent": 9,
            "resets_at": "2026-10-18T21:00:00+00:00",
            "scope": {"model": {"id": None, "display_name": "Fable"}, "surface": None},
        },
    ],
    "weekly_scoped_shares": [{"limit_index": 1, "used_percent_of_weekly": 5, "allowance_percent_of_weekly": 50}],
}

WHAM_PAYLOAD = {
    "plan_type": "promax",
    "rate_limit": {
        "allowed": True,
        "limit_reached": False,
        "secondary_window": None,
        "primary_window": {"used_percent": 17, "limit_window_seconds": 604800, "reset_at": 1792682884},
    },
    "additional_rate_limits": None,
    "model_usage": {"gpt-6-astra": {"available": True, "available_at": None}},
}


def _jwt(exp: float) -> str:
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"xx.{body}.yy"


def _write_claude_folder(folder: Path, token: str = SECRET_CLAUDE_TOKEN) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {"accessToken": token}}),
        encoding="utf-8",
    )
    return folder


def _write_claude_registry(tmp_path: Path, entries: dict[str, tuple[str, Path, str]]) -> Path:
    """entries: label -> (email, folder, scope)"""
    reg = {
        "emails": {lbl: email for lbl, (email, _, _) in entries.items()},
        "directories": [str(folder) for _, (_, folder, _) in entries.items()],
        "scopes": {lbl: scope for lbl, (_, _, scope) in entries.items()},
        "folders": {lbl: str(folder) for lbl, (_, folder, _) in entries.items()},
    }
    path = tmp_path / "claude-accounts.json"
    path.write_text(json.dumps(reg), encoding="utf-8")
    return path


def _auth_runner_for(folder_to_email: dict[str, str], *, plan: str = "max_20x", logged_in: bool = True):
    def runner(argv, env=None, capture_output=True, text=True):
        cfg = (env or {}).get("CLAUDE_CONFIG_DIR")
        email = folder_to_email.get(str(cfg))
        payload = {
            "loggedIn": logged_in and email is not None,
            "authMethod": "claude.ai",
            "apiProvider": "firstParty",
            "email": email,
            "accountId": "acct-1",
            "subscriptionType": plan,
            "loginExpiresAt": "2027-01-01T00:00:00Z",
        }
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
    return runner


def _bound_fetch(profile_by_token: dict[str, dict], usage_by_token: dict[str, tuple[int, object]], seen: list | None = None):
    def fetch(url, headers):
        tok = headers["Authorization"].removeprefix("Bearer ")
        if seen is not None:
            seen.append((url, tok))
        if url == claude_accounts.CLAUDE_PROFILE_URL:
            prof = profile_by_token.get(tok)
            if prof is None:
                return 401, {"error": "unauthorized"}
            return 200, prof
        if url == claude_accounts.CLAUDE_USAGE_URL:
            return usage_by_token.get(tok, (500, {"error": "unexpected"}))
        raise AssertionError(f"unexpected URL {url}")
    return fetch


def _profile(email: str, acct_uuid: str, org_uuid: str) -> dict:
    return {
        "account": {"uuid": acct_uuid, "email": email},
        "organization": {"uuid": org_uuid},
    }


def _store_with_selection(reg_path: Path, label: str, folder: Path, email: str, scope: str, fetch, runner) -> Store:
    store = Store.memory()
    login_schema.ensure(store)
    target = {
        "label": label,
        "config_dir": str(folder),
        "identity": claude_accounts.email_identity(email),
        "scope": scope,
    }
    claude_accounts.commit_selection(
        target,
        expected_version=0,
        store=store,
        registry_file=reg_path,
        auth_reader=lambda cfg: claude_accounts.auth_status(cfg, runner=runner),
        profile_reader=lambda cfg, *, login_expires_at: claude_accounts.read_provider_profile(
            cfg, login_expires_at=login_expires_at, fetch=fetch,
        ),
        now=NOW,
    )
    return store


def _codex_home(tmp_path: Path, name: str, exp: float, account_id: str = "acct-1") -> Path:
    folder = tmp_path / name
    folder.mkdir(parents=True, exist_ok=True)
    token = _jwt(exp)
    (folder / "auth.json").write_text(
        json.dumps({
            "auth_mode": "chatgpt",
            "tokens": {"access_token": token, "refresh_token": SECRET_CODEX_TOKEN, "account_id": account_id},
        }),
        encoding="utf-8",
    )
    return folder


# Test-named registry double (DECISION [ap:95BZJ7] §2(2); zero sys.modules fakes)
class _TestChatGPTRegistryError(RuntimeError):
    pass


@dataclass(frozen=True)
class _TestChatGPTAccount:
    label: str
    codex_home: Path
    credential_id: str | None = None

    @property
    def auth_path(self) -> Path:
        return self.codex_home / "auth.json"


class _TestChatGPTAccountsDouble:
    RegistryError = _TestChatGPTRegistryError

    def __init__(self, *, active: dict | None = None, listing: dict | None = None, listing_error: str | None = None):
        self._active = active or {"known": False, "credential_id": None, "credential_label": None, "detail": "stub"}
        self._listing = listing
        self._listing_error = listing_error

    def load_registry(self, path=None):
        if path is None or not Path(path).exists():
            raise _TestChatGPTRegistryError(f"no ChatGPT account registry at {path}")
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except ValueError:
            raise _TestChatGPTRegistryError(f"the ChatGPT account registry {path} is not valid JSON") from None
        if not isinstance(raw, dict):
            raise _TestChatGPTRegistryError("registry must be a JSON object")
        return {
            lbl: _TestChatGPTAccount(lbl, Path(row["codex_home"]), row.get("opencode_credential_id"))
            for lbl, row in raw.items()
        }

    def account_for_label(self, label: str, path=None):
        reg = self.load_registry(path)
        if label not in reg:
            raise _TestChatGPTRegistryError(f"{label} is not a configured ChatGPT account")
        return reg[label]

    def opencode_active(self, get=None, timeout=10):
        return self._active

    def active_binding(self, registry, active):
        cred = active.get("credential_id") if active.get("known") else None
        lbl = next((a.label for a in registry.values() if cred and a.credential_id == cred), None)
        return {
            "known": bool(active.get("known")),
            "credential_id": cred,
            "credential_label": active.get("credential_label") if active.get("known") else None,
            "label": lbl,
            "detail": active.get("detail"),
        }

    def account_stamp(self, account=None, active=None, registry=None, detail=None):
        active = active or {"known": False, "credential_id": None, "credential_label": None, "detail": detail}
        bound = self.active_binding(registry or {}, active)
        if not active.get("known"):
            state, text = None, detail or f"active account UNKNOWN — {active.get('detail')}"
        elif account is None:
            state, text = None, detail or "no configured account was read"
        elif account.credential_id is None:
            state, text = None, "active match UNKNOWN — no opencode_credential_id"
        elif account.credential_id == bound["credential_id"]:
            state, text = True, f"OpenCode reports credential {account.credential_id} as active"
        else:
            state, text = False, f"OpenCode's active credential is {bound['credential_id']}"
        return {
            "label": account.label if account else None,
            "codex_home": str(account.codex_home) if account else None,
            "opencode_credential_id": account.credential_id if account else None,
            "active": state,
            "active_credential_id": bound["credential_id"],
            "active_credential_label": bound["credential_label"],
            "active_label": bound["label"],
            "detail": text,
        }

    def list_accounts(self, path=None, get=None, timeout=10):
        if self._listing_error:
            raise _TestChatGPTRegistryError(self._listing_error)
        return self._listing


# ------------------------------------------------------------------------------------ F1 Claude tests

def test_f1_claude_bound_read_renders_fable_opus_and_never_leaks_token(tmp_path):
    work_dir = _write_claude_folder(tmp_path / ".claude-work", SECRET_CLAUDE_TOKEN)
    reg_path = _write_claude_registry(tmp_path, {"work": ("work@example.test", work_dir, "acct-w/org-w")})
    seen = []
    fetch = _bound_fetch(
        {SECRET_CLAUDE_TOKEN: _profile("work@example.test", "acct-w", "org-w")},
        {SECRET_CLAUDE_TOKEN: (200, CLAUDE_PAYLOAD)},
        seen=seen,
    )
    runner = _auth_runner_for({str(work_dir): "work@example.test"})
    store = _store_with_selection(reg_path, "work", work_dir, "work@example.test", "acct-w/org-w", fetch, runner)
    seen.clear()

    reading = oc_usage.account_usage(None, fetch=fetch, now=NOW, registry_path=reg_path, store=store, auth_runner=runner)
    assert reading["ok"] is True and reading["status"] == "ok" and reading["stale"] is False
    assert [url for url, _ in seen] == [claude_accounts.CLAUDE_PROFILE_URL, claude_accounts.CLAUDE_USAGE_URL]
    assert {tok for _, tok in seen} == {SECRET_CLAUDE_TOKEN}
    assert reading["account"]["label"] == "work" and reading["account"]["active"] is True
    assert reading["account"]["scope"] == "acct-w/org-w"
    assert [w["label"] for w in reading["windows"]] == ["weekly", "Fable weekly"]
    assert reading["windows"][1]["allowance_percent_of_weekly"] == 50 and not reading["opus_separate"]
    assert reading["metrics"]["seven_day_utilization"] == pytest.approx(0.53)

    text = "\n".join(oc_usage.render(reading, None))
    assert "Fable weekly" in text and "9%" in text and "Opus: no separate limit" in text
    assert "selected for new work" in text
    assert SECRET_CLAUDE_TOKEN not in text and SECRET_CLAUDE_TOKEN not in json.dumps(reading)
    store.close()


def test_f1_claude_five_hour_and_older_seven_day_payload(tmp_path):
    work_dir = _write_claude_folder(tmp_path / ".claude-work", "tok-1")
    reg_path = _write_claude_registry(tmp_path, {"work": ("work@example.test", work_dir, "acct-1/org-1")})
    payload = {
        "seven_day": {"utilization": 42.0, "resets_at": "2026-10-18T21:00:00+00:00"},
        "five_hour": {"utilization": 12.5, "resets_at": "2026-10-18T20:00:00+00:00"},
    }
    fetch = _bound_fetch(
        {"tok-1": _profile("work@example.test", "acct-1", "org-1")},
        {"tok-1": (200, payload)},
    )
    runner = _auth_runner_for({str(work_dir): "work@example.test"})
    store = Store.memory()
    login_schema.ensure(store)

    reading = oc_usage.account_usage("work", fetch=fetch, now=NOW, registry_path=reg_path, store=store, auth_runner=runner)
    assert reading["ok"] is True
    assert [(w["kind"], w["percent"]) for w in reading["windows"]] == [("seven_day", 42.0), ("five_hour", 12.5)]
    text = "\n".join(oc_usage.render(reading, None))
    assert "five-hour" in text and "12.5%" in text
    store.close()


def test_f1_claude_rejects_scope_mismatch_and_email_mismatch_as_not_known(tmp_path):
    work_dir = _write_claude_folder(tmp_path / ".claude-work", "tok-1")
    reg_path = _write_claude_registry(tmp_path, {"work": ("work@example.test", work_dir, "acct-w/org-expected")})
    runner = _auth_runner_for({str(work_dir): "work@example.test"})
    store = Store.memory()
    login_schema.ensure(store)

    wrong_scope_fetch = _bound_fetch(
        {"tok-1": _profile("work@example.test", "acct-w", "org-WRONG")},
        {"tok-1": (200, CLAUDE_PAYLOAD)},
    )
    res_scope = oc_usage.account_usage("work", fetch=wrong_scope_fetch, now=NOW, registry_path=reg_path, store=store, auth_runner=runner)
    assert res_scope["ok"] is False and res_scope["status"] == "not_known"
    assert "scope mismatch" in res_scope["error"]

    wrong_email_fetch = _bound_fetch(
        {"tok-1": _profile("other@example.test", "acct-w", "org-expected")},
        {"tok-1": (200, CLAUDE_PAYLOAD)},
    )
    res_email = oc_usage.account_usage("work", fetch=wrong_email_fetch, now=NOW, registry_path=reg_path, store=store, auth_runner=runner)
    assert res_email["ok"] is False and res_email["status"] == "not_known"
    assert "email identity" in res_email["error"]
    store.close()


def test_f1_claude_missing_registry_fails_loudly_and_missing_selection_is_not_known(tmp_path):
    store = Store.memory()
    login_schema.ensure(store)
    with pytest.raises(FileNotFoundError):
        oc_usage.account_usage(None, registry_path=tmp_path / "missing.json", store=store)

    work_dir = _write_claude_folder(tmp_path / ".claude-work", "tok-1")
    reg_path = _write_claude_registry(tmp_path, {"work": ("work@example.test", work_dir, "acct-w/org-w")})
    res = oc_usage.account_usage(
        None,
        fetch=lambda *a: pytest.fail("must not fetch without login_selection"),
        now=NOW,
        registry_path=reg_path,
        store=store,
    )
    assert res["ok"] is False and res["status"] == "not_known"
    assert "not recorded" in res["error"]

    unlisted = oc_usage.account_usage("ghost", now=NOW, registry_path=reg_path, store=store)
    assert unlisted["ok"] is False and unlisted["status"] == "auth_needed" and unlisted["not_enrolled"] is True
    store.close()


def test_f1_claude_missing_credentials_returns_auth_needed_without_leaking_path(tmp_path):
    empty_dir = tmp_path / ".claude-empty"
    empty_dir.mkdir()
    reg_path = _write_claude_registry(tmp_path, {"work": ("work@example.test", empty_dir, "acct-w/org-w")})
    runner = _auth_runner_for({str(empty_dir): "work@example.test"})
    store = Store.memory()
    login_schema.ensure(store)

    res = oc_usage.account_usage(
        "work",
        fetch=lambda *a: pytest.fail("must not fetch without stored credentials"),
        now=NOW,
        registry_path=reg_path,
        store=store,
        auth_runner=runner,
    )
    assert res["ok"] is False and res["status"] == "auth_needed" and res["needs_login"] is True
    assert str(empty_dir) not in res["error"]
    store.close()


def test_account_usage_refuses_retired_legacy_kwargs():
    with pytest.raises(TypeError):
        oc_usage.account_usage("work", force=True)
    with pytest.raises(TypeError):
        oc_usage.account_usage("work", renew=True)
    with pytest.raises(TypeError):
        oc_usage.account_usage("work", cache_dir="/tmp")
    with pytest.raises(TypeError):
        oc_usage.chatgpt_account_usage("work", force_refresh=True)


# ------------------------------------------------------------------------------------ Direct ChatGPT tests

def test_chatgpt_direct_read_makes_one_get_and_never_writes_disk(tmp_path):
    home = _codex_home(tmp_path, "work-home", NOW + 3600, "acct-w")
    auth_path = home / "auth.json"
    before_bytes = auth_path.read_bytes()
    seen = []

    def fetch(url, headers):
        seen.append((url, headers))
        return WHAM_PAYLOAD

    reading = oc_usage.chatgpt_usage(fetch=fetch, auth_path=auth_path, now=NOW)
    assert reading["ok"] is True and reading["status"] == "ok" and reading["stale"] is False
    assert len(seen) == 1 and seen[0][0] == oc_usage.CHATGPT_USAGE_URL
    assert seen[0][1]["ChatGPT-Account-Id"] == "acct-w"
    assert reading["windows"] == [{
        "label": "weekly", "kind": "weekly", "scope": "account",
        "seconds": 604800, "percent": 17.0, "resets_at": 1792682884.0,
    }]
    assert auth_path.read_bytes() == before_bytes
    assert list(home.iterdir()) == [auth_path]
    text = "\n".join(oc_usage.render_chatgpt(reading))
    assert "gpt-6-astra: available now" in text and SECRET_CODEX_TOKEN not in text


def test_chatgpt_expired_and_401_return_auth_needed_without_mutating_auth_json(tmp_path):
    expired_home = _codex_home(tmp_path, "expired", NOW - 60)
    expired_path = expired_home / "auth.json"
    before_expired = expired_path.read_bytes()
    res_exp = oc_usage.chatgpt_usage(
        fetch=lambda *a: pytest.fail("expired token must not fetch"),
        auth_path=expired_path,
        now=NOW,
    )
    assert res_exp["ok"] is False and res_exp["status"] == "auth_needed" and res_exp["needs_login"] is True
    assert "codex login" in res_exp["error"]
    assert expired_path.read_bytes() == before_expired
    assert list(expired_home.iterdir()) == [expired_path]

    valid_home = _codex_home(tmp_path, "valid", NOW + 3600)
    valid_path = valid_home / "auth.json"
    before_valid = valid_path.read_bytes()
    calls = []

    def reject(url, headers):
        calls.append(url)
        raise oc_usage.UsageHTTPError(401)

    res_401 = oc_usage.chatgpt_usage(fetch=reject, auth_path=valid_path, now=NOW)
    assert res_401["ok"] is False and res_401["status"] == "auth_needed" and res_401["http_status"] == 401
    assert "codex login" in res_401["error"] and len(calls) == 1
    assert valid_path.read_bytes() == before_valid
    assert list(valid_home.iterdir()) == [valid_path]


@pytest.mark.parametrize("bad_payload", [
    {},
    {"rate_limit": {}},
    {"rate_limit": {"primary_window": {"used_percent": True, "reset_at": NOW + 60}}},
    {"rate_limit": {"primary_window": {"used_percent": "bad", "reset_at": NOW + 60}}},
    {"rate_limit": {"primary_window": {"used_percent": 10, "reset_at": True}}},
])
def test_chatgpt_rejects_malformed_or_boolean_payloads(tmp_path, bad_payload):
    home = _codex_home(tmp_path, "bad", NOW + 3600)
    res = oc_usage.chatgpt_usage(fetch=lambda *a: bad_payload, auth_path=home / "auth.json", now=NOW)
    assert res["ok"] is False and res["status"] == "not_known"


def test_secret_http_error_body_never_printed(monkeypatch):
    class Opener:
        def open(self, req, timeout):
            raise urllib.error.HTTPError(
                req.full_url, 401, "oops", {},
                io.BytesIO(b'{"error":{"message":"secret-token", "code":"secret-token"}}'),
            )

    monkeypatch.setattr(oc_usage.oc_usage_api.urllib.request, "build_opener", lambda *a: Opener())
    with pytest.raises(oc_usage.UsageHTTPError) as caught:
        oc_usage.http_json("https://example.invalid", {"Authorization": "Bearer secret-token"})
    assert str(caught.value) == "HTTP 401"


def test_chatgpt_account_usage_resolves_label_active_and_propagates_registry_errors(tmp_path, monkeypatch):
    personal = _codex_home(tmp_path, "personal-home", NOW + 3600, "acct-p")
    work = _codex_home(tmp_path, "work-home", NOW + 3600, "acct-w")
    reg = tmp_path / "chatgpt-accounts.json"
    reg.write_text(json.dumps({
        "personal": {"codex_home": str(personal), "opencode_credential_id": "cred_p"},
        "work": {"codex_home": str(work), "opencode_credential_id": "cred_w"},
    }), encoding="utf-8")

    double = _TestChatGPTAccountsDouble(active={"known": True, "credential_id": "cred_w", "credential_label": "work", "detail": "ok"})
    monkeypatch.setattr(oc_usage, "_chatgpt_accounts", lambda: double)

    named = oc_usage.chatgpt_account_usage("work", fetch=lambda *a: WHAM_PAYLOAD, now=NOW, registry_path=reg)
    assert named["ok"] is True and named["account"]["label"] == "work" and named["account"]["active"] is True

    active_res = oc_usage.chatgpt_account_usage(None, fetch=lambda *a: WHAM_PAYLOAD, now=NOW, registry_path=reg)
    assert active_res["ok"] is True and active_res["account"]["label"] == "work"
    assert active_res["account"]["selected_by"] == "opencode-active"

    # Missing registry raises RegistryError loudly (never falling back to ~/.codex/auth.json)
    with pytest.raises(_TestChatGPTRegistryError):
        oc_usage.chatgpt_account_usage("work", fetch=lambda *a: pytest.fail("no fetch"), registry_path=tmp_path / "absent.json")
    with pytest.raises(_TestChatGPTRegistryError):
        oc_usage.chatgpt_account_usage(None, fetch=lambda *a: pytest.fail("no fetch"), registry_path=tmp_path / "absent.json")
    with pytest.raises(_TestChatGPTRegistryError):
        oc_usage.chatgpt_account_usage("unknown", fetch=lambda *a: pytest.fail("no fetch"), registry_path=reg)


# ------------------------------------------------------------------------------------ CLI tests

def test_cli_grok_renew_routes_to_oc_usage_grok_refresh_and_refuses_other_providers(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(
        oc_usage.oc_usage_grok,
        "refresh",
        lambda: calls.append(True) or {
            "ok": True,
            "dispatched_session": "ses_grok_1",
            "m1_id": 7,
            "model": "xai/grok-4.7#low",
            "check_in_s": 600,
            "reading": {
                "ok": True, "status": "ok", "provider": "grok",
                "account": {"label": None, "identity": "cred_xai_1", "active": True, "binding": "xAI OAuth"},
                "source": "grok", "observed_at": NOW, "age_seconds": 0, "windows": [], "notes": [],
            },
        },
    )
    assert oc_usage.main(["--provider", "grok", "--renew", "--json"]) == 0
    assert calls == [True]
    out = json.loads(capsys.readouterr().out)
    assert out["provider"] == "grok" and out["renew"]["dispatched_session"] == "ses_grok_1"

    for bad_argv, expected_hint in [
        (["--renew"], "grok"),
        (["--provider", "claude", "--renew"], "claude_accounts login"),
        (["--provider", "chatgpt", "--renew"], "codex login"),
        (["--provider", "neon", "--renew"], "neon_switch"),
        (["--provider", "ledger", "--renew"], "usage_db build"),
        (["--provider", "opencode-go", "--renew"], "saved credential"),
    ]:
        with pytest.raises(SystemExit) as caught:
            oc_usage.main(bad_argv)
        assert caught.value.code == 2
        assert expected_hint in capsys.readouterr().err


@pytest.mark.parametrize("retired_flag", ["--wake", "--refresh", "--refresh-only", "--refresh-codex"])
def test_cli_rejects_retired_flags(retired_flag):
    with pytest.raises(SystemExit) as caught:
        oc_usage.main([retired_flag])
    assert caught.value.code == 2


def test_cli_list_accounts_and_provider_views_have_no_main_or_default_labels(monkeypatch, capsys):
    listing = {
        "registry": "/tmp/accounts.json", "configured": True,
        "accounts": [{"label": "personal", "codex_home": "/home/p", "opencode_credential_id": "cred_p",
                      "auth_present": True, "active": True}],
        "active": {"known": True, "credential_id": "cred_p", "credential_label": "personal",
                   "label": "personal", "detail": "stub"},
    }
    monkeypatch.setattr(oc_usage, "_chatgpt_accounts", lambda: _TestChatGPTAccountsDouble(listing=listing))
    assert oc_usage.main(["--provider", "chatgpt", "--list-accounts", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["chatgpt_accounts"]["ok"] is True

    monkeypatch.setattr(oc_usage, "claude_accounts_usage", lambda **kw: [{
        "label": "work", "selected": True, "status": "ok",
        "reading": {
            "ok": True, "status": "ok", "plan": "max_20x", "observed_at": NOW, "age_seconds": 0,
            "account": {"label": "work", "identity": "a" * 64, "scope": "a/b", "active": True},
            "windows": [{"label": "weekly", "kind": "weekly_all", "percent": 25, "resets_at": NOW + 3600}],
            "opus_separate": False, "extra_usage": {"is_enabled": False}, "notes": [],
        },
    }])
    monkeypatch.setattr(oc_usage, "chatgpt_accounts_usage", lambda **kw: [{
        "label": None, "selected": None, "status": "not_known",
        "reading": {
            "ok": False, "status": "not_known", "error": "no registry",
            "account": {"label": None, "identity": None, "active": None}, "windows": [], "notes": [],
        },
    }])
    monkeypatch.setattr(oc_usage, "neon_accounts_usage", lambda **kw: [])
    monkeypatch.setattr(oc_usage.oc_usage_api, "read_all", lambda providers=None: {
        "opencode-go": {
            "ok": True, "status": "ok", "provider": "opencode-go", "id": "opencode-go:cred_go_1", "observed_at": NOW,
            "account": {"label": None, "identity": "cred_go_1", "active": True},
            "windows": [{"id": "5h", "label": "5h", "percent_used": 10, "resets_at": NOW + 3600}],
            "balances": [], "notes": [],
        },
    })
    assert oc_usage.main([]) == 0
    table = capsys.readouterr().out
    assert "claude:work *" in table and "opencode-go:cred_go_1 *" in table and "chatgpt:not recorded" in table
    assert ":main" not in table and ":default" not in table


def test_chatgpt_accounts_usage_reads_all_enrolled_in_order_with_one_active_lookup(tmp_path, monkeypatch):
    personal = _codex_home(tmp_path, "personal-home", NOW + 3600, "acct-p")
    work = _codex_home(tmp_path, "work-home", NOW + 3600, "acct-w")
    reg = tmp_path / "chatgpt-accounts.json"
    reg.write_text(json.dumps({
        "personal": {"codex_home": str(personal), "opencode_credential_id": "cred_p"},
        "work": {"codex_home": str(work), "opencode_credential_id": "cred_w"},
    }), encoding="utf-8")

    active_calls = []

    class _CountingDouble(_TestChatGPTAccountsDouble):
        def opencode_active(self, get=None, timeout=10):
            active_calls.append(True)
            return super().opencode_active(get=get, timeout=timeout)

    double = _CountingDouble(active={"known": True, "credential_id": "cred_w", "credential_label": "OpenAI", "detail": "ok"})
    monkeypatch.setattr(oc_usage, "_chatgpt_accounts", lambda: double)

    def fetch(url, headers):
        pct = 0 if headers["ChatGPT-Account-Id"] == "acct-p" else 89
        return {
            **WHAM_PAYLOAD,
            "rate_limit": {
                "allowed": True, "limit_reached": False, "secondary_window": None,
                "primary_window": {"used_percent": pct, "limit_window_seconds": 604800, "reset_at": 1792682884},
            },
        }

    rows = oc_usage.chatgpt_accounts_usage(fetch=fetch, now=NOW, registry_path=reg)
    assert len(active_calls) == 1
    assert [r["label"] for r in rows] == ["personal", "work"]
    assert [r["selected"] for r in rows] == [False, True]
    assert [r["status"] for r in rows] == ["ok", "ok"]
    assert rows[0]["reading"]["windows"][0]["percent"] == 0.0
    assert rows[1]["reading"]["windows"][0]["percent"] == 89.0
    assert rows[1]["reading"]["account"]["selected_by"] == "opencode-active"
    assert "selected_by" not in rows[0]["reading"]["account"]

    compact = "\n".join(oc_usage._render_compact_table(chatgpt_rows=rows))
    assert "chatgpt:personal" in compact and "wk 0%" in compact
    assert "chatgpt:work *" in compact and "wk 89%" in compact


def test_neon_accounts_usage_reads_active_once_and_lists_signed_out_from_registry(tmp_path):
    import oc_usage_neon as neon

    alice_id = neon.identity_hash("alice@example.com")
    bob_id = neon.identity_hash("bob@example.com")
    carol_id = neon.identity_hash("carol@example.com")
    subs = tmp_path / "subscriptions.json"
    subs.write_text(json.dumps({
        "schemaVersion": 1,
        "accounts": [
            {"provider": "neon", "label": "personal", "credentials": [{"kind": "local", "id": "alice@example.com"}]},
            {"provider": "neon", "label": "second", "credentials": [{"kind": "local", "id": "bob@example.com"}]},
            {"provider": "neon", "label": "third", "credentials": [{"kind": "local", "id": "carol@example.com"}]},
        ],
    }), encoding="utf-8")

    host_calls = []
    live_payload = {
        "command": {
            "data": {
                "plan_tier": "Ultra",
                "groups": [{
                    "name": "Gemini Models",
                    "buckets": [
                        {"window": "5h", "remaining_fraction": 0.96, "reset_time": "2026-12-16T05:00:00Z"},
                        {"window": "weekly", "remaining_fraction": 0.60, "reset_time": "2026-12-22T00:00:00Z"},
                    ],
                }],
            }
        }
    }

    def run_quota():
        host_calls.append(True)
        return live_payload

    rows = oc_usage.neon_accounts_usage(
        now=NOW,
        registry_path=subs,
        run=run_quota,
        login_account=lambda: {"identity": carol_id, "status": "known", "reason": None},
    )
    assert len(host_calls) == 1
    assert [r["label"] for r in rows] == ["personal", "second", "third"]
    assert [r["selected"] for r in rows] == [False, False, True]
    assert [r["status"] for r in rows] == ["not_known", "not_known", "ok"]
    for idx in (0, 1):
        rd = rows[idx]["reading"]
        assert rd["ok"] is False and rd["provider_data"]["signed_in"] is False
        assert "not readable while signed out" in rd["error"]
        assert "third" in rd["error"]
    assert rows[2]["reading"]["id"] == "neon:third"
    assert rows[2]["reading"]["ok"] is True

    # Unenrolled active login is not dropped: enrolled rows report signed out, plus live active row.
    dave_id = neon.identity_hash("dave@example.com")
    host_calls.clear()
    rows_unlisted = oc_usage.neon_accounts_usage(
        now=NOW,
        registry_path=subs,
        run=run_quota,
        login_account=lambda: {"identity": dave_id, "status": "known", "reason": None},
    )
    assert len(host_calls) == 1
    assert len(rows_unlisted) == 4
    assert [r["status"] for r in rows_unlisted] == ["not_known", "not_known", "not_known", "ok"]
    assert rows_unlisted[3]["selected"] is True and rows_unlisted[3]["reading"]["account"]["identity"] == dave_id

    # Absent subscriptions.json falls back to single live active read.
    host_calls.clear()
    rows_none = oc_usage.neon_accounts_usage(
        now=NOW,
        registry_path=tmp_path / "absent.json",
        run=run_quota,
        login_account=lambda: {"identity": alice_id, "status": "known", "reason": None},
    )
    assert len(host_calls) == 1 and len(rows_none) == 1 and rows_none[0]["status"] == "ok"


def test_cli_default_and_provider_views_list_all_chatgpt_and_neon_accounts_and_preserve_json_contract(monkeypatch, capsys):
    cg_personal = {
        "ok": True, "status": "ok", "plan": "promax", "observed_at": NOW, "age_seconds": 0,
        "account": {"label": "personal", "opencode_credential_id": "cred_p", "active": False, "active_label": "work"},
        "windows": [{"label": "weekly", "kind": "weekly", "scope": "account", "seconds": 604800, "percent": 0.0, "resets_at": NOW + 86400}],
        "models": {}, "limit_reached": False, "source": oc_usage.CHATGPT_SOURCE, "stale": False, "error": None, "notes": [],
    }
    cg_work = {
        "ok": True, "status": "ok", "plan": "promax", "observed_at": NOW, "age_seconds": 0,
        "account": {"label": "work", "opencode_credential_id": "cred_w", "active": True, "active_label": "work", "selected_by": "opencode-active"},
        "windows": [{"label": "weekly", "kind": "weekly", "scope": "account", "seconds": 604800, "percent": 89.0, "resets_at": NOW + 43200}],
        "models": {}, "limit_reached": False, "source": oc_usage.CHATGPT_SOURCE, "stale": False, "error": None, "notes": [],
    }
    cg_rows = [
        {"label": "personal", "selected": False, "status": "ok", "reading": cg_personal},
        {"label": "work", "selected": True, "status": "ok", "reading": cg_work},
    ]
    neon_personal = {
        "ok": False, "status": "not_known", "provider": "neon", "id": "neon:personal", "observed_at": NOW,
        "account": {"label": "personal", "identity": "a" * 16, "active": False},
        "windows": [], "balances": [], "provider_data": {"signed_in": False},
        "error": "not readable while signed out (active Neon login is third)", "notes": [],
    }
    neon_third = {
        "ok": True, "status": "ok", "provider": "neon", "id": "neon:third", "observed_at": NOW,
        "account": {"label": "third", "identity": "c" * 16, "active": True},
        "windows": [{"id": "5h", "label": "5h", "percent_used": 4.0, "resets_at": NOW + 3600}],
        "balances": [], "provider_data": {"signed_in": True}, "error": None, "notes": [],
    }
    neon_rows = [
        {"label": "personal", "selected": False, "status": "not_known", "reading": neon_personal},
        {"label": "third", "selected": True, "status": "ok", "reading": neon_third},
    ]

    monkeypatch.setattr(oc_usage, "claude_accounts_usage", lambda **kw: [{
        "label": "work", "selected": True, "status": "ok",
        "reading": {
            "ok": True, "status": "ok", "plan": "max_20x", "observed_at": NOW, "age_seconds": 0,
            "account": {"label": "work", "identity": "a" * 64, "scope": "a/b", "active": True},
            "windows": [{"label": "weekly", "kind": "weekly_all", "percent": 25, "resets_at": NOW + 3600}],
            "opus_separate": False, "extra_usage": {"is_enabled": False}, "notes": [],
        },
    }])
    monkeypatch.setattr(oc_usage, "chatgpt_accounts_usage", lambda **kw: cg_rows)
    monkeypatch.setattr(oc_usage, "neon_accounts_usage", lambda **kw: neon_rows)
    seen_read_all = []

    def fake_read_all(providers=None):
        seen_read_all.append(providers)
        return {
            "opencode-go": {
                "ok": True, "status": "ok", "provider": "opencode-go", "id": "opencode-go:cred_go_1", "observed_at": NOW,
                "account": {"label": None, "identity": "cred_go_1", "active": True},
                "windows": [{"id": "5h", "label": "5h", "percent_used": 10, "resets_at": NOW + 3600}],
                "balances": [], "notes": [],
            },
        }

    monkeypatch.setattr(oc_usage.oc_usage_api, "read_all", fake_read_all)

    # Default JSON preserves `chatgpt` and `providers["neon"]` while adding `chatgpt_accounts` and `neon_accounts`.
    assert oc_usage.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["chatgpt"]["account"]["label"] == "work"
    assert [r["label"] for r in payload["chatgpt_accounts"]] == ["personal", "work"]
    assert [r["label"] for r in payload["neon_accounts"]] == ["personal", "third"]
    assert payload["providers"]["neon"]["id"] == "neon:third"
    assert seen_read_all[-1] is not None and "neon" not in seen_read_all[-1]

    # Default text table shows every ChatGPT and Neon account.
    assert oc_usage.main([]) == 0
    table = capsys.readouterr().out
    assert "chatgpt:personal" in table and "chatgpt:work *" in table
    assert "neon:personal" in table and "not readable while signed out" in table
    assert "neon:third *" in table

    # `--provider chatgpt --json` and `--provider neon --json` include their full account lists too.
    assert oc_usage.main(["--provider", "chatgpt", "--json"]) == 0
    cg_payload = json.loads(capsys.readouterr().out)
    assert cg_payload["chatgpt"]["account"]["label"] == "work"
    assert [r["label"] for r in cg_payload["chatgpt_accounts"]] == ["personal", "work"]

    assert oc_usage.main(["--provider", "neon", "--json"]) == 0
    neon_payload = json.loads(capsys.readouterr().out)
    assert neon_payload["neon"]["id"] == "neon:third"
    assert [r["label"] for r in neon_payload["neon_accounts"]] == ["personal", "third"]

    # Default --verbose renders every enrolled ChatGPT and Neon block.
    assert oc_usage.main(["--verbose"]) == 0
    verbose = capsys.readouterr().out
    assert "account: personal" in verbose and "account: work" in verbose
    assert "Neon · personal · signed out" in verbose and "Neon · third · native · active" in verbose


def test_chatgpt_unbound_active_keeps_chatgpt_not_known_while_listing_all_accounts(tmp_path, monkeypatch, capsys):
    personal = _codex_home(tmp_path, "personal-home", NOW + 3600, "acct-p")
    work = _codex_home(tmp_path, "work-home", NOW + 3600, "acct-w")
    reg = tmp_path / "chatgpt-accounts.json"
    reg.write_text(json.dumps({
        "personal": {"codex_home": str(personal), "opencode_credential_id": "cred_p"},
        "work": {"codex_home": str(work), "opencode_credential_id": "cred_w"},
    }), encoding="utf-8")

    double = _TestChatGPTAccountsDouble(
        active={"known": True, "credential_id": "cred_other", "credential_label": "Other", "detail": "ok"}
    )
    monkeypatch.setattr(oc_usage, "_chatgpt_accounts", lambda: double)
    rows = oc_usage.chatgpt_accounts_usage(fetch=lambda *a: WHAM_PAYLOAD, now=NOW, registry_path=reg)
    assert [r["label"] for r in rows] == ["personal", "work"]
    assert [r["selected"] for r in rows] == [False, False]
    primary = oc_usage._primary_chatgpt_reading(rows, now=NOW)
    assert primary["ok"] is False and primary["status"] == "not_known"
    assert "cred_other" in primary["error"]


def test_neon_single_account_usage_resolves_enrolled_identity_and_refuses_signed_out(tmp_path):
    import oc_usage_neon as neon

    carol_id = neon.identity_hash("carol@example.com")
    subs = tmp_path / "subscriptions.json"
    subs.write_text(json.dumps({
        "schemaVersion": 1,
        "accounts": [
            {"provider": "neon", "label": "personal", "credentials": [{"kind": "local", "id": "alice@example.com"}]},
            {"provider": "neon", "label": "third", "credentials": [{"kind": "local", "id": "carol@example.com"}]},
        ],
    }), encoding="utf-8")

    signed_out = oc_usage._neon_single_account_usage(
        "personal",
        now=NOW,
        registry_path=subs,
        run=lambda: pytest.fail("signed-out Neon account must not call host quota_read"),
        login_account=lambda: {"identity": carol_id, "status": "known", "reason": None},
    )
    assert signed_out["ok"] is False and signed_out["status"] == "not_known"
    assert signed_out["provider_data"]["signed_in"] is False
    assert "not readable while signed out" in signed_out["error"]
    assert "third" in signed_out["error"]

    unlisted = oc_usage._neon_single_account_usage(
        "ghost",
        now=NOW,
        registry_path=subs,
        run=lambda: pytest.fail("unlisted Neon account must not call host quota_read"),
        login_account=lambda: {"identity": carol_id, "status": "known", "reason": None},
    )
    assert unlisted["ok"] is False and unlisted["status"] == "not_known"
    assert "not enrolled" in unlisted["error"]


def test_neon_single_account_usage_absent_registry_refuses_without_host_call(tmp_path):
    import oc_usage_neon as neon

    alice_id = neon.identity_hash("alice@example.com")
    absent = tmp_path / "absent-subscriptions.json"
    login_calls = []
    res = oc_usage._neon_single_account_usage(
        "personal",
        now=NOW,
        registry_path=absent,
        run=lambda: pytest.fail("absent registry must not call host quota_read for a named Neon account"),
        login_account=lambda: login_calls.append(True) or {"identity": alice_id, "status": "known", "reason": None},
    )
    assert login_calls == []
    assert res["ok"] is False and res["status"] == "not_known"
    assert res["windows"] == []
    assert res["account"]["label"] == "personal"
    assert res["account"]["identity"] is None
    assert res["account"]["active"] is False
    assert "not enrolled" in res["error"]
    assert res["provider_data"]["signed_in"] is None
    assert "attribution" not in res["provider_data"]

    # Retired 'host' pseudo-account still refuses cleanly without calling host.
    retired = oc_usage._neon_single_account_usage(
        "host",
        now=NOW,
        registry_path=absent,
        run=lambda: pytest.fail("retired host account must not call host quota_read"),
        login_account=lambda: pytest.fail("retired host account must not probe login"),
    )
    assert retired["ok"] is False and retired["status"] == "not_known" and retired["windows"] == []

    # Unlabelled default / --provider neon route still reads live when subscriptions.json is absent.
    host_calls = []
    live_payload = {
        "command": {
            "data": {
                "plan_tier": "Ultra",
                "groups": [{
                    "name": "Gemini Models",
                    "buckets": [
                        {"window": "5h", "remaining_fraction": 0.90, "reset_time": "2026-12-16T05:00:00Z"},
                        {"window": "weekly", "remaining_fraction": 0.70, "reset_time": "2026-12-22T00:00:00Z"},
                    ],
                }],
            }
        }
    }
    rows = oc_usage.neon_accounts_usage(
        now=NOW,
        registry_path=absent,
        run=lambda: host_calls.append(True) or live_payload,
        login_account=lambda: {"identity": alice_id, "status": "known", "reason": None},
    )
    assert len(host_calls) == 1 and len(rows) == 1
    assert rows[0]["label"] is None and rows[0]["selected"] is True and rows[0]["status"] == "ok"
    primary = oc_usage._primary_neon_reading(rows, now=NOW)
    assert primary is rows[0]["reading"] and primary["ok"] is True and primary["account"]["identity"] == alice_id


def test_primary_neon_reading_refuses_positional_fallback_and_preserves_selected_or_sole_unlabelled(tmp_path):
    import oc_usage_neon as neon

    alice_id = neon.identity_hash("alice@example.com")
    carol_id = neon.identity_hash("carol@example.com")
    subs = tmp_path / "subscriptions.json"
    subs.write_text(json.dumps({
        "schemaVersion": 1,
        "accounts": [
            {"provider": "neon", "label": "personal", "credentials": [{"kind": "local", "id": "alice@example.com"}]},
            {"provider": "neon", "label": "third", "credentials": [{"kind": "local", "id": "carol@example.com"}]},
        ],
    }), encoding="utf-8")

    live_payload = {
        "command": {
            "data": {
                "plan_tier": "Ultra",
                "groups": [{
                    "name": "Gemini Models",
                    "buckets": [
                        {"window": "5h", "remaining_fraction": 0.80, "reset_time": "2026-12-16T05:00:00Z"},
                        {"window": "weekly", "remaining_fraction": 0.55, "reset_time": "2026-12-22T00:00:00Z"},
                    ],
                }],
            }
        }
    }

    # Case 1: Active login changes mid-read on `third`, leaving `personal` signed-out (selected=False)
    # and `third` discarded (selected=None). Primary MUST NOT promote `rows[0]` (`personal`).
    login_seq = iter([
        {"identity": carol_id, "status": "known", "reason": None},  # personal check -> signed out
        {"identity": carol_id, "status": "known", "reason": None},  # third before quota_read
        {"identity": alice_id, "status": "known", "reason": None},  # third after quota_read -> changed!
        {"identity": alice_id, "status": "known", "reason": None},  # post-loop check -> already enrolled
    ])
    mid_rows = oc_usage.neon_accounts_usage(
        now=NOW,
        registry_path=subs,
        run=lambda: live_payload,
        login_account=lambda: next(login_seq),
    )
    assert [r["label"] for r in mid_rows] == ["personal", "third"]
    assert [r["selected"] for r in mid_rows] == [False, None]
    mid_primary = oc_usage._primary_neon_reading(mid_rows, now=NOW)
    assert mid_primary["ok"] is False and mid_primary["status"] == "not_known"
    assert mid_primary["id"] == "neon:not recorded"
    assert mid_primary["account"]["label"] is None
    assert mid_primary["account"]["identity"] is None
    assert mid_primary["account"]["active"] is None
    assert mid_primary["windows"] == []
    assert mid_primary["provider_data"]["signed_in"] is None
    assert "no active Neon reading established" in mid_primary["error"]
    assert "changed during quota_read" in mid_primary["error"]

    # Case 2: Active Neon login is unknown (all rows selected=None); primary MUST NOT promote `rows[0]`.
    unknown_rows = oc_usage.neon_accounts_usage(
        now=NOW,
        registry_path=subs,
        run=lambda: pytest.fail("unknown active login must not call host quota_read"),
        login_account=lambda: {"identity": None, "status": "not known", "reason": "login_file_missing"},
    )
    assert [r["selected"] for r in unknown_rows] == [None, None]
    unknown_primary = oc_usage._primary_neon_reading(unknown_rows, now=NOW)
    assert unknown_primary["ok"] is False and unknown_primary["status"] == "not_known"
    assert unknown_primary["account"]["label"] is None
    assert unknown_primary["account"]["identity"] is None
    assert unknown_primary["account"]["active"] is None
    assert unknown_primary["windows"] == []
    assert "no active Neon reading established" in unknown_primary["error"]
    assert "login_file_missing" in unknown_primary["error"]

    # Case 3: Single enrolled signed-out row (label != None) and truthy non-bool selected MUST NOT be promoted.
    single_enrolled = oc_usage._primary_neon_reading([mid_rows[0]], now=NOW)
    assert single_enrolled["ok"] is False and single_enrolled["status"] == "not_known"
    assert single_enrolled["account"]["label"] is None and single_enrolled["account"]["active"] is None
    assert single_enrolled["windows"] == []

    truthy_non_bool = oc_usage._primary_neon_reading(
        [{**mid_rows[0], "selected": 1}],
        now=NOW,
    )
    assert truthy_non_bool["ok"] is False and truthy_non_bool["account"]["label"] is None

    empty_primary = oc_usage._primary_neon_reading([], now=NOW)
    assert empty_primary["ok"] is False and empty_primary["status"] == "not_known"
    assert empty_primary["account"]["label"] is None and empty_primary["windows"] == []
    assert "no active Neon reading established" in empty_primary["error"]

    # Positive case 1: Selected active row (including non-ok active row such as validation_required) is returned.
    active_ok_rows = oc_usage.neon_accounts_usage(
        now=NOW,
        registry_path=subs,
        run=lambda: live_payload,
        login_account=lambda: {"identity": carol_id, "status": "known", "reason": None},
    )
    assert oc_usage._primary_neon_reading(active_ok_rows, now=NOW) is active_ok_rows[1]["reading"]

    val_req_reading = {
        "ok": False, "status": "validation_required", "provider": "neon", "id": "neon:third",
        "account": {"label": "third", "identity": carol_id, "active": True},
        "windows": [], "provider_data": {"validation_required": True, "signed_in": True},
        "error": "VALIDATION_REQUIRED",
    }
    val_rows = [mid_rows[0], {"label": "third", "selected": True, "status": "validation_required", "reading": val_req_reading}]
    assert oc_usage._primary_neon_reading(val_rows, now=NOW) is val_req_reading

    # Positive case 2: Sole unlabelled live row (len(rows) == 1 and label is None), even when selected is None.
    sole_unlabelled_reading = {
        "ok": False, "status": "not_known", "provider": "neon", "id": "neon:not recorded",
        "account": {"label": None, "identity": None, "active": None},
        "windows": [], "provider_data": {"signed_in": None},
        "error": "host offline",
    }
    sole_rows = [{"label": None, "selected": None, "status": "not_known", "reading": sole_unlabelled_reading}]
    assert oc_usage._primary_neon_reading(sole_rows, now=NOW) is sole_unlabelled_reading


def test_cli_neon_json_does_not_promote_first_row_when_no_row_selected(monkeypatch, capsys):
    neon_personal = {
        "ok": False, "status": "not_known", "provider": "neon", "id": "neon:personal", "observed_at": NOW,
        "account": {"label": "personal", "identity": "a" * 16, "active": False},
        "windows": [], "balances": [], "provider_data": {"signed_in": False},
        "error": "not readable while signed out (active Neon login is third)", "notes": [],
    }
    neon_third = {
        "ok": False, "status": "not_known", "provider": "neon", "id": "neon:third", "observed_at": NOW,
        "account": {"label": "third", "identity": "c" * 16, "active": None},
        "windows": [], "balances": [], "provider_data": {"signed_in": None},
        "error": "active Neon login changed during quota_read; reading discarded", "notes": [],
    }
    neon_rows = [
        {"label": "personal", "selected": False, "status": "not_known", "reading": neon_personal},
        {"label": "third", "selected": None, "status": "not_known", "reading": neon_third},
    ]

    monkeypatch.setattr(oc_usage, "neon_accounts_usage", lambda **kw: neon_rows)

    assert oc_usage.main(["--provider", "neon", "--json"]) == 1
    neon_payload = json.loads(capsys.readouterr().out)
    assert [r["label"] for r in neon_payload["neon_accounts"]] == ["personal", "third"]
    assert neon_payload["neon"]["ok"] is False and neon_payload["neon"]["status"] == "not_known"
    assert neon_payload["neon"]["account"]["label"] is None
    assert neon_payload["neon"]["account"]["identity"] is None
    assert neon_payload["neon"]["account"]["active"] is None
    assert neon_payload["neon"]["windows"] == []
    assert "changed during quota_read" in neon_payload["neon"]["error"]

    monkeypatch.setattr(oc_usage, "claude_accounts_usage", lambda **kw: [{
        "label": "work", "selected": True, "status": "ok",
        "reading": {
            "ok": True, "status": "ok", "plan": "max_20x", "observed_at": NOW, "age_seconds": 0,
            "account": {"label": "work", "identity": "a" * 64, "scope": "a/b", "active": True},
            "windows": [{"label": "weekly", "kind": "weekly_all", "percent": 25, "resets_at": NOW + 3600}],
            "opus_separate": False, "extra_usage": {"is_enabled": False}, "notes": [],
        },
    }])
    monkeypatch.setattr(oc_usage, "chatgpt_accounts_usage", lambda **kw: [{
        "label": "work", "selected": True, "status": "ok",
        "reading": {
            "ok": True, "status": "ok", "plan": "promax", "observed_at": NOW, "age_seconds": 0,
            "account": {"label": "work", "opencode_credential_id": "cred_w", "active": True},
            "windows": [{"label": "weekly", "kind": "weekly", "scope": "account", "seconds": 604800, "percent": 10.0, "resets_at": NOW + 43200}],
            "models": {}, "limit_reached": False, "source": oc_usage.CHATGPT_SOURCE, "stale": False, "error": None, "notes": [],
        },
    }])
    monkeypatch.setattr(oc_usage.oc_usage_api, "read_all", lambda providers=None: {})

    assert oc_usage.main(["--json"]) == 0
    full_payload = json.loads(capsys.readouterr().out)
    assert [r["label"] for r in full_payload["neon_accounts"]] == ["personal", "third"]
    assert full_payload["providers"]["neon"]["ok"] is False
    assert full_payload["providers"]["neon"]["status"] == "not_known"
    assert full_payload["providers"]["neon"]["account"]["label"] is None
    assert full_payload["providers"]["neon"]["account"]["identity"] is None
    assert full_payload["providers"]["neon"]["account"]["active"] is None
    assert full_payload["providers"]["neon"]["windows"] == []



