"""Real-boundary tests for Destination 2 `scripts/oc_managers.py` (Unit 8 O2, [ap:FFE6L8]).

Covers all 7 locked Unit 8 §15 (`15-s15-FFE6L8.md:324, 328-330`) test IDs plus:
- S1 self-send admission ([ap:JPPLWL] / [ap:CGDE07]) and Conductor -052 Ruling 1 direct
  `oc_steer.manager_admission(room, caller_id, target)` invocation (zero `getattr`/`hasattr`/`inspect`);
- so-r20 item 3 (A1 / D4-24 (b)) two paged `Room.sessions_by_parent(primary, role=...)` reads
  (`role='manager_sub'` for Manager sub-sessions and `role='manager_fork'` for quick forks, open and closed);
- Dan's G-U10-4 cut ([ap:U2PV19]) — zero Manager-private route or allowlist;
- `Dan waits on:`, active/superseded N-1 stand-downs, `Workflowy:`, `Stores:`, `Archive:`, `--json`,
  `--session`, I-3 caller identity, exit codes (0/1/2/75), and `Store.reader()` read-only safety.

Runs strictly on `Store.memory()` and `tmp_path` with injected subprocess/auth runners — zero
live stores, zero live OS/systemd/schtasks/Claude/OpenCode/Workflowy calls, zero fake `sys.modules`.
"""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
from typing import Any

import pytest

from claude_headless import accounts as claude_accounts

from engine.alloc import schema as alloc_schema
from engine.app import schema as app_schema
from engine.desk import schema as desk_schema
from engine.login import schema as login_schema
from engine.mark import schema as mark_schema
from engine.operations import ensure as operations_ensure
from engine.purge import schema as purge_schema
from engine.refusals import schema as refusals_schema
from engine.room import Room
import engine.room as room_mod
from engine.state import schema as state_schema
from engine.store import Store
from engine.supervision import schema as supervision_schema
import oc_managers
import oc_steer

REPO_ROOT = Path(__file__).resolve().parent.parent
OC_MANAGERS_PATH = REPO_ROOT / "scripts" / "oc_managers.py"

_NOW = 1_800_000_000.0
_BINDING_SHA = hashlib.sha256(b"test-managers-binding").hexdigest()


def _init_schemas(store: Store) -> Store:
    state_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    desk_schema.ensure(store)
    login_schema.ensure(store)
    app_schema.ensure(store)
    alloc_schema.ensure(store)
    refusals_schema.ensure(store)
    operations_ensure(store)
    return store


def _make_store() -> Store:
    return _init_schemas(Store.memory())


