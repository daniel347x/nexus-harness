"""Claude host restart, plain-start, account-switch, and offline compaction driver on restart_record (Unit 3 U3-P15).

Simple first-class lifecycle under ``<state_root>/restart.lock``:
- ``start``: ``planned`` -> ``starting_new`` -> ``completed`` | ``failed_uncertain``.
- ``warm``: live ``health`` witness once -> ``planned`` -> ``stopping_old`` (verified pidfd SIGTERM + kernel exit
  event + I-9 ``gone``) -> ``old_stopped`` -> ``starting_new`` (start the operation's systemd instance, wait
  for notify without deadline, then record its MainPID witness) -> ``completed`` | ``failed_uncertain``.
- ``account``: exclusive ``account-transition.lock`` inside ``restart.lock`` -> pre-stop ``Room.login_selection``
  CAS (optional ``--expected-active``) + fixed target verification via ``accounts.resolve_account`` + live
  ``health`` witness -> ``planned`` -> ``stopping_old`` -> ``old_stopped`` -> single ``accounts.commit_selection``
  recorded once as ``selection_answer`` -> unconditional ``starting_new`` (never leaving the shared host down on
  ``selection_moved``) -> ``completed`` | ``aborted`` | ``failed_uncertain``.
- ``compact``: live ``health`` witness once (or ``--host-already-stopped`` on ENOENT/ECONNREFUSED) ->
  [``stopping_old`` ->] ``old_stopped`` -> ``compacting`` (under non-blocking ``host.lock``:
  ``wal_checkpoint(TRUNCATE)``, ``VACUUM``, ``integrity_check`` == ``ok``, ``wal_checkpoint(TRUNCATE)``) ->
  ``completed``, or ``starting_new`` -> ``completed`` when ``--warm`` (``warm_after_compact = 1``).

A crashed operation is simply rerun as a new operation; earlier non-terminal rows never block or alter a new run.
Zero sleep loops, polling, deadlines, receipt files, or native-session scans.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
import errno
import fcntl
import json
import os
from pathlib import Path
import select
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from typing import Any
import uuid

_SCRIPTS = str(Path(__file__).resolve().parents[1])
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from engine.login import schema as _login_schema
from engine.room import Room as _Room
from engine.state import StateRefused as _StateRefused, process as _process_state
from engine.store import Store as _EngineStore
from . import accounts as _accounts, errors as _errors, restart_record
from .close_task import open_verified_pidfd as _open_verified_pidfd
from .host_start import _identity_from_file
from .store import Store, private_dir

_capture_witness = _process_state.capture_witness
_read_process = _process_state.read_process

REFUSED_EXIT = 3
ERROR_EXIT = 1
OPERATIONS_LIMIT = 10
_FALLBACK_POWERSHELL = "/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe"


def _resolve_powershell() -> str:
    found = shutil.which("powershell.exe")
    if found:
        return found
    if Path(_FALLBACK_POWERSHELL).is_file():
        return _FALLBACK_POWERSHELL
    return "powershell.exe"


def _popup_powershell_argv(title: str, text: str) -> list[str]:
    """Build non-blocking powershell.exe argv for a Win32 system-modal topmost MessageBox (161-a)."""
    t = str(text).replace("\x00", "").replace("'", "''")[:1500]
    ttl = str(title).replace("\x00", "").replace("'", "''")[:200]
    ps = f"[void](New-Object -ComObject WScript.Shell).Popup('{t}', 0, '{ttl}', 0x1000 + 0x40)"
    return [_resolve_powershell(), "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps]


# @beacon[
#   id=opc@claude_show_restart_popup,
#   slice_labels=opc-basic,opc-claude-restart,
#   kind=ast,
#   comment=Fire-and-forget topmost Windows pop-up via powershell.exe WScript.Shell.Popup (system-modal 0x1000+0x40, never blocking) on terminal Claude host restart outcomes; strictly no-op under OC_TEST_ISOLATION=1 or pytest and swallows missing-binary OSError.,
# ]
def show_restart_popup(
    title: str,
    text: str,
    *,
    env: Mapping[str, Any] | None = None,
    popen: Callable[..., Any] | None = None,
) -> bool:
    """Show one non-blocking topmost Windows pop-up from WSL; strict no-op under test isolation."""
    eff_env = os.environ if env is None else env
    if eff_env.get("OC_TEST_ISOLATION") == "1" or "PYTEST_CURRENT_TEST" in eff_env:
        return False
    spawn = subprocess.Popen if popen is None else popen
    try:
        spawn(
            _popup_powershell_argv(title, text),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except OSError:
        return False


def _notify_terminal_outcome(
    title: str,
    text: str,
    *,
    notifier: Callable[[str, str], Any] | None = None,
    env: Mapping[str, Any] | None = None,
) -> None:
    if notifier is not None:
        notifier(title, text)
    else:
        show_restart_popup(title, text, env=env)


# The new host provably never came up (it could not be spawned, or exited before its ready line) after
# the old one was stopped: the only RestartError codes after which no host is running.
_NEW_HOST_DIED_CODES: frozenset[str] = frozenset({"spawn_failed", "ready_pipe_eof"})


class RestartRefused(RuntimeError):
    """Pre-effect or admission refusal carrying a semantic code and optional report."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "restart_refused",
        report: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.report = report


