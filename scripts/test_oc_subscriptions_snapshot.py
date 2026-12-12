"""Offline registry-reader and snapshot tests; fake transports only, never live services."""
from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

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
    monkeypatch.setitem(subs.ADAPTERS, "neon", replace(subs.ADAPTERS["neon"], discover=lambda ctx: []))
    monkeypatch.setattr(claude_native, "account_labels", lambda: [])
    monkeypatch.setattr(claude_native, "selected_account", lambda: {"label": "home", "epoch": 1, "identity": "native"})
    monkeypatch.setattr(chatgpt_accounts, "load_registry", lambda: {})
    monkeypatch.setenv("OC_USAGE_DB", str(tmp_path / "absent-usage.sqlite"))  # pace reads no real database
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
    result = subs.normalize_claude(
        account, {"ok": False, "needs_login": True, "not_enrolled": True, "error": "missing is not enrolled"},
        subs.Context(now=NOW))
    assert result["status"] == "auth_needed" and "claude_accounts enroll missing" in result["error"]
    # Plain wording without typed needs_login / local_auth_error / not_enrolled stays unavailable.
    untyped = subs.normalize_claude(account, {"ok": False, "error": "missing is not enrolled"}, subs.Context(now=NOW))
    assert untyped["status"] == "unavailable"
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


def test_quota_guard_inputs_and_outcomes_are_unchanged_with_registry_present(tmp_path, monkeypatch):
    import oc_backend as backend
    from test_claude_extra_usage import ACCOUNT, guard, reading, record

    monkeypatch.setenv(subs.REGISTRY_ENV, str(tmp_path / "absent.json"))
    baseline = guard(monkeypatch, [record()], reading())
    path = write_registry(tmp_path, document("claude", "third"))
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    assert [item.id for item in subs.load(str(path)).accounts] == ["claude:third"]
    with_registry = guard(monkeypatch, [record()], reading())
    assert with_registry["quota"] == baseline["quota"]
    assert with_registry["busy_seats"] == baseline["busy_seats"] and with_registry["cap"] == baseline["cap"]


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


def nine_account_document():
    rows = []
    for provider, label in [("claude", "personal"), ("claude", "work"), ("claude", "third"),
                            ("chatgpt", "personal"), ("chatgpt", "work"), ("kimi", "main"),
                            ("zai", "main"), ("grok", "main"), ("openrouter", "main")]:
        changes = {}
        if provider == "openrouter":
            changes["settings"] = {"warn_below_usd": 50}
        rows.append(document(provider, label, **changes)["accounts"][0])
    return {"schemaVersion": 1, "accounts": rows}


