"""Unit 3 · 3l · `oc_login_watch.py` & `oc-login-watch.{service,timer}` tests (F1 §3.8 & §5.1 act 9)."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import oc_login_watch
from claude_headless import accounts
from engine.login import schema as login_schema
from engine.room import Room
from engine.state import schema as state_schema, sessions as state_sessions
from engine.store import Store

EMAIL_A = "personal@example.com"
EMAIL_B = "work@example.com"
ID_A = accounts.email_identity(EMAIL_A)
ID_B = accounts.email_identity(EMAIL_B)
SCOPE_A = "acct-a/org-a"
SCOPE_B = "acct-b/org-b"
NOW = datetime(2026, 12, 15, 18, 0, 0, tzinfo=timezone.utc).timestamp()


@pytest.fixture(autouse=True)
def private_process_reading(monkeypatch):
    from engine import room
    monkeypatch.setattr(room, "read_process", lambda *args: "alive")


def _setup_env(tmp_path: Path, **cfg_overrides) -> tuple[Store, Path, Path, str]:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    login_schema.ensure(store)
    from engine.alloc.store import Allocator
    from engine.operations import schema as operations_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    operations_schema.ensure(store)
    Allocator(store)

    folder_b = tmp_path / ".claude-work"
    folder_b.mkdir(exist_ok=True)
    reg = tmp_path / "claude-accounts.json"
    reg.write_text(
        json.dumps(
            {
                "emails": {"personal": EMAIL_A, "work": EMAIL_B},
                "directories": [str(folder_b)],
                "scopes": {"personal": SCOPE_A, "work": SCOPE_B},
                "folders": {"personal": "default", "work": str(folder_b)},
            }
        ),
        encoding="utf-8",
    )

    cfg = tmp_path / ".oc_config.json"
    cfg_data = {
        "claude_max_seats": 50,
        "claude_quota_seven_day": 0.97,
        "max_live_manager_forks": 12,
        "fork_context_limit": 0.65,
        "claude_login_warn_lead_s": 86400,
        "claude_signin_reminder_days": 7,
    }
    cfg_data.update(cfg_overrides)
    cfg.write_text(json.dumps(cfg_data), encoding="utf-8")
    return store, reg, cfg, str(folder_b)


def _auth(email: str, *, expires: str | None = "2026-12-25T00:00:00Z", logged_in: bool = True) -> dict:
    return {
        "loggedIn": logged_in,
        "authMethod": "claude.ai",
        "apiProvider": "firstParty",
        "email": email,
        "subscriptionType": "max",
        "loginExpiresAt": expires,
    }


def _bound_ok(scope: str, *, seven_day: float = 25.0, extra_enabled: bool = False) -> dict:
    return {
        "ok": True,
        "auth_refused": False,
        "profile_ok": True,
        "usage_ok": True,
        "scope": scope,
        "usage": {
            "seven_day": {"utilization": seven_day},
            "five_hour": {"utilization": 10.0},
            "extra_usage": {"is_enabled": extra_enabled, "monthly_limit": 10000, "used_credits": 100},
        },
        "profile_error": None,
        "usage_error": None,
    }


def _bound_401() -> dict:
    return {
        "ok": False,
        "auth_refused": True,
        "profile_ok": False,
        "usage_ok": False,
        "scope": None,
        "usage": None,
        "profile_error": "profile HTTP 401",
        "usage_error": "usage HTTP 401",
    }


def _seed_session(store: Store, cfg: Path, sid: str, *, role: str, login_id: str, login_dir: str, login_scope: str) -> None:
    from engine.state import start_write_modules

    work_dir = cfg.parent / "work" / sid
    work_dir.mkdir(parents=True, exist_ok=True)
    row = {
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
        "boot_id": "boot-1",
        "binding_sha256": hashlib.sha256(f"b-{sid}".encode()).hexdigest(),
        "spool": None,
        "read_offset": None,
        "seat": None,
        "holds_seat": 0,
        "covered_seq": 0,
        "program_kind": "freestanding",
        "run_dir": str(cfg.parent / "run" / sid),
        "cwd": str(work_dir),
        "effort": "high",
        "close_on_done": 0,
        "excluded_families": None,
        "prompt_source": None,
    }
    pre = {
        "config_path": str(cfg),
        "label": "personal" if login_id == ID_A else "work",
        "login": login_id,
        "login_dir": login_dir,
        "login_scope": login_scope,
        "engine_auth": _auth(EMAIL_A if login_id == ID_A else EMAIL_B),
        "profile_ok": True,
        "observed_scope": login_scope,
        "usage": {"seven_day": {"utilization": 20.0}, "extra_usage": {"is_enabled": False}},
    }
    with store.write(start_write_modules()) as tx:
        state_sessions.start(tx, core_row=row, preflight=pre)
        tx.execute("UPDATE sessions SET stop_kind = 'waiting' WHERE id = ?", (sid,))


def _select(store: Store, *, label: str, config_dir: str, ident: str, scope: str, version: int = 1) -> None:
    with store.write("login") as tx:
        tx.execute(
            """INSERT INTO login_selection (engine, label, config_dir, identity, scope, version, selected_at)
               VALUES ('claude', ?, ?, ?, ?, ?, '2026-12-15T12:00:00Z')
               ON CONFLICT(engine) DO UPDATE SET
                   label=excluded.label, config_dir=excluded.config_dir,
                   identity=excluded.identity, scope=excluded.scope, version=excluded.version""",
            (label, config_dir, ident, scope, version),
        )


def test_expiry_moves_sessions_to_selected_login(tmp_path: Path) -> None:
    """Locked ID: expired non-selected login moves non-Manager sessions via U2-P5 and leaves Managers untouched."""
    store, reg, cfg, folder_b = _setup_env(tmp_path)
    try:
        # Selected is 'work'; 'personal' expires (HTTP 401).
        _select(store, label="work", config_dir=folder_b, ident=ID_B, scope=SCOPE_B, version=1)
        _seed_session(store, cfg, "cc-worker-1", role="worker", login_id=ID_A, login_dir="default", login_scope=SCOPE_A)
        _seed_session(store, cfg, "cc-mgr-1", role="manager", login_id=ID_A, login_dir="default", login_scope=SCOPE_A)

        resumed: list[dict] = []
        sent: list[dict] = []

        res = oc_login_watch.run_once(
            store=store,
            now=NOW,
            registry_file=reg,
            config_path=cfg,
            auth_reader=lambda d: _auth(EMAIL_A if d is None else EMAIL_B),
            bound_reader=lambda d, *, login_expires_at: _bound_401() if d is None else _bound_ok(SCOPE_B, seven_day=20.0),
            resume_caller=lambda **kw: resumed.append(kw) or {"generation": 2},
            mail_sender=lambda **kw: sent.append(kw) or {"ok": True},
        )
        assert res["enrollment_status"] == "ready"
        assert len(resumed) == 1
        assert resumed[0]["session"] == "cc-worker-1"
        assert resumed[0]["expect_login"] == ID_A
        assert resumed[0]["expect_generation"] == 1
        # Manager untouched and named in role:inbox notice.
        assert any("cc-mgr-1" in m["body"] and m["to"] == "role:inbox" for m in sent)
        health = Room(store).login_watch_health()["data"]
        by_label = {r["label"]: r for r in health["accounts"]}
        assert by_label["personal"]["status"] == "expired"
        assert by_label["work"]["status"] == "ready"
    finally:
        store.close()


def test_refuses_when_selection_is_failed_login(tmp_path: Path) -> None:
    """Locked ID: when selected login fails and no enrolled peer has room, refuse by name & move nothing."""
    store, reg, cfg, folder_b = _setup_env(tmp_path)
    try:
        _select(store, label="personal", config_dir="default", ident=ID_A, scope=SCOPE_A, version=1)
        _seed_session(store, cfg, "cc-worker-1", role="worker", login_id=ID_A, login_dir="default", login_scope=SCOPE_A)

        resumed: list[dict] = []
        sent: list[dict] = []
        res = oc_login_watch.run_once(
            store=store,
            now=NOW,
            registry_file=reg,
            config_path=cfg,
            auth_reader=lambda d: _auth(EMAIL_A if d is None else EMAIL_B),
            bound_reader=lambda d, *, login_expires_at: _bound_401() if d is None else _bound_ok(SCOPE_B, seven_day=99.0, extra_enabled=False),
            resume_caller=lambda **kw: resumed.append(kw) or {"generation": 2},
            mail_sender=lambda **kw: sent.append(kw) or {"ok": True},
        )
        assert resumed == []
        refusals = [r for r in res["recoveries"] if r["login"] == "personal"]
        assert len(refusals) == 1 and refusals[0]["code"] == "selection_is_failed_login"
        assert any("selection_is_failed_login" in m["body"] and m["to"] == "role:inbox" for m in sent)
    finally:
        store.close()


def test_notices_go_to_inbox(tmp_path: Path) -> None:
    """Locked ID: every notice emitted by job:oc-login-watch goes strictly to role:inbox."""
    store, reg, cfg, folder_b = _setup_env(tmp_path)
    try:
        _select(store, label="work", config_dir=folder_b, ident=ID_B, scope=SCOPE_B, version=1)
        accounts.record_signin("work", store=store, now=NOW - 10 * 86400)
        sent: list[dict] = []
        oc_login_watch.run_once(
            store=store,
            now=NOW,
            registry_file=reg,
            config_path=cfg,
            auth_reader=lambda d: _auth(EMAIL_A, logged_in=False) if d is None else _auth(EMAIL_B, expires="2026-12-16T06:00:00Z"),
            bound_reader=lambda d, *, login_expires_at: _bound_ok(SCOPE_B, seven_day=10.0),
            mail_sender=lambda **kw: sent.append(kw) or {"ok": True},
        )
        assert len(sent) >= 3
        assert all(m["to"] == "role:inbox" for m in sent)
        assert all(m["sender"] == "job:oc-login-watch" for m in sent)
        keys = {m["key"] for m in sent}
        assert any(k.startswith("login-expiring:work:") for k in keys)
        assert any(k.startswith("signin-age:work:") for k in keys)
    finally:
        store.close()


@pytest.mark.parametrize("weekly, extra", [(98.0, False), (99.0, True)])
def test_watch_uses_each_sessions_subscription_policy(tmp_path, weekly, extra):
    """Soft policy exhaustion never moves a live session, including a writer whose 99% soft line is reached."""
    store, reg, cfg, folder_b = _setup_env(tmp_path)
    try:
        _select(store, label="work", config_dir=folder_b, ident=ID_B, scope=SCOPE_B)
        for sid, role in (("cc-ordinary", "worker"), ("cc-writer", "worker"), ("cc-manager", "manager")):
            _seed_session(store, cfg, sid, role=role, login_id=ID_A, login_dir="default", login_scope=SCOPE_A)
        # Seed the first-class fact directly; production birth propagation has real IPC coverage.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET app_act = 'note_writer' WHERE id = 'cc-writer'")
        moved, sent = [], []
        result = oc_login_watch.run_once(
            store=store, now=NOW, registry_file=reg, config_path=cfg,
            auth_reader=lambda d: _auth(EMAIL_A if d is None else EMAIL_B),
            bound_reader=lambda d, *, login_expires_at: _bound_ok(SCOPE_A, seven_day=weekly, extra_enabled=extra)
            if d is None else _bound_ok(SCOPE_B, seven_day=20.0),
            resume_caller=lambda **kw: moved.append(kw) or {"generation": 2},
            mail_sender=lambda **kw: sent.append(kw) or {"ok": True},
        )
        assert moved == []
        assert not any(item["session"] == "cc-manager" for item in moved)
        manager_notices = [n for n in sent if "Managers are not moved automatically" in n["body"]]
        # Managers have their own line (no usage percent), so 99% weekly never flags them for a move notice.
        assert not manager_notices
        assert result["accounts"][0]["exhausted"] is (not extra)
    finally:
        store.close()


def test_recovery_peer_uses_the_same_policy_for_privileged_work():
    rows = [{
        "label": "work", "status": "ready", "seven_day_utilization": 0.98,
        "subscription_room": False,
        "metrics": {"seven_day_utilization": 0.98, "max_window_utilization": 0.98, "extra_usage_room": True},
    }]
    assert oc_login_watch._pick_recovery_peer("personal", rows, seven_day_limit=0.97) is None
    assert oc_login_watch._pick_recovery_peer(
        "personal", rows, seven_day_limit=0.97, role="worker", app_act="note_writer",
    )["label"] == "work"


def test_sign_in_age_reminder_never_claims_expiry(tmp_path: Path) -> None:
    """Locked ID: sign-in age reminder states age only and never claims an expiry time."""
    store, reg, cfg, _folder_b = _setup_env(tmp_path)
    try:
        accounts.record_signin("personal", store=store, now=NOW - 9 * 86400)
        sent: list[dict] = []
        oc_login_watch.run_once(
            store=store,
            now=NOW,
            registry_file=reg,
            config_path=cfg,
            auth_reader=lambda d: _auth(EMAIL_A if d is None else EMAIL_B, expires=None),
            bound_reader=lambda d, *, login_expires_at: _bound_ok(SCOPE_A if d is None else SCOPE_B, seven_day=20.0),
            mail_sender=lambda **kw: sent.append(kw) or {"ok": True},
        )
        age_notices = [m for m in sent if m["key"].startswith("signin-age:personal:")]
        assert len(age_notices) == 1
        body = age_notices[0]["body"]
        assert "9.0 days ago" in body
        assert "does not claim an expiry time" in body
        # login_expires_at stays NULL when omitted, and status stays 'ready'.
        health = Room(store).login_watch_health()["data"]
        row_a = next(r for r in health["accounts"] if r["label"] == "personal")
        assert row_a["status"] == "ready" and row_a["login_expires_at"] is None
    finally:
        store.close()


def test_atomic_registry_failure_and_http200_past_expiry_and_selected_switch(tmp_path: Path) -> None:
    store, reg, cfg, folder_b = _setup_env(tmp_path)
    try:
        # 1. HTTP 200 with loginExpiresAt <= now stays 'ready' + urgent notice (never premature 'expired').
        sent: list[dict] = []
        resumed: list[dict] = []
        oc_login_watch.run_once(
            store=store,
            now=NOW,
            registry_file=reg,
            config_path=cfg,
            auth_reader=lambda d: _auth(EMAIL_A, expires="2026-12-15T17:00:00Z") if d is None else _auth(EMAIL_B),
            bound_reader=lambda d, *, login_expires_at: _bound_ok(SCOPE_A if d is None else SCOPE_B, seven_day=30.0),
            resume_caller=lambda **kw: resumed.append(kw) or {"generation": 2},
            mail_sender=lambda **kw: sent.append(kw) or {"ok": True},
        )
        assert resumed == []
        by_lbl = {r["label"]: r for r in Room(store).login_watch_health()["data"]["accounts"]}
        assert by_lbl["personal"]["status"] == "ready"
        assert by_lbl["personal"]["login_expires_at"] == "2026-12-15T17:00:00Z"
        assert any(m["key"] == "login-expiring:personal:2026-12-15T17:00:00Z" for m in sent)

        # 2. Registry read failure atomically deletes ALL login_watch_health rows & sets registry='unknown'.
        reg.write_text("{corrupt json", encoding="utf-8")
        fail_res = oc_login_watch.run_once(store=store, now=NOW + 60, registry_file=reg, config_path=cfg)
        assert fail_res["enrollment_status"] == "unknown"
        watch = Room(store).login_watch_health()["data"]
        assert watch["enrollment_status"] == "unknown"
        assert watch["accounts"] == []
        assert store.db.execute("SELECT COUNT(*) FROM login_watch_health").fetchone()[0] == 0

        # 3. Restore registry; selected 'personal' expires -> switches via use_account to 'work', moves worker.
        reg.write_text(
            json.dumps(
                {
                    "emails": {"personal": EMAIL_A, "work": EMAIL_B},
                    "directories": [folder_b],
                    "scopes": {"personal": SCOPE_A, "work": SCOPE_B},
                    "folders": {"personal": "default", "work": folder_b},
                }
            ),
            encoding="utf-8",
        )
        _select(store, label="personal", config_dir="default", ident=ID_A, scope=SCOPE_A, version=3)
        _seed_session(store, cfg, "cc-w-move", role="worker", login_id=ID_A, login_dir="default", login_scope=SCOPE_A)
        switched: list[dict] = []
        moved: list[dict] = []

        def commit_switch(**kwargs):
            switched.append(kwargs)
            _select(store, label="work", config_dir=folder_b, ident=ID_B, scope=SCOPE_B, version=4)
            return {"outcome": "committed", "version": 4}

        oc_login_watch.run_once(
            store=store,
            now=NOW + 120,
            registry_file=reg,
            config_path=cfg,
            auth_reader=lambda d: _auth(EMAIL_A if d is None else EMAIL_B),
            bound_reader=lambda d, *, login_expires_at: _bound_401() if d is None else _bound_ok(SCOPE_B, seven_day=15.0),
            use_account_caller=commit_switch,
            resume_caller=lambda **kw: moved.append(kw) or {"generation": 2},
            mail_sender=lambda **kw: {"ok": True},
        )
        assert switched == [{"label": "work", "expected_version": 3}]
        assert len(moved) == 1 and moved[0]["session"] == "cc-w-move"
    finally:
        store.close()


def test_missing_config_keys_and_systemd_unit_zero_timeouts_and_quota_wake_absent(tmp_path: Path) -> None:
    assert not (SCRIPTS / "claude_headless" / "quota_wake.py").exists()

    # Missing config keys send login-config-missing notices without blocking watch writes.
    store, reg, _, _ = _setup_env(tmp_path)
    missing_cfg = tmp_path / "missing.json"
    try:
        sent: list[dict] = []
        oc_login_watch.run_once(
            store=store,
            now=NOW,
            registry_file=reg,
            config_path=missing_cfg,
            auth_reader=lambda d: _auth(EMAIL_A if d is None else EMAIL_B),
            bound_reader=lambda d, *, login_expires_at: _bound_ok(SCOPE_A if d is None else SCOPE_B, seven_day=20.0),
            mail_sender=lambda **kw: sent.append(kw) or {"ok": True},
        )
        keys = {m["key"] for m in sent}
        assert "login-config-missing:claude_login_warn_lead_s" in keys
        assert "login-config-missing:claude_signin_reminder_days" in keys
        assert Room(store).login_watch_health()["data"]["enrollment_status"] == "ready"
    finally:
        store.close()

    # Systemd unit rendering & installer carry explicit User/Group/HOME/PATH and ZERO timeouts.
    svc = oc_login_watch.unit_text("oc-login-watch.service", user="dan", home="/home/dan", base_posix_path=("/usr/bin", "/bin"))
    assert "Type=oneshot" in svc
    assert "User=dan" in svc and "Group=dan" in svc
    assert "Environment=HOME=/home/dan" in svc
    assert "Environment=PATH=/home/dan/.local/bin:/home/dan/.opencode/bin:/usr/bin:/bin" in svc
    for banned in ("TimeoutStartSec", "RuntimeMaxSec", "WatchdogSec"):
        assert banned not in svc

    calls: list[list[str]] = []

    def fake_run(cmd, **_kw):
        calls.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    rc = oc_login_watch.install(
        run=fake_run,
        unit_dir=tmp_path / "systemd",
        user="dan",
        home="/home/dan",
        base_posix_path=("/usr/bin", "/bin"),
    )
    assert rc == 0
    assert calls[-1] == ["sudo", "-n", "systemctl", "enable", "--now", "oc-login-watch.timer"]


def _write_unit_registry(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    return path


def _attest_login_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from engine import identity

    cgroup = tmp_path / "login-watch.cgroup"
    cgroup.write_text("0::/system.slice/oc-login-watch.service\n", encoding="utf-8")
    ns = tmp_path / "login-watch.ns"
    ns.symlink_to(identity.INIT_CGROUP_NS)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cgroup)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns)


def test_attested_login_notice_writes_real_memory_mail(tmp_path, monkeypatch):
    from _test_u3_host_fixture import open_union_engine_store

    _attest_login_job(tmp_path, monkeypatch)
    with open_union_engine_store() as store:
        message, created = oc_login_watch._send_inbox_notice(
            store, key="login-recover:offline-notice", body="Private login notice.", now=NOW,
        )
        assert created is True
        saved = Room(store).message(message["id"])["data"]
        assert saved["sender"] == "job:oc-login-watch"
        assert saved["to"] == "role:inbox"
        assert saved["kind"] == "notice"
        assert saved["body"] == "Private login notice."


def test_default_login_resume_uses_real_dispatch_and_only_atomic_continuation(tmp_path, monkeypatch):
    from _test_u3_host_fixture import open_union_engine_store
    from host_contract import ContractHost

    _attest_login_job(tmp_path, monkeypatch)
    transport = ContractHost({"resume": {"generation": 2}})

    with open_union_engine_store() as store:
        sid = "cc-offline-login-move"
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, model, login, generation, holds_seat, covered_seq, close_on_done) "
                "VALUES (?, 'claude', 'worker', 'anthropic/claude-opus-5-5', ?, 1, 0, 0, 0)",
                (sid, ID_A),
            )
        result = oc_login_watch._default_u2p5_resume(
            session=sid, expect_login=ID_A, expect_generation=1,
            store=store, room=Room(store), host=transport, env={},
        )
        assert result["generation"] == 2
        assert transport.reached == [("resume", {
            "execution_id": sid, "expect_login": ID_A, "expect_generation": 1,
            "live_replacement": True, "attested_peer": None,
        })]
        assert store.read("SELECT * FROM messages") == []


# [ap:40QKKD] rev 5 §2.2/§2.4: Room.active_sessions deleted and replaced by Room.running_sessions.
@pytest.mark.parametrize("reader", ["login_signins", "login_selection", "running_sessions"])
def test_room_read_failure_is_loud(tmp_path, monkeypatch, reader):
    from engine.state import StateRefused

    store, reg, cfg, _ = _setup_env(tmp_path)
    monkeypatch.setattr(Room, reader, lambda *args, **kwargs: {
        "ok": False, "code": "unknown_coverage", "message": f"Private {reader} read failed.",
    })
    try:
        with pytest.raises(StateRefused) as error:
            oc_login_watch.run_once(
                store=store, now=NOW, registry_file=reg, config_path=cfg,
                auth_reader=lambda d: _auth(EMAIL_A if d is None else EMAIL_B),
                bound_reader=lambda d, *, login_expires_at: _bound_401() if d is None else _bound_ok(SCOPE_B),
                mail_sender=lambda **kwargs: {"ok": True},
                resume_caller=lambda **kwargs: {"generation": 2},
            )
        assert error.value.code == "unknown_coverage"
        assert f"Private {reader} read failed." in str(error.value)
    finally:
        store.close()


def test_install_x12_registry_driven_manager_and_fail_closed_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """X-12: install derives system/user manager solely from ONE unit registry and refuses fail-closed before running."""
    # 1. Default config/field_ownership.toml declares system -> /etc/systemd/system + sudo -n systemctl.
    default_cmds = oc_login_watch.install_commands()
    assert default_cmds[0] == ["sudo", "-n", "tee", "/etc/systemd/system/oc-login-watch.service"]
    assert default_cmds[-2:] == [
        ["sudo", "-n", "systemctl", "daemon-reload"],
        ["sudo", "-n", "systemctl", "enable", "--now", "oc-login-watch.timer"],
    ]

    # 2. Synthetic user-manager registry routes default unit_dir to ~/.config/systemd/user with zero sudo -n.
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    user_reg = _write_unit_registry(
        tmp_path / "user-registry.toml",
        '[[units]]\n'
        'unit = "oc-login-watch.service"\n'
        'owner_unit = "unit3"\n'
        'manager = "user"\n'
        'class = "timer_job"\n'
        'timer = "oc-login-watch.timer"\n'
        'halt_class = "pause"\n',
    )
    expected_user_dir = fake_home / ".config" / "systemd" / "user"
    written: dict[str, str] = {}
    calls: list[list[str]] = []

    def fake_run(cmd, *, input=None, **_kw):
        calls.append(list(cmd))
        if len(cmd) >= 2 and cmd[-2] == "tee":
            assert isinstance(input, str) and input
            written[Path(cmd[-1]).name] = input
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    rc = oc_login_watch.install(
        run=fake_run,
        user="dan",
        home=str(fake_home),
        base_posix_path=("/usr/bin", "/bin"),
        registry_path=user_reg,
    )
    assert rc == 0
    assert not any("sudo" in c for c in calls)
    assert calls == [
        ["mkdir", "-p", str(expected_user_dir)],
        ["tee", str(expected_user_dir / "oc-login-watch.service")],
        ["chmod", "0644", str(expected_user_dir / "oc-login-watch.service")],
        ["tee", str(expected_user_dir / "oc-login-watch.timer")],
        ["chmod", "0644", str(expected_user_dir / "oc-login-watch.timer")],
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "--now", "oc-login-watch.timer"],
    ]
    assert 'ExecStopPost=/bin/bash "' in written["oc-login-watch.service"]
    assert "engine stopped" in written["oc-login-watch.service"]
    for banned in ("TimeoutStartSec", "TimeoutStopSec", "RuntimeMaxSec", "WatchdogSec"):
        assert banned not in written["oc-login-watch.service"]
        assert banned not in written["oc-login-watch.timer"]

    # Dry-run resolves default unit_dir from registry without raising or invoking runner.
    assert oc_login_watch.install(
        dry_run=True,
        user="dan",
        home=str(fake_home),
        base_posix_path=("/usr/bin", "/bin"),
        registry_path=user_reg,
    ) == 0
    dry_out = capsys.readouterr().out
    assert f"# {expected_user_dir / 'oc-login-watch.timer'}" in dry_out
    assert "systemctl --user enable --now oc-login-watch.timer" in dry_out

    # 3. Missing timer row refuses with ValueError BEFORE any command runs.
    other_reg = _write_unit_registry(
        tmp_path / "other-registry.toml",
        '[[units]]\n'
        'unit = "oc-other.service"\n'
        'owner_unit = "unit3"\n'
        'manager = "system"\n'
        'class = "timer_job"\n'
        'timer = "oc-other.timer"\n'
        'halt_class = "pause"\n',
    )
    calls.clear()
    with pytest.raises(ValueError, match="timer_not_in_registry"):
        oc_login_watch.install(run=fake_run, registry_path=other_reg)
    assert calls == []

    # 4. Unreadable (missing file and corrupt TOML) registry refuses with ValueError BEFORE any command runs.
    with pytest.raises(ValueError, match="registry_unreadable"):
        oc_login_watch.install(run=fake_run, registry_path=tmp_path / "missing-registry.toml")
    assert calls == []

    corrupt_reg = _write_unit_registry(tmp_path / "corrupt-registry.toml", "[[units]\nbroken = \n")
    with pytest.raises(ValueError):
        oc_login_watch.install(run=fake_run, registry_path=corrupt_reg)
    assert calls == []

    # 5. Mismatched destination unit_dir (systemd/user vs manager=system, and systemd/system vs manager=user).
    with pytest.raises(ValueError, match="timer_path_manager_mismatch"):
        oc_login_watch.install(run=fake_run, unit_dir=tmp_path / "systemd" / "user")
    assert calls == []
    with pytest.raises(ValueError, match="timer_path_manager_mismatch"):
        oc_login_watch.install(run=fake_run, unit_dir=tmp_path / "systemd" / "system", registry_path=user_reg)
    assert calls == []

    # 6. Mismatched .timer template content (# manager: user vs registry manager=system) refuses BEFORE any command runs.
    fake_scripts = tmp_path / "fake_scripts"
    (fake_scripts / "systemd").mkdir(parents=True)
    (fake_scripts / "systemd" / "oc-login-watch.service").write_text(
        (SCRIPTS / "systemd" / "oc-login-watch.service").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (fake_scripts / "systemd" / "oc-login-watch.timer").write_text(
        "# manager: user\n[Unit]\n[Timer]\nOnBootSec=2min\n[Install]\nWantedBy=timers.target\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(oc_login_watch, "_SCRIPTS", fake_scripts)
    with pytest.raises(ValueError, match="timer_path_manager_mismatch"):
        oc_login_watch.install(run=fake_run, unit_dir=tmp_path / "neutral")
    assert calls == []
