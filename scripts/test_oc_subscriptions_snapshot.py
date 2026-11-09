"""Offline registry-reader and snapshot tests; fake transports only, never live services."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import chatgpt_accounts
import oc_client
import oc_subscriptions as subs
import oc_usage
from claude_headless import accounts as claude_native

NOW = 1_792_200_000.0
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def no_native_or_network(monkeypatch, tmp_path):
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])
    monkeypatch.setattr(claude_native, "account_labels", lambda: [])
    monkeypatch.setattr(claude_native, "selected_account", lambda: {"label": "home", "epoch": 1, "identity": "native"})
    monkeypatch.setattr(chatgpt_accounts, "load_registry", lambda: {})
    monkeypatch.setattr(oc_usage, "CLAUDE_CACHE_DIR", tmp_path / "claude-cache")


def document(provider="kimi", label="main", **changes):
    adapter = subs.ADAPTERS[provider]
    row = {"provider": provider, "label": label,
           "credentials": ([{"kind": "enrolled"}] if adapter.credential_kind == "enrolled" else
                           [{"kind": "opencode", "integration": adapter.integration, "id": f"cred_{provider}_{label}"}])}
    row.update(changes)
    return {"schemaVersion": 1, "accounts": [row]}


def write_registry(tmp_path, data):
    path = tmp_path / "subscriptions.json"
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")
    return path


def ok_raw(provider, label="main", **changes):
    adapter = subs.ADAPTERS[provider]
    raw = {"status": "ok", "ok": True, "observed_at": NOW, "age_seconds": 0,
           "account": {"label": label, "identity": f"cred_{provider}_{label}", "active": True,
                       "binding": "fixture", "plan": None},
           "windows": [], "balances": [], "banked_resets": None, "models": None,
           "provider_data": {}, "notes": []}
    if provider == "claude":
        raw.update(plan="max", account={"label": label, "identity": "login", "epoch": 1, "active": True})
    if provider == "chatgpt":
        raw.update(plan="pro", models={}, account={"label": label, "opencode_credential_id": f"cred_{provider}_{label}",
                                                    "active": True, "binding": "fixture"})
    raw.update(changes)
    return raw


def test_non_utf8_registry_is_a_registry_error_and_compatibility_fallback(tmp_path):
    path = write_registry(tmp_path, b"\xff\xfe\x00")
    with pytest.raises(subs.RegistryError, match="not UTF-8 text"):
        subs.load(str(path))
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
        registry = subs._current_registry()
        assert registry.source == "compat" and "not UTF-8 text" in registry.error
    finally:
        monkeypatch.undo()


def test_loader_keys_equal_schema_properties():
    schema = json.loads((ROOT / "config/subscriptions.schema.json").read_text())
    defs = schema["$defs"]
    assert subs.TOP_FIELDS == set(schema["properties"])
    assert subs.ACCOUNT_FIELDS == set(defs["account"]["properties"])
    assert {"kind"} == set(defs["enrolled"]["properties"])
    assert {"kind", "integration", "id", "name"} == set(defs["opencode"]["properties"])
    declared_settings = set().union(*(set(adapter.settings) for adapter in subs.ADAPTERS.values()))
    assert declared_settings == set(defs["account"]["properties"]["settings"]["properties"])


@pytest.mark.parametrize("provider", ["kimi", "zai", "grok", "openrouter"])
def test_adapter_read_raw_drives_oc_usage_with_fake_fetch(tmp_path, monkeypatch, provider):
    """The real wrapper reaches the real provider reader by credential id, with HTTP/credentials faked."""
    import oc_usage_api as api
    monkeypatch.setattr(api, "STATE_DIR", tmp_path / "api-cache")
    integration = subs.ADAPTERS[provider].integration
    credential_id = f"cred_{provider}_main"
    method = "oauth" if provider == "grok" else "key"
    value = ({"type": "oauth", "access": "fixture-access", "refresh": "fixture-refresh", "expires": 4_000_000_000_000}
             if method == "oauth" else {"type": "key", "key": "fixture-key"})

    def get(route, timeout=10):
        if route == "/api/integration":
            return [{"id": integration, "connections": [
                {"type": "credential", "id": credential_id, "label": "Fixture", "method": method}]}]
        assert route == "/api/credential"
        return [{"integrationID": integration, "id": credential_id, "value": value}]

    monkeypatch.setattr(oc_client, "oc_get", get)
    seen = []

    def fetch(url, headers, timeout=None):
        seen.append(url)
        if provider == "kimi":
            return {"usages": {"limit_5h": {"used_ratio": 0.1, "reset_time": "2026-11-09T03:57:41Z"}}}
        if provider == "zai":
            return {"code": 200, "success": True, "data": {"level": "max", "limits": [
                {"type": "CREDIT_LIMIT", "unit": 3, "number": 5, "usage": 100,
                 "currentValue": 10, "remaining": 90, "nextResetTime": 1_794_200_717_399}]}}
        if provider == "grok":
            return {"config": {"creditUsagePercent": 5,
                               "currentPeriod": {"end": "2026-11-15T13:53:11.043+00:00"}}}
        if url.endswith("/key"):
            return {"data": {"name": "fixture", "usage": 2, "limit": None, "limit_remaining": None}}
        return {"data": {"total_credits": 10, "total_usage": 12}}

    monkeypatch.setattr(oc_usage, "http_json", fetch)
    account = subs._validate_file(write_registry(tmp_path, document(provider)))[0][0]
    if provider == "openrouter":
        account = subs.Account(**{**account.__dict__, "settings": {"warn_below_usd": 50}})
    reading = subs.ADAPTERS[provider].read_raw(account, subs.ReadOptions(force=True), subs.Context())
    assert reading["ok"] is True and reading["account"]["identity"] == credential_id
    assert reading["account"]["label"] == "main"
    assert seen
    if provider == "openrouter":
        assert reading["balances"][0]["remaining"] == -2
        assert reading["balances"][0]["low"] is True and reading["balances"][0]["warn_below"] == 50


def test_claude_adapter_maps_renew_modes_and_never_passes_fixture_clock(tmp_path, monkeypatch):
    account = subs._validate_file(write_registry(tmp_path, document("claude", "home")))[0][0]
    calls = []

    def named(label, **kwargs):
        calls.append((label, kwargs))
        return ({"ok": False, "error": "expired", "account": {"label": label}}, None,
                {"label": label, "identity": "login"})

    monkeypatch.setattr(oc_usage, "account_usage", named)
    monkeypatch.setattr(oc_usage, "trigger_claude_renewal", lambda *args, **kwargs: {
        "status": "started", "retry_at": NOW + 60})
    raw = subs._read_claude_raw(account, subs.ReadOptions(renew="auto"), subs.Context(now=NOW))
    assert raw["status"] == "refresh_triggered" and raw["refresh_triggered"] is True
    assert raw["error"] == oc_usage.CLAUDE_RENEWAL_MESSAGE
    assert "now" not in calls[0][1] and calls[0][1]["return_account"] is True
    subs._read_claude_raw(account, subs.ReadOptions(renew="never"), subs.Context(now=NOW))
    assert calls[1][1]["renew"] is False
    subs._read_claude_raw(account, subs.ReadOptions(renew="deliberate"), subs.Context(now=NOW))
    assert calls[2][1]["renew"] is True


def test_chatgpt_adapter_does_not_pass_fixture_clock(monkeypatch):
    account = subs.Account("chatgpt", "work", "chatgpt:work", True, None, ({"kind": "enrolled"},), {}, "file")
    seen = {}
    monkeypatch.setattr(oc_usage, "chatgpt_account_usage", lambda label, **kwargs: seen.update(label=label, **kwargs) or ok_raw("chatgpt", "work"))
    subs._read_chatgpt_raw(account, subs.ReadOptions(), subs.Context(now=NOW))
    assert seen["label"] == "work" and "now" not in seen


def test_not_enrolled_and_unknown_extra_usage_are_honest():
    account = subs.Account("claude", "missing", "claude:missing", True, None, ({"kind": "enrolled"},), {}, "file")
    result = subs.normalize_claude(account, {"ok": False, "error": "missing is not enrolled"}, subs.Context(now=NOW))
    assert result["status"] == "auth_needed" and "claude_accounts enroll missing" in result["error"]
    raw = ok_raw("claude", "home")
    raw["extra_usage"] = {"is_enabled": None, "monthly_limit": None, "used_credits": None}
    result = subs.normalize_claude(account, raw, subs.Context(now=NOW))
    assert result["capabilities"]["at_limit"] == "unknown"


def test_read_selected_reuses_raw_by_id_and_snapshot_projects_registry(tmp_path, monkeypatch):
    rows = [document("claude", "home")["accounts"][0], document("chatgpt", "work")["accounts"][0],
            document("kimi", "main")["accounts"][0], document("openrouter", "main")["accounts"][0]]
    path = write_registry(tmp_path, {"schemaVersion": 1, "accounts": rows})
    registry = subs.load(str(path))
    raw_readings = {f"{row['provider']}:{row['label']}": ok_raw(row["provider"], row["label"]) for row in rows}

    def no_read(*args):
        pytest.fail("a preloaded account was read a second time")

    monkeypatch.setattr(subs, "_read_new_raw", no_read)
    monkeypatch.setattr(oc_usage, "account_usage", no_read)
    monkeypatch.setattr(oc_usage, "chatgpt_account_usage", no_read)
    readings = subs._read_selected(registry, ctx=subs.Context(now=NOW), raw_readings=raw_readings)
    assert [reading["id"] for reading in readings] == ["claude:home", "chatgpt:work", "kimi:main", "openrouter:main"]
    result = subs._snapshot_from_readings(registry, readings, NOW)
    assert result["generated_at"] == NOW and result["registry"]["source"] == "file"
    assert [row["provider"] for row in result["providers"]] == list(subs.ADAPTERS)
    claude = result["providers"][0]
    assert claude["active"] == "claude:home" and claude["accounts"] == ["claude:home"]
    assert result["accounts"] == readings


def test_list_command_uses_one_context_and_one_integration_get(tmp_path, monkeypatch, capsys):
    calls = []
    integrations = [{"id": "kimi-code-plan-global", "connections": [
        {"type": "credential", "id": "cred_kimi_main", "label": "Main"}]}]

    def get(self):
        if not self._integrations_read:
            calls.append(True)
            self._integrations_read = True
            self._integrations = integrations
        return self._integrations

    monkeypatch.setattr(subs.Context, "integrations", get)
    monkeypatch.setenv(subs.REGISTRY_ENV, str(tmp_path / "absent.json"))
    assert subs.main(["list", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["accounts"][0]["id"] == "kimi:default"
    assert calls == [True]
