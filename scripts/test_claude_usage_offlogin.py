"""Offline multi-account F1 Claude census tests: direct reads only, zero detached renewals or caches."""
from __future__ import annotations

import json

import pytest

from claude_headless import accounts as claude_accounts
from engine.login import schema as login_schema
from engine.store import Store
import oc_usage as U
from test_oc_usage import (
    CLAUDE_PAYLOAD,
    NOW,
    _auth_runner_for,
    _bound_fetch,
    _profile,
    _store_with_selection,
    _write_claude_folder,
    _write_claude_registry,
)

SECRET_PERSONAL = "NEVER-PRINT-PERSONAL-TOKEN"
SECRET_WORK = "NEVER-PRINT-WORK-TOKEN"
SECRET_THIRD = "NEVER-PRINT-THIRD-TOKEN"


def test_claude_accounts_usage_reads_each_enrolled_account_directly_with_zero_cross_account_bleed(tmp_path):
    p_dir = _write_claude_folder(tmp_path / ".claude-personal", SECRET_PERSONAL)
    w_dir = _write_claude_folder(tmp_path / ".claude-work", SECRET_WORK)
    t_dir = _write_claude_folder(tmp_path / ".claude-third", SECRET_THIRD)
    reg_path = _write_claude_registry(tmp_path, {
        "personal": ("personal@example.test", p_dir, "acct-p/org-p"),
        "work": ("work@example.test", w_dir, "acct-w/org-w"),
        "third": ("third@example.test", t_dir, "acct-t/org-t"),
    })
    runner = _auth_runner_for({
        str(p_dir): "personal@example.test",
        str(w_dir): "work@example.test",
        str(t_dir): "third@example.test",
    })
    fetch = _bound_fetch(
        {
            SECRET_PERSONAL: _profile("personal@example.test", "acct-p", "org-p"),
            SECRET_WORK: _profile("work@example.test", "acct-w", "org-w"),
            SECRET_THIRD: _profile("third@example.test", "acct-t", "org-t"),
        },
        {
            SECRET_PERSONAL: (401, {"error": "expired"}),
            SECRET_WORK: (200, {**CLAUDE_PAYLOAD, "limits": [{"kind": "weekly_all", "percent": 22, "resets_at": NOW + 1000}]}),
            SECRET_THIRD: (200, {**CLAUDE_PAYLOAD, "limits": [{"kind": "weekly_all", "percent": 33, "resets_at": NOW + 1000}]}),
        },
    )
    store = _store_with_selection(reg_path, "third", t_dir, "third@example.test", "acct-t/org-t", fetch, runner)

    rows = U.claude_accounts_usage(fetch=fetch, now=NOW, registry_path=reg_path, store=store, auth_runner=runner)
    assert [r["label"] for r in rows] == ["personal", "work", "third"]
    assert [r["selected"] for r in rows] == [False, False, True]
    assert [r["status"] for r in rows] == ["auth_needed", "ok", "ok"]
    assert rows[0]["reading"]["ok"] is False and rows[0]["reading"]["needs_login"] is True
    assert rows[1]["reading"]["windows"][0]["percent"] == 22.0
    assert rows[2]["reading"]["windows"][0]["percent"] == 33.0
    # Zero local cache files or renewal markers written anywhere under tmp_path
    assert not list(tmp_path.rglob("*.renewal.json"))
    assert not list(tmp_path.rglob("*.lock"))

    text = "\n".join(U.render_claude_accounts(rows))
    assert text.count("selected for new work") == 1
    for secret in (SECRET_PERSONAL, SECRET_WORK, SECRET_THIRD):
        assert secret not in text and secret not in json.dumps(rows)
    store.close()


def test_offlogin_logged_out_or_unreadable_never_spawns_and_keeps_other_accounts_ok(tmp_path):
    p_dir = _write_claude_folder(tmp_path / ".claude-personal", "tok-p")
    w_dir = _write_claude_folder(tmp_path / ".claude-work", "tok-w")
    reg_path = _write_claude_registry(tmp_path, {
        "personal": ("personal@example.test", p_dir, "acct-p/org-p"),
        "work": ("work@example.test", w_dir, "acct-w/org-w"),
    })

    def runner(argv, env=None, capture_output=True, text=True):
        cfg = (env or {}).get("CLAUDE_CONFIG_DIR")
        if cfg == str(p_dir):
            return type("R", (), {"returncode": 0, "stdout": json.dumps({"loggedIn": False}), "stderr": ""})()
        return _auth_runner_for({str(w_dir): "work@example.test"})(argv, env=env)

    seen_tokens = []
    fetch = _bound_fetch(
        {"tok-w": _profile("work@example.test", "acct-w", "org-w")},
        {"tok-w": (200, CLAUDE_PAYLOAD)},
        seen=seen_tokens,
    )
    store = Store.memory()
    login_schema.ensure(store)

    rows = U.claude_accounts_usage(fetch=fetch, now=NOW, registry_path=reg_path, store=store, auth_runner=runner)
    assert rows[0]["status"] == "auth_needed" and rows[0]["reading"]["needs_login"] is True
    assert rows[1]["status"] == "ok" and rows[1]["reading"]["ok"] is True
    assert {tok for _, tok in seen_tokens} == {"tok-w"}
    store.close()


def test_when_formats_near_and_far_resets_cleanly():
    near = U.when(NOW + 86400, now=NOW)
    far = U.when(NOW + 10 * 86400, now=NOW)
    assert len(near.split()) == 2 and len(far.split()) == 3
    assert U.when(True, now=NOW) == "?"