def _patch_room_live_reads(
    monkeypatch: pytest.MonkeyPatch,
    verdict_by_pid: dict[int | None, str],
    opencode_active: set[str] | None = None,
) -> None:
    def _fake_read_process(pid: int | None, _pid_start: Any, _boot_id: Any) -> str:
        return verdict_by_pid.get(pid, "not known")

    monkeypatch.setattr(room_mod, "read_process", _fake_read_process)
    monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set() if opencode_active is None else opencode_active)


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "claude",
    role: str = "manager",
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    parent: str | None = None,
    program: str | None = None,
    socket: str | None = None,
    label: str | None = None,
    pid: int | None = None,
    pid_start: int | None = None,
    close_requested_at: float | None = None,
    close_requested_by: str | None = None,
) -> None:
    eff_gen = 1 if engine in ("claude", "antigravity") else None
    eff_boot = "boot-test-1" if engine in ("claude", "antigravity") else None
    eff_bind = _BINDING_SHA if engine in ("claude", "antigravity") else None
    eff_run_dir = "/tmp/test-run" if engine in ("claude", "antigravity") else None
    eff_cwd = str(REPO_ROOT) if engine in ("claude", "antigravity") else None
    eff_effort = "high" if engine in ("claude", "antigravity") else None
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, close_requested_at, close_requested_by,
                engine_session_id, program_kind, transcript_path, run_dir, cwd, effort, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, ?, ?, ?, ?, ?,
                NULL, ?, NULL, NULL,
                ?, ?, ?, ?, ?,
                NULL, NULL, ?, ?, ?, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                ?, NULL, ?, ?,
                NULL, ?, NULL, ?, ?, ?, NULL,
                NULL, 0, ?, NULL, NULL
            )""",
            (
                sid,
                engine,
                program,
                socket,
                parent,
                role,
                "anthropic/claude-opus-5-5" if engine == "claude" else "openai/gpt-6-sol",
                eff_gen,
                pid,
                pid_start,
                eff_boot,
                eff_bind,
                seat,
                seat_number,
                holds_seat,
                _NOW,
                close_requested_at,
                close_requested_by,
                "program" if program else "freestanding",
                eff_run_dir,
                eff_cwd,
                eff_effort,
                label,
            ),
        )
        tx.execute(
            "UPDATE sessions SET live_state=?, last_activity_at=?, "
            "close_requested_at=NULL, close_requested_by=NULL WHERE id=?",
            ("stopped" if close_requested_at is not None else "running", _NOW, sid),
        )


def _seed_program(store: Store, prog_id: str, *, lifecycle: str = "open") -> None:
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs (id, kind, title, started_at, started_by, excluded_families, lifecycle) "
            "VALUES (?, 'full', 'Test Program', ?, 'cc-primary', '[]', ?)",
            (prog_id, _NOW, lifecycle),
        )


def _seed_deadline(
    store: Store,
    session_id: str,
    *,
    deadline_n: int = 1,
    state: str = "waiting",
    wake: str = "at:1800003600",
    to: str = "role:primary",
) -> int:
    with store.write(("state", "supervision")) as tx:
        cur = tx.execute(
            """INSERT INTO messages (
                key, kind, sender, "to", body, record, reply_to, supersedes, carry_of,
                wake, delivery, created_at, state, claims
            ) VALUES (?, 'ring', 'cc-primary', ?, 'deadline check', NULL, NULL, NULL, NULL, ?, 'steer', ?, ?, 0)""",
            (f"deadline:{session_id}:{deadline_n}", to, wake, _NOW, state),
        )
        msg_id = int(cur.lastrowid)
        tx.execute(
            "INSERT INTO session_supervision (session, deadline_n, deadline_id, last_checkin_at) "
            "VALUES (?, ?, ?, ?)",
            (session_id, deadline_n, msg_id, _NOW),
        )
    return msg_id


def _seed_login_selection(store: Store, *, label: str = "max-a", email: str = "dan-a@example.com") -> None:
    with store.write("login") as tx:
        tx.execute(
            "INSERT INTO login_selection (engine, label, config_dir, identity, scope, version, selected_at) "
            "VALUES ('claude', ?, '/tmp/claude-a', ?, 'acct-a/org-a', 3, '2026-12-15T20:00:00Z')",
            (label, email),
        )


def _write_registry(tmp_path: Path, *, entries: dict[str, tuple[str, str]]) -> Path:
    reg_path = tmp_path / "claude-registry.json"
    emails = {lbl: pair[0] for lbl, pair in entries.items()}
    folders = {lbl: pair[1] for lbl, pair in entries.items()}
    scopes = {lbl: f"acct-{lbl}/org-{lbl}" for lbl in entries}
    reg_path.write_text(
        json.dumps({"emails": emails, "directories": list(folders.values()), "scopes": scopes, "folders": folders}),
        encoding="utf-8",
    )
    return reg_path


def _write_daily_receipt(folder: Path, filename: str, payload: dict[str, Any]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / filename
    target.write_text(json.dumps(payload), encoding="utf-8")
    return target


def _ok_archive_runner(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
    assert cmd[:2] == ["systemctl", "show"]
    stdout = (
        "Id=oc-archive-daily.timer\n"
        "ActiveState=active\n"
        "SubState=waiting\n"
        "Result=success\n"
        "NextElapseUSecRealtime=2026-12-16 19:00:00 UTC\n"
        "LastTriggerUSec=2026-12-15 19:00:00 UTC\n"
        "\n"
        "Id=oc-archive-daily.service\n"
        "ActiveState=inactive\n"
        "SubState=dead\n"
        "Result=success\n"
        "NextElapseUSecRealtime=\n"
        "LastTriggerUSec=\n"
    )
    return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")


def _ok_jobs_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    assert "timeout" not in kwargs
    if cmd[0] == "systemctl":
        unit = cmd[-1]
        stdout = (
            "ActiveState=active\n"
            "SubState=running\n"
            "Result=success\n"
            "NRestarts=0\n"
            "ExecMainStartTimestamp=Tue 2026-12-15 20:00:00 UTC\n"
            "TimeoutStartUSec=1h\n"
            "TimeoutStopUSec=1h\n"
            "TimeoutAbortUSec=1h\n"
            "RuntimeMaxUSec=infinity\n"
            "WatchdogUSec=1h\n"
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
    if cmd[0] == "schtasks.exe":
        task = cmd[3]
        limit = "1:00" if task == "wsl-backup-watchdog" else "Disabled"
        last_res = "0" if task == "oc-tripwire-e" else "267014"
        csv_out = (
            '"TaskName","Status","Last Run Time","Last Result","Stop Task If Runs X Hours and X Mins"\n'
            f'"\\{task}","Ready","12/15/2026 8:00:00 PM","{last_res}","{limit}"\n'
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=csv_out, stderr="")
    raise AssertionError(f"unexpected command: {cmd!r}")


def _ok_auth_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    assert "timeout" not in kwargs
    env = kwargs.get("env") or {}
    cfg = env.get("CLAUDE_CONFIG_DIR", "default")
    email = "dan-b@example.com" if cfg == "/tmp/claude-b" else "dan-a@example.com"
    payload = {
        "loggedIn": True,
        "authMethod": "claude.ai",
        "apiProvider": "firstParty",
        "email": email,
        "accountId": f"acct-{email}",
        "subscriptionType": "max",
        "loginExpiresAt": "2026-12-20T00:00:00Z",
    }
    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")


def _allow_admission(_room: Room, _caller: str, _target: str) -> tuple[bool, None, None, None, str, bool]:
    return (True, None, None, None, "deliver", False)


# ------------------------------------------------------------------ Locked test 1


def test_each_line_one_owner_read_not_known_on_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _make_store()
    _seed_session(store, "cc-primary", engine="claude", role="manager", seat="role:primary", seat_number=421, holds_seat=1, pid=101, pid_start=1010)
    _seed_session(store, "oc-inbox", engine="opencode", role="standing", seat="role:inbox", seat_number=12, holds_seat=1)
    _seed_deadline(store, "cc-primary", state="waiting")
    _seed_deadline(store, "oc-inbox", state="passed")
    _seed_login_selection(store)
    _patch_room_live_reads(monkeypatch, {101: "alive"})

    reg_path = _write_registry(tmp_path, entries={"max-a": ("dan-a@example.com", "default")})
    arch_dir = tmp_path / "daily"
    _write_daily_receipt(
        arch_dir,
        "daily-20261215T190000Z.json",
        {"schema": "archive-daily-receipt/2", "started": "2026-12-15T19:00:00+00:00", "apply": True, "actor": "job:oc-archive-daily", "ledger_hold": None, "cuts": [], "sealed": [], "dev_clean": [], "mail": None},
    )

    rc = oc_managers.main(
        [],
        store=store,
        env={"CC_CONTEXT_EXECUTION_ID": "cc-primary"},
        admission_fn=_allow_admission,
        wfsize_fn=lambda: {"line": "Workflowy: 12.4 MB / 50 MB"},
        census_fn=lambda: {"line": "Stores: 0 lines crossed · oldest item none", "lines": ["a"], "entries": ["e"], "items": [], "raised": [], "cleared": []},
        archive_dir=arch_dir,
        archive_runner=_ok_archive_runner,
        registry_path=reg_path,
        auth_runner=_ok_auth_runner,
        jobs_runner=_ok_jobs_runner,
    )
    assert rc == oc_managers.EXIT_OK
    out = capsys.readouterr().out
    assert "Primary: held #421 by cc-primary" in out
    assert "Inbox: held #12 by oc-inbox" in out
    assert "Desk: unheld" in out
    assert "Allocator: unheld" in out
    assert "Dan waits on: no program" in out
    assert "Workflowy: 12.4 MB / 50 MB" in out
    assert "Stores: 0 lines crossed" in out
    assert "Archive:" in out
    assert "Sign-in:" in out
    assert "Jobs:" in out

    # Now inject failures across every owner section: nothing swallows or crashes, every line prints `not known (...)`.
    failing_room = Room(store)
    monkeypatch.setattr(failing_room, "program_waits", lambda **_kw: {"ok": False, "error": {"code": "db_locked", "message": "waits busy"}})
    monkeypatch.setattr(failing_room, "sessions_by_parent", lambda *_a, **_kw: {"ok": False, "error": {"code": "sub_err", "message": "sub failed"}})
    monkeypatch.setattr(failing_room, "running_sessions", lambda **_kw: {"ok": False, "error": {"code": "open_err", "message": "open failed"}})
    monkeypatch.setattr(failing_room, "login_selection", lambda **_kw: {"ok": False, "error": {"code": "login_err", "message": "login table missing"}})

    def _boom_wfsize() -> dict[str, Any]:
        raise RuntimeError("wfsize_status_unreadable: broken json")

    def _boom_runner(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="dbus offline")

    view = oc_managers.collect_view(
        room=failing_room,
        env={},
        admission_fn=_allow_admission,
        wfsize_fn=_boom_wfsize,
        census_fn=lambda: {"line": "corrupt census", "error": "corrupt census", "source_error": "corrupt census", "lines": [], "items": []},
        archive_dir=tmp_path / "missing-daily",
        archive_runner=_boom_runner,
        registry_path=tmp_path / "missing-registry.json",
        auth_runner=_boom_runner,
        jobs_runner=_boom_runner,
    )
    rendered = oc_managers.render(view)
    assert "Caller: not known (no_identity:" in rendered
    assert "Dan waits on: not known (db_locked: waits busy)" in rendered
    assert "Sub-sessions: not known (sub_err: sub failed)" in rendered
    assert "You may steer: not known (caller not known (no_identity:" in rendered
    assert "Open: not known (open_err: open failed)" in rendered
    assert "Workflowy: not known (RuntimeError: wfsize_status_unreadable: broken json)" in rendered
    assert "Stores: not known (corrupt census)" in rendered
    assert "systemd: not known (DailyArchiveRefused:" in rendered
    assert "receipt: not known (FileNotFoundError:" in rendered
    assert "selection: not known (login_err: login table missing)" in rendered
    assert "folders: not known (FileNotFoundError:" in rendered
    assert "oc-boom: not known (systemctl exit 1: dbus offline)" in rendered
    assert "wsl-backup-watchdog: not known (schtasks exit 1: dbus offline)" in rendered

    # Unheld role:primary exits 1.
    empty_store = _make_store()
    rc_unheld = oc_managers.main(
        [],
        store=empty_store,
        env={},
        admission_fn=_allow_admission,
        wfsize_fn=lambda: {"line": "Workflowy: ok"},
        census_fn=lambda: {"line": "Stores: ok", "lines": [], "items": []},
        archive_dir=arch_dir,
        archive_runner=_ok_archive_runner,
        registry_path=reg_path,
        auth_runner=_ok_auth_runner,
        jobs_runner=_ok_jobs_runner,
    )
    assert rc_unheld == oc_managers.EXIT_NO_PRIMARY
    assert "Primary: unheld" in capsys.readouterr().out

    # StaleBuildError exits 75 via real Store.reader(raise_on_stale=True) on tmp_path.
    db_path = tmp_path / "stale.sqlite3"
    disk_store = _init_schemas(Store.open(db_path, create=True))
    disk_store.close()
    raw_conn = sqlite3.connect(db_path)
    try:
        raw_conn.execute("UPDATE engine_schema SET min_reader_version = 999 WHERE name = 'state'")
        raw_conn.commit()
    finally:
        raw_conn.close()
    monkeypatch.setattr("engine.store.default_path", lambda: db_path)
    rc_stale = oc_managers.main([], env={})
    assert rc_stale == oc_managers.EXIT_STALE_BUILD
    assert "stale_build" in capsys.readouterr().err


# ------------------------------------------------------------------ Locked test 2


def test_no_workflowy_adoption(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = OC_MANAGERS_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)

    forbidden_attrs = (
        "adopt_primary",
        "elect_watch",
        "read_pages",
        "read_conversations",
        "as_inbox",
        "steer_rule",
        "reaping_health",
        "manager_state",
        "keeper_line",
        "archive_health",
        "read_allocator",
        "read_inbox_agent",
        "inbox_conversation",
        "_inbox_entry",
        "short_id",
        "resolve_target",
        "assemble",
    )
    for name in forbidden_attrs:
        assert not hasattr(oc_managers, name), f"legacy symbol still present on oc_managers: {name}"
        assert name not in source, f"legacy token {name!r} found in oc_managers.py"

    for token in (
        "CC_CONTEXT_HOST_SOCKET",
        "AGY_CONTEXT_HOST_SOCKET",
        "oc_archive_schedule",
        "oc_archive_alerts",
        "oc_inbox_agent",
        "login_statuses",
        "manager-quick",
        "record_kind",
        "sqlite_master",
        "time.sleep",
        "timeout=",
    ):
        assert token not in source, f"forbidden token {token!r} found in oc_managers.py"

    # Zero `except Exception` handlers, zero bare `except:`, zero runtime feature probes (`getattr`/`hasattr`/`inspect`).
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            assert node.type is not None, "bare except handler forbidden"
            if isinstance(node.type, ast.Name):
                assert node.type.id != "Exception", "broad `except Exception` forbidden in oc_managers.py"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {"getattr", "hasattr"}, f"runtime probe {node.func.id} forbidden"
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [alias.name for alias in node.names]
            if isinstance(node, ast.ImportFrom) and node.module:
                names.append(node.module)
            for mod in names:
                assert mod != "inspect", "inspect probe forbidden"
                assert "workflowy" not in mod.lower(), f"Workflowy import forbidden: {mod}"
                assert mod != "oc_backend", "legacy oc_backend import forbidden"

    # Prove real Store.reader(mode=ro) succeeds with zero writes against a tmp_path SQLite store.
    db_path = tmp_path / "engine.sqlite3"
    writer = _init_schemas(Store.open(db_path, create=True))
    _seed_session(writer, "cc-primary", engine="claude", role="manager", seat="role:primary", seat_number=422, holds_seat=1, pid=202, pid_start=2020)
    writer.close()

    _patch_room_live_reads(monkeypatch, {202: "alive"})
    monkeypatch.setattr("engine.store.default_path", lambda: db_path)
    reg_path = _write_registry(tmp_path, entries={"max-a": ("dan-a@example.com", "default")})
    arch_dir = tmp_path / "daily"
    arch_dir.mkdir()

    reader = Store.reader(db_path, raise_on_stale=True)
    try:
        assert reader.read_only is True
        view = oc_managers.collect_view(
            store=reader,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-primary"},
            admission_fn=_allow_admission,
            wfsize_fn=lambda: {"line": "Workflowy: ok"},
            census_fn=lambda: {"line": "Stores: ok", "lines": [], "items": []},
            archive_dir=arch_dir,
            archive_runner=_ok_archive_runner,
            registry_path=reg_path,
            auth_runner=_ok_auth_runner,
            jobs_runner=_ok_jobs_runner,
        )
        assert view["primary_held"] is True
        assert view["seats"]["primary"]["holder"] == "cc-primary"
    finally:
        reader.close()


# ------------------------------------------------------------------ Locked test 3


def test_sign_in_reads_login_owner_not_mail(tmp_path: Path) -> None:
    store = _make_store()
    _seed_session(store, "cc-primary", engine="claude", role="manager", seat="role:primary", seat_number=421, holds_seat=1)
    _seed_login_selection(store, label="max-a", email="dan-a@example.com")

    # Seed a contradictory stale Mail notice in `messages` that MUST be ignored by Sign-in:.
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO messages (
                key, kind, sender, "to", body, record, reply_to, supersedes, carry_of,
                wake, delivery, created_at, state, claims
            ) VALUES (
                'login-watch:max-a:expired', 'notice', 'job:oc-login-watch', 'role:primary',
                'STALE_MAIL_NOTICE: max-a is expired and broken', NULL, NULL, NULL, NULL,
                'now', 'steer', ?, 'passed', 1
            )""",
            (_NOW,),
        )

    reg_path = _write_registry(
        tmp_path,
        entries={
            "max-a": ("dan-a@example.com", "default"),
            "max-b": ("dan-b@example.com", "/tmp/claude-b"),
            "max-c": ("dan-c@example.com", "/tmp/claude-c"),
        },
    )

    seen_dirs: list[str] = []

    def _mixed_auth_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert "timeout" not in kwargs
        env = kwargs.get("env") or {}
        cfg = env.get("CLAUDE_CONFIG_DIR", "default")
        seen_dirs.append(cfg)
        if cfg == "default":
            payload = {
                "loggedIn": True,
                "authMethod": "claude.ai",
                "apiProvider": "firstParty",
                "email": "dan-a@example.com",
                "accountId": "acct-a",
                "subscriptionType": "max",
                "loginExpiresAt": "2026-12-20T00:00:00Z",
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
        if cfg == "/tmp/claude-b":
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="cli crash")
        # Wrong account in /tmp/claude-c
        payload = {
            "loggedIn": True,
            "authMethod": "claude.ai",
            "apiProvider": "firstParty",
            "email": "other@example.com",
            "accountId": "acct-other",
            "subscriptionType": "max",
            "loginExpiresAt": None,
        }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    room = Room(store)
    sign_in = oc_managers.read_sign_in(room, registry_path=reg_path, auth_runner=_mixed_auth_runner)
    assert seen_dirs == ["default", "/tmp/claude-b", "/tmp/claude-c"]
    assert sign_in["selection"]["status"] == "ok"
    assert sign_in["selection"]["data"]["label"] == "max-a"

    expected_a = claude_accounts.email_identity("dan-a@example.com")
    expected_other = claude_accounts.email_identity("other@example.com")
    by_label = {f["label"]: f for f in sign_in["folders"]}
    assert by_label["max-a"]["status"] == "ok"
    assert by_label["max-a"]["observed_identity"] == expected_a
    assert by_label["max-b"]["status"] == "not_known"
    assert "not known (ValueError:" in by_label["max-b"]["error"]
    assert by_label["max-c"]["status"] == "invalid"
    assert by_label["max-c"]["failure_reason"] == "wrong_account"

    rendered = oc_managers.render(
        oc_managers.collect_view(
            room=room,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-primary"},
            live=False,
            admission_fn=_allow_admission,
            wfsize_fn=lambda: {"line": "Workflowy: ok"},
            census_fn=lambda: {"line": "Stores: ok", "lines": [], "items": []},
            archive_dir=tmp_path,
            archive_runner=_ok_archive_runner,
            registry_path=reg_path,
            auth_runner=_mixed_auth_runner,
            jobs_runner=_ok_jobs_runner,
        )
    )
    assert "STALE_MAIL_NOTICE" not in rendered
    assert f"max-a: ok ({expected_a}, plan=max, expires=2026-12-20T00:00:00Z)" in rendered
    assert "max-b: not known (ValueError:" in rendered
    assert f"max-c: invalid (wrong_account; reported={expected_other})" in rendered


