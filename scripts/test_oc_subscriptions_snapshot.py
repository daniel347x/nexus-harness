"""Offline tests for rebuilt oc_subscriptions.snapshot and concise CLI output (no pace, no --refresh-only)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import oc_subscriptions as subs


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _write(tmp_path: Path, accounts: list[dict]) -> Path:
    path = tmp_path / "subscriptions.json"
    path.write_text(json.dumps({"schemaVersion": 1, "accounts": accounts}), encoding="utf-8")
    return path


def test_snapshot_read_only_direct_without_pace_or_refresh_only(tmp_path, monkeypatch, capsys):
    path = _write(tmp_path, [
        {"provider": "kimi", "label": "main", "credentials": [
            {"kind": "opencode", "integration": "kimi-code-plan-global", "id": "cred_k"}]},
        {"provider": "zai", "label": "off", "enabled": False, "credentials": [
            {"kind": "opencode", "integration": "zai-coding-plan", "id": "cred_z"}]},
    ])
    monkeypatch.setattr(subs, "registry_path", lambda p=None: path if p is None else Path(p))
    monkeypatch.setattr(
        subs,
        "_read_new_raw",
        lambda provider, acct, ctx: {
            "ok": True,
            "status": "ok",
            "observed_at": 1700000000.0,
            "windows": [{"id": "5h", "kind": "rolling_5h", "unit": "percent", "percent_used": 25.0, "resets_at": 1700018000.0}],
            "balances": [{"id": "wallet", "currency": "USD", "remaining": 12.5, "total": 20.0, "enabled": True}],
        },
    )
    monkeypatch.setattr(
        subs.Context,
        "integrations",
        lambda self: [{"id": "kimi-code-plan-global", "connections": [{"type": "credential", "id": "cred_k"}]}],
    )
    monkeypatch.setattr(subs.Context, "chatgpt_registry", lambda self: {})
    monkeypatch.setattr(subs.Context, "claude_selection", lambda self: {"status": "not_recorded", "data": None, "error": None})
    monkeypatch.setattr(subs.Context, "neon_gate", lambda self: {"status": "not_recorded", "data": None, "error": None})
    monkeypatch.setattr(subs.Context, "neon_login", lambda self: {"identity": None, "status": "not known", "reason": "login_file_missing"})

    rc = subs.main(["snapshot"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["omitted_disabled"] == 1
    assert [a["id"] for a in out["accounts"]] == ["kimi:main"]
    assert out["accounts"][0]["active"] is True
    assert "pace" not in out["accounts"][0]["windows"][0]
    assert "peak" not in out["accounts"][0]
    assert "engines" in out

    # --all includes disabled account
    rc_all = subs.main(["snapshot", "--all"])
    assert rc_all == 0
    out_all = json.loads(capsys.readouterr().out)
    assert [a["id"] for a in out_all["accounts"]] == ["kimi:main", "zai:off"]

    # --refresh-only flag is deleted
    with pytest.raises(SystemExit) as exc:
        subs.main(["snapshot", "--refresh-only"])
    assert exc.value.code == 2


def test_snapshot_on_absent_registry_reports_no_registry_and_exits_nonzero(tmp_path, monkeypatch, capsys):
    missing = tmp_path / "absent.json"
    monkeypatch.setattr(subs, "registry_path", lambda p=None: missing if p is None else Path(p))
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])
    monkeypatch.setattr(subs.Context, "chatgpt_registry", lambda self: {})
    monkeypatch.setattr(subs.Context, "claude_selection", lambda self: {"status": "not_recorded", "data": None, "error": None})
    monkeypatch.setattr(subs.Context, "neon_gate", lambda self: {"status": "not_recorded", "data": None, "error": None})
    monkeypatch.setattr(subs.Context, "neon_login", lambda self: {"identity": None, "status": "not known", "reason": "login_file_missing"})

    rc = subs.main(["snapshot"])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["registry"]["source"] == "no_registry"
    assert out["accounts"] == []
    assert not missing.exists()


def test_usage_readings_do_not_build_discarded_engine_diagnostics(tmp_path, monkeypatch):
    """A36: the usage reply keeps live account facts without discarded all-engine fan-out."""
    from engine.state import schema as state_schema
    from engine.store import Store

    with Store.memory() as store:
        state_schema.ensure(store)
        with store.write("state") as tx:
            for number in range(5000):
                tx.execute(
                    "INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done, "
                    "live_state, last_activity_at) VALUES (?, 'opencode', 'worker', 0, 0, 0, 'stopped', 1)",
                    (f"unrelated-{number}",),
                )
        path = _write(tmp_path, [
            {"provider": "kimi", "label": "main", "credentials": [
                {"kind": "opencode", "integration": "kimi-code-plan-global", "id": "cred_k"}]},
        ])
        monkeypatch.setattr(subs, "registry_path", lambda p=None: path if p is None else Path(p))
        monkeypatch.setattr(subs, "_read_new_raw", lambda *_args, **_kwargs: {
            "ok": True, "status": "ok", "observed_at": 1700000000.0,
            "windows": [], "balances": [],
        })
        monkeypatch.setattr(subs.Context, "integrations", lambda self: [
            {"id": "kimi-code-plan-global", "connections": [{"type": "credential", "id": "cred_k"}]},
        ])
        diagnostics = []

        def engine_answers(_ctx):
            diagnostics.append("all engine diagnostics")
            return {"fixture": {"status": "ok"}}

        monkeypatch.setattr(subs, "_engine_answers", engine_answers)
        payload = subs.readings(provider="kimi")
        assert payload["accounts"][0]["id"] == "kimi:main"
        assert payload["accounts"][0]["account"]["active"] is True
        assert "engines" not in payload
        assert diagnostics == []

        # The actual snapshot interface still requests and exposes its diagnostics.
        snapshot = subs.snapshot(provider="kimi")
        assert snapshot["engines"] == {"fixture": {"status": "ok"}}
        assert diagnostics == ["all engine diagnostics"]