def install_cli_fakes(tmp_path, monkeypatch):
    """Nine configured accounts, with real CLI routing, Claude census and snapshot reuse."""
    path = write_registry(tmp_path, nine_account_document())
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    labels = ("personal", "work", "third")
    accounts = {label: {"label": label, "identity": f"login-{label}", "epoch": 3} for label in labels}
    selected = accounts["third"]
    monkeypatch.setattr(oc_usage.oc_backend, "selected_account", lambda: selected)
    monkeypatch.setattr(oc_usage.oc_backend, "account_for_label", accounts.__getitem__)
    monkeypatch.setattr(claude_native, "selected_account", lambda: selected)
    monkeypatch.setattr(claude_native, "account_labels", lambda: list(labels))
    bindings = {label: chatgpt_accounts.Account(label, Path(f"/native/{label}"), f"cred_chatgpt_{label}")
                for label in ("personal", "work")}
    monkeypatch.setattr(chatgpt_accounts, "load_registry", lambda: bindings)
    integrations = [{"id": "openai", "connections": [{"type": "credential", "id": "cred_chatgpt_work"}]}]
    for provider in ("kimi", "zai", "grok", "openrouter"):
        integrations.append({"id": subs.ADAPTERS[provider].integration, "connections": [
            {"type": "credential", "id": f"cred_{provider}_main"}]})
    monkeypatch.setattr(subs.Context, "integrations", lambda self: integrations)

    raws = {}
    for provider, label in [("claude", "personal"), ("claude", "work"), ("claude", "third"),
                            ("chatgpt", "personal"), ("chatgpt", "work"), ("kimi", "main"),
                            ("zai", "main"), ("grok", "main"), ("openrouter", "main")]:
        raws[f"{provider}:{label}"] = ok_raw(provider, label)
    for label, account in accounts.items():
        raws[f"claude:{label}"]["account"].update(account)
    raws["claude:third"]["windows"] = [{"label": "weekly", "kind": "weekly_all", "percent": 33,
                                        "resets_at": NOW + 1000}]
    logins = {label: {"label": label, "state": "ready", "message": f"Fixture {label} is signed in"}
              for label in labels}
    rows = [{"label": label, "selected": label == "third", "status": "ok", "retry_at": None,
             "reading": {**raws[f"claude:{label}"], "login": logins[label]}, "frame_line": None}
            for label in labels]
    census = Mock(wraps=oc_usage.claude_account_census)
    calls = {"claude": [], "census": census, "chatgpt": [], "api": 0, "new": [], "read_provider": []}

    def monthly(*, fetch, now, cli_version, account, force, renew):
        assert fetch is oc_usage.http_json and now is None and cli_version is None
        label = account["label"]
        assert account == accounts[label]
        calls["claude"].append((label, force, renew))
        return raws[f"claude:{label}"]

    def login_rows(*, now):
        assert now is None
        return [{"label": label, "login": logins[label]} for label in labels]

    def chatgpt(label=None, **kwargs):
        calls["chatgpt"].append((label, kwargs))
        if label is None:
            label = "work"
        return raws[f"chatgpt:{label}"]

    def read_all():
        calls["api"] += 1
        return {provider: raws[f"{provider}:main"] for provider in ("kimi", "zai", "grok", "openrouter")}

    def new(provider, account, options, ctx):
        calls["new"].append((provider, account.id, options.force, options.renew))
        return raws[f"{provider}:{account.label}"]

    def read_provider(provider, **kwargs):
        calls["read_provider"].append((provider, kwargs))
        return raws.get(f"{provider}:main") or {
            "status": "unavailable", "ok": False, "error": "No configured fixture", "windows": [], "balances": []}

    monkeypatch.setattr(oc_usage, "claude_usage", monthly)
    monkeypatch.setattr(oc_usage, "claude_account_census", census)
    monkeypatch.setattr(claude_native, "login_rows", login_rows)
    monkeypatch.setattr(oc_usage, "_claude_host_rows", lambda: [])
    monkeypatch.setattr(oc_usage, "trigger_claude_renewal", lambda account, reading, now=None: None)
    monkeypatch.setattr(oc_usage, "chatgpt_account_usage", chatgpt)
    monkeypatch.setattr(oc_usage.oc_usage_api, "read_all", read_all)
    monkeypatch.setattr(oc_usage.oc_usage_api, "read_provider", read_provider)
    monkeypatch.setattr(subs, "_read_new_raw", new)
    return calls, raws, rows