class RestartError(RuntimeError):
    """Post-admission lifecycle error carrying a semantic code and optional report."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "restart_error",
        report: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.report = report


def _resolve_target_commit(
    target_commit: str | None = None,
    *,
    origin: str | os.PathLike[str] = __file__,
) -> str:
    """Resolve the running build's commit from published_source identity or git HEAD."""
    if isinstance(target_commit, str) and target_commit.strip():
        return target_commit.strip()
    ident = _identity_from_file(origin)
    if isinstance(ident, Mapping):
        commit = ident.get("commit")
        if isinstance(commit, str) and commit.strip():
            return commit.strip()
    repo_root = Path(origin).resolve().parents[2]
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise RestartError(f"target_commit_unknown: {exc}", code="target_commit_unknown") from exc
    sha = (completed.stdout or "").strip()
    if completed.returncode != 0 or not sha:
        detail = (completed.stderr or "").strip() or f"git rev-parse exited {completed.returncode}"
        raise RestartError(f"target_commit_unknown: {detail}", code="target_commit_unknown")
    return sha


def _default_health(socket_path: Path) -> dict[str, Any]:
    from .client import Client

    return Client(socket_path).call("health")


def _error_errno(exc: BaseException) -> int | None:
    direct = getattr(exc, "errno", None)
    if isinstance(direct, int):
        return direct
    cause = getattr(exc, "cause", None)
    if cause is not None:
        inner = getattr(cause, "errno", None)
        if isinstance(inner, int):
            return inner
    return None


def _is_no_running_host_error(exc: BaseException) -> bool:
    return _error_errno(exc) in (errno.ENOENT, errno.ECONNREFUSED)


def _extract_old_witness(health: Any) -> dict[str, Any]:
    if not isinstance(health, Mapping):
        raise RestartRefused("health_unreachable: invalid health reply", code="health_unreachable")
    host_pid = health.get("host_pid")
    witness = health.get("process_witness")
    if not isinstance(witness, Mapping):
        raise RestartRefused("health_unreachable: health reply missing process_witness", code="health_unreachable")
    pid = witness.get("pid")
    pid_start = witness.get("pid_start")
    boot_id = witness.get("boot_id")
    if (
        isinstance(host_pid, bool)
        or not isinstance(host_pid, int)
        or isinstance(pid, bool)
        or not isinstance(pid, int)
        or pid <= 0
        or host_pid != pid
        or isinstance(pid_start, bool)
        or not isinstance(pid_start, int)
        or not isinstance(boot_id, str)
        or not boot_id.strip()
    ):
        raise RestartRefused(
            f"health_unreachable: incomplete host witness in health reply ({witness!r})",
            code="health_unreachable",
        )
    return {"pid": pid, "pid_start": pid_start, "boot_id": boot_id.strip()}


def _acquire_host_lock_nb(root: Path) -> int:
    """Take non-blocking exclusive ``flock`` on ``<root>/host.lock``; refuse ``host_lock_held`` if busy."""
    lock_path = root / "host.lock"
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise RestartRefused(
            "host_lock_held: host.lock is held; refusing offline compaction while a host is running",
            code="host_lock_held",
        ) from None
    except BaseException:
        os.close(fd)
        raise
    return fd


def _default_wait_pidfd(pidfd: int) -> None:
    """Block on the kernel's exit event for ``pidfd`` with no deadline or sleep loop."""
    while True:
        try:
            select.select([pidfd], [], [])
            return
        except InterruptedError:
            continue


def _default_signal_pidfd(pidfd: int, sig: int) -> None:
    signal.pidfd_send_signal(pidfd, sig)


