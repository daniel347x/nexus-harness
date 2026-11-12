"""P9 subscription switching: existing engines, normalized outcomes, no live native IO."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import chatgpt_accounts
import oc_chatgpt_accounts
import oc_claude_accounts
import oc_client
import oc_subscriptions as subs


def make_account(provider: str, label: str) -> subs.Account:
    adapter = subs.ADAPTERS[provider]
    credential = ({"kind": "enrolled"} if adapter.credential_kind == "enrolled" else
                  {"kind": "opencode", "integration": adapter.integration, "id": f"cred_{provider}"})
    return subs.Account(provider, label, f"{provider}:{label}", True, None,
                        (credential,), dict(adapter.settings), "file")


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    rows = [make_account("claude", label) for label in ("home", "work", "third")]
    rows += [make_account("chatgpt", label) for label in ("work", "personal")]
    rows += [make_account(provider, "main") for provider in ("kimi", "zai", "grok", "openrouter")]
    registry = subs.Registry(rows, "file", "registry.json", None, [])
    bindings = {label: chatgpt_accounts.Account(label, tmp_path / label, f"cred_{label}")
                for label in ("work", "personal")}
    monkeypatch.setenv("OC_USAGE_DB", str(tmp_path / "absent-usage.sqlite"))  # pace reads no real database

    def forbidden(*args, **kwargs):
        raise AssertionError("uninjected native IO")

    monkeypatch.setattr(subs, "_current_registry", lambda: registry)
    monkeypatch.setattr(subs.Context, "selected_account",
                        lambda self: {"label": "third", "identity": "claude-third", "epoch": 7})
    monkeypatch.setattr(subs.Context, "chatgpt_registry", lambda self: bindings)
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])
    monkeypatch.setattr(chatgpt_accounts, "account_for_label", lambda label: bindings[label])
    monkeypatch.setattr(oc_claude_accounts, "use", forbidden)
    monkeypatch.setattr(oc_chatgpt_accounts, "ChatGptReadiness", lambda **kwargs: forbidden())
    monkeypatch.setattr(oc_client, "oc_call", forbidden)
    monkeypatch.setattr(oc_client, "oc_raw", forbidden)
    return SimpleNamespace(registry=registry, bindings=bindings, tmp_path=tmp_path)


def test_claude_new_work_confirmed_uses_existing_engine_without_native_secrets(monkeypatch):
    calls = []

    def use(label):
        calls.append(label)
        return {"action": "default_only", "changed": True, "restarted": False,
                "account": {"label": "work", "identity": "claude-work", "epoch": 8,
                            "email": "private@example.test", "config_dir": "/private/login"},
                "running_accounts": [{"label": "third", "identity": "claude-third", "epoch": 7,
                                      "count": 4, "email": "private@example.test"}]}

    monkeypatch.setattr(oc_claude_accounts, "use", use)
    result = subs.switch_account("claude:work")
    assert calls == ["work"]
    assert result["ok"] and result["phase"] == "confirmed" and result["attempted"]
    assert result["mode"] == "new_work" and result["from"] == "claude:third"
    assert result["proof"] == {"label": "work", "identity": "claude-work", "epoch": 8}
    assert result["native"]["restarted"] is False
    assert result["native"]["running_accounts"][0]["count"] == 4
    serialized = json.dumps(result)
    assert "private@example.test" not in serialized and "/private" not in serialized
    assert "no restart or model call" in result["detail"]


def test_claude_unchanged_target_is_selector_proof_only(monkeypatch):
    monkeypatch.setattr(oc_claude_accounts, "use", lambda label: {
        "action": "default_only", "changed": False, "restarted": False,
        "account": {"label": "third", "identity": "claude-third", "epoch": 7}})
    result = subs.switch_account("claude:third", mode="new_work")
    assert result["ok"] and result["phase"] == "unchanged" and not result["attempted"]
    assert result["from"] == "claude:third"
    assert result["proof"]["identity"] == "claude-third"
    assert result["native"]["restarted"] is False


def test_claude_expected_active_conflict_does_not_call_engine(monkeypatch):
    result = subs.switch_account("claude:work", expected_active="claude:home")
    assert not result["ok"] and result["phase"] == "conflict" and not result["attempted"]
    assert result["from"] == "claude:third" and "nothing was selected" in result["detail"]


def test_claude_migrate_is_manager_action_with_exact_command_and_no_engine(monkeypatch):
    result = subs.switch_account("claude:work", mode="migrate")
    assert result["phase"] == "manager_action" and not result["ok"] and not result["attempted"]
    assert result["from"] == "claude:third" and result["proof"] is None
    assert result["command"] == ("oc.sh claude_restart --account work --close-idle "
                                 "--resume ‹EXACT_MANAGER_UUID› --notify-manager")
    assert "last act" in result["detail"] and "did not restart" in result["detail"]


def test_claude_engine_error_is_secret_and_path_free(monkeypatch):
    def use(label):
        raise RuntimeError("Bearer VERY-SECRET-TOKEN at /private/login")

    monkeypatch.setattr(oc_claude_accounts, "use", use)
    result = subs.switch_account("claude:work")
    assert result["phase"] == "failed" and result["attempted"]
    serialized = json.dumps(result)
    assert "VERY-SECRET-TOKEN" not in serialized and "/private" not in serialized
    assert "Bearer <redacted>" in result["detail"]


def test_claude_readback_mismatch_is_not_a_confirmation(monkeypatch):
    monkeypatch.setattr(oc_claude_accounts, "use", lambda label: {
        "action": "default_only", "changed": False, "restarted": False,
        "account": {"label": "home", "identity": "claude-home", "epoch": 9}})
    result = subs.switch_account("claude:work")
    assert result["phase"] == "failed" and not result["ok"]
    assert result["proof"]["label"] == "home" and "did not confirm work" in result["detail"]


def test_chatgpt_confirmed_calls_shared_engine_and_sanitizes_proof(monkeypatch):
    calls = []

    def use_account(target, **kwargs):
        calls.append((target, kwargs))
        return {"ok": True, "phase": "confirmed", "attempted": True,
                "fromCredentialId": "cred_work", "label": "personal",
                "detail": "personal ready: openai/gpt-6.1-sol-fast answered OK; catalogs ready in 3 observed Locations.",
                "proof": {"credential_id": "cred_personal", "model": "openai/gpt-6.1-sol-fast",
                          "answer": "OK", "locations": ["/tmp", "/private/worker"], "scope": "observed",
                          "probed": True, "cleanupWarning": None}}

    monkeypatch.setattr(oc_chatgpt_accounts, "use_account", use_account)
    result = subs.switch_account("chatgpt:personal", expected_active="chatgpt:work")
    assert len(calls) == 1
    target, kwargs = calls[0]
    assert target.label == "personal" and kwargs == {"expected_active_id": "cred_work"}
    assert result["ok"] and result["phase"] == "confirmed" and result["attempted"]
    assert result["mode"] == "activate" and result["from"] == "chatgpt:work"
    assert result["proof"]["answer"] == "OK" and result["proof"]["location_count"] == 2
    assert "locations" not in result["proof"]
    assert "/private" not in json.dumps(result)


def test_chatgpt_unchanged_target_still_reports_exact_model_proof(monkeypatch):
    monkeypatch.setattr(oc_chatgpt_accounts, "use_account", lambda target, **kwargs: {
        "ok": True, "phase": "confirmed", "attempted": False,
        "fromCredentialId": "cred_work", "label": "work",
        "detail": "work ready: openai/gpt-6.1-sol-fast answered OK; catalogs ready in 2 observed Locations.",
        "proof": {"credential_id": "cred_work", "model": "openai/gpt-6.1-sol-fast", "answer": "OK",
                  "locations": ["/tmp", "/service-default"], "probed": True, "cleanupWarning": None}})
    result = subs.switch_account("chatgpt:work")
    assert result["ok"] and result["phase"] == "unchanged" and not result["attempted"]
    assert result["from"] == "chatgpt:work"
    assert result["proof"]["probed"] and result["proof"]["answer"] == "OK"
    assert result["proof"]["location_count"] == 2


def test_chatgpt_verified_rollback_is_restored_not_success(monkeypatch):
    monkeypatch.setattr(oc_chatgpt_accounts, "use_account", lambda target, **kwargs: {
        "ok": False, "phase": "failed", "attempted": True, "restored": True,
        "fromCredentialId": "cred_work", "label": "personal",
        "detail": "personal's login was not verified; switched back to work, which answered OK.",
        "rollbackProof": {"credential_id": "cred_work", "model": "openai/gpt-6.1-sol-fast",
                          "answer": "OK", "locations": ["/tmp"], "probed": True, "cleanupWarning": None}})
    result = subs.switch_account("chatgpt:personal")
    assert not result["ok"] and result["phase"] == "restored" and result["attempted"]
    assert result["from"] == "chatgpt:work" and result["proof"]["answer"] == "OK"
    assert result["native"]["rollbackProof"]["location_count"] == 1
    assert "switched back to work" in result["detail"]


def test_chatgpt_native_conflict_and_changed_map_to_conflict(monkeypatch):
    for native_phase in ("conflict", "changed"):
        monkeypatch.setattr(oc_chatgpt_accounts, "use_account", lambda target, _phase=native_phase, **kwargs: {
            "ok": False, "phase": _phase, "attempted": False, "fromCredentialId": "cred_work",
            "detail": "another native caller selected a different login; nothing was overwritten."})
        result = subs.switch_account("chatgpt:personal")
        assert result["phase"] == "conflict" and not result["ok"] and not result["attempted"]


def test_unexpected_chatgpt_engine_error_is_type_only(monkeypatch):
    def use_account(target, **kwargs):
        raise RuntimeError("VERY-SECRET-TOKEN and native response body")

    monkeypatch.setattr(oc_chatgpt_accounts, "use_account", use_account)
    result = subs.switch_account("chatgpt:personal")
    assert result["phase"] == "failed" and result["attempted"]
    assert result["detail"] == "chatgpt switch failed (RuntimeError)"
    assert "VERY-SECRET-TOKEN" not in json.dumps(result)


def test_chatgpt_native_error_text_is_redacted(monkeypatch):
    monkeypatch.setattr(oc_chatgpt_accounts, "use_account", lambda target, **kwargs: {
        "ok": False, "phase": "failed", "attempted": False, "fromCredentialId": "cred_work",
        "detail": "Bearer VERY-SECRET-TOKEN", "error": "api_key=VERY-SECRET-TOKEN"})
    result = subs.switch_account("chatgpt:personal")
    serialized = json.dumps(result)
    assert "VERY-SECRET-TOKEN" not in serialized
    assert result["detail"] == "Bearer <redacted>"
    assert result["native"]["error"] == "api_key=<redacted>"


@pytest.mark.parametrize("provider,reason", [
    ("grok", "metered API billing"),
    ("kimi", "no concurrency or refusal probe"),
    ("zai", "no second subscription"),
    ("openrouter", "no second key"),
])
def test_four_providers_are_unsupported_with_reason_and_no_modes(provider, reason):
    result = subs.switch_account(f"{provider}:main")
    assert not result["ok"] and result["phase"] == "unsupported" and not result["attempted"]
    assert result["mode"] is None and result["command"] is None and result["from"] is None
    assert reason in result["detail"]
    item = next(a for a in subs.accounts(provider) if a.label == "main")
    assert subs.ADAPTERS[provider].capabilities(item, None)["switch_modes"] == []
    assert provider not in subs.SWITCHES


def test_bad_modes_and_cross_provider_expectation_are_input_errors():
    with pytest.raises(subs.RegistryError, match="switch mode"):
        subs.switch_account("claude:work", mode="activate")
    with pytest.raises(subs.RegistryError, match="switch mode"):
        subs.switch_account("chatgpt:work", mode="migrate")
    with pytest.raises(subs.RegistryError, match="not a claude account"):
        subs.switch_account("claude:work", expected_active="chatgpt:work")


def test_use_command_json_text_manager_action_and_input_error(monkeypatch, capsys):
    monkeypatch.setattr(subs, "switch_account", lambda ref, mode=None: {
        "schemaVersion": 1, "ok": True, "id": ref, "mode": mode or "new_work", "phase": "unchanged",
        "attempted": False, "from": ref, "detail": "already selected", "proof": {}, "command": None, "native": {}})
    assert subs.main(["use", "claude:third", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["phase"] == "unchanged"
    assert subs.main(["use", "claude:third"]) == 0
    assert capsys.readouterr().out.strip() == "already selected"

    monkeypatch.setattr(subs, "switch_account", lambda ref, mode=None: {
        "schemaVersion": 1, "ok": False, "id": ref, "mode": "migrate", "phase": "manager_action",
        "attempted": False, "from": "claude:third", "detail": "Manager action required",
        "proof": None, "command": "oc.sh claude_restart --account work --close-idle --resume ‹EXACT_MANAGER_UUID› --notify-manager",
        "native": {}})
    assert subs.main(["use", "claude:work", "--mode", "migrate"]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "Manager action required" and lines[1].startswith("oc.sh claude_restart")

    def bad(ref, mode=None):
        raise subs.RegistryError("unknown subscription account claude:missing")

    monkeypatch.setattr(subs, "switch_account", bad)
    assert subs.main(["use", "claude:missing", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert not report["ok"] and "unknown subscription account" in report["detail"]


def test_real_cli_unsupported_json_exit_one(capsys):
    assert subs.main(["use", "kimi:main", "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["phase"] == "unsupported" and result["id"] == "kimi:main"


def test_chatgpt_inprocess_wrapper_passes_exact_engine_arguments(monkeypatch):
    calls = []

    class Checker:
        def use(self, credential_id, **kwargs):
            calls.append((credential_id, kwargs))
            return {"ok": True}

    checker = Checker()
    monkeypatch.setattr(oc_chatgpt_accounts, "ChatGptReadiness", lambda **kwargs: checker)
    account = chatgpt_accounts.Account("personal", Path("/unused"), "cred_personal")
    result = oc_chatgpt_accounts.use_account(account, directory="/probe", timeout=12,
                                             probe_timeout=34, expected_active_id="cred_work")
    assert result == {"ok": True}
    assert calls == [("cred_personal", {"label": "personal", "expected_active_id": "cred_work"})]
