"""Unit 3 account-switch restart tests (--account / --expected-active on restart.py + restart_record.py).

Real-boundary private-store tests strictly on tmp_path + private EngineStore + private host.sqlite3 +
private enrollment registry with injected auth/profile/host/pidfd/spawn collaborators: zero live contact,
zero fake sys.modules, zero sleeps or timeouts.
"""
from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import sys
import threading
from typing import Any

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import oc_claude_restart
from claude_headless import accounts, errors, restart, restart_record
from claude_headless.store import Store as HostStore
from engine.login import schema as login_schema
from engine.room import Room
from engine.store import Store as EngineStore


def _fake_spawn_writing_ready(
    *,
    child_pid: int = 55001,
    records: list[dict[str, Any]] | None = None,
):
    """Build an injected spawn_fn that drives the real OS ready pipe without launching a real host."""

    def _spawn(*, operation_id: str, ready_fd: int, root: Path, socket_path: Path) -> int:
        if records is not None:
            records.append(
                {
                    "operation_id": operation_id,
                    "ready_fd": ready_fd,
                    "root": str(root),
                    "socket_path": str(socket_path),
                }
            )
        dup_fd = os.dup(ready_fd)

        def _writer() -> None:
            try:
                payload = {
                    "host_pid": child_pid,
                    "process_witness": {"pid": child_pid, "pid_start": 9501, "boot_id": "boot-acct"},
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


def _setup_accounts_fixture(tmp_path: Path) -> dict[str, Any]:
    """Create private enrollment registry, private engine.sqlite3, and deterministic auth/profile readers."""
    work_dir = tmp_path / "claude-work"
    other_dir = tmp_path / "claude-other"
    work_dir.mkdir()
    other_dir.mkdir()

    personal_email = "personal@example.test"
    work_email = "work@example.test"
    other_email = "other@example.test"

    personal_scope = "acct-personal-uuid/org-personal-uuid"
    work_scope = "acct-work-uuid/org-work-uuid"
    other_scope = "acct-other-uuid/org-other-uuid"

    registry_file = tmp_path / "claude-accounts.json"
    registry_file.write_text(
        json.dumps(
            {
                "emails": {
                    "personal": personal_email,
                    "work": work_email,
                    "other": other_email,
                },
                "directories": [str(work_dir), str(other_dir)],
                "scopes": {
                    "personal": personal_scope,
                    "work": work_scope,
                    "other": other_scope,
                },
                "folders": {
                    "personal": accounts.DEFAULT_CONFIG_DIR_TOKEN,
                    "work": str(work_dir),
                    "other": str(other_dir),
                },
            }
        ),
        encoding="utf-8",
    )

    folder_map: dict[str | None, tuple[str, str]] = {
        None: (personal_email, personal_scope),
        str(work_dir): (work_email, work_scope),
        str(other_dir): (other_email, other_scope),
    }

    def auth_reader(directory: str | None) -> dict[str, Any]:
        email, _ = folder_map[directory]
        return {
            "loggedIn": True,
            "authMethod": "claude.ai",
            "apiProvider": "firstParty",
            "subscriptionType": "max",
            "email": email,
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
    login_schema.ensure(eng)
    personal_target = accounts.resolve_account(
        "personal",
        registry_file=registry_file,
        auth_reader=auth_reader,
        profile_reader=profile_reader,
    )
    accounts.commit_selection(
        personal_target,
        0,
        store=eng,
        registry_file=registry_file,
        auth_reader=auth_reader,
        profile_reader=profile_reader,
        now=1000.0,
    )

    return {
        "engine_store": eng,
        "registry_file": registry_file,
        "work_dir": work_dir,
        "other_dir": other_dir,
        "folder_map": folder_map,
        "auth_reader": auth_reader,
        "profile_reader": profile_reader,
    }


def _load_public_operation_fn():
    """Import transcription-pane/claude_accounts.py::_public_operation without duplicating its projection."""
    pane_dir = str(Path(__file__).resolve().parents[1] / "transcription-pane")
    if pane_dir not in sys.path:
        sys.path.insert(0, pane_dir)
    import claude_accounts as pane_accounts  # type: ignore[import-not-found]

    return pane_accounts._public_operation


@pytest.mark.parametrize("access", ["lapsed", "grant_expired"])
def test_rev4_c30_restart_receipt_carries_access_without_storing_it(tmp_path, monkeypatch, access):
    for key in ("CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)
    fx = _setup_accounts_fixture(tmp_path)
    eng = fx["engine_store"]
    root = tmp_path / "host"
    (fx["work_dir"] / ".credentials.json").write_text(json.dumps({
        "claudeAiOauth": {"accessToken": "idle-work", "expiresAt": 1},
    }))
    stopped, reads = [], []
    def read_auth(directory):
        return {**fx["auth_reader"](directory),
                "loginExpiresAt": "2030-01-01T00:00:00Z" if access == "lapsed" else "2020-01-01T00:00:00Z"}
    def read_profile(directory, **kwargs):
        reads.append(directory)
        return accounts.read_provider_profile(directory, fetch=lambda *a: (401, None), **kwargs)
    kwargs = dict(
        account_target="work", expected_active="personal", root=root, socket_path=tmp_path / "host.sock",
        operation_id="op-idle-work", engine_store=eng, registry_file=fx["registry_file"],
        auth_reader=read_auth, profile_reader=read_profile,
        prepare_dir_fn=lambda *a, **kw: {}, target_commit="1" * 40,
        health_fn=lambda: {"host_pid": 41001, "operation_id": "old-test-start", "process_witness": {"pid": 41001, "pid_start": 4101, "boot_id": "boot-acct"}},
        open_pidfd_fn=_open_fake_pidfd, signal_pidfd_fn=lambda *a: stopped.append(True),
        wait_pidfd_fn=lambda *a: None, read_process_fn=lambda *a: "gone",
        spawn_fn=_fake_spawn_writing_ready(child_pid=41002),
        capture_witness_fn=lambda pid: {"pid": pid, "pid_start": 4102, "boot_id": "boot-acct"},
        clock=lambda: 2000.0, notice_fn=lambda msg: None,
    )
    try:
        if access == "lapsed":
            answer = restart.account_switch_restart(**kwargs)
            assert answer["access"] == "lapsed" and answer["selection_answer"] == "committed"
            saved = restart_record.read_operations(root, "op-idle-work")
            assert saved["selection_answer"] == "committed" and "access" not in saved
            assert len(reads) == 2 and stopped == [True]
        else:
            with pytest.raises(restart.RestartRefused) as exc:
                restart.account_switch_restart(**kwargs)
            assert exc.value.code == "login_grant_expired" and stopped == []
    finally:
        eng.close()


def test_record_selection_answer_and_envelope(tmp_path: Path) -> None:
    """restart_record.record_selection_answer persists selection_answer + optional error and surfaces in envelope."""
    root = tmp_path / "host"
    restart_record.ensure_schema(root)
    with HostStore(root) as store:
        rec = restart_record.RestartRecord(store)
        rec.create(
            operation_id="op-rec-1",
            kind="account",
            target_commit="a" * 40,
            account_target="work",
            now=10.0,
        )
        updated = rec.record_selection_answer("op-rec-1", "committed", now=12.0)
        assert updated["selection_answer"] == "committed"
        assert updated["error"] is None
        assert updated["updated_at"] == 12.0

        updated2 = restart_record.record_selection_answer(
            store,
            "op-rec-1",
            "selection_moved",
            error="selection_moved: moved to other",
            now=13.0,
        )
        assert updated2["selection_answer"] == "selection_moved"
        assert updated2["error"] == "selection_moved: moved to other"

        with pytest.raises(ValueError, match="selection_answer"):
            rec.record_selection_answer("op-rec-1", "   ")
        with pytest.raises(ValueError, match="unknown restart operation"):
            rec.record_selection_answer("op-missing", "committed")

    receipt = restart_record.read_receipt(root, "op-rec-1", public=True)
    assert receipt is not None
    assert receipt["account_target"] == "work"
    assert receipt["selection_answer"] == "selection_moved"


def test_account_switch_committed_happy_path_and_pane_row_shape(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Happy path commits login_selection at old_stopped under exclusive transition_lock and matches App row shape."""
    for env_var in ("CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID"):
        monkeypatch.delenv(env_var, raising=False)

    fx = _setup_accounts_fixture(tmp_path)
    eng = fx["engine_store"]
    root = tmp_path / "host"
    sock = tmp_path / "host.sock"
    old_w = {"pid": 41001, "pid_start": 4101, "boot_id": "boot-acct"}

    events: list[str] = []
    prepared: list[tuple[str, bool]] = []
    spawns: list[dict[str, Any]] = []
    phases: list[str] = []
    transition_locked_at_old_stopped = False

    def _prepare_dir(directory: str | Path, *, mirror_preferences: bool = True) -> dict[str, Any]:
        prepared.append((str(directory), mirror_preferences))
        events.append("prepare_dir")
        return {"shared": [], "private": []}

    def _health() -> dict[str, Any]:
        events.append("health")
        return {"host_pid": 41001, "process_witness": old_w, "operation_id": "old-test-start"}

    def _on_phase(phase: str) -> None:
        nonlocal transition_locked_at_old_stopped
        phases.append(phase)
        if phase == "old_stopped":
            # Exclusive account-transition.lock must be held across old_stopped -> commit_selection -> starting_new.
            with pytest.raises(RuntimeError) as lock_exc:
                with accounts.transition_lock(root=root, shared=True):
                    pass
            assert errors.error_code(lock_exc.value) == errors.TRANSITION_IN_PROGRESS
            transition_locked_at_old_stopped = True

    try:
        report = restart.account_switch_restart(
            account_target="work",
            expected_active="personal",
            root=root,
            socket_path=sock,
            operation_id="op-acct-commit",
            engine_store=eng,
            registry_file=fx["registry_file"],
            auth_reader=fx["auth_reader"],
            profile_reader=fx["profile_reader"],
            prepare_dir_fn=_prepare_dir,
            target_commit="1" * 40,
            health_fn=_health,
            open_pidfd_fn=_open_fake_pidfd,
            signal_pidfd_fn=lambda fd, sig: events.append(f"sig:{sig}"),
            wait_pidfd_fn=lambda fd: events.append("wait_pidfd"),
            read_process_fn=lambda pid, start, boot: "gone",
            spawn_fn=_fake_spawn_writing_ready(child_pid=41002, records=spawns),
            capture_witness_fn=lambda pid: {"pid": pid, "pid_start": 4102, "boot_id": "boot-acct"},
            clock=lambda: 2000.0,
            notice_fn=lambda msg: None,
            phase_hook=_on_phase,
        )

        assert transition_locked_at_old_stopped is True
        assert phases == ["planned", "stopping_old", "old_stopped", "starting_new", "completed"]
        assert prepared == [(str(fx["work_dir"]), False)]
        assert events[0] == "prepare_dir"
        assert events[1] == "health"
        assert len(spawns) == 1

        # Envelope and restart_operations row carry kind='account', account_target, selection_answer='committed'.
        assert report["kind"] == "account"
        assert report["account_target"] == "work"
        assert report["selection_answer"] == "committed"
        assert report["phase"] == "completed"
        assert report["error"] is None
        assert report["new_host"]["pid"] == 41002
        assert "Account-switch restart completed: account work (committed)" in restart_record.warm_outcome_text(report)

        # login_selection advanced v1 personal -> v2 work with exact §3.8 columns (no actor column).
        sel = Room(eng).login_selection()
        assert sel["ok"] is True
        assert sel["data"]["label"] == "work"
        assert sel["data"]["version"] == 2
        assert set(sel["data"]) == {
            "engine",
            "label",
            "config_dir",
            "identity",
            "scope",
            "version",
            "selected_at",
        }

        # Committed restart_operations row matches transcription-pane/claude_accounts.py::_public_operation verbatim.
        row = restart_record.read_operations(root, "op-acct-commit")
        assert isinstance(row, dict)
        assert row["kind"] == "account"
        assert row["account_target"] == "work"
        assert row["selection_answer"] == "committed"
        assert row["phase"] == "completed"
        public_op = _load_public_operation_fn()(row)
        assert public_op == {
            "id": "op-acct-commit",
            "phase": "completed",
            "kind": "account",
            "account": "work",
            "oldHostDrained": 0,
            "createdAt": 2000.0,
            "updatedAt": 2000.0,
            "error": None,
        }

        # --operations --json exposes both account_target and selection_answer.
        assert oc_claude_restart.main(["--state-root", str(root), "--operations", "--json"]) == 0
        listed = json.loads(capsys.readouterr().out)
        assert listed["operations"][0]["account_target"] == "work"
        assert listed["operations"][0]["selection_answer"] == "committed"

        # Both locks released after completion.
        with restart_record.restart_lock(root):
            with accounts.transition_lock(root=root, shared=False):
                pass
    finally:
        eng.close()


def test_account_switch_unchanged_preserves_version_and_uses_i3_caller(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Selecting the already-active default login records selection_answer='unchanged', leaves version at 1, and restarts cleanly."""
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", "cc-operator-1")
    monkeypatch.delenv("AGY_CONTEXT_EXECUTION_ID", raising=False)
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)

    fx = _setup_accounts_fixture(tmp_path)
    eng = fx["engine_store"]
    root = tmp_path / "host"
    old_w = {"pid": 42001, "pid_start": 4201, "boot_id": "boot-u"}
    prepare_calls: list[Any] = []

    try:
        before = Room(eng).login_selection()["data"]
        assert before["label"] == "personal" and before["version"] == 1

        report = restart.account_switch_restart(
            account_target="personal",
            expected_active="personal",
            root=root,
            socket_path=tmp_path / "host.sock",
            operation_id="op-acct-unchanged",
            engine_store=eng,
            registry_file=fx["registry_file"],
            auth_reader=fx["auth_reader"],
            profile_reader=fx["profile_reader"],
            prepare_dir_fn=lambda *a, **kw: prepare_calls.append((a, kw)),
            target_commit="2" * 40,
            health_fn=lambda: {"host_pid": 42001, "process_witness": old_w, "operation_id": "old-test-start"},
            open_pidfd_fn=_open_fake_pidfd,
            signal_pidfd_fn=lambda fd, sig: None,
            wait_pidfd_fn=lambda fd: None,
            read_process_fn=lambda pid, start, boot: "gone",
            spawn_fn=_fake_spawn_writing_ready(child_pid=42002),
            capture_witness_fn=lambda pid: {"pid": pid, "pid_start": 4202, "boot_id": "boot-u"},
            clock=lambda: 2100.0,
            notice_fn=lambda msg: None,
        )

        assert prepare_calls == []  # default config dir never calls prepare_shared_directory
        assert report["kind"] == "account"
        assert report["account_target"] == "personal"
        assert report["selection_answer"] == "unchanged"
        assert report["phase"] == "completed"
        assert report["new_host"]["pid"] == 42002

        after = Room(eng).login_selection()["data"]
        assert after["label"] == "personal"
        assert after["version"] == 1
        assert after["selected_at"] == before["selected_at"]

        # Verify a subsequent real commit advances version with exact §3.8 columns (no actor column).
        report2 = restart.account_switch_restart(
            account_target="work",
            expected_active="personal",
            root=root,
            socket_path=tmp_path / "host.sock",
            operation_id="op-acct-i3",
            engine_store=eng,
            registry_file=fx["registry_file"],
            auth_reader=fx["auth_reader"],
            profile_reader=fx["profile_reader"],
            prepare_dir_fn=lambda directory, mirror_preferences=False: None,
            target_commit="2" * 40,
            health_fn=lambda: {"host_pid": 42002, "process_witness": {"pid": 42002, "pid_start": 4202, "boot_id": "boot-u"}, "operation_id": "old-test-start"},
            open_pidfd_fn=_open_fake_pidfd,
            signal_pidfd_fn=lambda fd, sig: None,
            wait_pidfd_fn=lambda fd: None,
            read_process_fn=lambda pid, start, boot: "gone",
            spawn_fn=_fake_spawn_writing_ready(child_pid=42003),
            capture_witness_fn=lambda pid: {"pid": pid, "pid_start": 4203, "boot_id": "boot-u"},
            clock=lambda: 2200.0,
            notice_fn=lambda msg: None,
        )
        assert report2["selection_answer"] == "committed"
        sel2 = Room(eng).login_selection()["data"]
        assert sel2["label"] == "work"
        assert sel2["version"] == 2
        assert set(sel2) == {
            "engine",
            "label",
            "config_dir",
            "identity",
            "scope",
            "version",
            "selected_at",
        }
    finally:
        eng.close()


def test_pre_stop_expected_active_mismatch_refuses_before_health_or_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Pre-stop --expected-active mismatch refuses selection_moved with zero row, health uncalled, and host untouched."""
    fx = _setup_accounts_fixture(tmp_path)
    eng = fx["engine_store"]
    root = tmp_path / "host"
    health_calls: list[int] = []
    pidfd_calls: list[int] = []
    spawn_calls: list[int] = []

    try:
        with pytest.raises(restart.RestartRefused) as exc_info:
            restart.account_switch_restart(
                account_target="work",
                expected_active="stale",
                root=root,
                socket_path=tmp_path / "host.sock",
                operation_id="op-pre-mismatch",
                engine_store=eng,
                registry_file=fx["registry_file"],
                auth_reader=fx["auth_reader"],
                profile_reader=fx["profile_reader"],
                target_commit="3" * 40,
                health_fn=lambda: health_calls.append(1) or {},
                open_pidfd_fn=lambda *a: pidfd_calls.append(1) or ("gone", None),
                spawn_fn=lambda **kw: spawn_calls.append(1) or 1,
            )

        assert exc_info.value.code == "selection_moved"
        assert exc_info.value.report is None
        assert health_calls == []
        assert pidfd_calls == []
        assert spawn_calls == []
        assert restart_record.read_operations(root, "op-pre-mismatch") is None
        assert Room(eng).login_selection()["data"]["label"] == "personal"

        # Same path through CLI exits REFUSED_EXIT with zero row written.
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
                target_commit="3" * 40,
                health_fn=lambda: health_calls.append(1) or {},
                **kw,
            ),
        )
        rc = oc_claude_restart.main(
            [
                "--state-root",
                str(root),
                "--socket-path",
                str(tmp_path / "host.sock"),
                "--account",
                "work",
                "--operation-id",
                "op-pre-mismatch-cli",
                "--expected-active",
                "stale",
            ]
        )
        assert rc == restart.REFUSED_EXIT
        assert "selection_moved" in capsys.readouterr().err
        assert health_calls == []
        assert restart_record.read_operations(root, "op-pre-mismatch-cli") is None
    finally:
        eng.close()


def test_pre_stop_unenrolled_and_unverified_account_and_transition_lock_refusals(
    tmp_path: Path,
) -> None:
    """Pre-stop unenrolled/unverified accounts and held transition_lock refuse before health or row creation."""
    fx = _setup_accounts_fixture(tmp_path)
    eng = fx["engine_store"]
    root = tmp_path / "host"
    health_calls: list[int] = []
    pidfd_calls: list[int] = []

    try:
        # 1. Valid-syntax unenrolled label -> not_enrolled before health / create_operation.
        with pytest.raises(restart.RestartRefused) as exc_not_enrolled:
            restart.account_switch_restart(
                account_target="unknown-acct",
                root=root,
                socket_path=tmp_path / "host.sock",
                operation_id="op-unenrolled",
                engine_store=eng,
                registry_file=fx["registry_file"],
                auth_reader=fx["auth_reader"],
                profile_reader=fx["profile_reader"],
                target_commit="4" * 40,
                health_fn=lambda: health_calls.append(1) or {},
                open_pidfd_fn=lambda *a: pidfd_calls.append(1) or ("gone", None),
            )
        assert exc_not_enrolled.value.code == "not_enrolled"
        assert exc_not_enrolled.value.report is None
        assert health_calls == []
        assert pidfd_calls == []
        assert restart_record.read_operations(root, "op-unenrolled") is None

        # 2. Invalid syntax label (underscore) -> ValueError before locks or host contact.
        with pytest.raises(ValueError, match="invalid_argument"):
            restart.account_switch_restart(
                account_target="unknown_acct",
                root=root,
                socket_path=tmp_path / "host.sock",
                operation_id="op-bad-label",
                engine_store=eng,
            )

        # 3. Profile failure during pre-stop resolve_account -> refuses before health / create_operation.
        with pytest.raises(restart.RestartRefused) as exc_profile:
            restart.account_switch_restart(
                account_target="work",
                root=root,
                socket_path=tmp_path / "host.sock",
                operation_id="op-profile-fail",
                engine_store=eng,
                registry_file=fx["registry_file"],
                auth_reader=fx["auth_reader"],
                profile_reader=lambda directory, *, login_expires_at: {"ok": False, "error": "profile HTTP 500"},
                target_commit="4" * 40,
                health_fn=lambda: health_calls.append(1) or {},
            )
        assert exc_profile.value.code == "account_unverified"
        assert health_calls == []
        assert restart_record.read_operations(root, "op-profile-fail") is None

        # 4. Held shared account-transition.lock -> refuses transition_in_progress before health / create_operation.
        with accounts.transition_lock(root=root, shared=True):
            with pytest.raises(restart.RestartRefused) as exc_lock:
                restart.account_switch_restart(
                    account_target="work",
                    root=root,
                    socket_path=tmp_path / "host.sock",
                    operation_id="op-transition-busy",
                    engine_store=eng,
                    registry_file=fx["registry_file"],
                    auth_reader=fx["auth_reader"],
                    profile_reader=fx["profile_reader"],
                    target_commit="4" * 40,
                    health_fn=lambda: health_calls.append(1) or {},
                )
        assert exc_lock.value.code == errors.TRANSITION_IN_PROGRESS
        assert health_calls == []
        assert restart_record.read_operations(root, "op-transition-busy") is None

        # 5. No running host (ENOENT) -> refuses no_running_host before create_operation and before commit_selection.
        with pytest.raises(restart.RestartRefused) as exc_no_host:
            restart.account_switch_restart(
                account_target="work",
                expected_active="personal",
                root=root,
                socket_path=tmp_path / "missing.sock",
                operation_id="op-no-host-acct",
                engine_store=eng,
                registry_file=fx["registry_file"],
                auth_reader=fx["auth_reader"],
                profile_reader=fx["profile_reader"],
                prepare_dir_fn=lambda directory, mirror_preferences=False: None,
                target_commit="4" * 40,
                health_fn=lambda: (_ for _ in ()).throw(FileNotFoundError(errno.ENOENT, "no socket")),
            )
        assert exc_no_host.value.code == "no_running_host"
        assert restart_record.read_operations(root, "op-no-host-acct") is None
        assert Room(eng).login_selection()["data"]["label"] == "personal"
    finally:
        eng.close()


def test_post_stop_selection_moved_race_keeps_newer_choice_and_starts_replacement_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Design §3.8 / §6:160: post-stop selection_moved records refusal, keeps newer v2, and STILL starts replacement host."""
    fx = _setup_accounts_fixture(tmp_path)
    eng = fx["engine_store"]
    root = tmp_path / "host"
    sock = tmp_path / "host.sock"
    old_w = {"pid": 45001, "pid_start": 4501, "boot_id": "boot-race"}
    phases: list[str] = []
    spawns: list[dict[str, Any]] = []

    other_target = accounts.resolve_account(
        "other",
        registry_file=fx["registry_file"],
        auth_reader=fx["auth_reader"],
        profile_reader=fx["profile_reader"],
    )

    def _on_phase(phase: str) -> None:
        phases.append(phase)
        if phase == "old_stopped":
            # Concurrent writer commits v2 'other' after pre-stop read saw v1 'personal'.
            res = accounts.commit_selection(
                other_target,
                1,
                store=eng,
                registry_file=fx["registry_file"],
                auth_reader=fx["auth_reader"],
                profile_reader=fx["profile_reader"],
                now=2500.0,
            )
            assert res["outcome"] == "committed" and res["version"] == 2

    try:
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
                target_commit="5" * 40,
                health_fn=lambda: {"host_pid": 45001, "process_witness": old_w, "operation_id": "old-test-start"},
                open_pidfd_fn=_open_fake_pidfd,
                signal_pidfd_fn=lambda fd, sig: None,
                wait_pidfd_fn=lambda fd: None,
                read_process_fn=lambda pid, start, boot: "gone",
                spawn_fn=_fake_spawn_writing_ready(child_pid=45002, records=spawns),
                capture_witness_fn=lambda pid: {"pid": pid, "pid_start": 4502, "boot_id": "boot-race"},
                clock=lambda: 2600.0,
                notice_fn=lambda msg: None,
                phase_hook=_on_phase,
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
                "--operation-id",
                "op-race-moved",
                "--expected-active",
                "personal",
            ]
        )

        assert rc == restart.REFUSED_EXIT
        captured = capsys.readouterr()
        assert "REFUSED (selection_moved)" in captured.err
        envelope_out = json.loads(captured.out)
        assert envelope_out["kind"] == "account"
        assert envelope_out["account_target"] == "work"
        assert envelope_out["selection_answer"] == "selection_moved"
        assert envelope_out["phase"] == "aborted"
        assert envelope_out["new_host"]["pid"] == 45002
        assert envelope_out["ready"]["host_pid"] == 45002
        assert "selection_moved" in str(envelope_out["error"])

        # Phase sequence proves replacement host started & readied before aborting on the selection refusal.
        assert phases == ["planned", "stopping_old", "old_stopped", "starting_new", "aborted"]
        assert len(spawns) == 1

        # Newer selection v2 'other' MUST NOT be overwritten.
        sel = Room(eng).login_selection()["data"]
        assert sel["label"] == "other"
        assert sel["version"] == 2
        assert set(sel) == {
            "engine",
            "label",
            "config_dir",
            "identity",
            "scope",
            "version",
            "selected_at",
        }

        # Persisted restart_operations row records both selection_answer and new_host_pid, compatible with App reader.
        row = restart_record.read_operations(root, "op-race-moved")
        assert isinstance(row, dict)
        assert row["selection_answer"] == "selection_moved"
        assert row["phase"] == "aborted"
        assert row["new_host_pid"] == 45002
        assert "selection_moved" in str(row["error"])
        public_op = _load_public_operation_fn()(row)
        assert public_op["phase"] == "aborted"
        assert public_op["account"] == "work"
        assert "selection_moved" in str(public_op["error"])
    finally:
        eng.close()


def test_post_stop_folder_target_mismatch_still_starts_replacement_host(tmp_path: Path) -> None:
    """A post-stop fixed-target preflight refusal (folder_target_mismatch) still starts the replacement host."""
    fx = _setup_accounts_fixture(tmp_path)
    eng = fx["engine_store"]
    root = tmp_path / "host"
    old_w = {"pid": 46001, "pid_start": 4601, "boot_id": "boot-ftm"}
    spawns: list[dict[str, Any]] = []
    switched_email = {"changed": False}

    def _dynamic_auth(directory: str | None) -> dict[str, Any]:
        if switched_email["changed"] and directory == str(fx["work_dir"]):
            return {
                "loggedIn": True,
                "authMethod": "claude.ai",
                "apiProvider": "firstParty",
                "subscriptionType": "max",
                "email": "someone-else@example.test",
            }
        return fx["auth_reader"](directory)

    def _on_phase(phase: str) -> None:
        if phase == "old_stopped":
            switched_email["changed"] = True

    try:
        with pytest.raises(restart.RestartRefused) as exc_info:
            restart.account_switch_restart(
                account_target="work",
                expected_active="personal",
                root=root,
                socket_path=tmp_path / "host.sock",
                operation_id="op-post-ftm",
                engine_store=eng,
                registry_file=fx["registry_file"],
                auth_reader=_dynamic_auth,
                profile_reader=fx["profile_reader"],
                prepare_dir_fn=lambda directory, mirror_preferences=False: None,
                target_commit="6" * 40,
                health_fn=lambda: {"host_pid": 46001, "process_witness": old_w, "operation_id": "old-test-start"},
                open_pidfd_fn=_open_fake_pidfd,
                signal_pidfd_fn=lambda fd, sig: None,
                wait_pidfd_fn=lambda fd: None,
                read_process_fn=lambda pid, start, boot: "gone",
                spawn_fn=_fake_spawn_writing_ready(child_pid=46002, records=spawns),
                capture_witness_fn=lambda pid: {"pid": pid, "pid_start": 4602, "boot_id": "boot-ftm"},
                clock=lambda: 2700.0,
                notice_fn=lambda msg: None,
                phase_hook=_on_phase,
            )

        assert exc_info.value.code == "folder_target_mismatch"
        assert len(spawns) == 1
        row = restart_record.read_operations(root, "op-post-ftm")
        assert isinstance(row, dict)
        assert row["selection_answer"] == "folder_target_mismatch"
        assert row["phase"] == "aborted"
        assert row["new_host_pid"] == 46002
        # Selection stays at v1 personal untouched.
        assert Room(eng).login_selection()["data"]["label"] == "personal"
        assert Room(eng).login_selection()["data"]["version"] == 1
    finally:
        eng.close()


def test_cli_account_option_validation_and_delegation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI rejects invalid --account/--expected-active combinations and delegates valid invocations cleanly."""
    for bad_argv in (
        ["--expected-active", "personal"],
        ["--expected-active", ""],
        ["--account", "work", "--compact-store"],
        ["--account", "work", "--host-already-stopped"],
        ["--account", "work", "--status", "op-1"],
        ["--account", "work", "--operations"],
        ["--close-covered", "--account", "work"],
        ["--close-covered", "--expected-active", "personal"],
        ["--account", "unknown_acct"],
        ["--account", "WORK"],
        ["--account", ""],
        ["--account", "   "],
        ["--account", "work", "--expected-active", "bad_label"],
    ):
        with pytest.raises(SystemExit) as exc_info:
            oc_claude_restart.main(bad_argv)
        assert exc_info.value.code == 2, f"expected exit 2 for {bad_argv!r}"

    seen: list[tuple[str, dict[str, Any]]] = []

    def _fake_run_restart(kind: str, **kwargs: Any) -> dict[str, Any]:
        seen.append((kind, kwargs))
        return {
            "schema": "claude-restart/1",
            "operation_id": kwargs["operation_id"],
            "kind": kind,
            "target_commit": "7" * 40,
            "warm_after_compact": False,
            "account_target": kwargs["account_target"],
            "selection_answer": "committed",
            "old_host": {"pid": 1, "pid_start": 1, "boot_id": "b"},
            "old_host_drained": True,
            "drained_streams": [],
            "new_host": {"pid": 2, "pid_start": 2, "boot_id": "b"},
            "phase": "completed",
            "error": None,
            "created_at": 1.0,
            "updated_at": 2.0,
            "commands": {"status": "bash scripts/claude_restart.sh --status op-del-1"},
        }

    monkeypatch.setattr(restart, "run_restart", _fake_run_restart)
    rc = oc_claude_restart.main(
        [
            "--state-root",
            str(tmp_path / "host"),
            "--socket-path",
            str(tmp_path / "host.sock"),
            "--account",
            "work",
            "--operation-id",
            "op-del-1",
            "--expected-active",
            "personal",
        ]
    )
    assert rc == 0
    assert len(seen) == 1
    kind, kw = seen[0]
    assert kind == "account"
    assert kw["account_target"] == "work"
    assert kw["expected_active"] == "personal"
    assert kw["operation_id"] == "op-del-1"
    out = json.loads(capsys.readouterr().out)
    assert out["kind"] == "account"
    assert out["selection_answer"] == "committed"