def test_default_cli_has_all_nine_in_order_and_reads_each_claude_once(tmp_path, monkeypatch, capsys):
    calls, raws, rows = install_cli_fakes(tmp_path, monkeypatch)
    assert oc_usage.main(["--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    expected = ["claude:personal", "claude:work", "claude:third", "chatgpt:personal", "chatgpt:work",
                "kimi:main", "zai:main", "grok:main", "openrouter:main"]
    assert [reading["id"] for reading in output["subscriptions"]["accounts"]] == expected
    assert set(output) == {"subscriptions"}
    assert not any(k in output for k in ("claude", "chatgpt", "claude_accounts", "kimi", "zai", "grok", "openrouter"))
    assert calls["claude"] == [("third", False, False), ("personal", False, False), ("work", False, False)]
    assert calls["census"].call_count == 1
    assert calls["api"] == 1 and calls["new"] == []  # active raw readings are reused, not repeated through the registry
    assert [label for label, _ in calls["chatgpt"]] == [None, "personal"]


def test_default_text_uses_registry_order_and_one_json_object_stays_clean(tmp_path, monkeypatch, capsys):
    install_cli_fakes(tmp_path, monkeypatch)
    assert oc_usage.main([]) == 0
    text = capsys.readouterr().out
    for ident in ("claude:personal", "claude:work", "claude:third *", "kimi:main", "zai:main", "grok:main", "openrouter:main"):
        assert ident in text
    assert text.index("claude:personal") < text.index("claude:work") < text.index("claude:third *")
    assert oc_usage.main(["--verbose"]) == 0
    verbose = capsys.readouterr().out
    claude_headers = [line for line in verbose.splitlines() if line.startswith("🔋 Claude Max")]
    assert len(claude_headers) == 3 and claude_headers[2].endswith(" · selected for new work")
    assert verbose.count(" · selected for new work") == 1


def test_provider_claude_text_marks_only_the_selected_account(tmp_path, monkeypatch, capsys):
    install_cli_fakes(tmp_path, monkeypatch)
    assert oc_usage.main(["--provider", "claude"]) == 0
    text = capsys.readouterr().out
    claude_rows = [line for line in text.splitlines() if line.startswith("claude:")]
    assert len(claude_rows) == 3 and "claude:third *" in claude_rows[2]
    assert sum(" *" in row for row in claude_rows) == 1
    assert oc_usage.main(["--provider", "claude", "--verbose"]) == 0
    verbose = capsys.readouterr().out
    claude_headers = [line for line in verbose.splitlines() if line.startswith("🔋 Claude Max")]
    assert len(claude_headers) == 3 and claude_headers[2].endswith(" · selected for new work")
    assert verbose.count(" · selected for new work") == 1


def test_provider_claude_reuses_census_for_snapshot_and_touches_no_other_provider(tmp_path, monkeypatch, capsys):
    calls, _, _ = install_cli_fakes(tmp_path, monkeypatch)
    assert oc_usage.main(["--provider", "claude", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert [row["id"] for row in output["subscriptions"]["accounts"]] == [
        "claude:personal", "claude:work", "claude:third"]
    assert calls["claude"] == [("third", False, False), ("personal", False, False), ("work", False, False)]
    assert calls["census"].call_count == 1
    assert calls["api"] == 0 and calls["new"] == [] and calls["chatgpt"] == []


def test_named_claude_keeps_census_but_subscription_is_only_named(tmp_path, monkeypatch, capsys):
    calls, _, rows = install_cli_fakes(tmp_path, monkeypatch)
    assert oc_usage.main(["--account", "work", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["account_requested"] == "work" and output["claude_accounts"] == rows
    assert output["subscription"]["id"] == "claude:work" and "subscriptions" not in output
    assert output["claude"] == rows[1]["reading"] and rows[2]["selected"] is True
    assert calls["claude"] == [("work", False, False), ("personal", False, False), ("third", False, False)]
    assert calls["census"].call_count == 1 and calls["api"] == 0 and calls["chatgpt"] == []


def test_detached_worker_does_not_read_or_renew_other_registry_accounts(tmp_path, monkeypatch, capsys):
    calls, _, _ = install_cli_fakes(tmp_path, monkeypatch)
    monkeypatch.setenv("OC_USAGE_RENEWAL_WORKER", "worker-owner")
    monkeypatch.setenv("OC_USAGE_RENEWAL_CACHE_KEY", "a" * 64)
    monkeypatch.setattr(subs, "_read_selected", lambda *args, **kwargs: pytest.fail("worker must not census the registry"))
    assert oc_usage.main(["--account", "personal", "--refresh", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["subscription"]["id"] == "claude:personal" and "claude_accounts" not in output
    assert calls["claude"] == [("personal", True, True)]
    calls["census"].assert_not_called()
    assert calls["new"] == []


def test_chatgpt_focused_read_adds_only_normalized_subscription(tmp_path, monkeypatch, capsys):
    calls, _, _ = install_cli_fakes(tmp_path, monkeypatch)
    assert oc_usage.main(["--provider", "chatgpt", "--account", "personal", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["subscription"]["id"] == "chatgpt:personal"
    assert [label for label, _ in calls["chatgpt"]] == ["personal"]
    assert calls["claude"] == [] and calls["api"] == 0


@pytest.mark.parametrize("argv", [
    ["--account", "kimi:main", "--json"],
    ["--provider", "kimi", "--account", "main", "--refresh-only", "--json"],
])
def test_new_provider_named_forms_read_only_that_credential(tmp_path, monkeypatch, capsys, argv):
    calls, _, _ = install_cli_fakes(tmp_path, monkeypatch)
    assert oc_usage.main(argv) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["subscription"]["id"] == "kimi:main" and output["kimi"]["account"]["identity"] == "cred_kimi_main"
    assert "subscriptions" not in output and calls["new"][-1][0] == "kimi"
    assert calls["api"] == 0 and calls["claude"] == [] and calls["chatgpt"] == []
    if "--refresh-only" in argv:
        assert calls["new"][-1][2:] == (True, "never")


def test_new_provider_exit_uses_registry_accounts_not_unregistered_legacy_active(tmp_path, monkeypatch, capsys):
    registry = subs.Registry([], "compat", str(tmp_path / "absent.json"), None, [])
    monkeypatch.setattr(subs, "_current_registry", lambda path=None, ctx=None: registry)
    monkeypatch.setattr(oc_usage.oc_usage_api, "read_provider", lambda provider, **kwargs: ok_raw(provider))
    assert oc_usage.main(["--provider", "kimi", "--json"]) == 1
    output = json.loads(capsys.readouterr().out)
    assert output["kimi"]["ok"] is True and output["subscriptions"]["accounts"] == []


def test_provider_openrouter_applies_registry_warning_to_raw_and_snapshot(tmp_path, monkeypatch, capsys):
    calls, raws, _ = install_cli_fakes(tmp_path, monkeypatch)
    path = Path(__import__("os").environ[subs.REGISTRY_ENV])
    data = json.loads(path.read_text())
    for row in data["accounts"]:
        if row["provider"] == "openrouter":
            row["settings"]["warn_below_usd"] = 25
    path.write_text(json.dumps(data))
    balance = {"id": "credits", "kind": "prepaid", "scope": "account", "currency": "USD",
               "total": 100, "used": 90, "remaining": 10, "period": "lifetime", "warn_below": 50, "low": False}
    raws["openrouter:main"]["balances"] = [balance]
    assert oc_usage.main(["--provider", "openrouter", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["openrouter"]["balances"][0]["warn_below"] == 25
    assert output["openrouter"]["balances"][0]["low"] is True
    assert output["subscriptions"]["accounts"][0]["balances"][0]["low"] is True
    assert calls["new"] == [] and calls["read_provider"][0][0] == "openrouter"


def test_default_refresh_only_forces_primary_and_new_providers_without_recursing(tmp_path, monkeypatch, capsys):
    calls, _, _ = install_cli_fakes(tmp_path, monkeypatch)
    monkeypatch.setattr(oc_usage.oc_usage_api, "read_all", lambda: pytest.fail("refresh-only uses forced individual reads"))

    def unexpected_renewal(account, reading, now=None):
        pytest.fail("refresh-only must not schedule Claude renewal")

    monkeypatch.setattr(oc_usage, "trigger_claude_renewal", unexpected_renewal)
    assert oc_usage.main(["--refresh-only", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert len(output["subscriptions"]["accounts"]) == 9
    assert calls["claude"] == [("third", True, False), ("personal", False, False), ("work", False, False)]
    assert calls["census"].call_count == 1
    assert [(provider, kwargs.get("force")) for provider, kwargs in calls["read_provider"]] == [
        ("kimi", True), ("zai", True), ("opencode-go", True), ("grok", True), ("openrouter", True), ("ollama", True),
        ("commandcode", True)]
    assert calls["new"] == []


def test_malformed_registry_is_reported_without_changing_success_exit(tmp_path, monkeypatch, capsys):
    path = write_registry(tmp_path, "not json")
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    monkeypatch.setattr(oc_usage, "claude_usage", lambda **kw: {"ok": False, "error": "offline"})
    monkeypatch.setattr(oc_usage, "claude_account_census", lambda *a, **k: [])
    monkeypatch.setattr(oc_usage, "chatgpt_account_usage", lambda **kw: {"ok": False, "error": "offline", "notes": []})
    monkeypatch.setattr(oc_usage, "_claude_host_rows", lambda: [])
    monkeypatch.setattr(oc_usage.oc_usage_api, "read_all", lambda: {"kimi": ok_raw("kimi")})
    assert oc_usage.main(["--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert "invalid JSON" in output["subscriptions"]["registry"]["error"]
    assert oc_usage.main([]) == 0
    text = capsys.readouterr().out
    assert text.startswith("❌ subscriptions.json: ") and "showing enrolled and discovered accounts" in text


def test_main_installs_sigterm_keyboard_interrupt_for_verified_switch_rollback(tmp_path, monkeypatch, capsys):
    import runpy
    import signal as signal_module
    registered = {}
    monkeypatch.setattr(oc_client, "oc_get", lambda *args, **kwargs: [])
    monkeypatch.setenv(subs.REGISTRY_ENV, str(tmp_path / "absent.json"))
    monkeypatch.setattr(sys, "argv", ["oc_subscriptions.py", "list", "--json"])
    monkeypatch.setattr(signal_module, "signal", lambda sig, handler: registered.setdefault(sig, handler))
    with pytest.raises(SystemExit) as caught:
        runpy.run_path(str(ROOT / "scripts/oc_subscriptions.py"), run_name="__main__")
    assert caught.value.code == 0 and registered[signal_module.SIGTERM]
    with pytest.raises(KeyboardInterrupt):
        registered[signal_module.SIGTERM](signal_module.SIGTERM, None)
    assert "only one" not in "\n".join(subs.UNSUPPORTED_SWITCH_REASONS.values())
