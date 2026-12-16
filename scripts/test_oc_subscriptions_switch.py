"""Offline tests for rebuilt oc_subscriptions.switch_account (Claude Room, ChatGPT R18, Neon manual-only)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import chatgpt_accounts
import oc_chatgpt_accounts
import oc_claude_accounts
import oc_subscriptions as subs
from engine.login import schema as login_schema
from engine.neon_gate import schema as neon_gate_schema
from engine.room import Room
from engine.store import Store


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _write(tmp_path: Path, accounts: list[dict]) -> Path:
    path = tmp_path / "subscriptions.json"
    path.write_text(json.dumps({"schemaVersion": 1, "accounts": accounts}), encoding="utf-8")
    return path


def test_claude_switch_uses_room_login_selection_and_oc_claude_accounts_use(tmp_path, monkeypatch):
    path = _write(tmp_path, [
        {"provider": "claude", "label": "home", "credentials": [{"kind": "enrolled"}]},
        {"provider": "claude", "label": "office", "credentials": [{"kind": "enrolled"}]},
    ])
    store = Store.memory()
    login_schema.ensure(store)
    with store.write("login") as tx:
        tx.execute(
            "INSERT INTO login_selection (engine, label, config_dir, identity, scope, version, selected_at, selected_by) "
            "VALUES ('claude', 'home', 'default', 'h@example.com', 'acc/org', 3, '2026-12-15T00:00:00Z', 'cc-1')"
        )
    called = []

    def fake_use(label, *, expected_version=None, **kw):
        called.append((label, expected_version))
        return {
            "action": "use_account",
            "outcome": "committed",
            "changed": True,
            "version": 4,
            "account": {"label": label, "identity": "o@example.com", "scope": "acc/org2", "version": 4},
        }

    monkeypatch.setattr(oc_claude_accounts, "use", fake_use)
    try:
        ctx = subs.Context(room=Room.over(store))
        # Conflict when expected_active mismatches Room.login_selection
        conflict = subs.switch_account("claude:office", mode="new_work", expected_active="claude:office", path=path, ctx=ctx)
        assert conflict["ok"] is False and conflict["phase"] == "conflict" and called == []

        # Migrate returns Manager command without calling use()
        mig = subs.switch_account("claude:office", mode="migrate", path=path, ctx=ctx)
        assert mig["phase"] == "manager_action" and "claude_restart --account office" in mig["command"]
        assert called == []

        # new_work calls oc_claude_accounts.use with expected_version=3
        ok = subs.switch_account("claude:office", mode="new_work", expected_active="claude:home", path=path, ctx=ctx)
        assert ok["ok"] is True and ok["phase"] == "confirmed"
        assert called == [("office", 3)]
    finally:
        store.close()


def test_chatgpt_switch_delegates_to_r18_use_account_with_no_verification_turn(tmp_path, monkeypatch):
    subs_path = _write(tmp_path, [
        {"provider": "chatgpt", "label": "personal", "credentials": [{"kind": "enrolled"}]},
        {"provider": "chatgpt", "label": "work", "credentials": [{"kind": "enrolled"}]},
    ])
    cg_path = tmp_path / "chatgpt-accounts.json"
    cg_path.write_text(json.dumps({
        "personal": {"codex_home": str(tmp_path / "codex-p"), "opencode_credential_id": "cred_p"},
        "work": {"codex_home": str(tmp_path / "codex-w"), "opencode_credential_id": "cred_w"},
    }), encoding="utf-8")

    seen = []

    def fake_use_account(target, expected_active_id=None, model=None, **kw):
        seen.append((target.label, target.credential_id, expected_active_id))
        return {
            "ok": True,
            "phase": "switched",
            "attempted": True,
            "restored": False,
            "fromCredentialId": "cred_p",
            "label": target.label,
            "nativeProblem": None,
            "detail": "switched to work (not verified)",
            "active_before": {"known": True, "credential_id": "cred_p"},
            "active_after": {"known": True, "credential_id": "cred_w"},
            "activation": {"ok": True, "route": "/api/credential/cred_w/activate"},
            "verification": "switched_not_verified",
            "limits": oc_chatgpt_accounts.SWITCH_LIMITS,
        }

    monkeypatch.setattr(oc_chatgpt_accounts, "use_account", fake_use_account)
    ctx = subs.Context(chatgpt_path=cg_path)
    res = subs.switch_account("chatgpt:work", expected_active="chatgpt:personal", path=subs_path, ctx=ctx)
    assert res["ok"] is True and res["phase"] == "switched"
    assert res["from_id"] == "chatgpt:personal"
    assert res["native"]["verification"] == "switched_not_verified"
    assert seen == [("work", "cred_w", "cred_p")]


def test_neon_switch_returns_manual_instructions_only_and_rejects_record_mode(tmp_path):
    subs_path = _write(tmp_path, [
        {"provider": "neon", "label": "home", "credentials": [{"kind": "local", "id": "dan@example.com"}]},
    ])
    store = Store.memory()
    neon_gate_schema.ensure(store)
    try:
        ctx = subs.Context(room=Room.over(store))
        res = subs.switch_account("neon:home", path=subs_path, ctx=ctx)
        assert res["phase"] == "manager_action"
        assert res["command"] == "agy acp --login"
        assert res["proof"]["neon_gate"]["status"] == "not_recorded"

        with pytest.raises(subs.RegistryError):
            subs.switch_account("neon:home", mode="record", path=subs_path, ctx=ctx)
    finally:
        store.close()


def test_unsupported_providers_report_unsupported(tmp_path):
    subs_path = _write(tmp_path, [
        {"provider": "kimi", "label": "main", "credentials": [
            {"kind": "opencode", "integration": "kimi-code-plan-global", "id": "cred_k"}]},
    ])
    res = subs.switch_account("kimi:main", path=subs_path)
    assert res["ok"] is False and res["phase"] == "unsupported"