# ------------------------------------------------------------------ Locked test 4


def test_sub_sessions_from_forks_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    store = _make_store()
    _seed_session(store, "cc-primary", engine="claude", role="manager", seat="role:primary", seat_number=417, holds_seat=1, pid=100, pid_start=1000)
    _seed_session(store, "cc-sub-a", engine="claude", role="manager_sub", parent="cc-primary", label="417-a", socket="[ap:SUBA11]", pid=101, pid_start=1010)
    _seed_session(store, "cc-sub-b", engine="claude", role="manager_sub", parent="cc-primary", label=None, socket=None, pid=102, pid_start=1020)
    _seed_session(store, "cc-sub-closed", engine="claude", role="manager_sub", parent="cc-primary", label="417-c", socket="[ap:SUBC33]", close_requested_at=_NOW - 600, close_requested_by="cc-primary")
    _seed_session(store, "cc-fork-a", engine="claude", role="manager_fork", parent="cc-primary", label=None, socket="[ap:FKA111]", pid=104, pid_start=1040)
    _seed_session(store, "cc-fork-closed", engine="claude", role="manager_fork", parent="cc-primary", label=None, socket="[ap:FKC333]", close_requested_at=_NOW - 500, close_requested_by="cc-primary")
    _seed_session(store, "cc-worker", engine="claude", role="worker", parent="cc-primary", socket="[ap:WRK111]", pid=103, pid_start=1030)
    _seed_deadline(store, "cc-sub-a", state="waiting", wake="at:1800003600")
    _seed_deadline(store, "cc-sub-b", state="passed", wake="at:1799999000")
    _seed_deadline(store, "cc-fork-a", state="waiting", wake="at:1800003600")
    _patch_room_live_reads(monkeypatch, {100: "alive", 101: "alive", 102: "gone", 103: "alive", 104: "alive"})

    room = Room(store)
    parent_calls: list[tuple[str, str | None]] = []
    real_by_parent = room.sessions_by_parent

    def _spy_by_parent(parent: str, *, role: str | None = None, **kw: Any) -> dict[str, Any]:
        parent_calls.append((parent, role))
        return real_by_parent(parent, role=role, **kw)

    monkeypatch.setattr(room, "sessions_by_parent", _spy_by_parent)

    subs = oc_managers.read_sub_sessions(room, "cc-primary", live=True)
    assert parent_calls == [("cc-primary", "manager_sub"), ("cc-primary", "manager_fork")]
    assert subs["ok"] is True
    assert subs["closed_note"] is None
    assert [r["id"] for r in subs["items"]] == ["cc-sub-a", "cc-sub-b", "cc-sub-closed"]
    assert subs["items"][0]["role"] == "manager_sub"
    assert subs["items"][0]["label"] == "417-a"
    assert subs["items"][0]["socket"] == "[ap:SUBA11]"
    assert subs["items"][0]["process"] == "alive"
    assert subs["items"][0]["deadline"]["passed"] is False
    assert subs["items"][0]["live_state"] == "running"
    assert subs["items"][1]["label"] is None
    assert subs["items"][1]["socket"] is None
    assert subs["items"][1]["process"] == "gone"
    assert subs["items"][1]["deadline"]["passed"] is True
    assert subs["items"][1]["live_state"] == "running"
    assert subs["items"][2]["label"] == "417-c"
    assert subs["items"][2]["socket"] == "[ap:SUBC33]"
    assert subs["items"][2]["live_state"] == "stopped"

    assert [r["id"] for r in subs["forks"]] == ["cc-fork-a", "cc-fork-closed"]
    assert subs["forks"][0]["role"] == "manager_fork"
    assert subs["forks"][0]["socket"] == "[ap:FKA111]"
    assert subs["forks"][0]["process"] == "alive"
    assert subs["forks"][0]["deadline"]["passed"] is False
    assert subs["forks"][0]["live_state"] == "running"
    assert subs["forks"][1]["socket"] == "[ap:FKC333]"
    assert subs["forks"][1]["live_state"] == "stopped"

    # Use real oc_steer.manager_admission so open/closed manager_sub and manager_fork flow into You may steer.
    monkeypatch.setattr(room, "sessions_by_parent", real_by_parent)
    view = oc_managers.collect_view(
        room=room,
        env={"CC_CONTEXT_EXECUTION_ID": "cc-primary"},
        live=True,
        wfsize_fn=lambda: {"line": "Workflowy: ok"},
        census_fn=lambda: {"line": "Stores: ok", "lines": [], "items": []},
        archive_dir=tmp_path,
        archive_runner=_ok_archive_runner,
        registry_path=_write_registry(tmp_path, entries={}),
        auth_runner=_ok_auth_runner,
        jobs_runner=_ok_jobs_runner,
    )
    assert view["you_may_steer"]["targets"] == [
        "cc-primary",
        "cc-sub-a",
        "cc-sub-b",
        "cc-sub-closed",
        "cc-fork-a",
        "cc-fork-closed",
    ]
    steer_by_target = {item["target"]: item for item in view["you_may_steer"]["items"]}
    assert steer_by_target["cc-primary"]["status"] == "allowed"
    assert steer_by_target["cc-sub-a"]["status"] == "allowed"
    assert steer_by_target["cc-sub-b"]["status"] == "allowed"
    assert steer_by_target["cc-sub-closed"]["status"] == "allowed"
    assert steer_by_target["cc-fork-a"]["status"] == "allowed"
    assert steer_by_target["cc-fork-closed"]["status"] == "allowed"

    rendered = oc_managers.render(view)
    assert "  cc-sub-a · label=417-a · socket=[ap:SUBA11] · process=alive · deadline=live" in rendered
    assert "  cc-sub-b · label=not known · socket=not known · process=gone · deadline=passed" in rendered
    assert "  cc-sub-closed · label=417-c · socket=[ap:SUBC33] · process=not known · deadline=not recorded · stopped" in rendered
    assert "  Quick forks:" in rendered
    assert "    cc-fork-a · label=not known · socket=[ap:FKA111] · process=alive · deadline=live" in rendered
    assert "    cc-fork-closed · label=not known · socket=[ap:FKC333] · process=not known · deadline=not recorded · stopped" in rendered
    assert "cc-sub-closed: refused (target_closed" in rendered
    assert "cc-fork-closed: refused (target_closed" in rendered
    assert "cc-worker" not in rendered.split("Open (")[0]
    assert "closed sub-sessions: not known (pending C0" not in rendered

    # Multi-page exhaustion through real Room.sessions_by_parent (>200 manager_sub AND >200 manager_fork, open + closed).
    paged_store = _make_store()
    _seed_session(paged_store, "cc-primary", engine="claude", role="manager", seat="role:primary", seat_number=418, holds_seat=1)
    for idx in range(205):
        _seed_session(
            paged_store,
            f"cc-sub-{idx:04d}",
            engine="claude",
            role="manager_sub",
            parent="cc-primary",
            label=f"418-sub-{idx:04d}",
            socket=f"[ap:S{idx:05d}]",
            close_requested_at=(_NOW - idx) if idx % 2 == 1 else None,
            close_requested_by="cc-primary" if idx % 2 == 1 else None,
        )
        _seed_session(
            paged_store,
            f"cc-fork-{idx:04d}",
            engine="claude",
            role="manager_fork",
            parent="cc-primary",
            label=None,
            socket=f"[ap:F{idx:05d}]",
            close_requested_at=(_NOW - idx) if idx % 2 == 1 else None,
            close_requested_by="cc-primary" if idx % 2 == 1 else None,
        )
    paged_room = Room(paged_store)
    paged_subs = oc_managers.read_sub_sessions(paged_room, "cc-primary", live=False)
    assert paged_subs["ok"] is True
    assert len(paged_subs["items"]) == 205
    assert paged_subs["items"][0]["id"] == "cc-sub-0000"
    assert paged_subs["items"][-1]["id"] == "cc-sub-0204"
    assert sum(1 for r in paged_subs["items"] if r["live_state"] == "stopped") == 102
    assert len(paged_subs["forks"]) == 205
    assert paged_subs["forks"][0]["id"] == "cc-fork-0000"
    assert paged_subs["forks"][-1]["id"] == "cc-fork-0204"
    assert sum(1 for r in paged_subs["forks"] if r["live_state"] == "stopped") == 102

    # Loud failure if Room.sessions_by_parent signals has_more without next_cursor or stalls on a repeated cursor.
    monkeypatch.setattr(
        paged_room,
        "sessions_by_parent",
        lambda *_a, **_kw: {"ok": True, "items": [{"id": "cc-sub-0000"}], "has_more": True, "next_cursor": None},
    )
    bad_subs = oc_managers.read_sub_sessions(paged_room, "cc-primary", live=False)
    assert bad_subs["ok"] is False
    assert "has_more without next_cursor" in (bad_subs["error"] or "")

    monkeypatch.setattr(
        paged_room,
        "sessions_by_parent",
        lambda *_a, **_kw: {"ok": True, "items": [{"id": "cc-sub-0000"}], "has_more": True, "next_cursor": "stuck-1"},
    )
    stalled_subs = oc_managers.read_sub_sessions(paged_room, "cc-primary", live=False)
    assert stalled_subs["ok"] is False
    assert "cursor_stalled" in (stalled_subs["error"] or "")


