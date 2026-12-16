"""Offline tests for rebuilt oc_subscriptions registry, schema, R16 enroll, billing_account, and normalization."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import threading

import pytest

import chatgpt_accounts
import oc_subscriptions as subs
from engine.login import schema as login_schema
from engine.neon_gate import schema as neon_gate_schema
from engine.room import Room
from engine.store import Store

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _write(tmp_path: Path, accounts: list[dict], name: str = "subscriptions.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps({"schemaVersion": 1, "accounts": accounts}), encoding="utf-8")
    return path


def test_example_registry_validates_against_schema_and_loader():
    schema = json.loads((REPO / "config/subscriptions.schema.json").read_text(encoding="utf-8"))
    example = json.loads((REPO / "config/subscriptions.example.json").read_text(encoding="utf-8"))
    schema_text = json.dumps(schema)
    example_text = json.dumps(example)
    for forbidden in ("selected_at", "first_use", "limits", "windows", "anchor", "share", "concurrency"):
        assert forbidden not in schema_text or forbidden == "share" and False
    # Verify exact schema properties for ledger and neon
    ledger_rules = [r for r in schema["$defs"]["account"]["allOf"] if r["if"]["properties"]["provider"].get("const") == "ledger"][0]
    assert list(ledger_rules["then"]["properties"]["settings"]["properties"]) == ["providers"]
    assert ledger_rules["then"]["properties"]["settings"]["required"] == ["providers"]
    assert ledger_rules["then"]["properties"]["settings"]["additionalProperties"] is False

    neon_rules = [r for r in schema["$defs"]["account"]["allOf"] if r["if"]["properties"]["provider"].get("const") == "neon"][0]
    assert neon_rules["then"]["properties"]["settings"] == {"type": "object", "additionalProperties": False}

    try:
        import jsonschema
        jsonschema.validate(example, schema)
    except ImportError:
        pass

    reg = subs.load(REPO / "config/subscriptions.example.json")
    assert reg.source == "file"
    assert len(reg.accounts) == len(example["accounts"])


def test_registry_path_is_fixed_and_ignores_env(monkeypatch, tmp_path):
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(tmp_path / "ignored.json"))
    expected = Path.home() / ".config/opencode-companion/subscriptions.json"
    assert subs.registry_path() == expected


def test_absent_registry_returns_no_registry_and_zero_synthetic_accounts(tmp_path):
    missing = tmp_path / "missing.json"
    reg = subs.load(missing)
    assert reg.source == "no_registry"
    assert reg.accounts == []
    assert subs.accounts(path=missing) == []
    assert not missing.exists()


@pytest.mark.parametrize("bad_accounts, why", [
    ([{"provider": "neon", "label": "home", "credentials": [{"kind": "local", "id": "a@example.invalid"}],
       "settings": {"selected_at": 1700000000}}], "unknown setting"),
    ([{"provider": "ledger", "label": "go", "credentials": [{"kind": "ledger"}],
       "settings": {"providers": ["opencode-go"], "limits": {"m": 100}}}], "unknown setting"),
    ([{"provider": "ledger", "label": "go", "credentials": [{"kind": "ledger"}],
       "settings": {"providers": ["opencode-go"], "windows": [{"id": "5h", "seconds": 18000, "share": 0.2}]}}], "unknown setting"),
    ([{"provider": "ledger", "label": "go", "credentials": [{"kind": "ledger"}],
       "settings": {"providers": ["opencode-go"], "concurrency": 4}}], "unknown setting"),
    ([{"provider": "ledger", "label": "go", "credentials": [{"kind": "ledger"}], "settings": {}}], "providers"),
    ([{"provider": "kimi", "label": "a", "credentials": [{"kind": "opencode", "integration": "kimi-code-plan-global", "id": "cred_1"}]},
      {"provider": "kimi", "label": "b", "credentials": [{"kind": "opencode", "integration": "kimi-code-plan-global", "id": "cred_1"}]}], "already used"),
])
def test_validation_rejects_deleted_fields_and_invalid_entries(tmp_path, bad_accounts, why):
    path = _write(tmp_path, bad_accounts)
    with pytest.raises(subs.RegistryError) as exc:
        subs.load(path)
    assert why in str(exc.value)


def test_malformed_registry_raises_loudly_with_no_compat_fallback(tmp_path):
    bad = tmp_path / "subscriptions.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(subs.RegistryError):
        subs.load(bad)
    with pytest.raises(subs.RegistryError):
        subs.accounts(path=bad)
    with pytest.raises(subs.RegistryError):
        subs.status(path=bad)


def test_billing_account_exact_credential_match_only(tmp_path):
    subs_path = _write(tmp_path, [
        {"provider": "kimi", "label": "exact", "credentials": [
            {"kind": "opencode", "integration": "kimi-code-plan-global", "id": "cred_kimi_1"}]},
        {"provider": "zai", "label": "follow", "credentials": [
            {"kind": "opencode", "integration": "zai-coding-plan", "id": None}]},
        {"provider": "ledger", "label": "cmd", "credentials": [{"kind": "ledger"}],
         "settings": {"providers": ["commandcode"]}},
    ])
    cg_path = tmp_path / "chatgpt-accounts.json"
    cg_path.write_text(json.dumps({
        "work": {"codex_home": str(tmp_path / "codex-work"), "opencode_credential_id": "cred_cg_work"},
    }), encoding="utf-8")

    assert subs.billing_account("kimi-code-plan-global", "cred_kimi_1", path=subs_path) == "kimi:exact"
    assert subs.billing_account("kimi-code-plan-global", "cred_other", path=subs_path) is None
    # Follow-active id=None MUST NOT match any credential
    assert subs.billing_account("zai-coding-plan", "cred_any", path=subs_path) is None
    # Provider-wide ledger MUST NOT match any credential
    assert subs.billing_account("commandcode", "cred_cmd", path=subs_path) is None
    # OpenAI exact match from chatgpt-accounts.json
    assert subs.billing_account("openai", "cred_cg_work", chatgpt_path=cg_path) == "chatgpt:work"
    assert subs.billing_account("openai", "cred_unknown", chatgpt_path=cg_path) is None
    # Missing chatgpt registry propagates loudly
    with pytest.raises(chatgpt_accounts.RegistryError):
        subs.billing_account("openai", "cred_cg_work", chatgpt_path=tmp_path / "absent.json")


def test_active_opencode_never_defaults_null_credential_to_true_and_propagates_errors():
    acct_null = subs.Account("kimi", "follow", "kimi:follow", True, None,
                             ({"kind": "opencode", "integration": "kimi-code-plan-global", "id": None},), {}, "file")
    acct_exact = subs.Account("kimi", "exact", "kimi:exact", True, None,
                              ({"kind": "opencode", "integration": "kimi-code-plan-global", "id": "cred_1"},), {}, "file")

    ctx = subs.Context()
    ctx._integrations_read = True
    ctx._integrations = [{"id": "kimi-code-plan-global", "connections": [{"type": "credential", "id": "cred_1"}]}]
    active = subs._active_opencode([acct_null, acct_exact], ctx, "kimi")
    assert active["kimi:follow"] is None
    assert active["kimi:exact"] is True

    failing_ctx = subs.Context()
    failing_ctx._integrations_read = True
    failing_ctx._integrations_error = ConnectionRefusedError("down")
    with pytest.raises(ConnectionRefusedError):
        subs._active_opencode([acct_exact], failing_ctx, "kimi")


def test_normalize_claude_and_chatgpt_structured_only_no_fabricated_retry():
    claude_acct = subs.Account("claude", "home", "claude:home", True, None, ({"kind": "enrolled"},), {}, "file")
    ctx = subs.Context(now=1700000000.0)
    norm_claude = subs.normalize_claude(claude_acct, {"ok": True, "windows": [], "account": {"label": "home"}}, ctx)
    assert norm_claude["ok"] is True and norm_claude["status"] == "ok"
    assert "retry_at" not in norm_claude
    assert "email-matched" not in norm_claude["account"]["binding"]

    cg_acct = subs.Account("chatgpt", "work", "chatgpt:work", True, None, ({"kind": "enrolled"},), {}, "file")
    norm_cg = subs.normalize_chatgpt(
        cg_acct,
        {"ok": True, "windows": [], "account": {"label": "work", "opencode_credential_id": "cred_w",
                                                "binding": "UNVERIFIED prose ignored"}},
        ctx,
    )
    assert norm_cg["provider_data"]["quota_state"] == "mapped"


def test_status_reads_claude_room_selection_and_neon_login_plus_gate_read_only(tmp_path):
    path = _write(tmp_path, [
        {"provider": "claude", "label": "home", "credentials": [{"kind": "enrolled"}]},
        {"provider": "neon", "label": "personal", "credentials": [{"kind": "local", "id": "dan@example.com"}]},
    ])
    login_file = tmp_path / "agy-login.json"
    login_file.write_text(json.dumps({"id_token_email": "dan@example.com"}), encoding="utf-8")

    store = Store.memory()
    login_schema.ensure(store)
    neon_gate_schema.ensure(store)
    with store.write("login") as tx:
        tx.execute(
            "INSERT INTO login_selection (engine, label, config_dir, identity, scope, version, selected_at, selected_by) "
            "VALUES ('claude', 'home', 'default', 'dan@example.com', 'acc/org', 2, '2026-12-15T00:00:00Z', 'cc-1')"
        )
    with store.write("neon_gate") as tx:
        tx.execute(
            "INSERT INTO neon_gate (id, state, set_at, set_by, version) "
            "VALUES (1, 'open', '2026-12-15T00:00:00Z', 'cc-1', 1)"
        )
    try:
        ctx = subs.Context(room=Room.over(store), neon_login_path=login_file)
        rows = subs.status(path=path, ctx=ctx)
        by_id = {r["id"]: r for r in rows}
        assert by_id["claude:home"]["active"] is True
        assert by_id["neon:personal"]["active"] is True
        engines = subs._engine_answers(ctx)
        assert engines["claude"]["status"] == "ok" and engines["claude"]["data"]["label"] == "home"
        assert engines["neon"]["gate"]["status"] == "ok" and engines["neon"]["gate"]["data"]["state"] == "open"
        assert engines["neon"]["login"]["identity"] == hashlib.sha256(b"dan@example.com").hexdigest()[:16]
    finally:
        store.close()


def test_enroll_creates_updates_refuses_registry_changed_and_serializes_concurrent_writers(tmp_path):
    reg_path = tmp_path / "cfg" / "subscriptions.json"
    res1 = subs.enroll(
        {"provider": "neon", "label": "home", "credentials": [{"kind": "local", "id": "a@example.com"}]},
        path=reg_path,
    )
    assert res1["ok"] is True and res1["created"] is True and reg_path.exists()
    # Zero lock file left beside subscriptions.json
    assert [p.name for p in reg_path.parent.iterdir()] == ["subscriptions.json"]

    # Hand edit between read and re-check refuses registry_changed without overwriting
    def hand_edit(where: Path) -> None:
        data = json.loads(where.read_text(encoding="utf-8"))
        data["accounts"].append({"provider": "claude", "label": "hand", "credentials": [{"kind": "enrolled"}]})
        where.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(subs.RegistryError) as exc:
        subs.enroll(
            {"provider": "neon", "label": "work", "credentials": [{"kind": "local", "id": "b@example.com"}]},
            path=reg_path,
            _before_recheck_hook=hand_edit,
        )
    assert "registry_changed" in str(exc.value)
    assert [a.id for a in subs.accounts(path=reg_path)] == ["neon:home", "claude:hand"]

    # Concurrent writers contend on directory inode across os.replace with zero lost entries
    errors: list[BaseException] = []

    def worker(idx: int) -> None:
        try:
            subs.enroll(
                {"provider": "neon", "label": f"acct-{idx}", "credentials": [{"kind": "local", "id": f"u{idx}@example.com"}]},
                path=reg_path,
            )
        except BaseException as err:  # noqa: BLE001
            errors.append(err)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    ids = {a.id for a in subs.accounts(path=reg_path)}
    assert {"neon:home", "claude:hand", "neon:acct-0", "neon:acct-1", "neon:acct-2", "neon:acct-3"} <= ids


def test_capabilities_single_truth_across_usage_api_and_subscriptions(tmp_path, monkeypatch):
    """WO-2: oc_usage_api.read_provider and oc_subscriptions emit identical capabilities straight from allocator-providers.json."""
    import allocator_providers as ap
    import oc_usage_api as usage_api
    from claude_headless import census

    monkeypatch.setattr(census, "NEON_LOGIN_PATH", tmp_path / "neon-oauth-token.json")
    for mod in (
        "oc_usage_kimi", "oc_usage_zai", "oc_usage_go", "oc_usage_grok",
        "oc_usage_openrouter", "oc_usage_ollama", "oc_usage_opendesign",
        "oc_usage_cmdcode", "oc_usage_neon", "oc_usage_ledger",
    ):
        __import__(mod)

    data = ap.load_provider_data()
    assert subs.SWITCH_MODES["neon"] == ("manual",)
    assert subs.SWITCH_MODES["neon"] == tuple(data["providers"]["neon"]["capabilities"]["switch_modes"])

    for provider_id, spec in data["providers"].items():
        sub_caps = subs._static_capabilities(provider_id, None)
        assert sub_caps["renew"] == spec["capabilities"]["renew"], provider_id
        assert sub_caps["switch_modes"] == spec["capabilities"]["switch_modes"], provider_id
        if provider_id in usage_api.PROVIDERS:
            api_caps = usage_api.PROVIDERS[provider_id]["capabilities"]
            assert api_caps["renew"] == sub_caps["renew"] == spec["capabilities"]["renew"], provider_id
            assert api_caps["switch_modes"] == sub_caps["switch_modes"] == spec["capabilities"]["switch_modes"], provider_id

    # End-to-end read_provider emission check for neon and grok matches oc_subscriptions identically.
    neon_reading = usage_api.read_provider(
        "neon",
        account="alice",
        now=1_796_250_000.0,
        run=lambda: {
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
        },
        login_account=lambda: {"identity": "0123456789abcdef", "status": "known", "reason": None},
    )
    assert neon_reading["ok"] is True
    neon_sub_caps = subs._static_capabilities("neon", None)
    assert neon_reading["capabilities"]["renew"] == neon_sub_caps["renew"] == "none"
    assert neon_reading["capabilities"]["switch_modes"] == neon_sub_caps["switch_modes"] == ["manual"]

    grok_reading = usage_api.read_provider(
        "grok",
        now=1_796_250_000.0,
        credential_get=lambda *a, **k: [],
    )
    grok_sub_caps = subs._static_capabilities("grok", None)
    assert grok_reading["capabilities"]["renew"] == grok_sub_caps["renew"] == "explicit"
    assert grok_reading["capabilities"]["switch_modes"] == grok_sub_caps["switch_modes"] == []
