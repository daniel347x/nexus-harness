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
        "scope": scope,
        "email": email,
        "identity": accounts.email_identity(email),
        "profile": {"account": {"uuid": acct_u, "email": email}, "organization": {"uuid": org_u}},
    }


def _ok_preflight(cfg: Path, *, seven_day: float = 0.25, extra_enabled: bool = False, **extra) -> dict:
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
            "five_hour": {"utilization": 0.1},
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
            profile_reader=lambda d: prof_map[d],
        )
        assert target_a == {"label": "personal", "config_dir": "default", "identity": ID_A, "scope": SCOPE_A}

        # 1. First commit (expected_version=0) -> committed v1.
        r1 = accounts.commit_selection(
            target_a,
            0,
            store=store,
            registry_file=reg,
            auth_reader=lambda d: auth_map[d],
            profile_reader=lambda d: prof_map[d],
        )
        assert r1["outcome"] == "committed" and r1["version"] == 1

        # 2. Retry with same target & old expected_version -> unchanged v1 (does not bump version).
        r2 = accounts.commit_selection(
            target_a,
            0,
            store=store,
            registry_file=reg,
            auth_reader=lambda d: auth_map[d],
            profile_reader=lambda d: prof_map[d],
        )
        assert r2["outcome"] == "unchanged" and r2["version"] == 1

        # 3. Switch to work at v1 -> committed v2.
        target_b = accounts.resolve_account(
            "work",
            registry_file=reg,
            auth_reader=lambda d: auth_map[d],
            profile_reader=lambda d: prof_map[d],
        )
        r3 = accounts.commit_selection(
            target_b,
            1,
            store=store,
            registry_file=reg,
            auth_reader=lambda d: auth_map[d],
            profile_reader=lambda d: prof_map[d],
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
                profile_reader=lambda d: prof_map[d],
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
                profile_reader=lambda d: prof_map[d],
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
        return 200, {"seven_day": {"utilization": 0.4}, "extra_usage": {"is_enabled": False}}

    res = accounts.read_bound_usage_and_profile(str(folder), fetch=fake_fetch)
    assert res["ok"] is True
    assert res["scope"] == "acct-1/org-1"
    assert len(seen) == 2
    assert seen[0][1] == seen[1][1] == "Bearer tok-exact-bytes-123"
    assert "tok-exact-bytes-123" not in json.dumps(res)


def test_f1_x1_cap_fork_limit_d5_quota_and_session_columns(tmp_path: Path) -> None:
    cfg = _write_cfg(tmp_path, claude_max_seats=2, max_live_manager_forks=1, fork_context_limit=0.65)
    store = _make_store(tmp_path)
    try:
        # 1. Manager starts outside cap & quota.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-mgr", role="manager"),
                preflight={"config_path": str(cfg), "login": ID_A, "login_dir": "default", "login_scope": SCOPE_A},
            )
            tx.execute("UPDATE sessions SET context_tokens = 200, context_window = 1000 WHERE id = 'cc-mgr'")

        # 2. Counted worker 1 records row/context_target/login/login_dir/login_scope.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-w1", role="worker"),
                start_args={"row": "RESEARCH.explain", "context_target": 0.72},
                preflight=_ok_preflight(cfg, seven_day=0.20),
            )

        # 3. Manager fork 1 (counted against both cap 2 and fork limit 1).
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-f1", role="manager_fork", parent="cc-mgr"),
                preflight=_ok_preflight(cfg, seven_day=0.20),
            )

        # 4. Third counted Claude start hits seat cap (2).
        with pytest.raises(StateRefused) as cap_exc:
            with store.write(start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row=_base_core_row("cc-w2", role="worker"),
                    preflight=_ok_preflight(cfg, seven_day=0.20),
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
                    preflight=_ok_preflight(cfg_wide, seven_day=0.99, extra_enabled=True),
                )
        assert held_exc.value.code == "quota_exhausted"

        # 8. Room readers: session projects F1 cols, open_sessions(login=...), open_counted, open_forks_for_curation.
        room = Room(store)
        s = room.session("cc-w1")["data"]
        assert s["row"] == "RESEARCH.explain"
        assert s["context_target"] == pytest.approx(0.72)
        assert s["login"] == ID_A
        assert s["login_dir"] == "default"
        assert s["login_scope"] == SCOPE_A
        assert [r["id"] for r in room.open_sessions(engine="claude", login=ID_A, live=False)["items"]] == [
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
                preflight={"config_path": str(cfg), "login": ID_A, "login_dir": "default", "login_scope": SCOPE_A},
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

            # X13 keyed wire refusal notice via sessions.advance_output -> role:inbox, idempotent.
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
                "SELECT key, sender, \"to\" FROM messages WHERE key = 'claude-refusal:cc-exp:1:42'"
            ).fetchall()
            assert len(notices) == 1
            assert notices[0]["sender"] == "claude-host"
            assert notices[0]["to"] == "role:inbox"

        # login_flow.renew_login writes login_signins in Store.write("login").
        res = login_flow.renew_login(
            "personal",
            lambda _url: "code#state",
            store=store,
            registry_file=reg,
            flow_runner=lambda _argv, _env, cb: cb("https://claude.ai/oauth/authorize?code=true"),
            auth_reader=lambda _d: _ok_auth(EMAIL_A),
            profile_reader=lambda _d: _ok_profile(EMAIL_A, SCOPE_A),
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
        assert [row["key"] for row in notices] == ["claude-refusal:cc-rate:1:120", "claude-refusal:cc-rate:1:480"]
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
            first = x13(tx, session="cc-rate", generation=1, wire_refusal={"offset": offset, "summary": "Refused"})
            second = x13(tx, session="cc-rate", generation=1, wire_refusal={"offset": offset, "summary": "Refused"})
            assert first["sent"] is True and second["duplicate"] is True
            assert first["key"] == second["key"] == f"claude-refusal:cc-rate:1:{offset}"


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
                preflight={"config_path": str(cfg), "login": ID_A, "login_dir": "default", "login_scope": SCOPE_A},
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
                profile_reader=lambda _d: _ok_profile(EMAIL_A, SCOPE_A),
            )
        assert refused.value.code == "caller_refused"

        # role:primary admitted -> commits selection v1.
        res = host.use_account(
            label="personal",
            caller="cc-primary",
            env=primary_env,
            registry_file=reg,
            auth_reader=lambda _d: _ok_auth(EMAIL_A),
            profile_reader=lambda _d: _ok_profile(EMAIL_A, SCOPE_A),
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
            profile_reader=lambda d: _ok_profile(EMAIL_A, SCOPE_A) if d is None else _ok_profile(EMAIL_B, SCOPE_B),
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
