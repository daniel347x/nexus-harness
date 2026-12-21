"""so-r20 item 7 (CQ-U23-1 / F20): login_selection and login_signins carry exact Design §3.8 columns with no actor column.

Proves on strictly private tmp_path fixtures (zero live DB, zero ~/.claude*, zero HTTP, zero claude CLI):
- LOGIN_SCHEMA v1 and config/field_ownership.toml declare the exact 7-column login_selection and 2-column login_signins.
- Interactive renew_login (behind oc.sh claude_accounts login) completes with no session env and no actor parameter,
  leaving a login_signins row with exact §3.8 columns via Room.login_signins().
- Interactive claude_restart --account completes with no session env and no actor parameter,
  leaving a login_selection row with exact §3.8 columns via Room.login_selection().
- Host.use_account preserves caller attestation as admission while storing no copy of the caller.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
from pathlib import Path
import sys
import threading
import tomllib
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import oc_claude_accounts
import oc_claude_restart
from claude_headless import accounts, host as host_mod, login_flow, restart
from engine import identity
from engine.login import schema as login_schema
from engine.room import Room
from engine.state import StateRefused, schema as state_schema, sessions as state_sessions
from engine.store import Store as EngineStore

EXPECTED_SELECTION_COLS = {
    "engine",
    "label",
    "config_dir",
    "identity",
    "scope",
    "version",
    "selected_at",
}
EXPECTED_SIGNIN_COLS = {
    "label",
    "signed_in_at",
}

EMAIL_PERSONAL = "personal-so20@example.test"
EMAIL_WORK = "work-so20@example.test"
SCOPE_PERSONAL = "acct-so20-a/org-so20-a"
SCOPE_WORK = "acct-so20-b/org-so20-b"


def _clear_session_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID"):
        monkeypatch.delenv(var, raising=False)


def _setup_fixture(tmp_path: Path) -> dict[str, Any]:
    work_dir = tmp_path / "claude-work"
    work_dir.mkdir()
    reg = tmp_path / "claude-accounts.json"
    reg.write_text(
        json.dumps(
            {
                "emails": {
                    "personal": EMAIL_PERSONAL,
                    "work": EMAIL_WORK,
                },
                "directories": [str(work_dir)],
                "scopes": {
                    "personal": SCOPE_PERSONAL,
                    "work": SCOPE_WORK,
                },
                "folders": {
                    "personal": accounts.DEFAULT_CONFIG_DIR_TOKEN,
                    "work": str(work_dir),
                },
            }
        ),
        encoding="utf-8",
    )

    folder_map: dict[str | None, tuple[str, str]] = {
        None: (EMAIL_PERSONAL, SCOPE_PERSONAL),
        str(work_dir): (EMAIL_WORK, SCOPE_WORK),
    }

    def auth_reader(directory: str | None) -> dict[str, Any]:
        email, _ = folder_map[directory]
        return {
            "loggedIn": True,
            "authMethod": "claude.ai",
            "apiProvider": "firstParty",
            "subscriptionType": "max",
            "email": email,
            "loginExpiresAt": "2027-01-10T00:00:00Z",
        }

    def profile_reader(directory: str | None, *, login_expires_at) -> dict[str, Any]:
        email, scope = folder_map[directory]
        return {
            "ok": True,
            "auth_refused": False,
            "status_code": 200,
            "scope": scope,
            "email": email,
            "identity": accounts.email_identity(email),
        }

    eng = EngineStore.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(eng)
    login_schema.ensure(eng)
    return {
        "engine_store": eng,
        "registry_file": reg,
        "work_dir": work_dir,
        "auth_reader": auth_reader,
        "profile_reader": profile_reader,
    }


def _fake_spawn_writing_ready(child_pid: int = 61002):
    def _spawn(*, operation_id: str, ready_fd: int, root: Path, socket_path: Path) -> int:
        dup_fd = os.dup(ready_fd)

        def _writer() -> None:
            try:
                payload = {
                    "host_pid": child_pid,
                    "process_witness": {"pid": child_pid, "pid_start": 6102, "boot_id": "boot-so20"},
                    "operation_id": operation_id,
                }
                os.write(dup_fd, (json.dumps(payload) + "\n").encode("utf-8"))
            finally:
                os.close(dup_fd)

        threading.Thread(target=_writer, daemon=True).start()
        return child_pid

    return _spawn


def _open_fake_pidfd(pid: int, pid_start: int, boot_id: str) -> tuple[str, int | None]:
    r_fd, w_fd = os.pipe()
    os.close(w_fd)
    return ("alive", r_fd)


def test_login_schema_and_field_ownership_exact_s38_columns(tmp_path: Path) -> None:
    store = EngineStore.open(tmp_path / "engine.sqlite3", create=True)
    try:
        ver = login_schema.ensure(store)
        assert ver == 1

        sel_cols = {row["name"] for row in store.db.execute("PRAGMA table_info(login_selection)").fetchall()}
        signin_cols = {row["name"] for row in store.db.execute("PRAGMA table_info(login_signins)").fetchall()}
        assert sel_cols == EXPECTED_SELECTION_COLS
        assert signin_cols == EXPECTED_SIGNIN_COLS
    finally:
        store.close()

    raw = tomllib.loads((REPO_ROOT / "config" / "field_ownership.toml").read_text(encoding="utf-8"))
    fields = raw["fields"]
    toml_sel_cols = {
        row["column"] for row in fields if row.get("block") == "engine.login.login_selection"
    }
    toml_signin_cols = {
        row["column"] for row in fields if row.get("block") == "engine.login.login_signins"
    }
    assert toml_sel_cols == EXPECTED_SELECTION_COLS
    assert toml_signin_cols == EXPECTED_SIGNIN_COLS


def test_renew_login_interactive_no_actor_leaves_exact_s38_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _clear_session_env(monkeypatch)
    fx = _setup_fixture(tmp_path)
    eng = fx["engine_store"]
    try:
        # Neither renew_login nor record_signin accepts an actor parameter.
        assert set(inspect.signature(login_flow.renew_login).parameters) == {
            "label",
            "request_code",
            "store",
            "registry_file",
            "flow_runner",
            "auth_reader",
            "profile_reader",
            "now",
        }
        assert set(inspect.signature(accounts.record_signin).parameters) == {
            "label",
            "store",
            "now",
        }

        # record_signin still enforces label syntax.
        with pytest.raises(ValueError, match="account label"):
            accounts.record_signin("BAD_LABEL", store=eng, now=1700000000.0)

        # Direct renew_login with zero session env writes exact §3.8 login_signins row.
        res = login_flow.renew_login(
            "personal",
            lambda _url: "code#state",
            store=eng,
            registry_file=fx["registry_file"],
            flow_runner=lambda _argv, _env, cb: cb("https://claude.ai/oauth/authorize?code=true"),
            auth_reader=fx["auth_reader"],
            profile_reader=fx["profile_reader"],
            now=1700000100.0,
        )
        assert set(res) == {
            "label",
            "config_dir",
            "identity",
            "scope",
            "login_expires_at",
            "signed_in_at",
        }
        assert res["label"] == "personal"

        # CLI path `oc.sh claude_accounts login` forwards renew_login(label, _paste_code) cleanly.
        real_renew = login_flow.renew_login
        monkeypatch.setattr(
            login_flow,
            "renew_login",
            lambda label, request_code: real_renew(
                label,
                lambda _url: "code#state-2",
                store=eng,
                registry_file=fx["registry_file"],
                flow_runner=lambda _argv, _env, cb: cb("https://claude.ai/oauth/authorize?code=true"),
                auth_reader=fx["auth_reader"],
                profile_reader=fx["profile_reader"],
                now=1700000200.0,
            ),
        )
        rc = oc_claude_accounts.main(["login", "work"])
        assert rc == 0
        cli_out = json.loads(capsys.readouterr().out)
        assert cli_out["label"] == "work"
        assert set(cli_out) == {
            "label",
            "config_dir",
            "identity",
            "scope",
            "login_expires_at",
            "signed_in_at",
        }

        ans = Room(eng).login_signins()
        assert ans["ok"] is True
        items = ans["items"]
        assert [row["label"] for row in items] == ["personal", "work"]
        for row in items:
            assert set(row) == EXPECTED_SIGNIN_COLS
    finally:
        eng.close()


def test_claude_restart_account_interactive_no_actor_leaves_exact_s38_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _clear_session_env(monkeypatch)
    fx = _setup_fixture(tmp_path)
    eng = fx["engine_store"]
    root = tmp_path / "host"
    sock = tmp_path / "host.sock"
    old_w = {"pid": 61001, "pid_start": 6101, "boot_id": "boot-so20"}

    try:
        # commit_selection and run_restart take no actor parameter and restart has no actor fallback helper.
        assert not any(name.startswith("_default_select") for name in dir(restart))
        assert set(inspect.signature(accounts.commit_selection).parameters) == {
            "target",
            "expected_version",
            "store",
            "accept_lapsed",
            "registry_file",
            "auth_reader",
            "profile_reader",
            "now",
        }
        assert "selected" not in {
            p for p in inspect.signature(restart.run_restart).parameters if "by" in p
        }

        # Seed v1 'personal' through real commit_selection with expected_version=0.
        personal_target = accounts.resolve_account(
            "personal",
            registry_file=fx["registry_file"],
            auth_reader=fx["auth_reader"],
            profile_reader=fx["profile_reader"],
        )
        r1 = accounts.commit_selection(
            personal_target,
            0,
            store=eng,
            registry_file=fx["registry_file"],
            auth_reader=fx["auth_reader"],
            profile_reader=fx["profile_reader"],
            now=1700001000.0,
        )
        assert r1["outcome"] == "committed" and r1["version"] == 1
        assert set(r1["selection"]) == EXPECTED_SELECTION_COLS

        # Interactive CLI `oc.sh claude_restart --account work` with zero session env commits v2 'work'.
        real_run_restart = restart.run_restart
        monkeypatch.setattr(
            restart,
            "run_restart",
            lambda kind, **kw: real_run_restart(
                kind,
                engine_store=eng,
                registry_file=fx["registry_file"],
                auth_reader=fx["auth_reader"],
                profile_reader=fx["profile_reader"],
                prepare_dir_fn=lambda directory, mirror_preferences=False: None,
                target_commit="a" * 40,
                health_fn=lambda: {"host_pid": 61001, "process_witness": old_w, "operation_id": "old-test-start"},
                open_pidfd_fn=_open_fake_pidfd,
                signal_pidfd_fn=lambda fd, sig: None,
                wait_pidfd_fn=lambda fd: None,
                read_process_fn=lambda pid, start, boot: "gone",
                spawn_fn=_fake_spawn_writing_ready(child_pid=61002),
                capture_witness_fn=lambda pid: {"pid": pid, "pid_start": 6102, "boot_id": "boot-so20"},
                clock=lambda: 1700002000.0,
                notice_fn=lambda msg: None,
                **kw,
            ),
        )
        rc = oc_claude_restart.main(
            [
                "--state-root",
                str(root),
                "--socket-path",
                str(sock),
                "--account",
                "work",
                "--expected-active",
                "personal",
                "--operation-id",
                "op-so20-acct",
            ]
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["kind"] == "account"
        assert out["account_target"] == "work"
        assert out["selection_answer"] == "committed"
        assert out["phase"] == "completed"

        sel_ans = Room(eng).login_selection()
        assert sel_ans["ok"] is True
        sel = sel_ans["data"]
        assert sel["label"] == "work"
        assert sel["version"] == 2
        assert set(sel) == EXPECTED_SELECTION_COLS

        # CAS expected_version still refuses stale version on commit_selection.
        with pytest.raises(StateRefused) as moved:
            accounts.commit_selection(
                personal_target,
                1,
                store=eng,
                registry_file=fx["registry_file"],
                auth_reader=fx["auth_reader"],
                profile_reader=fx["profile_reader"],
                now=1700003000.0,
            )
        assert moved.value.code == "selection_moved"
    finally:
        eng.close()


def test_host_use_account_keeps_admission_attestation_and_stores_no_caller_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = _setup_fixture(tmp_path)
    eng = fx["engine_store"]
    cfg = tmp_path / ".oc_config.json"
    cfg.write_text(
        json.dumps(
            {
                "claude_max_seats": 50,
                "claude_quota_seven_day": 0.97,
                "max_live_manager_forks": 12,
                "fork_context_limit": 0.65,
            }
        ),
        encoding="utf-8",
    )
    host = host_mod.Host(root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=eng)
    try:
        from _test_u3_host_fixture import ensure_union_schemas, start_write_modules

        ensure_union_schemas(eng)

        def _row(sid: str, *, role: str, seat: str | None = None) -> dict[str, Any]:
            return {
                "id": sid,
                "engine": "claude",
                "program": None,
                "socket": None,
                "parent": None,
                "role": role,
                "model": None,
                "requested_model": "anthropic/claude-opus-5-5",
                "requested_ladder": None,
                "requested_rung": None,
                "generation": 1,
                "pid": None,
                "pid_start": None,
                "boot_id": "boot-so20",
                "binding_sha256": hashlib.sha256(f"bind-{sid}".encode()).hexdigest(),
                "spool": None,
                "read_offset": None,
                "seat": seat,
                "holds_seat": 0,
                "covered_seq": 0,
                "program_kind": "freestanding",
                "run_dir": f"/tmp/run/{sid}",
                "cwd": str(tmp_path),
                "effort": "high",
                "close_on_done": 0,
                "excluded_families": None,
                "prompt_source": None,
            }

        preflight = {
            "config_path": str(cfg),
            "label": "personal",
            "login": accounts.email_identity(EMAIL_PERSONAL),
            "login_dir": "default",
            "login_scope": SCOPE_PERSONAL,
            "engine_auth": fx["auth_reader"](None),
            "profile_ok": True,
            "observed_scope": SCOPE_PERSONAL,
            "usage": {"seven_day": {"utilization": 20.0}, "extra_usage": {"is_enabled": False}},
        }
        with eng.write(start_write_modules()) as tx:
            state_sessions.start(tx, core_row=_row("cc-pri", role="manager", seat="role:primary"), preflight=preflight)
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'cc-pri'")
            state_sessions.start(tx, core_row=_row("cc-wrk", role="worker"), preflight=preflight)

        # Unattested caller and ordinary worker are still refused.
        with pytest.raises(host_mod.SendBusy) as no_caller:
            host.use_account(
                label="personal",
                registry_file=fx["registry_file"],
                auth_reader=fx["auth_reader"],
                profile_reader=fx["profile_reader"],
            )
        assert no_caller.value.code == "caller_refused"

        with pytest.raises(host_mod.SendBusy) as wrk_refused:
            host.use_account(
                label="personal",
                caller="cc-wrk",
                env={
                    "CC_CONTEXT_EXECUTION_ID": "cc-wrk",
                    "CC_CONTEXT_GENERATION": "1",
                    "CC_CONTEXT_BINDING": "bind-cc-wrk",
                },
                registry_file=fx["registry_file"],
                auth_reader=fx["auth_reader"],
                profile_reader=fx["profile_reader"],
            )
        assert wrk_refused.value.code == "caller_refused"
        assert Room(eng).login_selection()["data"] is None

        # Admitted role:primary commits with exact §3.8 row (no caller column).
        res = host.use_account(
            label="personal",
            caller="cc-pri",
            env={
                "CC_CONTEXT_EXECUTION_ID": "cc-pri",
                "CC_CONTEXT_GENERATION": "1",
                "CC_CONTEXT_BINDING": "bind-cc-pri",
            },
            registry_file=fx["registry_file"],
            auth_reader=fx["auth_reader"],
            profile_reader=fx["profile_reader"],
        )
        assert res["outcome"] == "committed" and res["version"] == 1
        assert set(res["selection"]) == EXPECTED_SELECTION_COLS

        # Peer-attested job:oc-login-watch commits v2 with exact §3.8 row (no caller column).
        monkeypatch.setattr(
            accounts,
            "prepare_shared_directory",
            lambda directory, *, mirror_preferences=True, **kw: {"shared": [], "private": []},
        )
        monkeypatch.setattr(
            identity,
            "attested_peer_unit",
            lambda _sock, *, required_act=None, config_path=None: ("job", "oc-login-watch"),
        )
        res2 = host.use_account(
            label="work",
            peer_sock=object(),
            registry_file=fx["registry_file"],
            auth_reader=fx["auth_reader"],
            profile_reader=fx["profile_reader"],
        )
        assert res2["outcome"] == "committed" and res2["version"] == 2
        assert set(res2["selection"]) == EXPECTED_SELECTION_COLS
        assert set(Room(eng).login_selection()["data"]) == EXPECTED_SELECTION_COLS
    finally:
        host.close_stores()
        eng.close()
