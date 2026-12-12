from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
import sys
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import chatgpt_accounts
import oc_subscriptions as subs
from claude_headless import accounts as claude_native

NOW = 1_792_200_000.0
ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "config/subscriptions.example.json"
SCHEMA = ROOT / "config/subscriptions.schema.json"


@pytest.fixture(autouse=True)
def no_native_or_network(monkeypatch, tmp_path):
    """Every test supplies its own public integration/enrolment data; nothing live is read."""
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])
    monkeypatch.setattr(claude_native, "account_labels", lambda: [])
    monkeypatch.setattr(claude_native, "selected_account", lambda: {"label": "home", "epoch": 1, "identity": "native"})
    monkeypatch.setattr(chatgpt_accounts, "load_registry", lambda: {})
    monkeypatch.setenv("OC_USAGE_DB", str(tmp_path / "absent-usage.sqlite"))  # pace reads no real database


def make_account(provider="kimi", label="main", **changes):
    adapter = subs.ADAPTERS[provider]
    credential = ({"kind": adapter.credential_kind} if adapter.credential_kind in ("enrolled", "vela") else
                  {"kind": "opencode", "integration": adapter.integration, "id": f"cred_{provider}"})
    values = dict(provider=provider, label=label, id=f"{provider}:{label}", enabled=True, plan=None,
                  credentials=(credential,), settings=dict(adapter.settings), origin="file")
    values.update(changes)
    return subs.Account(**values)


def document(provider="kimi", label="main", **changes):
    adapter = subs.ADAPTERS[provider]
    row = {"provider": provider, "label": label,
           "credentials": ([{"kind": adapter.credential_kind}] if adapter.credential_kind in ("enrolled", "vela") else
                           [{"kind": "opencode", "integration": adapter.integration, "id": f"cred_{provider}_{label}"}])}
    row.update(changes)
    return {"schemaVersion": 1, "accounts": [row]}


def write_registry(tmp_path, data, name="subscriptions.json"):
    path = tmp_path / name
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_missing_file_is_legal_compatibility_set(tmp_path):
    registry = subs.load(str(tmp_path / "absent.json"))
    assert registry.source == "compat"
    assert registry.error is None
    assert [a.id for a in registry.accounts] == ["neon:host"]


def test_example_loads_and_shows_n_accounts_and_m_credentials():
    registry = subs.load(str(EXAMPLE))
    assert registry.error is None
    assert len(registry.accounts) == 15
    assert [a.provider for a in registry.accounts] == [
        "claude", "claude", "chatgpt", "chatgpt", "kimi", "zai", "grok", "openrouter", "ollama", "opendesign", "opencode-go",
        "commandcode", "neon", "neon", "ledger"]
    assert [a.label for a in registry.accounts if a.provider == "claude"] == ["home", "office"]
    assert [a.label for a in registry.accounts if a.provider == "chatgpt"] == ["home", "office"]
    openrouter = next(a for a in registry.accounts if a.provider == "openrouter")
    assert len(openrouter.credentials) == 2
    assert openrouter.settings["warn_below_usd"] == 50
    assert next(a for a in registry.accounts if a.provider == "kimi").settings["region"] == "global"


@pytest.fixture
def reload_catalog_adapters(tmp_path, monkeypatch):
    """Import a fresh adapter module against a real private catalog, without changing other tests' module."""
    import allocator_providers as ap

    data = copy.deepcopy(ap.load_provider_data())
    original_load = ap.load_provider_data
    path = tmp_path / "allocator-providers.json"

    def reload(data):
        path.write_text(json.dumps(data), encoding="utf-8")
        monkeypatch.setattr(ap, "load_provider_data", lambda source=None: original_load(path if source is None else source))
        name = "_pb_subscriptions_catalog_reload"
        spec = importlib.util.spec_from_file_location(name, subs.__file__)
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)
        return module

    return data, reload


@pytest.mark.parametrize("credential_kind", ["opencode", "vela", "enrolled"])
def test_adapter_metadata_follows_a_fresh_catalog_reload(reload_catalog_adapters, credential_kind):
    data, reload = reload_catalog_adapters
    data["providers"]["kimi"].update(call_provider="kimi-catalog-test", credential_kind=credential_kind,
                                     settings_keys=["region", "catalog_only"])
    fresh = reload(data)
    adapter = fresh.ADAPTERS["kimi"]
    assert adapter.credential_kind == credential_kind
    assert adapter.integration == ("kimi-catalog-test" if credential_kind in ("opencode", "vela") else None)
    assert adapter.settings == {"region": "global", "catalog_only": None}
    assert list(fresh.ADAPTERS) == list(subs.ADAPTERS)
    assert fresh.ADAPTERS["openrouter"].settings == {"warn_below_usd": 50}
    for provider, current in fresh.ADAPTERS.items():
        assert set(current.settings) == set(data["providers"][provider]["settings_keys"])
        assert current.title == subs.ADAPTERS[provider].title
        assert current.legacy_key == subs.ADAPTERS[provider].legacy_key


def test_adapter_defaults_must_be_declared_in_catalog_settings(reload_catalog_adapters):
    data, reload = reload_catalog_adapters
    data["providers"]["kimi"]["settings_keys"] = []
    with pytest.raises(ValueError, match="settings_keys"):
        reload(data)


def test_compatibility_merge_order_origin_and_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_native, "account_labels", lambda: ["file", "new"])
    monkeypatch.setattr(chatgpt_accounts, "load_registry", lambda: {"personal": object(), "work": object()})
    integrations = [
        {"id": "zai-coding-plan", "connections": [{"type": "credential", "id": "saved", "label": "Z"}]},
        {"id": "kimi-code-plan-global", "connections": []},
    ]
    monkeypatch.setattr(subs.Context, "integrations", lambda self: integrations)
    data = {"schemaVersion": 1, "accounts": [
        document("claude", "file")["accounts"][0],
        document("chatgpt", "personal")["accounts"][0],
        document("kimi", "main")["accounts"][0],
        document("openrouter", "main")["accounts"][0],
    ]}
    path = write_registry(tmp_path, data)
    registry = subs.load(str(path))
    assert [(a.id, a.origin) for a in registry.accounts] == [
        ("claude:file", "file"), ("claude:new", "enrolled"),
        ("chatgpt:personal", "file"), ("chatgpt:work", "enrolled"),
        ("kimi:main", "file"), ("zai:default", "discovered"), ("openrouter:main", "file"),
        ("neon:host", "discovered"),
    ]
    assert registry.source == "file"
    assert next(a for a in registry.accounts if a.id == "zai:default").credentials[0]["id"] is None