# ------------------------------------------------------------------ Locked test 5


def test_you_may_steer_from_unit4_admission(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _make_store()
    _seed_session(store, "cc-old-primary", engine="claude", role="manager", seat="role:primary", seat_number=416, holds_seat=0)
    _seed_session(store, "cc-primary", engine="claude", role="manager", seat="role:primary", seat_number=417, holds_seat=1)
    _seed_session(store, "cc-sub-a", engine="claude", role="manager_sub", parent="cc-primary", label="417-a", socket="[ap:SUB417A]")
    _seed_session(store, "cc-fork-a", engine="claude", role="manager_fork", parent="cc-primary", label=None)
    _seed_session(store, "cc-old-sub", engine="claude", role="manager_sub", parent="cc-old-primary", label="416-a", socket="[ap:SUB416A]")
    _seed_session(store, "cc-old-fork", engine="claude", role="manager_fork", parent="cc-old-primary", label=None)
    room = Room(store)

    # Case 1: S1 self-send ([ap:JPPLWL] / [ap:CGDE07]) — primary calling on itself is admitted with ZERO `yourself` refusal!
    primary_caller = oc_managers.read_caller(room, session="cc-primary")
    subs = oc_managers.read_sub_sessions(room, "cc-primary", live=False)
    calls: list[tuple[Room, str, str]] = []

    def _unit4_predicate(r: Room, caller_id: str, target_id: str) -> tuple[bool, str | None, str | None, str | None, str | None, bool]:
        calls.append((r, caller_id, target_id))
        if target_id == "cc-primary":
            return (True, None, None, None, "deliver", False)
        if target_id == "cc-sub-a":
            return (True, None, None, None, "deliver", False)
        if target_id == "cc-fork-a":
            return (False, "target_closed", "fork is closed", "cc-primary", None, False)
        return (False, "no_longer_current", "older primary", "cc-primary", None, False)

    res = oc_managers.read_you_may_steer(room, primary_caller, "cc-primary", subs, admission_fn=_unit4_predicate)
    assert res["ok"] is True
    assert [(c, t) for _, c, t in calls] == [
        ("cc-primary", "cc-primary"),
        ("cc-primary", "cc-sub-a"),
        ("cc-primary", "cc-fork-a"),
    ]
    assert calls[0][0] is room
    by_target = {it["target"]: it for it in res["items"]}
    assert by_target["cc-primary"]["allowed"] is True
    assert by_target["cc-primary"]["action"] == "deliver"
    assert by_target["cc-primary"]["code"] is None
    assert by_target["cc-sub-a"]["allowed"] is True
    assert by_target["cc-fork-a"]["allowed"] is False
    assert by_target["cc-fork-a"]["code"] == "target_closed"
    assert by_target["cc-fork-a"]["instead"] == "cc-primary"

    # Case 2: Fork and sub-session of an older primary each include caller's own Manager parent (deduplicated, stable order).
    old_fork_caller = oc_managers.read_caller(room, session="cc-old-fork")
    calls.clear()
    res_fork = oc_managers.read_you_may_steer(room, old_fork_caller, "cc-primary", subs, admission_fn=_unit4_predicate)
    assert [(c, t) for _, c, t in calls] == [
        ("cc-old-fork", "cc-primary"),
        ("cc-old-fork", "cc-sub-a"),
        ("cc-old-fork", "cc-fork-a"),
        ("cc-old-fork", "cc-old-primary"),
    ]
    assert res_fork["items"][3]["code"] == "no_longer_current"

    # Case 2b: Real oc_steer.manager_admission differentiates manager_sub (Manager) vs manager_fork (non-Manager) on older primary.
    old_sub_caller = oc_managers.read_caller(room, session="cc-old-sub")
    res_old_sub_real = oc_managers.read_you_may_steer(room, old_sub_caller, "cc-primary", subs)
    assert res_old_sub_real["targets"] == ["cc-primary", "cc-sub-a", "cc-fork-a", "cc-old-primary"]
    sub_real_by_t = {it["target"]: it for it in res_old_sub_real["items"]}
    assert sub_real_by_t["cc-primary"]["allowed"] is True
    assert sub_real_by_t["cc-sub-a"]["allowed"] is True
    assert sub_real_by_t["cc-fork-a"]["allowed"] is True
    assert sub_real_by_t["cc-old-primary"]["allowed"] is True
    assert "current primary is cc-primary" in (sub_real_by_t["cc-old-primary"]["why"] or "")

    res_old_fork_real = oc_managers.read_you_may_steer(room, old_fork_caller, "cc-primary", subs)
    fork_real_by_t = {it["target"]: it for it in res_old_fork_real["items"]}
    assert fork_real_by_t["cc-primary"]["allowed"] is True
    assert fork_real_by_t["cc-sub-a"]["allowed"] is True
    assert fork_real_by_t["cc-fork-a"]["allowed"] is True
    assert fork_real_by_t["cc-old-primary"]["allowed"] is False
    assert fork_real_by_t["cc-old-primary"]["code"] == "no_longer_current"

    # Case 3: Direct call to `oc_steer.manager_admission(room, caller_id, target)` when present (Conductor -052 Ruling 1).
    direct_calls: list[tuple[str, str]] = []

    def _direct_m2(r: Room, caller_id: str, target_id: str) -> tuple[bool, None, str | None, None, str, bool]:
        assert r is room
        direct_calls.append((caller_id, target_id))
        return (True, None, "reopen and proceed" if target_id == "cc-sub-a" else None, None, "deliver", target_id == "cc-sub-a")

    monkeypatch.setattr(oc_steer, "manager_admission", _direct_m2, raising=False)
    res_direct = oc_managers.read_you_may_steer(room, primary_caller, "cc-primary", subs)
    assert res_direct["ok"] is True
    assert direct_calls == [
        ("cc-primary", "cc-primary"),
        ("cc-primary", "cc-sub-a"),
        ("cc-primary", "cc-fork-a"),
    ]
    assert res_direct["items"][1]["reopen"] is True

    # Case 4: When `oc_steer.manager_admission` is absent (pre-M2 base), direct call raises AttributeError
    # surfaced through the ordinary visible-error path with ZERO local fallback rule.
    monkeypatch.delattr(oc_steer, "manager_admission", raising=False)
    res_missing = oc_managers.read_you_may_steer(room, primary_caller, "cc-primary", subs)
    assert res_missing["ok"] is False
    assert all(it["status"] == "not_known" for it in res_missing["items"])
    assert all("not known (AttributeError:" in (it["error"] or "") for it in res_missing["items"])


# ------------------------------------------------------------------ Locked test 6


def test_open_lists_rows_with_close_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    store = _make_store()
    _seed_session(store, "cc-primary", engine="claude", role="manager", seat="role:primary", seat_number=421, holds_seat=1, pid=10, pid_start=100)
    _seed_session(store, "oc-inbox", engine="opencode", role="standing", seat="role:inbox", seat_number=7, holds_seat=1)
    _seed_session(store, "agy-worker-1", engine="antigravity", role="worker", program="[ap:PRG111]", socket="[ap:SCK111]", pid=11, pid_start=110)
    _seed_session(store, "cc-worker-2", engine="claude", role="worker", program="[ap:PRG222]", socket="[ap:SCK222]", pid=12, pid_start=120)
    _seed_session(store, "cc-closed", engine="claude", role="worker", program="[ap:PRG999]", close_requested_at=_NOW - 50, close_requested_by="cc-primary")
    _seed_deadline(store, "agy-worker-1", state="waiting", wake="at:1800003600")
    _seed_deadline(store, "cc-worker-2", state="passed", wake="at:1799999000")
    _patch_room_live_reads(monkeypatch, {10: "alive", 11: "alive", 12: "gone"})

    room = Room(store)
    open_data = oc_managers.read_open_sessions(room, live=True)
    assert open_data["ok"] is True
    assert open_data["total"] == 4
    group_keys = [(g["role"], g["engine"]) for g in open_data["groups"]]
    assert group_keys == [
        ("manager", "claude"),
        ("standing", "opencode"),
        ("worker", "antigravity"),
        ("worker", "claude"),
    ]
    all_ids = [item["id"] for grp in open_data["groups"] for item in grp["items"]]
    assert "cc-closed" not in all_ids

    rendered = oc_managers.render(
        oc_managers.collect_view(
            room=room,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-primary"},
            live=True,
            admission_fn=_allow_admission,
            wfsize_fn=lambda: {"line": "Workflowy: ok"},
            census_fn=lambda: {"line": "Stores: ok", "lines": [], "items": []},
            archive_dir=tmp_path,
            archive_runner=_ok_archive_runner,
            registry_path=_write_registry(tmp_path, entries={}),
            auth_runner=_ok_auth_runner,
            jobs_runner=_ok_jobs_runner,
        )
    )
    assert "Open (4):" in rendered
    assert "worker / antigravity (1):" in rendered
    assert "agy-worker-1 · program=[ap:PRG111] · socket=[ap:SCK111] · process=alive · deadline=live" in rendered
    assert "close: oc.sh seat close agy-worker-1" in rendered
    assert "cc-worker-2 · program=[ap:PRG222] · socket=[ap:SCK222] · process=gone · deadline=passed" in rendered
    assert "close: oc.sh seat close cc-worker-2" in rendered
    assert "oc-inbox · program=none · socket=none · process=not known · deadline=not recorded · close: oc.sh seat close oc-inbox" in rendered
    assert "cc-closed" not in rendered


# ------------------------------------------------------------------ Locked test 7


def test_jobs_line_reads_windows_tasks_and_stop_deadlines() -> None:
    seen_cmds: list[list[str]] = []

    def _runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert "timeout" not in kwargs, "zero unapproved subprocess timeouts allowed"
        seen_cmds.append(list(cmd))
        if cmd[0] == "systemctl":
            unit = cmd[-1]
            if unit == "oc-tripwire.service":
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unit unreachable")
            stdout = (
                "ActiveState=active\n"
                "SubState=running\n"
                "Result=success\n"
                "NRestarts=2\n"
                "ExecMainStartTimestamp=Tue 2026-12-15 19:00:00 UTC\n"
                "TimeoutStartUSec=1h\n"
                "TimeoutStopUSec=1h\n"
                "TimeoutAbortUSec=1h\n"
                "RuntimeMaxUSec=infinity\n"
                "WatchdogUSec=1h\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
        if cmd[0] == "schtasks.exe":
            task = cmd[3]
            if task == "oc-tripwire-e":
                csv_out = (
                    '"TaskName","Status","Last Run Time","Last Result","Stop Task If Runs X Hours and X Mins"\n'
                    '"\\oc-tripwire-e","Running","12/15/2026 7:00:00 AM","267009","Disabled"\n'
                )
                return subprocess.CompletedProcess(cmd, 0, stdout=csv_out, stderr="")
            if task == "wsl-backup-watchdog":
                csv_out = (
                    '"TaskName","Status","Last Run Time","Last Result","Stop Task If Runs X Hours and X Mins"\n'
                    '"\\wsl-backup-watchdog","Ready","12/15/2026 8:00:00 PM","267014","1:00"\n'
                )
                return subprocess.CompletedProcess(cmd, 0, stdout=csv_out, stderr="")
        raise AssertionError(f"unexpected command {cmd!r}")

    jobs = oc_managers.read_jobs(runner=_runner)
    assert len(jobs["linux"]) == 12
    assert [u["unit"] for u in jobs["linux"]] == list(oc_managers.UNIT8_LINUX_UNITS)
    assert "oc-context-line" not in [u["unit"] for u in jobs["linux"]]
    assert [t["task"] for t in jobs["windows"]] == ["oc-tripwire-e", "wsl-backup-watchdog"]
    assert jobs["ok"] is False  # oc-tripwire failed

    expected_props = ",".join(oc_managers.SYSTEMD_JOB_PROPERTIES)
    linux_cmds = [c for c in seen_cmds if c[0] == "systemctl"]
    win_cmds = [c for c in seen_cmds if c[0] == "schtasks.exe"]
    assert len(linux_cmds) == 12
    assert all(c[:5] == ["systemctl", "show", "-p", expected_props, "--no-pager"] for c in linux_cmds)
    assert win_cmds == [
        ["schtasks.exe", "/Query", "/TN", "oc-tripwire-e", "/V", "/FO", "CSV"],
        ["schtasks.exe", "/Query", "/TN", "wsl-backup-watchdog", "/V", "/FO", "CSV"],
    ]

    by_unit = {u["unit"]: u for u in jobs["linux"]}
    assert by_unit["oc-boom"]["status"] == "ok"
    assert by_unit["oc-boom"]["properties"]["TimeoutStopUSec"] == "1h"
    assert by_unit["oc-boom"]["properties"]["TimeoutAbortUSec"] == "1h"
    assert by_unit["oc-boom"]["properties"]["WatchdogUSec"] == "1h"
    assert by_unit["oc-tripwire"]["status"] == "not_known"
    assert "not known (systemctl exit 1: unit unreachable)" in by_unit["oc-tripwire"]["error"]

    by_task = {t["task"]: t for t in jobs["windows"]}
    assert by_task["oc-tripwire-e"]["fields"]["Status"] == "Running"
    assert by_task["wsl-backup-watchdog"]["fields"]["Last Result"] == "267014"
    assert by_task["wsl-backup-watchdog"]["fields"]["Time Limit"] == "1:00"

    # Malformed CSV fails visibly as `not known` (never silent empty values).
    def _bad_csv_runner(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout="garbage,header\n1,2\n", stderr="")

    bad_task = oc_managers._read_windows_task("wsl-backup-watchdog", _bad_csv_runner)
    assert bad_task["status"] == "not_known"
    assert "not known (ValueError: malformed schtasks CSV" in bad_task["error"]


# ------------------------------------------------------------------ Additional coverage


def test_dan_waits_and_standing_stand_down(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _make_store()
    _seed_session(store, "cc-primary", engine="claude", role="manager", seat="role:primary", seat_number=421, holds_seat=1, pid=1, pid_start=10)
    # Desk stood down at #5 (matches latest #5 -> active).
    _seed_session(store, "oc-desk-5", engine="opencode", role="standing", seat="role:desk", seat_number=5, holds_seat=0, close_requested_at=_NOW - 10, close_requested_by="cc-primary")
    # Inbox had stand-down at #3, superseded by new holder #4 -> NOT active.
    _seed_session(store, "oc-inbox-3", engine="opencode", role="standing", seat="role:inbox", seat_number=3, holds_seat=0, close_requested_at=_NOW - 20, close_requested_by="cc-primary")
    _seed_session(store, "oc-inbox-4", engine="opencode", role="standing", seat="role:inbox", seat_number=4, holds_seat=1)
    _seed_program(store, "[ap:PRG001]")
    _seed_program(store, "[ap:PRG002]")
    with store.write("operations") as tx:
        tx.execute(
            "INSERT INTO standing_stand_downs (seat, seat_number, stood_down_at, stood_down_by) "
            "VALUES ('role:desk', 5, ?, 'cc-primary'), ('role:inbox', 3, ?, 'cc-primary')",
            (_NOW - 10, _NOW - 20),
        )
        tx.execute(
            "INSERT INTO program_waits (program, waited_on_at, waited_on_by) "
            "VALUES ('[ap:PRG001]', ?, 'cc-primary'), ('[ap:PRG002]', ?, 'cc-primary')",
            (_NOW - 100, _NOW - 50),
        )
    _patch_room_live_reads(monkeypatch, {1: "alive"})

    room = Room(store)
    seats = oc_managers.read_standing_seats(room, live=True)
    assert seats["desk"]["status"] == "no_holder"
    assert seats["desk"]["stood_down"] is True
    assert seats["desk"]["stand_down"]["seat_number"] == 5
    assert seats["inbox"]["status"] == "held"
    assert seats["inbox"]["stood_down"] is False

    waits = oc_managers.read_dan_waits(room)
    assert waits["ok"] is True
    assert [m["program"] for m in waits["items"]] == ["[ap:PRG001]", "[ap:PRG002]"]
    assert "[ap:PRG001]" in waits["line"]
    assert "[ap:PRG002]" in waits["line"]
    assert waits["line"].startswith("Dan waits on: ")

    # If seat_latest_number fails while a stand-down row exists, surface stand_down=not known (never coerce False).
    monkeypatch.setattr(room, "seat_latest_number", lambda _seat: {"ok": False, "error": {"code": "io_err", "message": "disk read failed"}})
    seats_err = oc_managers.read_standing_seats(room, live=False)
    assert seats_err["desk"]["stood_down"] is False
    assert "not known (" in (seats_err["desk"]["stand_down_error"] or "")


def test_read_dan_waits_multipage_has_more_and_missing_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    """WO-15 (managers hunk): read_dan_waits pages >200 program_waits rows via has_more/next_cursor and fails loudly on missing cursor."""
    store = _make_store()
    _seed_session(store, "cc-primary", engine="claude", role="manager", seat="role:primary", seat_number=421, holds_seat=1)
    with store.write("state") as tx:
        for idx in range(205):
            prog = f"[ap:P{idx:05d}]"
            tx.execute(
                "INSERT INTO programs(id, kind, title, started_at, started_by, excluded_families, lifecycle) "
                "VALUES (?, 'full', ?, ?, 'cc-primary', '[]', 'open')",
                (prog, f"Program {idx}", _NOW - 500 + idx),
            )
    with store.write("operations") as tx:
        for idx in range(205):
            prog = f"[ap:P{idx:05d}]"
            tx.execute(
                "INSERT INTO program_waits(program, waited_on_at, waited_on_by) VALUES (?, ?, 'cc-primary')",
                (prog, _NOW - 300 + idx),
            )
    room = Room(store)
    waits = oc_managers.read_dan_waits(room)
    assert waits["ok"] is True
    assert len(waits["items"]) == 205
    assert waits["items"][0]["program"] == "[ap:P00000]"
    assert waits["items"][-1]["program"] == "[ap:P00204]"

    monkeypatch.setattr(
        room,
        "program_waits",
        lambda **_kw: {"ok": True, "items": [{"program": "[ap:P00000]"}], "has_more": True, "next_cursor": None},
    )
    bad = oc_managers.read_dan_waits(room)
    assert bad["ok"] is False
    assert "has_more without next_cursor" in (bad["error"] or "")


def test_workflowy_stores_and_archive_reads(tmp_path: Path) -> None:
    empty_daily = tmp_path / "empty-daily"
    empty_daily.mkdir()
    arch_empty = oc_managers.read_archive_status(archive_dir=empty_daily, runner=_ok_archive_runner)
    assert arch_empty["ok"] is True
    assert arch_empty["receipt"]["status"] == "no_recorded_run"
    assert arch_empty["receipt"]["text"] == "no recorded run"

    # Newest daily-*.json chosen deterministically by filename.
    pop_daily = tmp_path / "pop-daily"
    _write_daily_receipt(pop_daily, "daily-20261214T190000Z.json", {"started": "2026-12-14T19:00:00Z", "apply": True, "cuts": [1], "sealed": [], "dev_clean": []})
    _write_daily_receipt(pop_daily, "daily-20261215T190000Z.json", {"started": "2026-12-15T19:00:00Z", "apply": True, "cuts": [1, 2], "sealed": [3], "dev_clean": [], "ledger_hold": {"code": "corrupt_line"}})
    arch_pop = oc_managers.read_archive_status(archive_dir=pop_daily, runner=_ok_archive_runner)
    assert arch_pop["ok"] is True
    assert arch_pop["receipt"]["data"]["file"] == "daily-20261215T190000Z.json"
    assert arch_pop["receipt"]["data"]["cuts"] == 2
    assert "ledger_hold=corrupt_line" in arch_pop["receipt"]["text"]

    # Corrupt newest JSON -> not known.
    bad_daily = tmp_path / "bad-daily"
    bad_daily.mkdir()
    (bad_daily / "daily-20261216T190000Z.json").write_text("{bad json", encoding="utf-8")
    arch_bad = oc_managers.read_archive_status(archive_dir=bad_daily, runner=_ok_archive_runner)
    assert arch_bad["ok"] is False
    assert "not known (JSONDecodeError:" in arch_bad["receipt"]["text"]

    # Workflowy & Stores non-mapping refusal.
    wf_bad = oc_managers.read_workflowy_status(wfsize_fn=lambda: None)
    assert wf_bad["ok"] is False
    assert "Workflowy: not known (ValueError:" in wf_bad["line"]
    st_bad = oc_managers.read_stores_status(census_fn=lambda: "not-a-dict")
    assert st_bad["ok"] is False
    assert "Stores: not known (ValueError:" in st_bad["line"]


def test_cli_json_and_caller_resolution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _make_store()
    _seed_session(store, "cc-primary", engine="claude", role="manager", seat="role:primary", seat_number=421, holds_seat=1, pid=50, pid_start=500)
    _patch_room_live_reads(monkeypatch, {50: "alive"})
    reg_path = _write_registry(tmp_path, entries={"max-a": ("dan-a@example.com", "default")})
    arch_dir = tmp_path / "daily"
    arch_dir.mkdir()

    # --session flag + --json output envelope.
    rc = oc_managers.main(
        ["--session", "cc-primary", "--json"],
        store=store,
        env={},
        admission_fn=_allow_admission,
        wfsize_fn=lambda: {"line": "Workflowy: ok"},
        census_fn=lambda: {"line": "Stores: ok", "lines": [], "items": []},
        archive_dir=arch_dir,
        archive_runner=_ok_archive_runner,
        registry_path=reg_path,
        auth_runner=_ok_auth_runner,
        jobs_runner=_ok_jobs_runner,
    )
    assert rc == oc_managers.EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == "managers-status/2"
    assert payload["primary_held"] is True
    assert payload["caller"]["source"] == "flag"
    assert payload["caller"]["id"] == "cc-primary"
    assert "manager-quick" not in json.dumps(payload)

    # Multiple I-3 env vars -> caller not known (several_identities), rest of view still succeeds.
    view_multi = oc_managers.collect_view(
        store=store,
        env={"CC_CONTEXT_EXECUTION_ID": "cc-primary", "OPENCODE_SESSION_ID": "ses-other"},
        admission_fn=_allow_admission,
        wfsize_fn=lambda: {"line": "Workflowy: ok"},
        census_fn=lambda: {"line": "Stores: ok", "lines": [], "items": []},
        archive_dir=arch_dir,
        archive_runner=_ok_archive_runner,
        registry_path=reg_path,
        auth_runner=_ok_auth_runner,
        jobs_runner=_ok_jobs_runner,
    )
    assert view_multi["caller"]["known"] is False
    assert "several_identities" in view_multi["caller"]["error"]
    assert view_multi["primary_held"] is True

    # Blank --session exits 2.
    with pytest.raises(SystemExit) as excinfo:
        oc_managers.main(["--session", "   "], store=store, env={})
    assert excinfo.value.code == oc_managers.EXIT_CLI
