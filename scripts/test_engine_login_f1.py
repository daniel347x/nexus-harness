"""Unit 3 · 3l · F1 `login` Store module, accounts, fillers (X1/X3/X4/X13/X15), Room readers, and Host verbs."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import uuid

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from claude_headless import accounts, host as host_mod, launch, login_flow
from engine import identity
from engine.login import fillers as login_fillers, schema as login_schema
from engine.room import Room
from engine.state import StateRefused, messages as state_messages, schema as state_schema, sessions as state_sessions, start_write_modules
from engine.store import Store

EMAIL_A = "Dan.Alpha@Example.COM"
EMAIL_B = "Dan.Beta@Example.COM"
ID_A = accounts.email_identity(EMAIL_A)
ID_B = accounts.email_identity(EMAIL_B)
SCOPE_A = "acct-aaaa-1111/org-aaaa-9999"
SCOPE_B = "acct-bbbb-2222/org-bbbb-8888"


def _write_cfg(tmp_path: Path, **overrides) -> Path:
    cfg = tmp_path / ".oc_config.json"
    data = {
        "claude_max_seats": 50,
        "claude_quota_seven_day": 0.97,
        "max_live_manager_forks": 12,
        "fork_context_limit": 0.65,
        "claude_login_warn_lead_s": 86400,
        "claude_signin_reminder_days": 7,
    }
    data.update(overrides)
    cfg.write_text(json.dumps(data), encoding="utf-8")
    return cfg


def _write_registry(tmp_path: Path) -> Path:
    reg = tmp_path / "claude-accounts.json"
    folder_b = tmp_path / ".claude-work"
    folder_b.mkdir(exist_ok=True)
    reg.write_text(
        json.dumps(
            {
                "emails": {"personal": EMAIL_A.casefold(), "work": EMAIL_B.casefold()},
                "directories": [str(folder_b)],
                "scopes": {"personal": SCOPE_A, "work": SCOPE_B},
                "folders": {"personal": "default", "work": str(folder_b)},
            }
        ),
        encoding="utf-8",
    )
    return reg


def _ok_auth(email: str, *, expires: str | None = "2026-12-20T00:00:00Z") -> dict:
    return {
        "loggedIn": True,
        "authMethod": "claude.ai",
        "apiProvider": "firstParty",
        "email": email,
        "accountId": "acct-id",
        "subscriptionType": "max",
        "loginExpiresAt": expires,
    }


def _ok_profile(email: str, scope: str) -> dict:
    acct_u, org_u = scope.split("/")
    return {
        "ok": True,
        "auth_refused": False,
        "status_code": 200,
        "access": "current",
        "scope": scope,
        "email": email,
        "identity": accounts.email_identity(email),
        "profile": {"account": {"uuid": acct_u, "email": email}, "organization": {"uuid": org_u}},
    }


def _ok_preflight(cfg: Path, *, seven_day: float = 25.0, extra_enabled: bool = False, **extra) -> dict:
    base = {
        "config_path": str(cfg),
        "label": "personal",
        "login": ID_A,
        "login_dir": "default",
        "login_scope": SCOPE_A,
        "engine_auth": _ok_auth(EMAIL_A),
        "profile_ok": True,
        "observed_scope": SCOPE_A,
        "usage": {
            "seven_day": {"utilization": seven_day},
            "five_hour": {"utilization": 10.0},
            "extra_usage": {"is_enabled": extra_enabled, "monthly_limit": 10000, "used_credits": 100},
        },
    }
    base.update(extra)
    return base


def _make_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    login_schema.ensure(store)
    from engine.alloc import schema as alloc_schema
    from engine.operations import schema as operations_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema
    alloc_schema.ensure(store)
    operations_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    return store


@pytest.mark.parametrize("site", [1, 2])
@pytest.mark.parametrize("access", ["current", "lapsed", "grant_expired"])
def test_rev4_c40_c41_c42_enroll_reads_own_grant_and_is_strict(tmp_path, monkeypatch, site, access):
    from test_f1_login_watch_recovery import NOW, FUTURE, PAST

    home = tmp_path / "home"
    default = home / ".claude"
    default.mkdir(parents=True)
    reg = tmp_path / "registry.json"
    reg.write_text('{"emails": {}, "scopes": {}, "folders": {}, "directories": []}\n')
    before = hashlib.sha256(reg.read_bytes()).hexdigest()
    grant = PAST if access == "grant_expired" else FUTURE
    seen, requests, logins = [], [], []
    monkeypatch.setattr(accounts.time, "time", lambda: NOW)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    destination = default if site == 1 else home / ".claude-new"

    def write_record():
        destination.mkdir(parents=True, exist_ok=True)
        (destination / ".credentials.json").write_text(json.dumps({
            "claudeAiOauth": {"accessToken": "enroll-token", "expiresAt": (NOW + (100 if access == "current" else -1)) * 1000},
        }))

    if site == 1:
        write_record()

    def read_auth(directory):
        if directory is None and site == 2:
            return _ok_auth(EMAIL_B, expires="2031-01-01T00:00:00Z")
        return _ok_auth(EMAIL_A, expires=grant)

    def fetch(url, headers):
        requests.append(url)
        return 200, {"account": {"uuid": "acct-aaaa-1111", "email": EMAIL_A},
                     "organization": {"uuid": "org-aaaa-9999"}}

    def profile(directory, *, login_expires_at):
        seen.append((directory, login_expires_at))
        return accounts.read_provider_profile(directory, login_expires_at=login_expires_at, fetch=fetch)

    def login(argv, *, env):
        logins.append(argv)
        assert env["CLAUDE_CONFIG_DIR"] == str(destination)
        write_record()
        return 0

    kwargs = dict(registry_file=reg, home=home, auth_reader=read_auth, profile_reader=profile, login_runner=login)
    if access == "current":
        result = accounts.enroll("new", EMAIL_A, **kwargs)
        assert result["scope"] == SCOPE_A
        recorded = accounts.read_registry(reg)
        assert recorded["scopes"]["new"] == SCOPE_A
        assert recorded["folders"]["new"] == ("default" if site == 1 else str(destination))
        assert len(requests) == 1
    else:
        code = "access_lapsed" if access == "lapsed" else "login_grant_expired"
        with pytest.raises(ValueError, match=code) as exc:
            accounts.enroll("new", EMAIL_A, **kwargs)
        if site == 2:
            assert "registry unchanged" in str(exc.value)
        assert hashlib.sha256(reg.read_bytes()).hexdigest() == before
        assert requests == []
    assert seen == [(None if site == 1 else str(destination), grant)]
    assert len(logins) == (site == 2)


def test_rev4_c44_login_flow_passes_actual_grant_and_refuses_lapsed(tmp_path, monkeypatch):
    from test_f1_login_watch_recovery import FUTURE

    reg = _write_registry(tmp_path)
    seen = []
    with _make_store(tmp_path) as store:
        def profile(directory, *, login_expires_at):
            seen.append((directory, login_expires_at))
            return {"ok": False, "access": "lapsed", "error": "access_lapsed: owner refreshes on next use"}
        with pytest.raises(ValueError, match="access_lapsed"):
            login_flow.renew_login(
                "personal", lambda _: "code#state", store=store, registry_file=reg,
                flow_runner=lambda argv, env, cb: cb("https://example.invalid/oauth"),
                auth_reader=lambda d: _ok_auth(EMAIL_A, expires=FUTURE), profile_reader=profile,
            )
        assert seen == [(None, FUTURE)]
        assert Room(store).login_selection()["data"] is None
        assert Room(store).login_signins()["items"] == []


def _base_core_row(sid: str, *, engine: str = "claude", role: str = "worker", parent: str | None = None, seat: str | None = None) -> dict:
    return {
        "id": sid,
        "engine": engine,
        "program": None,
        "socket": None,
        "parent": parent,
        "role": role,
        "model": None,
        "requested_model": "anthropic/claude-opus-5-5" if engine == "claude" else "antigravity/gemini-4-neon",
        "requested_ladder": None,
        "requested_rung": None,
        "generation": 1 if engine != "opencode" else None,
        "pid": None,
        "pid_start": None,
        "boot_id": "boot-1" if engine != "opencode" else None,
        "binding_sha256": hashlib.sha256(f"bind-{sid}".encode()).hexdigest() if engine != "opencode" else None,
        "spool": None,
        "read_offset": None,
        "seat": seat,
        "holds_seat": 0,
        "covered_seq": 0,
        "program_kind": "freestanding",
        "run_dir": f"/tmp/run/{sid}" if engine != "opencode" else None,
        "cwd": f"/tmp/run/{sid}" if engine != "opencode" else None,
        "effort": "high" if engine != "opencode" else None,
        "close_on_done": 0,
        "excluded_families": None,
        "prompt_source": None,
    }


def test_login_schema_four_tables_zero_problem_started_at_and_room_snapshot(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    try:
        cols = {
            row["name"]
            for row in store.db.execute("PRAGMA table_info(login_watch_health)").fetchall()
        }
        assert cols == {"label", "status", "checked_at", "login_expires_at", "detail"}
        assert "problem_started_at" not in cols

        # 4-state CHECK rejects legacy 'expiring' / 'end_window'.
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("login") as tx:
                tx.execute(
                    "INSERT INTO login_watch_health (label, status, checked_at, login_expires_at, detail) "
                    "VALUES ('personal', 'expiring', '2026-12-15T12:00:00Z', NULL, NULL)"
                )

        # Room.login_watch_health returns deterministic not_recorded before first run.
        room = Room(store)
        ans0 = room.login_watch_health()
        assert ans0["ok"] is True
        assert ans0["data"] == {
            "enrollment_status": "not_recorded",
            "checked_at": None,
            "detail": None,
            "accounts": [],
        }

        # login_selection is None before first commit; login_signins is empty.
        assert room.login_selection()["data"] is None
        assert room.login_signins()["items"] == []
    finally:
        store.close()


def test_accounts_commit_selection_cas_fixed_target_and_no_legacy_reconstruction(tmp_path: Path) -> None:
    for forbidden in (
        "selected_account",
        "selector_snapshot",
        "known_login_expiry",
        "login_health",
        "recovery_peer",
        "capture_fork_account",
        "fork_login_room",
    ):
        assert not hasattr(accounts, forbidden), f"legacy helper {forbidden!r} must be deleted"

    # launch.build_launch refuses missing account (zero selected_account fallback).
    run_dir = tmp_path / "r"
    run_dir.mkdir()
    with pytest.raises(ValueError, match="explicit admitted account"):
        launch.build_launch(
            run_dir,
            native_uuid=str(uuid.uuid4()),
            cwd=str(tmp_path),
            model=launch.MAX_MODEL_FAMILIES[0],
            effort=launch.EFFORT_LEVELS[0],
            system_prompt="p",
            environ={"PATH": "/usr/bin", "WORKFLOWY_MCP_BEARER": "tok"},
            workflowy_url="http://127.0.0.1:8766/mcp",
            account=None,
            generation=1,
        )

    reg = _write_registry(tmp_path)
    folder_b = str(tmp_path / ".claude-work")
    store = _make_store(tmp_path)
    try:
        auth_map = {None: _ok_auth(EMAIL_A), folder_b: _ok_auth(EMAIL_B)}
        prof_map = {None: _ok_profile(EMAIL_A, SCOPE_A), folder_b: _ok_profile(EMAIL_B, SCOPE_B)}

        target_a = accounts.resolve_account(
            "personal",
            registry_file=reg,
            auth_reader=lambda d: auth_map[d],
            profile_reader=lambda d, *, login_expires_at: prof_map[d],
        )
        assert target_a == {"label": "personal", "config_dir": "default", "identity": ID_A, "scope": SCOPE_A, "access": "current"}

        # 1. First commit (expected_version=0) -> committed v1.
        r1 = accounts.commit_selection(
            target_a,
            0,
            store=store,
            registry_file=reg,
            auth_reader=lambda d: auth_map[d],
            profile_reader=lambda d, *, login_expires_at: prof_map[d],
        )
        assert r1["outcome"] == "committed" and r1["version"] == 1

        # 2. Retry with same target & old expected_version -> unchanged v1 (does not bump version).
        r2 = accounts.commit_selection(
            target_a,
            0,
            store=store,
            registry_file=reg,
            auth_reader=lambda d: auth_map[d],
            profile_reader=lambda d, *, login_expires_at: prof_map[d],
        )
        assert r2["outcome"] == "unchanged" and r2["version"] == 1

        # 3. Switch to work at v1 -> committed v2.
        target_b = accounts.resolve_account(
            "work",
            registry_file=reg,
            auth_reader=lambda d: auth_map[d],
            profile_reader=lambda d, *, login_expires_at: prof_map[d],
        )
        r3 = accounts.commit_selection(
            target_b,
            1,
            store=store,
            registry_file=reg,
            auth_reader=lambda d: auth_map[d],
            profile_reader=lambda d, *, login_expires_at: prof_map[d],
        )
        assert r3["outcome"] == "committed" and r3["version"] == 2

        # 4. Stale expected_version=1 trying to commit personal -> selection_moved.
        with pytest.raises(StateRefused) as exc:
            accounts.commit_selection(
                target_a,
                1,
                store=store,
                registry_file=reg,
                auth_reader=lambda d: auth_map[d],
                profile_reader=lambda d, *, login_expires_at: prof_map[d],
            )
        assert exc.value.code == "selection_moved"
        assert "the selection moved" in exc.value.message

        # 5. Fixed-target retry when folder changed account -> folder_target_mismatch.
        auth_map[None] = _ok_auth(EMAIL_B)
        with pytest.raises(StateRefused) as exc2:
            accounts.commit_selection(
                target_a,
                2,
                store=store,
                registry_file=reg,
                auth_reader=lambda d: auth_map[d],
                profile_reader=lambda d, *, login_expires_at: prof_map[d],
            )
        assert exc2.value.code == "folder_target_mismatch"
        assert "the folder no longer holds the target" in exc2.value.message
    finally:
        store.close()


def test_bound_usage_and_profile_uses_exact_same_token_bytes(tmp_path: Path) -> None:
    folder = tmp_path / ".claude-bound"
    folder.mkdir()
    (folder / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {"accessToken": "tok-exact-bytes-123"}}),
        encoding="utf-8",
    )
    seen: list[tuple[str, str]] = []

    def fake_fetch(url: str, headers: dict) -> tuple[int, dict]:
        seen.append((url, headers["Authorization"]))
        if url == accounts.CLAUDE_PROFILE_URL:
            return 200, {"account": {"uuid": "acct-1", "email": EMAIL_A}, "organization": {"uuid": "org-1"}}
        return 200, {"seven_day": {"utilization": 40.0}, "extra_usage": {"is_enabled": False}}

    res = accounts.read_bound_usage_and_profile(str(folder), login_expires_at=None, fetch=fake_fetch)
    assert res["ok"] is True
    assert res["scope"] == "acct-1/org-1"
    assert len(seen) == 2
    assert seen[0][1] == seen[1][1] == "Bearer tok-exact-bytes-123"
    assert "tok-exact-bytes-123" not in json.dumps(res)


def test_f1_x1_cap_fork_limit_d5_quota_and_session_columns(tmp_path: Path) -> None:
    cfg = _write_cfg(tmp_path, claude_max_seats=2, max_live_manager_forks=1, fork_context_limit=0.65)
    store = _make_store(tmp_path)
    try:
        # 1. Manager starts outside the ordinary cap on its authorized subscription line.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-mgr", role="manager"),
                preflight=_ok_preflight(cfg, seven_day=98.0),
            )
            tx.execute("UPDATE sessions SET context_tokens = 200, context_window = 1000 WHERE id = 'cc-mgr'")

        # 2. Counted worker 1 records row/context_target/login/login_dir/login_scope.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-w1", role="worker"),
                start_args={"row": "RESEARCH.explain", "context_target": 0.72},
                preflight=_ok_preflight(cfg, seven_day=20.0),
            )

        # 3. Manager fork 1 (counted against both cap 2 and fork limit 1).
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-f1", role="manager_fork", parent="cc-mgr"),
                preflight=_ok_preflight(cfg, seven_day=20.0),
            )

        # 4. Third counted Claude start hits seat cap (2).
        with pytest.raises(StateRefused) as cap_exc:
            with store.write(start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row=_base_core_row("cc-w2", role="worker"),
                    preflight=_ok_preflight(cfg, seven_day=20.0),
                )
        assert cap_exc.value.code == "claude_seat_cap_reached"
        assert cap_exc.value.details["sessions"] == ["cc-f1", "cc-w1"]

        # 5. Second Manager fork on Neon (outside Claude cap) still hits Manager fork limit (1)!
        with pytest.raises(StateRefused) as fork_exc:
            with store.write(start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row=_base_core_row("agy-f2", engine="antigravity", role="manager_fork", parent="cc-mgr"),
                    start_args={"config_path": str(cfg)},
                )
        assert fork_exc.value.code == "manager_fork_limit_reached"

        # 6. Annual credential always refused.
        cfg_wide = _write_cfg(tmp_path, claude_max_seats=50)
        with pytest.raises(StateRefused) as ann_exc:
            with store.write(start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row=_base_core_row("cc-ann", role="worker"),
                    preflight=_ok_preflight(cfg_wide, annual=True),
                )
        assert ann_exc.value.code == "annual_login_refused"

        # 7. Held row RESEARCH.explain refuses extra-usage-only even when extra_usage enabled.
        with pytest.raises(StateRefused) as held_exc:
            with store.write(start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row=_base_core_row("cc-held", role="worker"),
                    start_args={"row": "RESEARCH.explain"},
                    preflight=_ok_preflight(cfg_wide, seven_day=99.0, extra_enabled=True),
                )
        assert held_exc.value.code == "quota_exhausted"

        # 8. Room readers: session projects F1 cols, running_sessions(login=...), open_counted, open_forks_for_curation.
        #    Lifecycle [ap:40QKKD] rev 5 §2.2: running_sessions replaces the deleted open_sessions.
        room = Room(store)
        s = room.session("cc-w1")["data"]
        assert s["row"] == "RESEARCH.explain"
        assert s["context_target"] == pytest.approx(0.72)
        assert s["login"] == ID_A
        assert s["login_dir"] == "default"
        assert s["login_scope"] == SCOPE_A
        assert [r["id"] for r in room.running_sessions(engine="claude", login=ID_A, live=False)["items"]] == [
            "cc-f1",
            "cc-mgr",
            "cc-w1",
        ]
        assert [r["id"] for r in room.open_counted("claude")["items"]] == ["cc-f1", "cc-w1"]
        curation = room.open_forks_for_curation("cc-other-primary")["items"]
        assert len(curation) == 1 and curation[0]["id"] == "cc-f1"
    finally:
        store.close()


def test_f1_x3_x4_x13_x15_fillers_and_renew_login_records_signin(tmp_path: Path) -> None:
    cfg = _write_cfg(tmp_path)
    reg = _write_registry(tmp_path)
    store = _make_store(tmp_path)
    try:
        exts = identity.load_extension_fillers()
        x3 = dict(exts.hooks_for("X3"))["F1"]
        x4 = dict(exts.hooks_for("X4"))["F1"]

        # X4 unconditional initialize check (email casefold SHA-256 + byte-for-byte org UUID).
        ok_init = x4(
            phase="initialize",
            expected_identity=ID_A,
            expected_scope=SCOPE_A,
            reply={"account": {"email": EMAIL_A.lower()}, "stored_login_organization_uuid": "org-aaaa-9999"},
        )
        assert ok_init["ok"] is True

        with pytest.raises(StateRefused) as bad_org:
            x4(
                phase="initialize",
                expected_identity=ID_A,
                expected_scope=SCOPE_A,
                reply={"account": {"email": EMAIL_A}, "stored_login_organization_uuid": "org-WRONG"},
            )
        assert bad_org.value.code == "initialize_org_mismatch"

        with pytest.raises(StateRefused) as missing_key:
            x4(
                phase="initialize",
                expected_identity=ID_A,
                expected_scope=SCOPE_A,
                reply={"account": {"email": EMAIL_A}},
            )
        assert missing_key.value.code == "initialize_identity_missing"

        # Seed held-row session + one passed/not-known message -> X3 & X15 both refuse generation_held_to_subscription_room.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-mgr", role="manager", seat="role:primary"),
                preflight=_ok_preflight(cfg, seven_day=98.0),
            )
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'cc-mgr'")
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-exp", role="worker"),
                start_args={"row": "RESEARCH.explain"},
                preflight=_ok_preflight(cfg),
            )
            msg1, _ = state_messages.insert_message(
                tx,
                kind="ask",
                sender="cc-mgr",
                to="cc-exp",
                body="first",
                delivery="queue",
                record=None,
                reply_to=None,
                supersedes=None,
                carry_of=None,
                wake="now",
                door=None,
                key="test:exp:1",
            )
            tx.execute(
                "UPDATE messages SET state = 'not known', passed_to = 'cc-exp', generation = 1 WHERE id = ?",
                (msg1["id"],),
            )
            msg2, _ = state_messages.insert_message(
                tx,
                kind="ask",
                sender="cc-mgr",
                to="cc-exp",
                body="second",
                delivery="queue",
                record=None,
                reply_to=None,
                supersedes=None,
                carry_of=None,
                wake="now",
                door=None,
                key="test:exp:2",
            )
            with pytest.raises(StateRefused) as x3_exc:
                x3(
                    tx,
                    message={"id": msg2["id"]},
                    session={"id": "cc-exp", "engine": "claude", "generation": 1},
                    generation=1,
                )
            assert x3_exc.value.code == "generation_held_to_subscription_room"

            mgr_env = {
                "CC_CONTEXT_EXECUTION_ID": "cc-mgr",
                "CC_CONTEXT_GENERATION": "1",
                "CC_CONTEXT_BINDING": "bind-cc-mgr",
            }
            with pytest.raises(StateRefused) as x15_exc:
                state_messages.resolve_not_known(tx, id=msg1["id"], action="resend", caller="cc-mgr", env=mgr_env)
            assert x15_exc.value.code == "generation_held_to_subscription_room"

            # X13 keyed wire refusal notice via sessions.record_output -> birth-column target (unparented worker -> role:primary), idempotent.
            tx.execute(
                "UPDATE sessions SET spool = '/tmp/s.bin', read_offset = 0, pid = 123, pid_start = 1 WHERE id = 'cc-exp'"
            )
            state_sessions.record_output(
                tx,
                session="cc-exp",
                spool_generation=1,
                spool_path="/tmp/s.bin",
                read_offset=42,
                wire_refusal={"offset": 42, "summary": "weekly_rejected"},
            )
            notices = tx.execute(
                "SELECT key, sender, \"to\" FROM messages WHERE key = 'claude-refusal:cc-exp:1:42:role:primary'"
            ).fetchall()
            assert len(notices) == 1
            assert notices[0]["sender"] == "claude-host"
            assert notices[0]["to"] == "role:primary"

        # login_flow.renew_login writes login_signins in Store.write("login").
        res = login_flow.renew_login(
            "personal",
            lambda _url: "code#state",
            store=store,
            registry_file=reg,
            flow_runner=lambda _argv, _env, cb: cb("https://claude.ai/oauth/authorize?code=true"),
            auth_reader=lambda _d: _ok_auth(EMAIL_A),
            profile_reader=lambda _d, *, login_expires_at: _ok_profile(EMAIL_A, SCOPE_A),
            now=1700000000.0,
        )
        assert res["label"] == "personal" and set(res) == {
            "label",
            "config_dir",
            "identity",
            "scope",
            "login_expires_at",
            "signed_in_at",
        }
        signins = Room(store).login_signins()["items"]
        assert len(signins) == 1 and signins[0]["label"] == "personal" and set(signins[0]) == {"label", "signed_in_at"}
    finally:
        store.close()


def test_f1_x13_distinct_spool_offsets_commit_distinct_rate_limit_notices(tmp_path: Path) -> None:
    with _make_store(tmp_path) as store:
        with store.write(start_write_modules()) as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done, "
                "generation, spool, pid, pid_start, started_at) "
                "VALUES ('cc-rate', 'claude', 'worker', 0, 0, 0, 1, '/tmp/rate.bin', 123, 1, 1)"
            )
        for offset in (120, 480):
            with store.write(start_write_modules()) as tx:
                result = state_sessions.record_output(
                    tx, session="cc-rate", spool_generation=1, spool_path="/tmp/rate.bin", read_offset=offset,
                    wire_refusal={
                        "type": "rate_limit_event",
                        "offset": 9,
                        "rate_limit_info": {"status": "rejected", "rateLimitType": "seven_day", "resetsAt": offset + 1000},
                    },
                )
                assert result["updated"] is True
        notices = store.read("SELECT key, body FROM messages WHERE kind = 'notice' ORDER BY id")
        assert [row["key"] for row in notices] == [
            "claude-refusal:cc-rate:1:120:role:primary",
            "claude-refusal:cc-rate:1:480:role:primary",
        ]
        for row, offset in zip(notices, (120, 480)):
            assert f"(offset {offset})" in row["body"]
            assert '"status": "rejected"' in row["body"]
            assert '"rateLimitType": "seven_day"' in row["body"]
            assert f'"resetsAt": {offset + 1000}' in row["body"]


@pytest.mark.parametrize("offset", [0, 120])
def test_f1_x13_accepts_real_wire_offset_and_deduplicates(tmp_path: Path, offset: int) -> None:
    with _make_store(tmp_path) as store:
        x13 = dict(identity.load_extension_fillers().hooks_for("X13"))["F1"]
        with store.write(start_write_modules()) as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done, "
                "generation, spool, pid, pid_start, started_at) "
                "VALUES ('cc-rate', 'claude', 'worker', 0, 0, 0, 1, '/tmp/rate.bin', 123, 1, 1)"
            )
            first = x13(tx, session="cc-rate", generation=1, wire_refusal={"offset": offset, "summary": "Refused"})
            second = x13(tx, session="cc-rate", generation=1, wire_refusal={"offset": offset, "summary": "Refused"})
            assert first["sent"] is True and second["duplicate"] is True
            assert first["key"] == second["key"] == f"claude-refusal:cc-rate:1:{offset}:role:primary"


@pytest.mark.parametrize("bad", [None, True, -1, 1.5, "120"])
@pytest.mark.parametrize("source", ["read_offset", "wire_offset"])
def test_f1_x13_missing_or_invalid_offset_refuses(tmp_path: Path, bad, source: str) -> None:
    with _make_store(tmp_path) as store:
        x13 = dict(identity.load_extension_fillers().hooks_for("X13"))["F1"]
        wire_refusal = {"summary": "Refused", "event": 120}
        kwargs = {"read_offset": bad} if source == "read_offset" else {}
        if source == "wire_offset":
            wire_refusal["offset"] = bad
        with pytest.raises(StateRefused) as exc:
            with store.write(start_write_modules()) as tx:
                x13(tx, session="cc-rate", generation=1, wire_refusal=wire_refusal, **kwargs)
        assert exc.value.code == "invalid_argument"
        assert store.read("SELECT id FROM messages") == []


def test_host_use_account_and_account_status_attestation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = _write_cfg(tmp_path)
    reg = _write_registry(tmp_path)
    store = _make_store(tmp_path)
    host = host_mod.Host(root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=store)
    try:
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-primary", role="manager", seat="role:primary"),
                preflight=_ok_preflight(cfg, seven_day=98.0),
            )
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'cc-primary'")
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-worker", role="worker"),
                preflight=_ok_preflight(cfg),
            )

        worker_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-worker",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": "bind-cc-worker",
        }
        primary_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-primary",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": "bind-cc-primary",
        }

        # Ordinary worker refused.
        with pytest.raises(host_mod.SendBusy) as refused:
            host.use_account(
                label="personal",
                caller="cc-worker",
                env=worker_env,
                registry_file=reg,
                auth_reader=lambda _d: _ok_auth(EMAIL_A),
                profile_reader=lambda _d, *, login_expires_at: _ok_profile(EMAIL_A, SCOPE_A),
            )
        assert refused.value.code == "caller_refused"

        # role:primary admitted -> commits selection v1.
        res = host.use_account(
            label="personal",
            caller="cc-primary",
            env=primary_env,
            registry_file=reg,
            auth_reader=lambda _d: _ok_auth(EMAIL_A),
            profile_reader=lambda _d, *, login_expires_at: _ok_profile(EMAIL_A, SCOPE_A),
        )
        assert res["outcome"] == "committed" and res["version"] == 1

        # Peer-attested job:oc-login-watch admitted over peer_sock.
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
        folder_b = str(tmp_path / ".claude-work")
        res2 = host.use_account(
            label="work",
            peer_sock=object(),
            registry_file=reg,
            auth_reader=lambda d: _ok_auth(EMAIL_A if d is None else EMAIL_B),
            profile_reader=lambda d, *, login_expires_at: _ok_profile(EMAIL_A, SCOPE_A) if d is None else _ok_profile(EMAIL_B, SCOPE_B),
        )
        assert res2["outcome"] == "committed" and res2["version"] == 2
        assert set(res2["selection"]) == {
            "engine",
            "label",
            "config_dir",
            "identity",
            "scope",
            "version",
            "selected_at",
        }

        # account_status reads Room + registry only.
        st = asyncio.run(host.dispatch({"method": "account_status", "params": {"registry_file": str(reg)}}))
        assert st["selection"]["label"] == "work"
        assert st["watch"]["enrollment_status"] == "not_recorded"
        assert [e["label"] for e in st["enrolled"]] == ["personal", "work"]
        assert "account_status" in host.health()["implemented"]
        assert "use_account" in host.health()["implemented"]
    finally:
        host.close_stores()
        store.close()


def test_f1_row_birth_across_all_three_engines_gate_validation_immutability_and_toml(tmp_path: Path) -> None:
    """Stage 2: F1 X1 persists explicit row across all 3 engines, omits honestly, gates malformed input, and keeps row birth-immutable."""
    import tomllib
    from engine.neon_gate import schema as neon_gate_schema, set_gate as set_neon_gate
    from engine.state import resume_write_modules

    cfg = _write_cfg(tmp_path, claude_max_seats=10)
    store = _make_store(tmp_path)
    neon_gate_schema.ensure(store)
    try:
        # Seed one OpenCode manager caller holding role:primary so OpenCode worker starts & neon_gate open have an attested caller.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_base_core_row("ses_row_mgr", engine="opencode", role="manager", seat="role:primary"),
            )
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'ses_row_mgr'")
        oc_caller = {"caller": "ses_row_mgr", "env": {"OPENCODE_SESSION_ID": "ses_row_mgr"}}
        set_neon_gate(store, state="open", expected_version=0, caller="ses_row_mgr", env=oc_caller["env"])

        # 1. Explicit row persisted across Claude, OpenCode, and Neon through real sessions.start + F1 X1.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-row-1", engine="claude", role="worker"),
                start_args={"row": "IMPL.primary"},
                preflight=_ok_preflight(cfg),
            )
            state_sessions.start(
                tx,
                core_row=_base_core_row("ses_row_oc_1", engine="opencode", role="worker"),
                caller_check=oc_caller,
                start_args={"row": "ANALYST.tower"},
            )
            state_sessions.start(
                tx,
                core_row=_base_core_row("agy-row-1", engine="antigravity", role="worker"),
                start_args={"row": "SPEC.author"},
            )
            # Omitted / None row stays honestly NULL across all 3 engines.
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-row-none", engine="claude", role="worker"),
                start_args={"row": None},
                preflight=_ok_preflight(cfg),
            )
            state_sessions.start(
                tx,
                core_row=_base_core_row("ses_row_oc_none", engine="opencode", role="worker"),
                caller_check=oc_caller,
                start_args={},
            )
            state_sessions.start(
                tx,
                core_row=_base_core_row("agy-row-none", engine="antigravity", role="worker"),
                start_args={"row": None},
            )

        room = Room(store)
        assert room.session("cc-row-1", live=False)["data"]["row"] == "IMPL.primary"
        assert room.session("ses_row_oc_1", live=False)["data"]["row"] == "ANALYST.tower"
        assert room.session("agy-row-1", live=False)["data"]["row"] == "SPEC.author"
        assert room.session("cc-row-none", live=False)["data"]["row"] is None
        assert room.session("ses_row_oc_none", live=False)["data"]["row"] is None
        assert room.session("agy-row-none", live=False)["data"]["row"] is None

        # 2. Malformed row rejected in X1(phase='gate') before _insert_row on all 3 engines.
        for bad_idx, bad_val in enumerate(("", "   ", " IMPL.primary ", 123)):
            for eng, sid, pre, cc in (
                ("claude", f"cc-bad-{bad_idx}", _ok_preflight(cfg), None),
                ("opencode", f"ses_bad_{bad_idx}", None, oc_caller),
                ("antigravity", f"agy-bad-{bad_idx}", None, None),
            ):
                with pytest.raises(StateRefused) as bad_exc:
                    with store.write(start_write_modules()) as tx:
                        state_sessions.start(
                            tx,
                            core_row=_base_core_row(sid, engine=eng, role="worker"),
                            caller_check=cc,
                            start_args={"row": bad_val},
                            preflight=pre,
                        )
                assert bad_exc.value.code == "invalid_argument"
                assert room.session(sid, live=False)["ok"] is False

        # 3. OpenCode post_create_refusal_mode=True catches malformed row in X1(phase='gate') and writes a
        #    stopped failed-birth row + X12 refused outcome. Under [ap:MTAN2E] rev 2, prospective failed-birth
        #    OpenCode rows keep stop_act_generation = NULL (ended_by_act == False).
        with store.write(start_write_modules()) as tx:
            res = state_sessions.start(
                tx,
                core_row=_base_core_row("ses_oc_closed_badrow", engine="opencode", role="worker"),
                caller_check=oc_caller,
                start_args={"row": "  "},
                post_create_refusal_mode=True,
            )
        assert res["refused"] is True
        assert res["code"] == "invalid_argument"
        closed_data = room.session("ses_oc_closed_badrow", live=False)["data"]
        assert (closed_data["live_state"], closed_data["stop_act_generation"], closed_data["ended_by_act"]) == (
            "stopped", None, False,
        )
        assert closed_data["row"] is None

        # 4. Birth immutability on resume (next_generation) for Claude and Neon, and immutable existing['row'] in D5 quota gate.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-held-imm", engine="claude", role="worker"),
                start_args={"row": "RESEARCH.explain"},
                preflight=_ok_preflight(cfg, seven_day=20.0),
            )
            tx.execute(
                "UPDATE sessions SET drained_generation = 1, model = 'anthropic/claude-opus-5-5' "
                "WHERE id IN ('cc-row-1', 'cc-held-imm')"
            )
            tx.execute(
                "UPDATE sessions SET drained_generation = 1, model = 'antigravity/gemini-4-neon' "
                "WHERE id = 'agy-row-1'"
            )

        # Resume cc-row-1 (born IMPL.primary) with extra-usage-only AND attempted override start_args['row']='RESEARCH.explain':
        # must admit using immutable birth row IMPL.primary and leave stored row unchanged!
        with store.write(resume_write_modules()) as tx:
            state_sessions.next_generation(
                tx,
                session="cc-row-1",
                expected_generation=1,
                boot_id="boot-1",
                binding_sha256=hashlib.sha256(b"bind-cc-row-1-g2").hexdigest(),
                start_args={"row": "RESEARCH.explain"},
                preflight=_ok_preflight(cfg, seven_day=99.0, extra_enabled=True),
            )
        assert room.session("cc-row-1", live=False)["data"]["generation"] == 2
        assert room.session("cc-row-1", live=False)["data"]["row"] == "IMPL.primary"

        # Resume cc-held-imm (born RESEARCH.explain) with extra-usage-only AND attempted override start_args['row']='IMPL.primary':
        # must refuse quota_exhausted using immutable birth row RESEARCH.explain!
        with pytest.raises(StateRefused) as held_res_exc:
            with store.write(resume_write_modules()) as tx:
                state_sessions.next_generation(
                    tx,
                    session="cc-held-imm",
                    expected_generation=1,
                    boot_id="boot-1",
                    binding_sha256=hashlib.sha256(b"bind-cc-held-imm-g2a").hexdigest(),
                    start_args={"row": "IMPL.primary"},
                    preflight=_ok_preflight(cfg, seven_day=99.0, extra_enabled=True),
                )
        assert held_res_exc.value.code == "quota_exhausted"
        assert room.session("cc-held-imm", live=False)["data"]["row"] == "RESEARCH.explain"

        # Healthy resume on cc-held-imm with attempted override still keeps RESEARCH.explain unchanged.
        with store.write(resume_write_modules()) as tx:
            state_sessions.next_generation(
                tx,
                session="cc-held-imm",
                expected_generation=1,
                boot_id="boot-1",
                binding_sha256=hashlib.sha256(b"bind-cc-held-imm-g2").hexdigest(),
                start_args={"row": "IMPL.primary"},
                preflight=_ok_preflight(cfg, seven_day=20.0),
            )
        assert room.session("cc-held-imm", live=False)["data"]["generation"] == 2
        assert room.session("cc-held-imm", live=False)["data"]["row"] == "RESEARCH.explain"

        # Neon resume also never mutates birth row.
        with store.write(resume_write_modules()) as tx:
            state_sessions.next_generation(
                tx,
                session="agy-row-1",
                expected_generation=1,
                boot_id="boot-1",
                binding_sha256=hashlib.sha256(b"bind-agy-row-1-g2").hexdigest(),
                start_args={"row": "MUTATED.row"},
            )
        assert room.session("agy-row-1", live=False)["data"]["generation"] == 2
        assert room.session("agy-row-1", live=False)["data"]["row"] == "SPEC.author"

        # 5. config/field_ownership.toml parses cleanly and aligns sessions.row moment with birth-only cross-engine contract.
        toml_path = Path(__file__).resolve().parents[1] / "config" / "field_ownership.toml"
        raw_toml = tomllib.loads(toml_path.read_text(encoding="utf-8"))
        row_entries = [
            f for f in raw_toml["fields"]
            if f.get("block") == "engine.state.sessions" and f.get("column") == "row"
        ]
        assert len(row_entries) == 1
        assert row_entries[0]["owner_script"] == "F1 X1(phase='record')"
        assert "once at session birth" in row_entries[0]["moment"]
        assert "across all engines" in row_entries[0]["moment"]
        assert "immutable" in row_entries[0]["moment"]
    finally:
        store.close()


def test_f1_t1_room_seams_x1_resume_x3_claim_x4_snapshot_and_x15_resolve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stage 2 T1: X1 resume, X3 claim (pass_one), X4 send (_SnapshotTx), and X15 resolve all read through Room in-tx and fail closed."""
    from engine.msg import worker as msg_worker
    from engine.room import _SnapshotTx
    from engine.state import resume_write_modules

    cfg = _write_cfg(tmp_path, claude_max_seats=10)
    store = _make_store(tmp_path)
    try:
        # Spy delegates to real production Room.session and Room.messages so we prove real Room usage with zero substitute logic.
        room_calls: list[tuple[str, str, type, bool | None]] = []
        orig_session = Room.session
        orig_messages = Room.messages

        def spy_session(self: Room, session_id: str, *, tx=None, live: bool = True):
            room_calls.append(("session", session_id, type(tx), live))
            return orig_session(self, session_id, tx=tx, live=live)

        def spy_messages(self: Room, **kw):
            room_calls.append(("messages", f"{kw.get('passed_to')}:{kw.get('state')}:g{kw.get('generation')}:l{kw.get('limit')}", type(kw.get("tx")), None))
            return orig_messages(self, **kw)

        monkeypatch.setattr(Room, "session", spy_session)
        monkeypatch.setattr(Room, "messages", spy_messages)

        # Birth real sessions through production sessions.start + F1 X1 (zero SQL row seeding for sessions.row).
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-mgr", role="manager", seat="role:primary"),
                preflight=_ok_preflight(cfg, seven_day=98.0),
            )
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'cc-mgr'")
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-held", role="worker"),
                start_args={"row": "RESEARCH.explain"},
                preflight=_ok_preflight(cfg),
            )
            tx.execute(
                "UPDATE sessions SET drained_generation = 1, pid = 4242, pid_start = 100, model = 'anthropic/claude-opus-5-5' "
                "WHERE id = 'cc-held'"
            )

        exts = identity.load_extension_fillers()
        x3 = dict(exts.hooks_for("X3"))["F1"]
        x4 = dict(exts.hooks_for("X4"))["F1"]

        # --- (A) X1 resume: expect_login CAS + Room.session(tx=Tx, live=False) ---
        room_calls.clear()
        with pytest.raises(StateRefused) as moved_exc:
            with store.write(resume_write_modules()) as tx:
                state_sessions.next_generation(
                    tx,
                    session="cc-held",
                    expected_generation=1,
                    boot_id="boot-1",
                    binding_sha256=hashlib.sha256(b"bind-cc-held-g2a").hexdigest(),
                    start_args={"expect_login": ID_B},
                    preflight=_ok_preflight(cfg),
                )
        assert moved_exc.value.code == "login_moved"
        assert any(c[0] == "session" and c[1] == "cc-held" and c[3] is False for c in room_calls)

        # Advance to generation 2 cleanly so generation 1 messages can test older-generation exclusion.
        with store.write(resume_write_modules()) as tx:
            state_sessions.next_generation(
                tx,
                session="cc-held",
                expected_generation=1,
                boot_id="boot-1",
                binding_sha256=hashlib.sha256(b"bind-cc-held-g2").hexdigest(),
                start_args={"expect_login": ID_A},
                preflight=_ok_preflight(cfg),
            )
            tx.execute(
                "UPDATE sessions SET pid = 4243, pid_start = 101, boot_id = 'boot-1', model = 'anthropic/claude-opus-5-5' "
                "WHERE id = 'cc-held'"
            )

        # Seed older-generation (gen 1) messages in BOTH 'passed' and 'not known' -> must NOT block generation 2!
        with store.write("state") as tx:
            m_old_passed, _ = state_messages.insert_message(
                tx, kind="ask", sender="cc-mgr", to="cc-held", body="old passed", delivery="queue",
                record=None, reply_to=None, supersedes=None, carry_of=None, wake="now", door=None, key="t1:old:1",
            )
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'cc-held', generation = 1 WHERE id = ?", (m_old_passed["id"],))
            m_old_nk, _ = state_messages.insert_message(
                tx, kind="ask", sender="cc-mgr", to="cc-held", body="old nk", delivery="queue",
                record=None, reply_to=None, supersedes=None, carry_of=None, wake="now", door=None, key="t1:old:2",
            )
            tx.execute("UPDATE messages SET state = 'not known', passed_to = 'cc-held', generation = 1 WHERE id = ?", (m_old_nk["id"],))

        # --- (B) X4 send snapshot over real Store.read_snapshot() + _SnapshotTx(snap) ---
        # No blocker on gen 2 (older gen 1 rows excluded in SQL before LIMIT) -> admitted, owes_work .execute() succeeds on _SnapshotTx!
        room_calls.clear()
        with store.read_snapshot() as snap:
            ro_tx = _SnapshotTx(snap)
            assert x4(ro_tx, phase="send", session="cc-held", generation=2) == {"ok": True}
        assert any(c[0] == "session" and c[1] == "cc-held" and c[2] is _SnapshotTx and c[3] is False for c in room_calls)
        assert any(c[0] == "messages" and c[1] == "cc-held:passed:g2:l1" and c[2] is _SnapshotTx for c in room_calls)
        assert any(c[0] == "messages" and c[1] == "cc-held:not known:g2:l1" and c[2] is _SnapshotTx for c in room_calls)

        # --- (C) X3/X4 exact held-input matrix: single blocker, excluded-only, excluded-first + second blocker in same & cross state ---
        with store.write("state") as tx:
            m_g2_p1, _ = state_messages.insert_message(
                tx, kind="ask", sender="cc-mgr", to="cc-held", body="g2 p1", delivery="queue",
                record=None, reply_to=None, supersedes=None, carry_of=None, wake="now", door=None, key="t1:g2:p1",
            )
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'cc-held', generation = 2 WHERE id = ?", (m_g2_p1["id"],))

        # Unexcluded check sees 'passed' blocker -> refused; excluding m_g2_p1 alone -> admitted!
        with store.read_snapshot() as snap:
            ro_tx = _SnapshotTx(snap)
            with pytest.raises(StateRefused) as blk_p:
                x4(ro_tx, phase="send", session="cc-held", generation=2)
            assert blk_p.value.code == "generation_held_to_subscription_room"
            assert blk_p.value.details["prior_message"] == m_g2_p1["id"]
            assert x4(ro_tx, phase="send", session="cc-held", generation=2, exclude_message_id=m_g2_p1["id"]) == {"ok": True}

        # Excluded FIRST message + SECOND blocker in SAME state ('passed') -> limit=2 finds second blocker and refuses!
        with store.write("state") as tx:
            m_g2_p2, _ = state_messages.insert_message(
                tx, kind="ask", sender="cc-mgr", to="cc-held", body="g2 p2", delivery="queue",
                record=None, reply_to=None, supersedes=None, carry_of=None, wake="now", door=None, key="t1:g2:p2",
            )
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'cc-held', generation = 2 WHERE id = ?", (m_g2_p2["id"],))

        room_calls.clear()
        with store.read_snapshot() as snap:
            ro_tx = _SnapshotTx(snap)
            with pytest.raises(StateRefused) as excl_same:
                x4(ro_tx, phase="send", session="cc-held", generation=2, exclude_message_id=m_g2_p1["id"])
            assert excl_same.value.code == "generation_held_to_subscription_room"
            assert excl_same.value.details["prior_message"] == m_g2_p2["id"]
        assert any(c[0] == "messages" and c[1] == "cc-held:passed:g2:l2" for c in room_calls)

        # Cross-state: m_g2_p1 is excluded in 'passed' (after removing m_g2_p2 from gen 2), while m_g2_nk is in 'not known' -> refuses!
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'returned' WHERE id = ?", (m_g2_p2["id"],))
            m_g2_nk, _ = state_messages.insert_message(
                tx, kind="ask", sender="cc-mgr", to="cc-held", body="g2 nk", delivery="queue",
                record=None, reply_to=None, supersedes=None, carry_of=None, wake="now", door=None, key="t1:g2:nk",
            )
            tx.execute("UPDATE messages SET state = 'not known', passed_to = 'cc-held', generation = 2 WHERE id = ?", (m_g2_nk["id"],))

        with store.read_snapshot() as snap:
            ro_tx = _SnapshotTx(snap)
            with pytest.raises(StateRefused) as excl_cross:
                x4(ro_tx, phase="send", session="cc-held", generation=2, exclude_message_id=m_g2_p1["id"])
            assert excl_cross.value.code == "generation_held_to_subscription_room"
            assert excl_cross.value.details["prior_message"] == m_g2_nk["id"]

        # Same-state 'not known': excluded FIRST 'not known' + SECOND 'not known' -> limit=2 refuses!
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'returned' WHERE id = ?", (m_g2_p1["id"],))
            m_g2_nk2, _ = state_messages.insert_message(
                tx, kind="ask", sender="cc-mgr", to="cc-held", body="g2 nk2", delivery="queue",
                record=None, reply_to=None, supersedes=None, carry_of=None, wake="now", door=None, key="t1:g2:nk2",
            )
            tx.execute("UPDATE messages SET state = 'not known', passed_to = 'cc-held', generation = 2 WHERE id = ?", (m_g2_nk2["id"],))

        with store.read_snapshot() as snap:
            ro_tx = _SnapshotTx(snap)
            with pytest.raises(StateRefused) as excl_nk_same:
                x4(ro_tx, phase="send", session="cc-held", generation=2, exclude_message_id=m_g2_nk["id"])
            assert excl_nk_same.value.code == "generation_held_to_subscription_room"
            assert excl_nk_same.value.details["prior_message"] == m_g2_nk2["id"]

        # --- (D) Actual X3 production claim path via msg/worker.py::pass_one ---
        with store.write("state") as tx:
            m_wait, _ = state_messages.insert_message(
                tx, kind="ask", sender="cc-mgr", to="cc-held", body="waiting claim", delivery="queue",
                record=None, reply_to=None, supersedes=None, carry_of=None, wake="now", door=None, key="t1:g2:wait",
            )
        room_calls.clear()
        claim_res = msg_worker.pass_one(
            store,
            m_wait["id"],
            halt_lock_path=tmp_path / "no-halt.lock",
            read_proc=lambda *a, **kw: "alive",
            capture_self_witness=lambda *a, **kw: {"pid": 999, "pid_start": 10, "boot_id": "boot-1"},
            host_send=lambda sid, payload: {"ok": True, "native_id": "should-not-deliver"},
        )
        assert claim_res["claimed"] is False
        assert claim_res["outcome"] == "refused_by_gate"
        assert claim_res["reason"] == "generation_held_to_subscription_room"
        assert any(c[0] == "session" and c[1] == "cc-held" and c[3] is False for c in room_calls)
        assert any(c[0] == "messages" and c[1].startswith("cc-held:") for c in room_calls)

        # --- (E) Actual X15 production resolve_not_known: current-gen blocks drop AND resend; older-gen admits ---
        mgr_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-mgr",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": "bind-cc-mgr",
        }
        for action in ("drop", "resend"):
            room_calls.clear()
            with pytest.raises(StateRefused) as x15_cur:
                with store.write("state") as tx:
                    state_messages.resolve_not_known(tx, id=m_g2_nk["id"], action=action, caller="cc-mgr", env=mgr_env)
            assert x15_cur.value.code == "generation_held_to_subscription_room"
            assert any(c[0] == "session" and c[1] == "cc-held" and c[3] is False for c in room_calls)

        # Older generation (gen 1) not known message CAN be resolved cleanly via drop!
        with store.write("state") as tx:
            old_res = state_messages.resolve_not_known(tx, id=m_old_nk["id"], action="drop", caller="cc-mgr", env=mgr_env)
        assert old_res["state"] == "returned" and old_res["returned_why"] == "dropped"

        # --- (F) Fail-closed on non-not_found Room failure (stale reader floor -> unknown_coverage on ALL 3 F1 readers!) ---
        # Impossible if direct tx.execute SQL were still bypassing Room!
        orig_floor = store.db.execute("SELECT min_reader_version FROM engine_schema WHERE name = 'state'").fetchone()[0]
        try:
            with store.write("engine") as tx:
                tx.execute("UPDATE engine_schema SET min_reader_version = 999999 WHERE name = 'state'")
            with store.write("state") as tx:
                tx.execute("UPDATE sessions SET drained_generation = 2 WHERE id = 'cc-held'")

            # 1) X1 resume fails closed with unknown_coverage
            with pytest.raises(StateRefused) as stale_x1:
                with store.write(resume_write_modules()) as tx:
                    state_sessions.next_generation(
                        tx,
                        session="cc-held",
                        expected_generation=2,
                        boot_id="boot-1",
                        binding_sha256=hashlib.sha256(b"bind-cc-held-g3").hexdigest(),
                        preflight=_ok_preflight(cfg),
                    )
            assert stale_x1.value.code == "unknown_coverage"

            # 2) X3 hook fails closed with unknown_coverage (never treats unread as no blocker!)
            with pytest.raises(StateRefused) as stale_x3:
                with store.write("state") as tx:
                    x3(tx, message={"id": m_wait["id"]}, session={"id": "cc-held", "engine": "claude", "generation": 2}, generation=2)
            assert stale_x3.value.code == "unknown_coverage"

            # 3) X4 send over real _SnapshotTx fails closed with unknown_coverage
            with pytest.raises(StateRefused) as stale_x4:
                with store.read_snapshot() as snap:
                    x4(_SnapshotTx(snap), phase="send", session="cc-held", generation=2)
            assert stale_x4.value.code == "unknown_coverage"

            # 4) X15 resolve_not_known fails closed with unknown_coverage
            with pytest.raises(StateRefused) as stale_x15:
                with store.write("state") as tx:
                    state_messages.resolve_not_known(tx, id=m_g2_nk["id"], action="drop", caller="cc-mgr", env=mgr_env)
            assert stale_x15.value.code == "unknown_coverage"
        finally:
            with store.write("engine") as tx:
                tx.execute("UPDATE engine_schema SET min_reader_version = ? WHERE name = 'state'", (orig_floor,))
    finally:
        store.close()