def test_file_entry_whose_label_is_not_enrolled_stays_listed(tmp_path):
    path = write_registry(tmp_path, document("claude", "missing"))
    registry = subs.load(str(path))
    assert [a.id for a in registry.accounts] == ["claude:missing", "neon:host"]
    assert registry.accounts[0].origin == "file"


def test_chatgpt_without_registry_has_unverified_default(tmp_path, monkeypatch):
    monkeypatch.setattr(chatgpt_accounts, "load_registry", lambda: None)
    registry = subs.load(str(tmp_path / "missing.json"))
    assert len(registry.accounts) == 2
    assert registry.accounts[0].id == "chatgpt:default"
    assert registry.accounts[0].origin == "enrolled"


INVALID_CASES = [
    ("{bad json", "invalid JSON", False),
    ([], "top level", True),
    ({"schemaVersion": 1, "accounts": [], "extra": 1}, "unknown top-level", True),
    ({"schemaVersion": True, "accounts": []}, "schemaVersion", True),
    ({"accounts": []}, "schemaVersion", True),
    ({"schemaVersion": 1}, "accounts", True),
    ({"schemaVersion": 1, "accounts": {}, }, "accounts", True),
    ({"schemaVersion": 1, "accounts": [4]}, "must be an object", True),
    ({"schemaVersion": 1, "accounts": [{**document()["accounts"][0], "unknown": 1}]}, "unknown field", True),
    ({"schemaVersion": 1, "accounts": [{"provider": "other", "label": "main", "credentials": [{"kind": "enrolled"}]}]},
     "unknown provider", True),
    (document(label="Bad Label"), "label", True),
    ({"schemaVersion": 1, "accounts": [document()["accounts"][0], document()["accounts"][0]]}, "duplicate", False),
    (document(enabled="yes"), "enabled", True),
    (document(plan=4), "plan", True),
    (document(plan="x" * 41), "plan", True),
    (document(credentials=[]), "non-empty", True),
    (document(credentials={}), "non-empty", True),
    (document(credentials=[{"kind": "enrolled"}, {"kind": "enrolled"}]), "allows only", True),
    (document("claude", credentials=[{"kind": "enrolled"}, {"kind": "enrolled"}]), "exactly one", True),
    (document(credentials=[{"kind": "opencode", "integration": "wrong", "id": "x"}]), "integration", True),
    (document(credentials=[{"kind": "opencode", "integration": "kimi-code-plan-global", "id": "x", "extra": 1}]),
     "unknown field", True),
    (document(credentials=[{"kind": "opencode", "integration": "kimi-code-plan-global", "id": "x", "name": 4}]),
     "name", True),
    (document(settings={"unknown": 1}), "unknown setting", True),
    (document(settings=[]), "settings", True),
    (document("openrouter", settings={"warn_below_usd": -1}), "warn_below_usd", True),
    (document("openrouter", settings={"warn_below_usd": True}), "warn_below_usd", True),
    (document(settings={"region": "moon"}), "region", True),
    ({"$schema": 4, "schemaVersion": 1, "accounts": []}, "$schema", True),
]


@pytest.mark.parametrize("data,expected,schema_covered", INVALID_CASES)
def test_loud_validation_and_schema_agreement(tmp_path, data, expected, schema_covered):
    path = write_registry(tmp_path, data)
    with pytest.raises(subs.RegistryError) as caught:
        subs.load(str(path))
    message = str(caught.value)
    assert str(path) in message
    assert expected.lower() in message.lower()
    if schema_covered:
        jsonschema = pytest.importorskip("jsonschema")
        schema = json.loads(SCHEMA.read_text())
        validator = jsonschema.Draft202012Validator(schema)
        assert list(validator.iter_errors(data)), data


def test_duplicate_opencode_credential_in_two_accounts_is_loud(tmp_path):
    first = document("kimi", "one", credentials=[{"kind": "opencode", "integration": "kimi-code-plan-global", "id": "shared"}])["accounts"][0]
    second = document("kimi", "two", credentials=[{"kind": "opencode", "integration": "kimi-code-plan-global", "id": "shared"}])["accounts"][0]
    path = write_registry(tmp_path, {"schemaVersion": 1, "accounts": [first, second]})
    with pytest.raises(subs.RegistryError, match="already used"):
        subs.load(str(path))


def test_two_null_refs_for_one_integration_are_loud(tmp_path):
    first = document("kimi", "one", credentials=[{"kind": "opencode", "integration": "kimi-code-plan-global", "id": None}])
    second = document("zai", "two", credentials=[{"kind": "opencode", "integration": "kimi-code-plan-global", "id": None}])
    # Use two accounts on the same integration; the provider/integration mismatch itself must not mask the sharing rule.
    second = document("kimi", "two", credentials=[{"kind": "opencode", "integration": "kimi-code-plan-global", "id": None}])
    path = write_registry(tmp_path, {"schemaVersion": 1, "accounts": [first["accounts"][0], second["accounts"][0]]})
    with pytest.raises(subs.RegistryError, match="two null references"):
        subs.load(str(path))