def _install_host_template() -> None:
    """Render and install through the engine's command owner before stopping the old host."""
    import oc_engine

    name = "oc-claude-host@.service"
    text = oc_engine.unit_text(name)
    for command in oc_engine.install_commands(unit_names=(name,)):
        try:
            done = subprocess.run(
                command,
                input=text if command[2] == "tee" else None,
                capture_output=True,
                text=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RestartError(f"host_unit_install_failed: {exc}", code="host_unit_install_failed") from exc
        if done.returncode != 0:
            detail = (done.stderr or done.stdout or "").strip()
            raise RestartError(
                f"host_unit_install_failed: {' '.join(command)}: {detail}",
                code="host_unit_install_failed",
            )


# @beacon[
#   id=opc@default_spawn_host,
#   slice_labels=opc-claude-restart,opc-host-core,
#   kind=ast,
#   comment=Production start only: sudo -n systemctl start oc-claude-host@<held operation_id>.service waits for Type=notify, then one unit-state read supplies MainPID, ControlGroup and the start result; that MainPID's kernel cgroup must match systemd's ControlGroup. The template passes --operation-id %i. No host Popen, ready pipe, phase lookup or tools-slice escape; no timeout or second recovery.,
# ]
def _default_spawn_host(
    *,
    operation_id: str,
    root: Path,
    socket_path: Path,
) -> int:
    """Start the held instance; return its notified MainPID after matching its kernel cgroup to ControlGroup."""
    import oc_engine
    from memory_cap_exec import cgroup

    del root, socket_path  # The production template uses the host's existing defaults.
    unit = f"oc-claude-host@{operation_id}.service"
    returncode = None
    detail = None
    try:
        done = subprocess.run(
            ["sudo", "-n", "systemctl", "start", unit], capture_output=True, text=True,
        )
        returncode = done.returncode
        detail = (done.stderr or done.stdout or "").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        detail = f"{type(exc).__name__}: {exc}"

    after = oc_engine.unit_state(
        unit, properties=("ActiveState", "SubState", "Result", "MainPID", "InvocationID", "ControlGroup"),
    )
    active = after.get("active_state")
    result = after.get("result")
    pid = after.get("main_pid")
    if returncode == 0 and after.get("ok") and active == "active" and pid:
        try:
            actual_cgroup = cgroup(pid)
        except OSError as exc:
            raise RestartError(f"host_container_not_known: {exc}", code="host_container_not_known") from exc
        if actual_cgroup != after.get("control_group"):
            raise RestartError(
                f"host_container_mismatch: {actual_cgroup!r} is not the started instance",
                code="host_container_mismatch",
            )
        return int(pid)

    code = "host_start_not_known"
    if (
        returncode is not None
        and after.get("ok")
        and active in ("failed", "inactive")
        and not pid
        and result
        and result != "success"
    ):
        code = (
            "ready_pipe_eof"
            if after.get("invocation_id") and result in ("exit-code", "signal", "core-dump", "protocol")
            else "spawn_failed"
        )
    raise RestartError(
        f"{code}: systemd start returncode={returncode!r}, unit={after!r}, detail={detail!r}",
        code=code,
    )


def _compact_host_store(
    store: Store,
    root: Path,
    operation_id: str,
    *,
    clock: Callable[[], float],
    phase_hook: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run offline ``host.sqlite3`` compaction while holding non-blocking ``host.lock``."""
    try:
        host_lock_fd = _acquire_host_lock_nb(root)
    except RestartRefused as exc:
        row = restart_record.record_error(store, operation_id, f"{exc.code}: {exc}", now=clock())
        exc.report = restart_record.envelope(row)
        raise

    try:
        restart_record.set_phase(store, operation_id, "compacting", now=clock())
        if phase_hook is not None:
            phase_hook("compacting")
        db = store.db
        if db.in_transaction:
            raise RestartError("compact_store requires host.sqlite3 outside any transaction", code="in_transaction")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("VACUUM")
        integrity = [str(r[0]) for r in db.execute("PRAGMA integrity_check").fetchall()]
        if integrity != ["ok"]:
            detail = f"corrupt_store: integrity_check returned {integrity!r}"
            row = restart_record.record_error(store, operation_id, detail, now=clock())
            raise RestartError(detail, code="corrupt_store", report=restart_record.envelope(row))
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return {"integrity_ok": True}
    except RestartError:
        raise
    except Exception as exc:
        detail = f"compact_failed: {type(exc).__name__}: {exc}"
        row = restart_record.record_error(store, operation_id, detail, now=clock())
        raise RestartError(detail, code="compact_failed", report=restart_record.envelope(row)) from exc
    finally:
        os.close(host_lock_fd)


def _read_current_selection(eng_store: Any) -> tuple[str | None, int]:
    """Read current Claude login_selection once via Room; return ``(label_or_None, expected_version)``."""
    _login_schema.ensure(eng_store)
    sel = _Room(eng_store).login_selection()
    if not isinstance(sel, Mapping) or sel.get("ok") is not True:
        err = sel.get("error") if isinstance(sel, Mapping) and isinstance(sel.get("error"), Mapping) else {}
        code = str(err.get("code") or (sel.get("code") if isinstance(sel, Mapping) else None) or "room_unreadable")
        msg = str(
            err.get("message")
            or (sel.get("message") if isinstance(sel, Mapping) else None)
            or "Room.login_selection failed"
        )
        raise RestartRefused(f"{code}: {msg}", code=code)
    cur = sel.get("data")
    if cur is None:
        return (None, 0)
    if not isinstance(cur, Mapping) or "label" not in cur or "version" not in cur:
        raise RestartRefused("room_unreadable: invalid login_selection row", code="room_unreadable")
    return (str(cur["label"]), int(cur["version"]))


def _verify_account_target(
    account_target: str,
    *,
    registry_file: str | os.PathLike[str] | None,
    auth_reader: Callable[..., dict[str, Any]] | None,
    profile_reader: Callable[..., dict[str, Any]] | None,
    prepare_dir_fn: Callable[..., Any] | None,
) -> dict[str, Any]:
    """Verify fixed destination target once via enrollment registry + accounts.resolve_account and prepare dir."""
    try:
        registry = _accounts.read_registry(registry_file)
    except (OSError, ValueError) as exc:
        raise RestartRefused(f"registry_unreadable: {exc}", code="registry_unreadable") from exc
    if account_target not in registry["emails"]:
        raise RestartRefused(
            f"not_enrolled: label {account_target!r} is not in the enrollment registry",
            code="not_enrolled",
        )
    try:
        target = _accounts.resolve_account(
            account_target,
            accept_lapsed=True,
            registry_file=registry_file,
            auth_reader=auth_reader,
            profile_reader=profile_reader,
        )
    except _StateRefused as exc:
        raise RestartRefused(f"{exc.code}: {exc.message}", code=exc.code) from exc
    except (ValueError, OSError) as exc:
        code = _errors.error_code(exc) or "account_unverified"
        raise RestartRefused(f"{code}: {exc}", code=code) from exc

    if not _accounts.is_default_config_dir(target["config_dir"]):
        prep = prepare_dir_fn if prepare_dir_fn is not None else _accounts.prepare_shared_directory
        try:
            prep(target["config_dir"], mirror_preferences=False)
        except (ValueError, OSError) as exc:
            raise RestartRefused(f"shared_directory_refused: {exc}", code="shared_directory_refused") from exc
    return target


# @beacon[
#   id=opc@run_restart,
#   slice_labels=opc-basic,opc-claude-restart,opc-host-core,
#   kind=ast,
#   comment=Sole Claude host lifecycle driver under restart.lock for start, warm, account and compact: preserves account-transition.lock, Room selection CAS and the selection answer at old_stopped. Install and daemon-reload the template before stopping; old stop stays verified pidfd SIGTERM of the main, kernel exit and I-9 gone. Start sudo -n systemctl start oc-claude-host@<held operation_id>.service (--operation-id %i), no production host Popen, ready pipe, phase lookup or escape. After notify capture MainPID and record_successor_witness before completion. Definitive spawn_failed or ready_pipe_eof uses record_error and main's one existing plain-start recovery; unknown start does not. Account selection explicitly accepts lapsed access at verification and commit, and carries access only on the returned receipt, not the stored selection outcome.,
# ]
def run_restart(
    kind: str,
    *,
    root: str | os.PathLike[str] | None = None,
    socket_path: str | os.PathLike[str] | None = None,
    operation_id: str | None = None,
    warm_after_compact: bool = False,
    host_already_stopped: bool = False,
    account_target: str | None = None,
    expected_active: str | None = None,
    engine_store: Any = None,
    engine_db_path: str | os.PathLike[str] | None = None,
    registry_file: str | os.PathLike[str] | None = None,
    auth_reader: Callable[..., dict[str, Any]] | None = None,
    profile_reader: Callable[..., dict[str, Any]] | None = None,
    prepare_dir_fn: Callable[..., Any] | None = None,
    target_commit: str | None = None,
    health_fn: Callable[[], Mapping[str, Any]] | None = None,
    open_pidfd_fn: Callable[[int, int, str], tuple[str, int | None]] | None = None,
    signal_pidfd_fn: Callable[[int, int], None] | None = None,
    wait_pidfd_fn: Callable[[int], None] | None = None,
    read_process_fn: Callable[[int, int, str], str] | None = None,
    spawn_fn: Callable[..., Any] | None = None,
    capture_witness_fn: Callable[[int], Mapping[str, Any] | None] | None = None,
    clock: Callable[[], float] = time.time,
    notice_fn: Callable[[str], None] | None = None,
    phase_hook: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Execute one lifecycle act under restart.lock; account acts accept lapse and return access without storing it."""
    if kind not in ("start", "warm", "account", "compact"):
        raise ValueError(f"unsupported lifecycle kind: {kind!r}")
    if warm_after_compact and kind != "compact":
        raise ValueError("warm_after_compact applies only to kind='compact'")
    if host_already_stopped and kind != "compact":
        raise ValueError("host_already_stopped applies only to kind='compact'")
    if kind != "account" and (account_target is not None or expected_active is not None):
        raise ValueError("account_target and expected_active apply only to kind='account'")
    if kind == "account":
        if not _accounts.valid_label(account_target):
            raise ValueError(f"invalid_argument: account_target must be a valid account label, got {account_target!r}")
        if expected_active is not None and not _accounts.valid_label(expected_active):
            raise ValueError(f"invalid_argument: expected_active must be a valid account label, got {expected_active!r}")

    from .host import SOCKET_PATH, STATE_ROOT

    state_root = private_dir(root or STATE_ROOT)
    sock_path = Path(socket_path or SOCKET_PATH)
    namespace = {"state_root": str(state_root), "socket_path": str(sock_path)}
    op_id = operation_id.strip() if isinstance(operation_id, str) and operation_id.strip() else str(uuid.uuid4())

    get_health = health_fn if health_fn is not None else (lambda: _default_health(sock_path))
    open_pidfd = open_pidfd_fn if open_pidfd_fn is not None else _open_verified_pidfd
    signal_pidfd = signal_pidfd_fn if signal_pidfd_fn is not None else _default_signal_pidfd
    wait_pidfd = wait_pidfd_fn if wait_pidfd_fn is not None else _default_wait_pidfd
    read_proc = read_process_fn if read_process_fn is not None else _read_process
    cap_witness = capture_witness_fn if capture_witness_fn is not None else _capture_witness
    emit_notice = notice_fn if notice_fn is not None else (lambda msg: print(msg, file=sys.stderr, flush=True))

    try:
        lock_ctx = restart_record.restart_lock(state_root)
        lock_ctx.__enter__()
    except restart_record.RestartLockHeld as exc:
        raise RestartRefused(str(exc), code="restart_in_progress") from None

    transition_ctx: Any = None
    eng_store: Any = None
    owns_engine_store = False
    try:
        resolved_target: dict[str, Any] | None = None
        expected_version: int | None = None
        if kind == "account":
            assert account_target is not None
            try:
                transition_ctx = _accounts.transition_lock(root=state_root, shared=False)
                transition_ctx.__enter__()
            except RuntimeError as exc:
                transition_ctx = None
                if _errors.error_code(exc) == _errors.TRANSITION_IN_PROGRESS:
                    raise RestartRefused(str(exc), code=_errors.TRANSITION_IN_PROGRESS) from None
                raise

            if engine_store is not None:
                eng_store = engine_store
            else:
                eng_store = _EngineStore.open(engine_db_path)
                owns_engine_store = True

            cur_label, expected_version = _read_current_selection(eng_store)
            if expected_active is not None and cur_label != expected_active:
                raise RestartRefused(
                    f"selection_moved: expected active {expected_active!r}, currently {cur_label!r}",
                    code="selection_moved",
                )
            resolved_target = _verify_account_target(
                account_target,
                registry_file=registry_file,
                auth_reader=auth_reader,
                profile_reader=profile_reader,
                prepare_dir_fn=prepare_dir_fn,
            )

        restart_record.ensure_schema(state_root)
        commit = _resolve_target_commit(target_commit)
        # Tolerated ([ap:HAOAN5], CQ-H1 [ap:8PB9FM]): no recorded fact names the C7 merge commit;
        # restarting onto a pre-C7 commit is a by-hand act, so target_commit is recorded without an ancestor check.

        old_witness: dict[str, Any] | None = None
        if kind in ("warm", "account", "compact"):
            try:
                health = get_health()
            except Exception as exc:
                if _is_no_running_host_error(exc):
                    if kind == "compact" and host_already_stopped:
                        old_witness = None
                    else:
                        raise RestartRefused(
                            f"no_running_host: {exc}",
                            code="no_running_host",
                        ) from exc
                else:
                    raise RestartRefused(
                        f"health_unreachable: {exc}",
                        code="health_unreachable",
                    ) from exc
            else:
                old_witness = _extract_old_witness(health)
                if not isinstance(health.get("operation_id"), str) or not health["operation_id"].strip():
                    raise RestartRefused(
                        "old_host_operation_id_missing: health has no operation_id",
                        code="old_host_operation_id_missing",
                    )

        compaction_info: dict[str, Any] | None = None
        selection_refusal: tuple[str, str] | None = None
        with Store(state_root) as store:
            restart_record.create_operation(
                store,
                operation_id=op_id,
                kind=kind,
                target_commit=commit,
                warm_after_compact=1 if warm_after_compact else 0,
                account_target=account_target if kind == "account" else None,
                old_host_witness=old_witness,
                now=clock(),
            )
            if phase_hook is not None:
                phase_hook("planned")

            if spawn_fn is None and (kind != "compact" or warm_after_compact):
                try:
                    _install_host_template()
                except RestartError as exc:
                    row = restart_record.record_error(store, op_id, str(exc), now=clock())
                    exc.report = restart_record.envelope(row, namespace=namespace)
                    raise

            if kind in ("warm", "account", "compact"):
                if old_witness is not None:
                    restart_record.set_phase(store, op_id, "stopping_old", now=clock())
                    if phase_hook is not None:
                        phase_hook("stopping_old")
                    old_pid = int(old_witness["pid"])
                    old_start = int(old_witness["pid_start"])
                    old_boot = str(old_witness["boot_id"])
                    pidfd_state, pidfd = open_pidfd(old_pid, old_start, old_boot)
                    if pidfd_state == "not_known":
                        detail = f"old_host_not_known: cannot verify pidfd for host pid {old_pid}"
                        row = restart_record.record_error(store, op_id, detail, now=clock())
                        raise RestartRefused(
                            detail,
                            code="old_host_not_known",
                            report=restart_record.envelope(row, namespace=namespace),
                        )
                    if pidfd_state == "alive":
                        if pidfd is None:
                            detail = f"old_host_not_known: missing pidfd for alive host pid {old_pid}"
                            row = restart_record.record_error(store, op_id, detail, now=clock())
                            raise RestartError(
                                detail,
                                code="old_host_not_known",
                                report=restart_record.envelope(row, namespace=namespace),
                            )
                        try:
                            emit_notice(
                                f"Stopping host pid {old_pid} (operation {op_id}); waiting on exit event. "
                                "While exiting, the host serves `health` naming any drain holders and serves I-8 closes."
                            )
                            try:
                                signal_pidfd(pidfd, signal.SIGTERM)
                            except ProcessLookupError:
                                pass
                            wait_pidfd(pidfd)
                        finally:
                            try:
                                os.close(pidfd)
                            except OSError:
                                pass

                    post_state = read_proc(old_pid, old_start, old_boot)
                    if post_state != "gone":
                        detail = f"old_host_not_gone: I-9 read_process returned {post_state!r} for pid {old_pid}"
                        row = restart_record.record_error(store, op_id, detail, now=clock())
                        raise RestartError(
                            detail,
                            code="old_host_not_gone",
                            report=restart_record.envelope(row, namespace=namespace),
                        )

                restart_record.set_phase(store, op_id, "old_stopped", now=clock())
                if phase_hook is not None:
                    phase_hook("old_stopped")

            if kind == "account":
                assert resolved_target is not None
                assert expected_version is not None
                try:
                    commit_result = _accounts.commit_selection(
                        resolved_target,
                        expected_version,
                        accept_lapsed=True,
                        store=eng_store,
                        registry_file=registry_file,
                        auth_reader=auth_reader,
                        profile_reader=profile_reader,
                        now=clock(),
                    )
                except _StateRefused as exc:
                    refusal_msg = f"{exc.code}: {exc.message}"
                    restart_record.record_selection_answer(
                        store,
                        op_id,
                        exc.code,
                        error=refusal_msg,
                        now=clock(),
                    )
                    selection_refusal = (exc.code, refusal_msg)
                except (OSError, ValueError) as exc:
                    code = _errors.error_code(exc) or "selection_failed"
                    refusal_msg = f"{code}: {exc}"
                    restart_record.record_selection_answer(
                        store,
                        op_id,
                        code,
                        error=refusal_msg,
                        now=clock(),
                    )
                    selection_refusal = (code, refusal_msg)
                else:
                    outcome = str(commit_result["outcome"])
                    restart_record.record_selection_answer(store, op_id, outcome, now=clock())

            if kind == "compact":
                compaction_info = _compact_host_store(
                    store,
                    state_root,
                    op_id,
                    clock=clock,
                    phase_hook=phase_hook,
                )
                if not warm_after_compact:
                    row = restart_record.set_phase(store, op_id, "completed", now=clock())
                    if phase_hook is not None:
                        phase_hook("completed")
                    return restart_record.envelope(
                        row,
                        drained_streams=restart_record.get_drained_streams(store, op_id),
                        compaction=compaction_info,
                        namespace=namespace,
                    )

            # Production readiness is this instance's notify; only injected test spawns use a pipe.
            restart_record.set_phase(store, op_id, "starting_new", now=clock())
            if phase_hook is not None:
                phase_hook("starting_new")

            ready_r, ready_w = os.pipe() if spawn_fn is not None else (-1, -1)
            spawned_pid: int | None = None
            try:
                if spawn_fn is None:
                    spawned_pid = _default_spawn_host(
                        operation_id=op_id, root=state_root, socket_path=sock_path,
                    )
                else:
                    try:
                        spawned = spawn_fn(
                            operation_id=op_id,
                            ready_fd=ready_w,
                            root=state_root,
                            socket_path=sock_path,
                        )
                        spawned_pid = int(getattr(spawned, "pid", spawned))
                    finally:
                        os.close(ready_w)
            except Exception as exc:
                if ready_r >= 0:
                    os.close(ready_r)
                code = exc.code if isinstance(exc, RestartError) else (
                    "spawn_failed" if spawn_fn is not None else "host_start_not_known"
                )
                detail = str(exc) if isinstance(exc, RestartError) else f"{code}: {type(exc).__name__}: {exc}"
                row = restart_record.record_error(store, op_id, detail, now=clock())
                raise RestartError(
                    detail,
                    code=code,
                    report=restart_record.envelope(row, compaction=compaction_info, namespace=namespace),
                ) from exc

            try:
                new_witness = cap_witness(spawned_pid)
                if not isinstance(new_witness, Mapping):
                    detail = f"new_host_witness_unavailable: capture_witness returned {new_witness!r} for pid {spawned_pid}"
                    row = restart_record.record_error(store, op_id, detail, now=clock())
                    raise RestartError(
                        detail,
                        code="new_host_witness_unavailable",
                        report=restart_record.envelope(row, compaction=compaction_info, namespace=namespace),
                    )
                restart_record.record_successor_witness(store, op_id, new_witness, now=clock())

                if spawn_fn is None:
                    ready_payload = {
                        "host_pid": spawned_pid, "process_witness": dict(new_witness), "operation_id": op_id,
                    }
                else:
                    with os.fdopen(ready_r, "rb") as ready_stream:
                        ready_r = -1
                        raw_line = ready_stream.readline()
            except RestartError:
                if ready_r >= 0:
                    os.close(ready_r)
                raise
            except Exception as exc:
                if ready_r >= 0:
                    os.close(ready_r)
                detail = f"ready_pipe_error: {type(exc).__name__}: {exc}"
                row = restart_record.record_error(store, op_id, detail, now=clock())
                raise RestartError(
                    detail,
                    code="ready_pipe_error",
                    report=restart_record.envelope(row, compaction=compaction_info, namespace=namespace),
                ) from exc

            if spawn_fn is not None and not raw_line:
                detail = "ready_pipe_eof: new host exited before writing its ready line"
                row = restart_record.record_error(store, op_id, detail, now=clock())
                raise RestartError(
                    detail,
                    code="ready_pipe_eof",
                    report=restart_record.envelope(row, compaction=compaction_info, namespace=namespace),
                )
            if spawn_fn is not None:
                try:
                    ready_payload = json.loads(raw_line.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as exc:
                    detail = f"ready_pipe_invalid_json: {exc}"
                    row = restart_record.record_error(store, op_id, detail, now=clock())
                    raise RestartError(
                        detail,
                        code="ready_pipe_invalid_json",
                        report=restart_record.envelope(row, compaction=compaction_info, namespace=namespace),
                    ) from exc
            if not isinstance(ready_payload, dict) or ready_payload.get("operation_id") != op_id:
                detail = (
                    f"ready_pipe_mismatch: expected operation_id={op_id!r}, "
                    f"got {ready_payload.get('operation_id') if isinstance(ready_payload, dict) else ready_payload!r}"
                )
                row = restart_record.record_error(store, op_id, detail, now=clock())
                raise RestartError(
                    detail,
                    code="ready_pipe_mismatch",
                    report=restart_record.envelope(row, compaction=compaction_info, namespace=namespace),
                )

            if selection_refusal is not None:
                refusal_code, refusal_msg = selection_refusal
                row = restart_record.set_phase(store, op_id, "aborted", error=refusal_msg, now=clock())
                if phase_hook is not None:
                    phase_hook("aborted")
                raise RestartRefused(
                    refusal_msg,
                    code=refusal_code,
                    report=restart_record.envelope(
                        row,
                        drained_streams=restart_record.get_drained_streams(store, op_id),
                        ready_record=ready_payload,
                        compaction=compaction_info,
                        namespace=namespace,
                    ),
                )

            row = restart_record.set_phase(store, op_id, "completed", now=clock())
            if phase_hook is not None:
                phase_hook("completed")
            result = restart_record.envelope(
                row,
                drained_streams=restart_record.get_drained_streams(store, op_id),
                ready_record=ready_payload,
                compaction=compaction_info,
                namespace=namespace,
            )
            if kind == "account":
                result["access"] = commit_result["access"]
            return result
    finally:
        try:
            if owns_engine_store and eng_store is not None:
                eng_store.close()
        finally:
            try:
                if transition_ctx is not None:
                    transition_ctx.__exit__(None, None, None)
            finally:
                lock_ctx.__exit__(None, None, None)


def start_host(**kwargs: Any) -> dict[str, Any]:
    """Run a plain ``kind = 'start'`` host start synchronously through ``run_restart``."""
    return run_restart("start", **kwargs)


def warm_restart(**kwargs: Any) -> dict[str, Any]:
    """Run a ``kind = 'warm'`` host restart synchronously through ``run_restart``."""
    return run_restart("warm", **kwargs)


def account_switch_restart(
    *,
    account_target: str,
    expected_active: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Run a ``kind = 'account'`` host restart switching Claude ``login_selection`` at ``old_stopped``."""
    return run_restart(
        "account",
        account_target=account_target,
        expected_active=expected_active,
        **kwargs,
    )


def compact_store(*, warm: bool = False, host_already_stopped: bool = False, **kwargs: Any) -> dict[str, Any]:
    """Run an offline ``kind = 'compact'`` store compaction (optionally followed by warm start)."""
    return run_restart(
        "compact",
        warm_after_compact=warm,
        host_already_stopped=host_already_stopped,
        **kwargs,
    )


def _cap_operations(
    items: Sequence[Any],
    limit: int | None,
    *,
    flag: str = "--all",
    noun: str = "operations",
) -> tuple[list[Any], str | None]:
    rows = list(items)
    if limit is None or len(rows) <= limit:
        return rows, None
    omitted = len(rows) - limit
    return rows[:limit], f"… {omitted} more {noun} ({flag} for all)"


def _short_operation_error(text: Any, *, limit: int = 120) -> str | None:
    if not text:
        return None
    line = next((ln.strip() for ln in str(text).splitlines() if ln.strip()), "")
    if not line:
        return None
    line = " ".join(line.split())
    return (line[: limit - 1].rstrip() + "…") if len(line) > limit else line


def _operation_summary(row: Mapping[str, Any]) -> dict[str, Any]:
    ts = row.get("updated_at") or row.get("created_at")
    when = time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(float(ts))) if isinstance(ts, (int, float)) else None
    commit = str(row.get("target_commit") or "")
    return {
        "operation_id": str(row["operation_id"]),
        "when": when,
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "kind": str(row["kind"]),
        "warm_after_compact": bool(row.get("warm_after_compact")),
        "account_target": row.get("account_target"),
        "selection_answer": row.get("selection_answer"),
        "commit": commit[:8] or None,
        "phase": str(row["phase"]),
        "old_host_drained": bool(row.get("old_host_drained")),
        "error_summary": _short_operation_error(row.get("error")),
    }


def _format_operation_line(summary: Mapping[str, Any]) -> str:
    parts = [str(summary.get("when") or "?"), str(summary["operation_id"])]
    kind = str(summary["kind"])
    if kind == "compact" and summary.get("warm_after_compact"):
        kind = "compact+warm"
    elif kind == "account" and summary.get("account_target"):
        kind = f"account:{summary['account_target']}"
    parts.append(kind)
    if summary.get("commit"):
        parts.append(f"→{summary['commit']}")
    phase = str(summary.get("phase") or "?")
    if summary.get("error_summary"):
        parts.append(f"{phase}: {summary['error_summary']}")
    else:
        parts.append(phase)
    return " · ".join(parts)


def _render_operations(
    root: str | os.PathLike[str],
    *,
    show_all: bool = False,
    as_json: bool = False,
) -> str:
    """Render recorded ``restart_operations`` rows newest first (default newest 10, ``--all``, ``--json``)."""
    rows = restart_record.read_operations(root)
    assert isinstance(rows, list)
    summaries = [_operation_summary(row) for row in rows]
    shown, footer = _cap_operations(
        summaries,
        None if show_all else OPERATIONS_LIMIT,
        flag="--all",
        noun="operations",
    )
    if as_json:
        return json.dumps(
            {
                "schema": "claude-restart/1",
                "total": len(summaries),
                "shown": len(shown),
                "omitted": len(summaries) - len(shown),
                "operations": shown,
            },
            ensure_ascii=False,
        )
    if not summaries:
        return "No recorded restart operations."
    lines = [_format_operation_line(item) for item in shown]
    if footer:
        lines.append(footer)
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="claude_restart.sh",
        description="Synchronous Claude host warm restart, account switch, offline store compaction, and operation status.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--socket-path",
        type=Path,
        default=None,
        help="operator/test override for the host Unix socket path",
    )
    parser.add_argument(
        "--state-root",
        type=Path,
        default=None,
        help="operator/test override for the host state root",
    )
    parser.add_argument(
        "--warm",
        action="store_true",
        help="warm restart (default when no read-only, account, or compact flag is given; with --compact-store, starts host after compaction)",
    )
    parser.add_argument(
        "--account",
        metavar="LABEL",
        dest="account",
        default=None,
        help="account-switch restart: commit login_selection to LABEL at old_stopped and start replacement host",
    )
    parser.add_argument(
        "--expected-active",
        metavar="LABEL",
        dest="expected_active",
        default=None,
        help="with --account: CAS precondition refusing selection_moved before stopping if another login is active",
    )
    parser.add_argument(
        "--compact-store",
        action="store_true",
        help="offline VACUUM + integrity_check on host.sqlite3 while no host holds host.lock",
    )
    parser.add_argument(
        "--host-already-stopped",
        action="store_true",
        help="with --compact-store: allow compaction when live health reports ENOENT/ECONNREFUSED",
    )
    parser.add_argument(
        "--operation-id",
        dest="operation_id",
        default=None,
        help="explicit operation ID (UUID4 allocated when omitted)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--status", metavar="ID", help="read-only operation status from restart_operations")
    mode.add_argument(
        "--operations",
        action="store_true",
        help="list recorded restart_operations newest first (default newest 10; --all, --json)",
    )
    parser.add_argument("--all", action="store_true", help="with --operations: show every recorded operation")
    parser.add_argument("--json", action="store_true", help="with --operations: emit JSON")
    return parser


def validate_warm_options(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Validate CLI option combinations before acquiring locks or contacting the host."""
    if args.status is not None and not args.status.strip():
        parser.error("--status needs an operation ID; an empty one starts nothing")
    if (args.status or args.operations) and any(
        (
            args.warm,
            args.compact_store,
            args.host_already_stopped,
            args.operation_id,
            args.account is not None,
            args.expected_active is not None,
        )
    ):
        parser.error("--status/--operations are read-only and cannot combine with restart/compact/account flags")
    if args.expected_active is not None and args.account is None:
        parser.error("--expected-active requires --account")
    if args.account is not None and (args.compact_store or args.host_already_stopped):
        parser.error("--account cannot combine with --compact-store or --host-already-stopped")
    if args.account is not None and not _accounts.valid_label(args.account.strip()):
        parser.error(f"--account label must contain only lowercase letters, digits, or hyphens: {args.account!r}")
    if args.expected_active is not None and not _accounts.valid_label(args.expected_active.strip()):
        parser.error(
            f"--expected-active label must contain only lowercase letters, digits, or hyphens: {args.expected_active!r}"
        )
    if args.host_already_stopped and not args.compact_store:
        parser.error("--host-already-stopped requires --compact-store")
    if (args.all or args.json) and not args.operations:
        parser.error("--all/--json require --operations")


# @beacon[
#   id=opc@claude_restart_main,
#   slice_labels=opc-basic,opc-claude-restart,
#   kind=ast,
#   comment=Synchronous CLI entry for warm restart, --account LABEL [--expected-active LABEL], --compact-store [--warm] [--host-already-stopped], --status ID, and --operations over restart_record.py; fires one non-blocking topmost Windows pop-up on terminal restart outcomes (never on --status/--operations) with zero detached workers or settlement loops.,
# ]
def main(
    argv: Sequence[str] | None = None,
    *,
    notifier: Callable[[str, str], Any] | None = None,
    env: Mapping[str, Any] | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    validate_warm_options(parser, args)

    from .host import SOCKET_PATH, STATE_ROOT

    root = args.state_root or STATE_ROOT
    socket_path = args.socket_path or SOCKET_PATH
    namespace = {"state_root": str(root), "socket_path": str(socket_path)}

    if args.status or args.operations:
        try:
            if args.status:
                receipt = restart_record.read_receipt(root, args.status.strip(), namespace=namespace)
                if receipt is None:
                    raise ValueError(f"unknown restart operation: {args.status.strip()}")
                print(json.dumps(receipt, ensure_ascii=False))
            else:
                print(_render_operations(root, show_all=bool(args.all), as_json=bool(args.json)))
            return 0
        except Exception as exc:
            print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
            return ERROR_EXIT

    if args.account is not None:
        kind = "account"
    elif args.compact_store:
        kind = "compact"
    else:
        kind = "warm"
    try:
        report = run_restart(
            kind,
            root=root,
            socket_path=socket_path,
            operation_id=args.operation_id,
            warm_after_compact=bool(args.compact_store and args.warm),
            host_already_stopped=bool(args.host_already_stopped),
            account_target=args.account.strip() if args.account is not None else None,
            expected_active=args.expected_active.strip() if args.expected_active is not None else None,
        )
    except RestartRefused as exc:
        print(f"REFUSED ({exc.code}): {exc}", file=sys.stderr)
        if exc.report is not None:
            print(json.dumps(exc.report, ensure_ascii=False))
        pre_stop = exc.report is None or exc.code in (
            "restart_in_progress",
            "transition_in_progress",
            "host_lock_held",
        )
        title = "Claude host restart: NOT RUN" if pre_stop else "Claude host restart: FAILED"
        body = (
            restart_record.warm_outcome_text(exc.report)
            if exc.report is not None
            else f"NOT RUN ({exc.code}): {exc}"
        )
        _notify_terminal_outcome(title, body, notifier=notifier, env=env)
        return REFUSED_EXIT
    except RestartError as exc:
        print(f"ERROR ({exc.code}): {exc}", file=sys.stderr)
        if exc.report is not None:
            print(json.dumps(exc.report, ensure_ascii=False))
        timed_out = "timeout" in str(exc.code).lower() or isinstance(
            exc.__cause__, (TimeoutError, subprocess.TimeoutExpired)
        )
        title = "Claude host restart: TIMED OUT" if timed_out else "Claude host restart: FAILED"
        body = (
            restart_record.warm_outcome_text(exc.report)
            if exc.report is not None
            else f"FAILED ({exc.code}): {exc}"
        )
        if exc.code in _NEW_HOST_DIED_CODES and (kind != "compact" or args.warm):
            # The old host is gone and the new one died at start: leave no host down. One plain start,
            # its own restart_operations row; adopted sessions come back without input either way.
            print("Old host stopped and the new host died at start; running one plain host start.", file=sys.stderr)
            try:
                fallback = start_host(root=root, socket_path=socket_path)
            except (RestartRefused, RestartError) as fb_exc:
                print(f"PLAIN START FAILED ({fb_exc.code}): {fb_exc}", file=sys.stderr)
                body += f"\n\nPlain start FAILED ({fb_exc.code}): {fb_exc}\nNO CLAUDE HOST IS RUNNING."
            except Exception as fb_exc:  # noqa: BLE001 - reported, never swallowed
                print(f"PLAIN START FAILED: {type(fb_exc).__name__}: {fb_exc}", file=sys.stderr)
                body += f"\n\nPlain start FAILED: {type(fb_exc).__name__}: {fb_exc}\nNO CLAUDE HOST IS RUNNING."
            else:
                print(json.dumps(fallback, ensure_ascii=False))
                up = fallback.get("phase") == "completed"
                body += (
                    "\n\nPlain start DONE: the host is up; sessions it adopted have no input stream (resume them)."
                    if up
                    else f"\n\nPlain start ended in phase {fallback.get('phase')!r}: check the host."
                )
                title = "Claude host restart: FAILED, host restarted plain" if up else title
        _notify_terminal_outcome(title, body, notifier=notifier, env=env)
        return ERROR_EXIT
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        timed_out = isinstance(exc, (TimeoutError, subprocess.TimeoutExpired))
        title = "Claude host restart: TIMED OUT" if timed_out else "Claude host restart: FAILED"
        _notify_terminal_outcome(title, f"{type(exc).__name__}: {exc}", notifier=notifier, env=env)
        return ERROR_EXIT

    summary = restart_record.warm_outcome_text(report)
    print(summary, file=sys.stderr)
    print(json.dumps(report, ensure_ascii=False))
    completed = report.get("phase") == "completed"
    title = "Claude host restart: DONE" if completed else "Claude host restart: FAILED"
    _notify_terminal_outcome(title, summary, notifier=notifier, env=env)
    return 0 if completed else ERROR_EXIT


if __name__ == "__main__":
    raise SystemExit(main())