def test_malformed_file_falls_back_for_accounts_and_json_list(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(claude_native, "account_labels", lambda: ["home"])
    path = write_registry(tmp_path, "not json")
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    assert [a.id for a in subs.accounts()] == ["claude:home", "neon:host"]
    assert subs.main(["list", "--json"]) == 1
    output = json.loads(capsys.readouterr().out)
    assert output["registry"]["source"] == "compat"
    assert "invalid JSON" in output["registry"]["error"]
    assert [a["id"] for a in output["accounts"]] == ["claude:home", "neon:host"]


def test_malformed_text_list_starts_with_contract_line(tmp_path, monkeypatch, capsys):
    path = write_registry(tmp_path, "not json")
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    assert subs.main(["list"]) == 1
    output = capsys.readouterr().out
    assert output.startswith("❌ subscriptions.json: ")
    assert output.splitlines()[0].endswith("showing enrolled and discovered accounts")


def test_account_reference_bare_label_and_bad_reference(tmp_path, monkeypatch):
    path = write_registry(tmp_path, document("claude", "home"))
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    assert subs.account("home").id == "claude:home"
    assert subs.account("claude:home").id == "claude:home"
    with pytest.raises(subs.RegistryError, match="unknown subscription"):
        subs.account("chatgpt:home")
    with pytest.raises(subs.RegistryError, match="unknown provider"):
        subs.account("other:home")


def test_status_is_cheap_and_active_is_tri_state(tmp_path, monkeypatch):
    work = chatgpt_accounts.Account("work", Path("/native/home"), "cred_work")
    personal = chatgpt_accounts.Account("personal", Path("/native/other"), None)
    monkeypatch.setattr(chatgpt_accounts, "load_registry", lambda: {"work": work, "personal": personal})
    integrations = [
        {"id": "openai", "connections": [{"type": "credential", "id": "cred_work", "label": "Work"}]},
        {"id": "kimi-code-plan-global", "connections": [{"type": "credential", "id": "cred_kimi_main", "label": "K"}]},
        {"id": "xai", "connections": [{"type": "credential", "id": "other", "label": "API"}]},
    ]
    monkeypatch.setattr(subs.Context, "integrations", lambda self: integrations)
    data = {"schemaVersion": 1, "accounts": [
        document("chatgpt", "work")["accounts"][0], document("chatgpt", "personal")["accounts"][0],
        document("kimi", "main")["accounts"][0],
        document("grok", "main", credentials=[{"kind": "opencode", "integration": "xai", "id": None}])["accounts"][0],
    ]}
    path = write_registry(tmp_path, data)
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    rows = subs.status()
    assert rows[0]["active"] is True
    assert rows[1]["active"] is None
    assert rows[2]["active"] is True
    assert rows[3]["active"] is True  # a null reference means the integration's active connection by definition
    assert rows[2]["capabilities"]["switch_modes"] == []
    assert "codex_home" not in json.dumps(rows)


def test_unreferenced_credentials_include_paste_ready_entry(tmp_path, monkeypatch):
    integrations = [{"id": "kimi-code-plan-global", "connections": [
        {"type": "credential", "id": "active", "label": "Main"},
        {"type": "credential", "id": "spare", "label": "Spare Key"},
    ]}]
    monkeypatch.setattr(subs.Context, "integrations", lambda self: integrations)
    row = document("kimi", "main", credentials=[{"kind": "opencode", "integration": "kimi-code-plan-global", "id": None}])
    path = write_registry(tmp_path, row)
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    extra = subs.unreferenced_credentials()
    assert len(extra) == 1
    assert extra[0]["id"] == "spare"
    entry = json.loads(extra[0]["entry"])
    assert entry["provider"] == "kimi"
    assert entry["label"] == "spare-key"
    assert entry["credentials"][0]["id"] == "spare"


def claude_fixture():
    return {
        "ok": True, "plan": "default_claude_max_20x", "source": subs.SOURCE["claude"],
        "observed_at": NOW - 20, "age_seconds": 20, "stale": False,
        "account": {"label": "work", "epoch": 2, "identity": "login-hash"},
        "windows": [
            {"label": "weekly", "kind": "weekly_all", "percent": 15, "resets_at": "2026-10-18T21:00:00+00:00"},
            {"label": "Fable weekly", "kind": "weekly_scoped", "percent": 0,
             "resets_at": "2026-10-18T21:00:00+00:00"},
            {"label": "five-hour", "kind": "five_hour", "percent": 20,
             "resets_at": "2026-10-17T05:00:00+00:00"},
        ],
        "opus_separate": True,
        "extra_usage": {"is_enabled": True, "monthly_limit": 25000, "used_credits": 15572,
                        "monthly_remaining": 9428, "currency": "USD", "decimal_places": 2,
                        "spend_limit_reached": False,
                        "prepaid_balance": {"amount_minor": 500, "currency": "USD", "exponent": 2}},
        "reset_credits": [{"count": 2, "clears": ["seven_day"], "expires_at": NOW + 1000,
                           "granted_at": NOW - 1000, "title": "Grant", "usable_now": True, "paused": False}],
        "_frame_line": "weekly 15% /home/private/login abcdef1234567890abcdef1234 person@example.com",
        "token": "DO-NOT-EMIT", "raw_body": "DO-NOT-EMIT-EITHER",
    }


def test_normalize_claude_today_shape_and_secret_projection():
    account = make_account("claude", "work")
    result = subs.normalize_claude(account, claude_fixture(), subs.Context(now=NOW))
    assert result["status"] == "ok" and result["ok"] is True
    assert result["account"] == {"label": "work", "identity": "login-hash", "active": None,
                                 "binding": "enrolled login (email-matched native folder)",
                                 "plan": "default_claude_max_20x", "origin": "file"}
    assert [w["id"] for w in result["windows"]] == ["weekly", "weekly:fable", "5h"]
    assert result["windows"][1]["scope"] == "model" and result["windows"][1]["model"] == "Fable"
    assert result["windows"][0]["used"] == 15 and result["windows"][0]["remaining"] == 85
    assert isinstance(result["windows"][0]["resets_at"], float)
    extra = result["balances"][0]
    assert extra["kind"] == "spend_cap" and extra["total"] == 250 and extra["used"] == 155.72
    assert extra["remaining"] == 94.28
    assert result["balances"][1]["remaining"] == 5
    assert result["banked_resets"][0]["count"] == 2 and result["banked_resets"][0]["clears"] == ["weekly"]
    assert result["capabilities"]["at_limit"] == "extra_usage"
    assert result["provider_data"]["account_stamp"]["epoch"] == 2
    assert "abcdef1234567890abcdef1234" not in result["provider_data"]["frame_line"]
    assert "<path>" in result["provider_data"]["frame_line"]
    assert "<email>" in result["provider_data"]["frame_line"]
    encoded = json.dumps(result)
    assert "DO-NOT-EMIT" not in encoded and "DO-NOT-EMIT-EITHER" not in encoded
    assert set(result) == {"schemaVersion", "id", "provider", "account", "ok", "status", "source", "observed_at",
                           "age_seconds", "stale", "error", "retry_at", "windows", "balances", "banked_resets",
                           "models", "capabilities", "provider_data", "notes"}


def test_claude_scoped_shares_and_banked_targets_survive_the_meter_database_chain(tmp_path):
    import usage_db_quota as quota
    import usage_db_store as store

    raw = claude_fixture()
    raw["windows"][1].update(percent=26, allowance_percent_of_weekly=50, used_percent_of_weekly=13)
    raw["reset_credits"][0]["clears"] = ["seven_day", "seven_day_overage_included", "future_limit"]
    result = subs.normalize_claude(make_account("claude", "work"), raw, subs.Context(now=NOW))
    fable = result["windows"][1]
    assert fable["percent_used"] == 26 and fable["limit"] == 100
    assert fable["allowance_percent_of_weekly"] == 50
    assert fable["used_percent_of_weekly"] == 13
    assert result["banked_resets"][0]["clears"] == ["weekly", "weekly:fable", "future_limit"]
    with store.connect(tmp_path / "usage.sqlite") as db:
        quota.import_reading(db, result, "fixture", sampled_at=NOW)
        row = db.execute("SELECT used_percent, raw FROM quota_readings WHERE window='weekly:fable'").fetchone()
        assert row["used_percent"] == 26
        stored = json.loads(row["raw"])["window"]
        assert stored["allowance_percent_of_weekly"] == 50
        assert stored["used_percent_of_weekly"] == 13


def test_claude_unknown_scoped_shares_are_not_invented():
    raw = claude_fixture()
    raw["windows"][1].update(allowance_percent_of_weekly=None, used_percent_of_weekly=True)
    result = subs.normalize_claude(make_account("claude", "work"), raw, subs.Context(now=NOW))
    assert "allowance_percent_of_weekly" not in result["windows"][1]
    assert "used_percent_of_weekly" not in result["windows"][1]
    raw["windows"] = raw["windows"][:1]
    raw["reset_credits"][0]["clears"] = ["seven_day_overage_included"]
    result = subs.normalize_claude(make_account("claude", "work"), raw, subs.Context(now=NOW))
    assert result["banked_resets"][0]["clears"] == ["seven_day_overage_included"]


def test_normalize_claude_auth_rate_refresh_and_expired_window():
    account = make_account("claude", "missing")
    raw = {"ok": False, "needs_login": True, "local_auth_error": True, "not_enrolled": True,
           "error": "reworded missing-login detail", "account": {"label": "missing"}}
    result = subs.normalize_claude(account, raw, subs.Context(now=NOW))
    assert result["status"] == "auth_needed"
    assert "claude_accounts enroll missing" in result["error"]
    # Without typed not_enrolled/enrollment_status, old wording alone stays ordinary login guidance.
    ordinary = subs.normalize_claude(account, {"ok": False, "needs_login": True, "local_auth_error": True,
                                               "error": "no usable enrolled native login",
                                               "account": {"label": "missing"}}, subs.Context(now=NOW))
    assert "claude_accounts login missing" in ordinary["error"]
    limited = subs.normalize_claude(account, {"ok": False, "rate_limited": True, "retry_at": NOW + 30}, subs.Context(now=NOW))
    assert limited["status"] == "rate_limited" and limited["retry_at"] == NOW + 30
    refreshing = subs.normalize_claude(account, {"ok": False, "refresh_triggered": True}, subs.Context(now=NOW))
    assert refreshing["status"] == "refresh_triggered" and refreshing["retry_at"] == NOW + 60
    old = claude_fixture()
    old["stale"] = True
    old["ok"] = False
    old["observed_at"] = NOW - 500
    old["windows"] = [{"label": "weekly", "kind": "seven_day", "percent": 90, "resets_at": NOW - 1}]
    expired = subs.normalize_claude(account, old, subs.Context(now=NOW))
    assert expired["status"] == "stale"
    assert expired["windows"][0]["used"] is None
    assert expired["windows"][0]["remaining"] is None
    assert expired["windows"][0]["percent_used"] is None
    assert expired["windows"][0]["limit"] == 100


def chatgpt_fixture():
    return {
        "ok": True, "plan": "promax", "limit_reached": False, "source": subs.SOURCE["chatgpt"],
        "observed_at": NOW, "age_seconds": 0, "stale": False, "token_expires_at": NOW + 300,
        "windows": [{"label": "five-hour", "percent": 17, "resets_at": NOW + 3600},
                    {"label": "weekly", "percent": 42, "resets_at": NOW + 50000},
                    {"label": "gpt-6-astra weekly", "percent": 3, "resets_at": NOW + 50000}],
        "models": {"gpt-6-astra": {"available": True, "available_at": None},
                   "gpt-6-luna": {"available": False, "available_at": NOW + 80000}},
        "reset_credits": [{"expires_at": NOW + 1000, "granted_at": NOW - 1000, "title": "Weekly reset"}],
        "account": {"label": "work", "codex_home": "/home/private/codex", "opencode_credential_id": "cred_work",
                    "active": True, "active_credential_id": "cred_work", "active_credential_label": "Work",
                    "active_label": "work", "binding": "configured label → saved OpenCode credential ID"},
        "cache_tag": "DO-NOT-EMIT", "account_key": "DO-NOT-EMIT", "notes": [],
    }


def test_normalize_chatgpt_today_shape_and_secret_projection():
    result = subs.normalize_chatgpt(make_account("chatgpt", "work"), chatgpt_fixture(), subs.Context(now=NOW))
    assert result["status"] == "ok"
    assert result["account"]["identity"] == "cred_work" and result["account"]["active"] is True
    assert result["account"]["plan"] == "promax"
    assert [w["id"] for w in result["windows"]] == ["5h", "weekly", "weekly:gpt-6-astra"]
    assert result["windows"][2]["scope"] == "model" and result["windows"][2]["model"] == "gpt-6-astra"
    assert result["banked_resets"] == [{"count": 1, "clears": ["weekly"], "expires_at": NOW + 1000,
                                        "granted_at": NOW - 1000, "title": "Weekly reset",
                                        "usable_now": None, "paused": None}]
    assert result["models"]["gpt-6-luna"]["available"] is False
    assert result["provider_data"]["quota_state"] == "mapped"
    assert result["provider_data"]["account_stamp"]["active_label"] == "work"
    encoded = json.dumps(result)
    assert "/home/private" not in encoded and "DO-NOT-EMIT" not in encoded


def test_normalize_chatgpt_stale_unverified_and_auth():
    stale_raw = chatgpt_fixture()
    stale_raw.update(ok=False, stale=True, error="HTTP 500", age_seconds=45)
    stale = subs.normalize_chatgpt(make_account("chatgpt", "work"), stale_raw, subs.Context(now=NOW))
    assert stale["status"] == "stale" and stale["stale"] is True and stale["ok"] is False
    unverified_raw = chatgpt_fixture()
    unverified_raw["account"] = {"label": None, "binding": "default Codex login; UNVERIFIED", "active": None}
    unverified = subs.normalize_chatgpt(make_account("chatgpt", "default"), unverified_raw, subs.Context(now=NOW))
    assert unverified["provider_data"]["quota_state"] == "unverified"
    auth = subs.normalize_chatgpt(make_account("chatgpt", "work"),
                                  {"ok": False, "error": "no usable Codex ChatGPT login; run `codex login`",
                                   "needs_login": True, "stale": True, "observed_at": NOW - 100},
                                  subs.Context(now=NOW))
    assert auth["status"] == "auth_needed"  # auth precedence outranks the last-good stale reading
    assert auth["stale"] is True
    coded = subs.normalize_chatgpt(make_account("chatgpt", "work"),
                                   {"ok": False, "error": "HTTP 400 (invalid_grant)", "error_code": "invalid_grant"},
                                   subs.Context(now=NOW))
    assert coded["status"] == "auth_needed"
    prose_only = subs.normalize_chatgpt(make_account("chatgpt", "work"),
                                        {"ok": False, "error": "transient error mentioning refresh token"},
                                        subs.Context(now=NOW))
    assert prose_only["status"] == "unavailable"  # prose alone never decides auth_needed
    missing = subs.normalize_chatgpt(make_account("chatgpt", "missing"),
                                     {"ok": False, "error": "missing is not a configured ChatGPT account",
                                      "unenrolled": True},
                                     subs.Context(now=NOW))
    assert missing["status"] == "auth_needed" and "codex login" in missing["error"]


def test_conform_fills_fields_maps_status_and_drops_provider_data():
    account = make_account("kimi")
    raw = {"status": "legacy", "account": {"identity": "opaque", "active": False, "binding": "fixture"},
           "windows": [{"id": "5h", "label": "five-hour", "kind": "rolling_5h", "seconds": 18000,
                        "unit": "percent", "used": 12.345, "resets_at": NOW + 10}],
           "provider_data": {"user_level_name": "Ultra", "raw": "DO-NOT-EMIT"},
           "notes": ["safe"]}
    result = subs.conform(raw, account, {"legacy": "ok"})
    assert result["status"] == "ok" and result["ok"] is True
    assert result["windows"][0]["percent_used"] == 12.35
    assert result["windows"][0]["used"] == 12.35 and result["windows"][0]["remaining"] == 87.65
    assert result["provider_data"] == {"user_level_name": "Ultra"}
    assert result["balances"] == [] and result["banked_resets"] is None and result["models"] is None
    assert result["capabilities"]["model_families"] == ["kimi-code-plan-global/"]
    assert "DO-NOT-EMIT" not in json.dumps(result)


def test_conform_out_of_range_percentage_is_unknown_not_invented():
    result = subs.conform({"status": "ok", "windows": [{"id": "weekly", "unit": "percent", "used": 140}]},
                          make_account("kimi"))
    window = result["windows"][0]
    assert window["percent_used"] is None and window["used"] is None and window["remaining"] is None
    assert window["limit"] == 100


def test_clean_text_redacts_secrets_paths_and_emails_but_keeps_source():
    cleaned = subs._clean_text("Bearer SECRET access_token=TOKEN person@example.com /home/private/file")
    assert "SECRET" not in cleaned and "TOKEN" not in cleaned
    assert "person@example.com" not in cleaned and "/home/private" not in cleaned
    assert subs._clean_text(subs.SOURCE["claude"]) == subs.SOURCE["claude"]


def test_api_adapters_are_wired_with_capabilities(tmp_path, monkeypatch):
    providers = ("kimi", "zai", "grok", "openrouter", "ollama", "opendesign", "opencode-go", "commandcode")
    rows = [document(provider)["accounts"][0] for provider in providers]
    path = write_registry(tmp_path, {"schemaVersion": 1, "accounts": rows})
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    monkeypatch.setattr(subs, "_read_new_raw", lambda provider, account, options, ctx: {
        "status": "ok", "ok": True, "observed_at": NOW, "windows": [], "balances": [], "notes": []})
    for provider in providers:
        result = subs.read_usage(f"{provider}:main")
        assert result["status"] == "ok" and result["ok"] is True
        assert result["capabilities"]["read_usage"] is True
        # A provider whose module declares a meter wake renews in the background (oc_usage_wake).
        assert result["capabilities"]["renew"] == ("background" if provider in ("grok", "opendesign") else "none")
        assert result["capabilities"]["switch_modes"] == []
    assert [r["provider"] for r in subs.read_all()] == [*providers, "neon"]


def test_ollama_account_follows_the_active_key_and_reports_extra_usage(tmp_path):
    data = document("ollama", "main", plan="Max",
                    credentials=[{"kind": "opencode", "integration": "ollama-cloud", "id": None}])
    account = subs._validate_file(write_registry(tmp_path, data))[0][0]
    assert account.credentials[0]["id"] is None and account.plan == "Max"
    raw = {"ok": True, "status": "ok", "observed_at": NOW, "source": subs.SOURCE["ollama"],
           "account": {"identity": "cred_ollama", "active": True},
           "windows": [{"id": "monthly", "label": "monthly", "kind": "monthly", "unit": "usd",
                        "used": 27.5, "limit": 100, "remaining": 72.5, "resets_at": NOW + 60}],
           "balances": [{"id": "purchased", "label": "purchased credits", "kind": "prepaid",
                         "currency": "USD", "remaining": 25, "enabled": True}],
           "provider_data": {"allowance_usd": 100, "purchased_usd": 25,
                             "period": {"from": "2026-11-18T09:30:00Z", "until": "2026-12-18T09:30:00Z"},
                             "raw": "DO-NOT-EMIT"},
           "notes": []}
    result = subs.conform(raw, account)
    assert result["account"]["plan"] == "Max" and result["status"] == "ok"
    assert result["windows"][0]["unit"] == "usd" and result["windows"][0]["percent_used"] == 27.5
    assert result["balances"][0]["kind"] == "prepaid" and result["balances"][0]["enabled"] is True
    assert result["capabilities"]["model_families"] == ["ollama-cloud/"]
    assert result["capabilities"]["concurrency_limit"] == 10
    assert result["capabilities"]["quota_kind"] == "both"
    assert result["capabilities"]["at_limit"] == "extra_usage"
    assert result["provider_data"] == {"allowance_usd": 100, "purchased_usd": 25,
                                       "period": {"from": "2026-11-18T09:30:00Z",
                                                  "until": "2026-12-18T09:30:00Z"}}
    assert "DO-NOT-EMIT" not in json.dumps(result)
    stopped = subs.conform({**raw, "balances": []}, account)
    assert stopped["capabilities"]["at_limit"] == "stop"


def test_disabled_account_never_calls_reader(tmp_path, monkeypatch):
    path = write_registry(tmp_path, document("claude", "home", enabled=False))
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    monkeypatch.setattr(subs, "_read_claude_raw", lambda *args: pytest.fail("disabled account was read"))
    result = subs.read_usage("claude:home")
    assert result["status"] == "disabled" and result["windows"] == [] and result["balances"] == []


def test_adapter_exception_is_secret_free_unavailable(tmp_path, monkeypatch):
    path = write_registry(tmp_path, document("kimi", "main"))
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    adapter = subs.ADAPTERS["kimi"]

    def explode(*args):
        raise RuntimeError("raw body with SECRET")

    monkeypatch.setitem(subs.ADAPTERS, "kimi", replace(adapter, read_raw=explode))
    result = subs.read_usage("kimi:main")
    assert result["status"] == "unavailable"
    assert result["error"] == "kimi reader failed (RuntimeError)"
    assert "SECRET" not in json.dumps(result)


def test_renew_none_adds_note(tmp_path, monkeypatch):
    path = write_registry(tmp_path, document("kimi", "main"))
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    monkeypatch.setattr(subs, "_read_new_raw", lambda *args: {"status": "unavailable", "error": "offline"})
    result = subs.renew("kimi:main")
    assert result["status"] == "unavailable"
    assert result["notes"][-1] == "this provider has no deliberate renewal"


def test_cli_list_and_check_success_and_invalid(tmp_path, monkeypatch, capsys):
    path = write_registry(tmp_path, document("kimi", "main"))
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    assert subs.main(["list"]) == 0
    output = capsys.readouterr().out
    assert "kimi:main · Kimi Code" in output
    assert subs.main(["check", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["valid"] is True
    path.write_text("bad", encoding="utf-8")
    assert subs.main(["check", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["valid"] is False and report["problems"]


def test_check_notes_wide_mode_without_invalidating(tmp_path, monkeypatch, capsys):
    path = write_registry(tmp_path, document("kimi", "main"))
    path.chmod(0o644)
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    assert subs.main(["check"]) == 0
    output = capsys.readouterr().out
    assert "wider than 0600 (not enforced)" in output
    assert "OK " in output


def test_cli_snapshot_prints_json_and_uses_reading_exit_status(tmp_path, monkeypatch, capsys):
    path = write_registry(tmp_path, document("kimi", "main"))
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    seen = []

    def raw(provider, account, options, ctx):
        seen.append((provider, options.force, options.renew))
        return {"status": "ok", "ok": True, "observed_at": NOW, "windows": [], "balances": []}

    monkeypatch.setattr(subs, "_read_new_raw", raw)
    assert subs.main(["snapshot"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["schemaVersion"] == 1 and [a["id"] for a in output["accounts"]] == ["kimi:main", "neon:host"]
    assert "registry" not in output and "omitted_disabled" not in output
    assert subs.main(["snapshot", "--provider", "kimi", "--refresh-only"]) == 0
    kimi_out = json.loads(capsys.readouterr().out)
    assert kimi_out["providers"] == [{"provider": "kimi"}]
    assert sorted(seen[:2]) == [("kimi", False, "auto"), ("neon", False, "auto")]
    assert seen[-1] == ("kimi", True, "never")


def test_cli_snapshot_omits_disabled_unless_all_and_drops_diagnostic_bloat(tmp_path, monkeypatch, capsys):
    doc = {"schemaVersion": 1, "accounts": [
        document("kimi", "main")["accounts"][0],
        document("openrouter", "main")["accounts"][0],
        {"provider": "ledger", "label": "go", "enabled": False, "credentials": [{"kind": "local"}],
         "settings": {"opencode_providers": ["opencode-go"], "windows": {"5h": 100}}},
    ]}
    path = write_registry(tmp_path, doc)
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    fake_readings = [
        {
            "schemaVersion": 1, "id": "kimi:main", "provider": "kimi",
            "account": {"label": "main", "identity": "cred_kimi", "active": True,
                        "binding": "OpenCode active credential", "plan": "Ultra", "origin": "file"},
            "ok": True, "status": "ok", "source": "coding/v1/usages", "observed_at": NOW,
            "age_seconds": 12.4, "stale": False, "error": None, "retry_at": None,
            "windows": [{
                "id": "5h", "label": "five-hour", "kind": "rolling_5h", "seconds": 18000, "unit": "percent",
                "used": 25.0, "limit": 100, "remaining": 75.0, "percent_used": 25.0, "percent_resolution": 1,
                "resets_at": NOW + 3600.4, "reset_semantics": "timestamp", "scope": "account", "model": None,
                "pace": {
                    "burn_per_hour": {
                        "h1": {"rate": 10.0, "measured_over_hours": 1.0},
                        "h6": {"rate": 5.5, "measured_over_hours": 5.0},
                        "h24": {"rate": 4.25, "measured_over_hours": 12.0},
                    },
                    "hours_left": 1.0, "line_per_hour": 60.0,
                    "projected_percent_at_reset": {"h1": 35.0, "h6": 30.5, "h24": 29.25},
                    "state": "cold", "estimated": False,
                },
            }],
            "balances": [{"id": "wallet", "label": "wallet", "kind": "wallet", "currency": "USD",
                          "total": 100.0, "used": 0.0, "remaining": 100.0, "enabled": False, "pace": None}],
            "banked_resets": [{"count": 1, "title": "unused banked reset prose"}],
            "models": {"m1": {"available": True, "available_at": None}},
            "capabilities": {"read_usage": True, "quota_kind": "both"},
            "provider_data": {"windows_ratio": {"5h": 0.25}, "login": {"warning": "sign-in expires soon"},
                              "native_overage": {"state": "allowed"}, "extra_usage": {"is_enabled": False}},
            "notes": ["verbose explanatory note"], "peak": None,
        },
        {
            "schemaVersion": 1, "id": "openrouter:main", "provider": "openrouter",
            "account": {"label": "main", "identity": "cred_or", "active": True, "binding": "OpenRouter",
                        "plan": None, "origin": "file"},
            "ok": True, "status": "ok", "source": "api/v1/credits", "observed_at": NOW,
            "age_seconds": 0, "stale": False, "error": None, "retry_at": None,
            "windows": [],
            "balances": [{"id": "credits", "label": "prepaid credit", "kind": "prepaid", "currency": "USD",
                          "total": 100.0, "used": 80.0, "remaining": 20.0, "enabled": None,
                          "warn_below": 50.0, "low": True,
                          "pace": {"burn_per_day": {"d1": {"rate": 3.19, "measured_over_hours": 24.0},
                                                    "d7": {"rate": 12.5, "measured_over_hours": 168.0}},
                                   "estimated": False}}],
            "banked_resets": None, "models": None, "capabilities": {"read_usage": True},
            "provider_data": {"keys": [{"name": "current", "usage": 80.0}], "credits_endpoint": "ok"},
            "notes": [], "peak": None,
        },
        {
            "schemaVersion": 1, "id": "ledger:go", "provider": "ledger",
            "account": {"label": "go", "identity": None, "active": None, "binding": "configured",
                        "plan": "Go Plus", "origin": "file"},
            "ok": False, "status": "disabled", "source": "ledger", "observed_at": None,
            "age_seconds": None, "stale": False, "error": None, "retry_at": None,
            "windows": [], "balances": [], "banked_resets": None, "models": None,
            "capabilities": {"read_usage": False}, "provider_data": {}, "notes": [], "peak": None,
        },
    ]
    full_envelope = {
        "schemaVersion": 1, "generated_at": NOW + 0.4,
        "registry": {"source": "file", "path": str(path), "error": None, "warnings": []},
        "providers": [
            {"provider": "kimi", "title": "Kimi Code", "quota_kind": "both",
             "active": "kimi:main", "accounts": ["kimi:main"]},
            {"provider": "openrouter", "title": "OpenRouter", "quota_kind": "balance",
             "active": "openrouter:main", "accounts": ["openrouter:main"]},
            {"provider": "ledger", "title": "Usage ledger", "quota_kind": "windows",
             "active": None, "accounts": ["ledger:go"]},
        ],
        "accounts": fake_readings,
    }
    monkeypatch.setattr(subs, "snapshot", lambda provider=None, force=False: full_envelope)

    assert subs.main(["snapshot"]) == 0
    raw_out = capsys.readouterr().out
    assert ": " not in raw_out.split('"login_warning"')[0]  # compact JSON separators
    out = json.loads(raw_out)
    assert out["schemaVersion"] == 1 and out["generated_at"] == int(NOW)
    assert "registry" not in out
    assert out["omitted_disabled"] == 1
    assert out["providers"] == [{"provider": "kimi", "active": "kimi:main"},
                                {"provider": "openrouter", "active": "openrouter:main"}]
    assert [a["id"] for a in out["accounts"]] == ["kimi:main", "openrouter:main"]
    kimi = out["accounts"][0]
    for dropped in ("schemaVersion", "account", "ok", "stale", "source", "observed_at", "error", "retry_at",
                    "balances", "banked_resets", "models", "capabilities", "provider_data", "notes", "peak"):
        assert dropped not in kimi
    assert kimi["active"] is True and kimi["age_seconds"] == 12
    assert kimi["login_warning"] == "sign-in expires soon" and kimi["overage"] == "allowed"
    assert kimi["windows"] == [{
        "id": "5h", "percent_used": 25, "remaining": 75, "resets_at": int(NOW + 3600),
        "pace": {"state": "cold", "hours_left": 1, "line_per_hour": 60,
                 "burn_per_hour": 4.25, "projected_pct": 29.2},
    }]
    or_acct = out["accounts"][1]
    assert or_acct["balances"] == [{
        "id": "credits", "currency": "USD", "remaining": 20, "total": 100,
        "low": True, "warn_below": 50, "burn_per_day": {"d1": 3.19, "d7": 12.5},
    }]

    assert subs.main(["snapshot", "--all"]) == 0
    out_all = json.loads(capsys.readouterr().out)
    assert "omitted_disabled" not in out_all
    assert [a["id"] for a in out_all["accounts"]] == ["kimi:main", "openrouter:main", "ledger:go"]
    assert out_all["accounts"][-1] == {"id": "ledger:go", "provider": "ledger", "status": "disabled"}

    # No dump flags behind --verbose or --compact per output contract rules 1 & 2.
    for forbidden in ("--verbose", "--compact", "--max-lines"):
        with pytest.raises(SystemExit) as caught:
            subs.main(["snapshot", forbidden])
        assert caught.value.code == 2
        capsys.readouterr()


def test_cli_snapshot_preserves_actionable_nonpercent_windows_alerts_and_help_budget(monkeypatch, capsys):
    envelope = {
        "schemaVersion": 1, "generated_at": NOW,
        "registry": {"source": "compat", "path": "/tmp/sub.json", "error": "bad json", "warnings": ["w1"]},
        "providers": [{"provider": "ollama", "active": "ollama:main"},
                      {"provider": "neon", "active": None},
                      {"provider": "openrouter", "active": None}],
        "accounts": [
            {
                "id": "ollama:main", "provider": "ollama", "account": {"active": True},
                "ok": True, "status": "ok", "age_seconds": 0, "stale": False,
                "windows": [{"id": "monthly", "model": "deepseek", "unit": "usd",
                             "used": 172.2262, "limit": 300.0, "remaining": 127.7738,
                             "percent_used": 57.41, "resets_at": NOW + 1000,
                             "pace": {"state": "on_line", "estimated": True}}],
                "balances": [],
                "peak": {"now": False, "next_start": NOW + 500.4, "next_end": NOW + 900.2, "multiplier": 2},
                "models": {"ok-model": {"available": True, "available_at": None},
                           "blocked": {"available": False, "available_at": NOW + 300.2}},
                "provider_data": {"limit_reached": True, "eligible": False, "model_covered": False,
                                  "unpriced_calls": 3},
            },
            {
                "id": "neon:second", "provider": "neon", "account": {"active": False},
                "ok": False, "status": "auth_needed", "stale": True, "age_seconds": 900,
                "error": "verify account", "retry_at": NOW + 60.4,
                "windows": [{"id": "5h", "unit": "percent", "percent_used": None, "remaining": None,
                             "resets_at": NOW - 10}],
                "balances": [],
                "provider_data": {"validation_required": True, "last_read_error": "Bearer SECRET-TOK"},
            },
            {
                "id": "openrouter:main", "provider": "openrouter", "account": {"active": None},
                "ok": True, "status": "ok", "age_seconds": 0, "stale": False,
                "windows": [],
                "balances": [{"id": "credits", "currency": "USD", "total": None, "used": 12.5,
                              "remaining": None, "enabled": None}],
                "provider_data": {},
            },
        ],
    }
    monkeypatch.setattr(subs, "snapshot", lambda provider=None, force=False: envelope)
    assert subs.main(["snapshot"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["registry"] == {"error": "bad json", "warnings": ["w1"]}
    ollama = out["accounts"][0]
    assert ollama["windows"] == [{
        "id": "monthly", "model": "deepseek", "unit": "usd",
        "used": 172.23, "limit": 300, "remaining": 127.77, "percent_used": 57.4,
        "resets_at": int(NOW + 1000), "pace": {"state": "on_line", "estimated": True},
    }]
    assert ollama["peak"] == {"now": False, "next_start": int(NOW + 500), "next_end": int(NOW + 900), "multiplier": 2}
    assert ollama["models"] == {"blocked": {"available": False, "available_at": int(NOW + 300)}}
    assert ollama["limit_reached"] is True and ollama["eligible"] is False
    assert ollama["model_covered"] is False and ollama["unpriced_calls"] == 3
    neon = out["accounts"][1]
    assert neon["stale"] is True and neon["retry_at"] == int(NOW + 60)
    assert neon["validation_required"] is True
    assert "SECRET-TOK" not in neon["last_read_error"] and "Bearer <redacted>" in neon["last_read_error"]
    assert neon["windows"] == [{"id": "5h", "percent_used": None, "resets_at": int(NOW - 10)}]
    assert out["accounts"][2]["balances"] == [{"id": "credits", "currency": "USD", "used": 12.5}]

    for argv in (["--help"], ["snapshot", "--help"]):
        with pytest.raises(SystemExit) as caught:
            subs.main(argv)
        assert caught.value.code == 0
        help_text = capsys.readouterr().out
        assert len(help_text.encode("utf-8")) <= 2048
        if argv[0] == "snapshot":
            assert "--all" in help_text and "usage --json" in help_text


def test_public_adapter_order_switch_constants_and_sections(tmp_path, monkeypatch):
    monkeypatch.setenv(subs.REGISTRY_ENV, str(tmp_path / "absent.json"))
    assert list(subs.ADAPTERS) == ["claude", "chatgpt", "kimi", "zai", "grok", "openrouter", "ollama", "opendesign", "opencode-go",
                                   "commandcode", "neon", "ledger"]
    assert subs.SWITCH_MODES == {"claude": ("new_work", "migrate"), "chatgpt": ("activate",)}
    assert set(subs.SWITCHES) == {"claude", "chatgpt"}
    result = subs.snapshot()
    assert result["schemaVersion"] == 1 and [row["id"] for row in result["accounts"]] == ["neon:host"]
    assert [row["provider"] for row in result["providers"]] == list(subs.ADAPTERS)


def test_public_example_and_schema_have_no_private_labels_or_ids():
    for path in (EXAMPLE, SCHEMA):
        text = path.read_text()
        for forbidden in ("daniel347x", "cred_1", "personal", "third", ".codex", ".claude"):
            assert forbidden not in text
    example = json.loads(EXAMPLE.read_text())
    assert {a["label"] for a in example["accounts"]} <= {"home", "office", "main", "go"}
    assert all(a["label"] != "default" for a in example["accounts"])


def test_no_secret_in_any_cli_output(tmp_path, monkeypatch, capsys):
    secret = "VERY-SECRET-TOKEN"
    path = write_registry(tmp_path, document("kimi", "main"))
    monkeypatch.setenv(subs.REGISTRY_ENV, str(path))
    monkeypatch.setattr(subs, "unreferenced_credentials", lambda: [])
    monkeypatch.setattr(subs, "_read_new_raw", lambda *args: {
        "status": "unavailable", "error": f"Bearer {secret}", "windows": [], "balances": []})
    assert subs.main(["list", "--json"]) == 0
    assert subs.main(["check", "--json"]) == 0
    assert subs.main(["snapshot"]) == 1
    assert subs.main(["use", "kimi:main"]) == 1
    output = capsys.readouterr().out
    assert secret not in output
    assert "Bearer <redacted>" in output
    assert "/api/credential" not in output


def test_quota_state_uses_typed_error_kind_not_registry_words():
    assert subs._quota_state({"error_kind": "registry_invalid", "error": "completely reworded"}) == "invalid"
    assert subs._quota_state({"quota_state": "invalid", "error": "reworded"}) == "invalid"
    assert subs._quota_state({"error": "invalid malformed registry json unknown field"}) == "unknown"
