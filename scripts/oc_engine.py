#!/usr/bin/env python3
"""oc.sh engine: Destination 2 single-job mail delivery loop, pass processes, supervision hooks, and operator commands.

    oc.sh engine run [--passes N]             single-job loop (Type=notify, WatchdogSec=3600; exit 75 on StaleBuildError)
    oc.sh engine pass                         one Mail.step pass by hand (no sd_notify)
    oc.sh engine pass-one <id> [--halt-incident <I>]  per-claim pass process (U4-P3)
    oc.sh engine settle-one <id>              OpenCode dead-marked claim settler (U4-P4)
    oc.sh engine stop-pass M-<id> [--json]    pidfd-bound SIGKILL admitted in BEGIN IMMEDIATE as role:primary (U4-P17)
    oc.sh engine stopped [--json]             ExecStopPost= stop report / timer-job exit-0 all-clear (Design §3.15.4)
    oc.sh engine alert [--json]               OnFailure= final-failure report from MONITOR_* env only (U4-P10 duty 1)
    oc.sh engine infra-watch [--json]         declared-unit watch over owner managers, never self (U4-P10 duty 2)
    oc.sh engine status [--json]              live systemctl show + loopback probes (display only; zero heartbeat)
    oc.sh engine schema-apply state [--json]  exclusive maintenance hold, state ensure, durable floor readback verdict
    oc.sh engine capture [--json]             save keeper stacks via engine.capture (diagnostic only)
    oc.sh engine restart [--json]             capture first, then synchronous systemctl restart + single live reading
    oc.sh engine daily [--dry-run] [--direct] act-5 daily pass through oc-engine-daily.service (--direct for unit/tests)
    oc.sh engine seat-cutoff [--json]         candidate-only SW-1 one-hour cutoff client (job:oc-seat-cutoff, CH-CUT/X19)
    oc.sh engine access-heal [--json]         D4-9 Windows Tailscale service & Serve single-attempt self-heal
    oc.sh engine workflowy-tab [--json]       D4-9 NEXUS Workflowy tab watch & single-attempt recovery
    oc.sh engine windows-watch [--json]       D4-9 Windows Tailscale/Serve/NEXUS/Task Scheduler native watch
    oc.sh engine install [--print]            install declared Unit 4 units with @UID@ substitution (zero sudoers preflight)
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import pwd
import signal
import socket
import subprocess
import sys
import time
import tomllib
from typing import Any, NamedTuple

from published_source import stable_entry

HERE = Path(__file__).resolve().parent
REPO = HERE.parent

UNIT = "oc-engine"
ALERT = "oc-engine-alert"
INFRA_WATCH = "oc-infra-watch"
DAILY = "oc-engine-daily"
SEAT_CUTOFF = "oc-seat-cutoff"
ACCESS_HEAL = "oc-access-heal"
WORKFLOWY_TAB = "oc-workflowy-tab"
WINDOWS_WATCH = "oc-windows-watch"
SEAT_CUTOFF_STANDING_SEATS: tuple[str, ...] = ("role:inbox", "role:desk", "role:allocator")
SEAT_CUTOFF_SKIPPABLE_CODES: frozenset[str] = frozenset({
    "already_closed",
    "no_session_row",
    "not_in_cutoff_cohort",
    "no_uncovered_work",
    "cutoff_not_elapsed",
    "passing_claim_in_flight",
})
NS_PIN_UNIT = "oc-cgroup-ns-pin.service"  # root boot pin read by engine.identity.pinned_init_cgroup_ns
UNITS: tuple[str, ...] = (
    f"{UNIT}.service",
    f"{ALERT}.service",
    f"{INFRA_WATCH}.service",
    f"{INFRA_WATCH}.timer",
    f"{DAILY}.service",
    f"{DAILY}.timer",
    f"{SEAT_CUTOFF}.service",
    f"{SEAT_CUTOFF}.timer",
    f"{ACCESS_HEAL}.service",
    f"{ACCESS_HEAL}.timer",
    f"{WORKFLOWY_TAB}.service",
    f"{WORKFLOWY_TAB}.timer",
    f"{WINDOWS_WATCH}.service",
    f"{WINDOWS_WATCH}.timer",
    NS_PIN_UNIT,
    "oc-claude-host@.service",
    "oc-opencode.service",
)
UNIT_TIMERS: tuple[str, ...] = (
    f"{INFRA_WATCH}.timer",
    f"{DAILY}.timer",
    f"{SEAT_CUTOFF}.timer",
    f"{ACCESS_HEAL}.timer",
    f"{WORKFLOWY_TAB}.timer",
    f"{WINDOWS_WATCH}.timer",
)
UNIT_DIR = Path("/etc/systemd/system")

SHOWN: tuple[str, ...] = (
    "LoadState",
    "UnitFileState",
    "ActiveState",
    "SubState",
    "Result",
    "NRestarts",
    "InvocationID",
    "MainPID",
)
INFRA_WATCH_PROPERTIES: tuple[str, ...] = (
    "LoadState",
    "UnitFileState",
    "ActiveState",
    "SubState",
    "Result",
    "InvocationID",
    "ExecMainCode",
    "ExecMainStatus",
)
TRANSITIONAL_STATES = frozenset({"activating", "deactivating", "reloading"})
SELF_INFRA_UNITS = frozenset({f"{INFRA_WATCH}.service", f"{INFRA_WATCH}.timer"})

DAILY_KIND = "engine-daily"
DAILY_SEAT: dict[str, Any] = {
    "agent": "quick-sol61-xhigh",
    "model": "openai/gpt-6.1-sol",
    "effort": "xhigh",
    "context_target": 0.6,
}
DAILY_CUTOFF_S = 3600.0  # Dan's third approved timeout [ap:MGS0KW] (Manager-Session-419 item 2)

LOOPBACK_PROBES: tuple[tuple[str, str, int], ...] = (
    ("opencode", "127.0.0.1", 4096),
    ("payload-proxy", "127.0.0.1", 4097),
    ("manager-app", "127.0.0.1", 9911),
)
PROBE_TIMEOUT_S = 2.0


class WatchedUnit(NamedTuple):
    """One exact systemd unit entry observed by `oc.sh engine infra-watch`."""

    name: str
    manager: str  # "system" | "user"
    kind: str  # "continuous_watchdog" | "continuous_service" | "timer" | "timer_service"


_VALID_UNIT_MANAGERS = frozenset({"system", "user"})
_VALID_UNIT_CLASSES = frozenset({"watchdog_daemon", "continuous_service", "timer_job", "timer"})


def _load_unit_registry_rows(config_path: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    """Read and validate `[[units]]` rows from `config/field_ownership.toml` (fail closed)."""
    from engine import identity

    path = identity.DEFAULT_OWNERSHIP_CONFIG if config_path is None else Path(os.fspath(config_path))
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError, ValueError) as err:
        raise ValueError(f"cannot load unit registry from {path}: {err}") from None
    if not isinstance(data, dict) or not isinstance(data.get("units"), list):
        raise ValueError(f"{path}: missing [[units]] list")
    rows: list[dict[str, Any]] = []
    seen_units: set[str] = set()
    for idx, entry in enumerate(data["units"]):
        if not isinstance(entry, dict):
            raise ValueError(f"{path}: units[{idx}] must be a table")
        unit_name = entry.get("unit")
        manager = entry.get("manager")
        unit_class = entry.get("class")
        if not isinstance(unit_name, str) or not unit_name.strip() or unit_name != unit_name.strip():
            raise ValueError(f"{path}: units[{idx}].unit must be a non-empty string")
        if unit_name in seen_units:
            raise ValueError(f"{path}: duplicate unit {unit_name!r} in [[units]]")
        seen_units.add(unit_name)
        if manager not in _VALID_UNIT_MANAGERS:
            raise ValueError(f"{path}: units[{idx}].manager invalid for {unit_name!r}: {manager!r}")
        if unit_class not in _VALID_UNIT_CLASSES:
            raise ValueError(f"{path}: units[{idx}].class invalid for {unit_name!r}: {unit_class!r}")
        timer_name = entry.get("timer")
        if unit_class == "timer_job":
            if not isinstance(timer_name, str) or not timer_name.endswith(".timer") or timer_name != timer_name.strip():
                raise ValueError(f"{path}: units[{idx}].timer invalid for timer_job {unit_name!r}: {timer_name!r}")
        rows.append(dict(entry))
    return rows


# @beacon[
#   id=oc-engine@load_watched_units,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Single-registry loader for infra-watch, status, and stopped() reading [[units]] from config/field_ownership.toml (Design §5.1 act 11): maps watchdog_daemon, continuous_service, timer_job (timer + timer_service), and timer strictly under each row's declared manager, excluding oc-infra-watch.{service,timer}.,
# ]
def load_watched_units(config_path: str | os.PathLike[str] | None = None) -> tuple[WatchedUnit, ...]:
    """Build the watched systemd unit tuple strictly from `config/field_ownership.toml` `[[units]]`."""
    rows = _load_unit_registry_rows(config_path=config_path)
    watched: list[WatchedUnit] = []
    for row in rows:
        unit_name = row["unit"]
        manager = row["manager"]
        unit_class = row["class"]
        if unit_class == "watchdog_daemon":
            entries = (WatchedUnit(unit_name, manager, "continuous_watchdog"),)
        elif unit_class == "continuous_service":
            entries = (WatchedUnit(unit_name, manager, "continuous_service"),)
        elif unit_class == "timer_job":
            entries = (
                WatchedUnit(row["timer"], manager, "timer"),
                WatchedUnit(unit_name, manager, "timer_service"),
            )
        else:  # unit_class == "timer"
            entries = (WatchedUnit(unit_name, manager, "timer"),)
        for item in entries:
            if item.name not in SELF_INFRA_UNITS:
                watched.append(item)
    return tuple(watched)


WATCHED_UNITS: tuple[WatchedUnit, ...] = load_watched_units()
WATCHDOG_DAEMONS: frozenset[str] = frozenset(
    u.name for u in WATCHED_UNITS if u.kind == "continuous_watchdog"
)
TIMER_JOB_SERVICES: frozenset[str] = frozenset(
    u.name for u in WATCHED_UNITS if u.kind == "timer_service"
) | frozenset({f"{INFRA_WATCH}.service"})


def _at(ts: float | None) -> str:
    return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC") if ts else "never"


def _load_provider_catalog(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Load the one declared provider catalog (`config/allocator-providers.json`), failing loudly if corrupt/unreadable."""
    import allocator_providers

    target = allocator_providers.DATA_PATH if path is None else Path(os.fspath(path))
    return allocator_providers.load_provider_data(target)


# ---------------------------------------------------------------------------------------------- units & install

def unit_text(
    name: str = f"{UNIT}.service",
    *,
    user: str | None = None,
    home: str | None = None,
    uid: int | None = None,
) -> str:
    """Render one declared Unit 4 template substituting @OC_SH@, @USER@, @HOME@, @REPO@, and @UID@."""
    entry = pwd.getpwuid(os.getuid())
    eff_user = entry.pw_name if user is None else user
    eff_home = entry.pw_dir if home is None else home
    eff_uid = os.getuid() if uid is None else int(uid)
    return (
        (HERE / "systemd" / name)
        .read_text(encoding="utf-8")
        .replace("@OC_SH@", str(stable_entry("scripts/oc.sh", origin=__file__)))
        .replace("@USER@", eff_user)
        .replace("@HOME@", eff_home)
        .replace("@REPO@", str(stable_entry("", origin=__file__)))
        .replace("@UID@", str(eff_uid))
    )


# @beacon[
#   id=oc-engine@install_commands,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Build installation commands for all 17 unit files, including the root boot pin, non-enabled Claude host template and non-enabled OpenCode unit, or only selected files with daemon-reload and no enable. Verify all 6 timers against the system registry with zero sudoers preflight; full installation enables the boot pin before the engine and timers and reads the pin back.,
# ]
def install_commands(
    unit_dir: Path = UNIT_DIR,
    *,
    config_path: str | os.PathLike[str] | None = None,
    unit_names: Sequence[str] | None = None,
) -> list[list[str]]:
    """Install all 17 unit files or an explicit selection after verifying timer rows in `[[units]]`.

    Selected-only installation writes only the named files and runs daemon-reload, never enabling any unit.
    A full install includes the Claude host template and OpenCode unit without enabling them and enables the root cgroup-namespace
    boot pin with `enable --now` immediately after daemon-reload, before enabling the engine service and timers.
    A fresh install writes the pin; an already-active oneshot is left as it is, so the pin never disappears
    during an install. The install verb then reads the pin back and exits 2 on refusal.
    """
    rows = _load_unit_registry_rows(config_path=config_path)
    timer_managers = {
        row["timer"]: row["manager"]
        for row in rows
        if row["class"] == "timer_job"
    }
    for timer_name in UNIT_TIMERS:
        if timer_managers.get(timer_name) != "system":
            raise ValueError(
                f"timer {timer_name!r} must be declared with manager='system' in config/field_ownership.toml [[units]]"
            )
    commands: list[list[str]] = []
    for name in UNITS if unit_names is None else unit_names:
        target = unit_dir / name
        commands.append(["sudo", "-n", "tee", str(target)])
        commands.append(["sudo", "-n", "chmod", "0644", str(target)])
    commands.append(["sudo", "-n", "systemctl", "daemon-reload"])
    if unit_names is not None:
        return commands
    return commands + [
        ["sudo", "-n", "systemctl", "enable", "--now", NS_PIN_UNIT],
        ["sudo", "-n", "systemctl", "enable", f"{UNIT}.service"],
        *(["sudo", "-n", "systemctl", "enable", "--now", timer_name] for timer_name in UNIT_TIMERS),
    ]


# @beacon[
#   id=oc-engine@unit_state,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Read live systemd unit properties via systemctl show on the unit's owner manager (system or --user, inheriting installed XDG_RUNTIME_DIR with zero code fallback and zero built-in timeout): returns exact LoadState, UnitFileState, ActiveState, SubState, Result, NRestarts, InvocationID (empty -> None), MainPID, requested ControlGroup (empty or absent -> None), ExecMainCode, and ExecMainStatus (absent/0 -> None), or ok=False with error on read failure.,
# ]
def unit_state(
    name: str = f"{UNIT}.service",
    *,
    user: bool = False,
    properties: Sequence[str] = SHOWN,
    run: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Read live systemd properties, including ControlGroup when requested, on the owner manager with no timeout."""
    cmd = ["systemctl", *(["--user"] if user else []), "show"]
    for prop in properties:
        cmd.extend(["-p", prop])
    cmd.append(name)
    runner = subprocess.run if run is None else run
    try:
        done = runner(cmd, capture_output=True, text=True)
        if done.returncode != 0:
            detail = (done.stderr or done.stdout or "").strip()[:240] or f"exit {done.returncode}"
            return {
                "ok": False,
                "unit": name,
                "manager": "user" if user else "system",
                "error": detail,
                "command": cmd,
            }
    except (OSError, subprocess.SubprocessError) as error:
        return {
            "ok": False,
            "unit": name,
            "manager": "user" if user else "system",
            "error": f"{type(error).__name__}: {error}"[:240],
            "command": cmd,
        }

    seen: dict[str, str] = {}
    for raw_line in (done.stdout or "").splitlines():
        if "=" in raw_line:
            k, v = raw_line.split("=", 1)
            seen[k.strip()] = v.strip()

    restarts_raw = seen.get("NRestarts", "")
    main_raw = seen.get("MainPID", "")
    inv_raw = seen.get("InvocationID", "")
    exec_code_raw = seen.get("ExecMainCode", "")
    exec_status_raw = seen.get("ExecMainStatus", "")
    exec_main_code = exec_code_raw if (exec_code_raw and exec_code_raw != "0") else None
    exec_main_status = (
        exec_status_raw
        if (exec_status_raw and not (exec_status_raw == "0" and exec_main_code is None))
        else None
    )
    return {
        "ok": True,
        "unit": name,
        "manager": "user" if user else "system",
        "load_state": seen.get("LoadState") or None,
        "unit_file_state": seen.get("UnitFileState") or None,
        "active_state": seen.get("ActiveState") or None,
        "sub_state": seen.get("SubState") or None,
        "result": seen.get("Result") or None,
        "n_restarts": int(restarts_raw) if restarts_raw.isdigit() else None,
        "invocation_id": inv_raw if inv_raw else None,
        "main_pid": int(main_raw) if main_raw.isdigit() and int(main_raw) > 0 else None,
        "control_group": seen.get("ControlGroup") or None,
        "exec_main_code": exec_main_code,
        "exec_main_status": exec_main_status,
        "command": cmd,
    }


def _launch_engine_notice_pass(
    message_id: int,
    *,
    claims: int = 0,
    launch_unit: Callable[[list[str]], Any] | None = None,
    halt_lock_path: Path | str | None = None,
    oc_sh: Path | str | None = None,
) -> tuple[bool, list[str], str | None]:
    """Explicitly launch the core pass unit for a committed `oc-engine.service` notice (Design §3.15.4)."""
    from engine.msg.store import build_pass_unit_cmd
    from engine.msg.worker import DEFAULT_HALT_LOCK

    lock_path = DEFAULT_HALT_LOCK if halt_lock_path is None else halt_lock_path
    cmd = build_pass_unit_cmd(
        int(message_id),
        int(claims) + 1,
        halt_incident=None,
        halt_lock_path=lock_path,
        oc_sh=oc_sh,
    )
    runner = subprocess.run if launch_unit is None else launch_unit
    try:
        done = runner(cmd, capture_output=True, text=True) if launch_unit is None else runner(cmd)
    except (OSError, subprocess.SubprocessError) as err:
        detail = f"{type(err).__name__}: {err}"
        print(f"oc-engine pass launch failed for M-{message_id}: {detail}", file=sys.stderr, flush=True)
        return False, cmd, detail

    if done is not None and getattr(done, "returncode", 0) != 0:
        detail = ((getattr(done, "stderr", "") or getattr(done, "stdout", "") or "").strip()[:240]
                  or f"exit {done.returncode}")
        print(f"oc-engine pass launch refused for M-{message_id}: {detail}", file=sys.stderr, flush=True)
        return False, cmd, detail
    return True, cmd, None


# ---------------------------------------------------------------------------------------------- stop-pass (U4-P17)

def _display_pass_unit_state(unit_name: str, *, run: Callable[..., Any] | None = None) -> dict[str, Any]:
    obs = unit_state(unit_name, user=True, properties=("ActiveState", "SubState"), run=run)
    if not obs.get("ok"):
        return {"unit": unit_name, "active_state": None, "sub_state": None, "error": obs.get("error")}
    return {"unit": unit_name, "active_state": obs.get("active_state"), "sub_state": obs.get("sub_state")}


# @beacon[
#   id=oc-engine@stop_pass,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=U4-P17 pidfd-bound stop-pass: reads Room.message (refuses not_passing), binds claim witness outside SQLite (boot_id, pidfd_open, /proc/<pid>/stat field 22 under open fd -> witness_gone only on positive OS answers, witness_not_known on unreadable/refused), admits role:primary caller + unchanged claim and sends SIGKILL via pidfd_send_signal inside BEGIN IMMEDIATE writing nothing to SQLite, then exits the write transaction and closes the pidfd on EVERY outcome before display-only unit state and I-9 readings.,
# ]
def stop_pass(
    store: Any,
    message_id: int | str,
    *,
    env: Mapping[str, Any] | None = None,
    proc: Path | None = None,
    boot_id_path: Path | None = None,
    pidfd_open: Callable[[int], int] | None = None,
    pidfd_send_signal: Callable[[int, int], Any] | None = None,
    close_fd: Callable[[int], Any] = os.close,
    read_unit_state: Callable[[str], dict[str, Any]] | None = None,
    read_proc: Callable[..., str] | None = None,
) -> dict[str, Any]:
    """Bind the passing claim's process witness via pidfd, admit role:primary in BEGIN IMMEDIATE, and SIGKILL."""
    from engine.msg.vocab import parse_message_id
    from engine.room import Room
    from engine.state import StateRefused, process as state_process, sessions as state_sessions

    mid = parse_message_id(message_id)
    proc_root = state_process.PROC if proc is None else Path(proc)
    boot_path = state_process.BOOT_ID_PATH if boot_id_path is None else Path(boot_id_path)
    proc_oracle = state_process.read_process if read_proc is None else read_proc
    unit_reader = _display_pass_unit_state if read_unit_state is None else read_unit_state

    ans = Room.over(store).message(mid)
    if not ans.get("ok") or not isinstance(ans.get("data"), dict):
        return {"ok": False, "outcome": "not_passing", "code": 1, "message_id": mid, "signalled": False,
                "detail": (ans.get("error") or {}).get("message") or "message not found"}
    row = ans["data"]
    if row.get("state") != "passing":
        return {"ok": False, "outcome": "not_passing", "code": 1, "message_id": mid, "signalled": False,
                "state": row.get("state")}

    claim_pid = row.get("claim_pid")
    claim_start = row.get("claim_start")
    claim_boot = row.get("claim_boot")
    claims = int(row.get("claims") or 0)
    unit_name = f"oc-pass-{mid}-{claims}"

    def _finish(outcome: str, *, ok: bool, signalled: bool, error: str | None = None) -> dict[str, Any]:
        unit_display = unit_reader(unit_name)
        i9_state = proc_oracle(claim_pid, claim_start, claim_boot, proc=proc_root, boot_id_path=boot_path)
        return {
            "ok": ok,
            "outcome": outcome,
            "code": 0 if ok else 1,
            "message_id": mid,
            "signalled": signalled,
            "error": error,
            "unit": unit_display,
            "i9_process": i9_state,
        }

    expected_start = state_process._parse_pid_start(claim_start)
    if (
        isinstance(claim_pid, bool)
        or not isinstance(claim_pid, int)
        or claim_pid <= 0
        or expected_start is None
        or not isinstance(claim_boot, str)
        or not claim_boot.strip()
    ):
        return _finish("witness_not_known", ok=False, signalled=False, error="incomplete_claim_witness")

    # Bind witness outside SQLite: boot_id -> pidfd_open -> /proc/<pid>/stat field 22 while fd stays open.
    try:
        current_boot = boot_path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError as err:
        code_name = errno.errorcode.get(err.errno, str(err.errno)) if err.errno else type(err).__name__
        return _finish("witness_not_known", ok=False, signalled=False, error=f"boot_id {code_name}: {err}")
    if not current_boot:
        return _finish("witness_not_known", ok=False, signalled=False, error="empty_boot_id")
    if current_boot != claim_boot.strip():
        return _finish("witness_gone", ok=False, signalled=False, error="boot_id_changed")

    opener = getattr(os, "pidfd_open", None) if pidfd_open is None else pidfd_open
    sender = getattr(signal, "pidfd_send_signal", None) if pidfd_send_signal is None else pidfd_send_signal
    if opener is None or sender is None:
        return _finish("witness_not_known", ok=False, signalled=False, error="ENOSYS: pidfd unavailable")

    try:
        fd = opener(claim_pid)
    except OSError as err:
        if err.errno == errno.ESRCH:
            return _finish("witness_gone", ok=False, signalled=False, error="ESRCH")
        code_name = errno.errorcode.get(err.errno, str(err.errno)) if err.errno else type(err).__name__
        return _finish("witness_not_known", ok=False, signalled=False, error=f"pidfd_open {code_name}: {err}")

    outcome = "signalled"
    ok = True
    signalled = True
    error: str | None = None
    try:
        stat_text: str | None = None
        try:
            stat_text = (proc_root / str(claim_pid) / "stat").read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            outcome, ok, signalled, error = "witness_gone", False, False, "ENOENT"
        except OSError as err:
            if err.errno == errno.ENOENT:
                outcome, ok, signalled, error = "witness_gone", False, False, "ENOENT"
            else:
                code_name = errno.errorcode.get(err.errno, str(err.errno)) if err.errno else type(err).__name__
                outcome, ok, signalled, error = "witness_not_known", False, False, f"stat {code_name}: {err}"

        if stat_text is not None:
            parsed = state_process._parse_stat(stat_text)
            if parsed is None:
                outcome, ok, signalled, error = "witness_not_known", False, False, "unparseable_stat"
            else:
                pstate_char, actual_start = parsed
                if actual_start != expected_start or pstate_char in ("Z", "X"):
                    outcome, ok, signalled, error = "witness_gone", False, False, "pid_start_or_state_mismatch"
                else:
                    # Admit role:primary and signal inside ONE BEGIN IMMEDIATE write transaction, writing NOTHING to SQLite.
                    # Record outcome locally and exit the write transaction BEFORE calling _finish(...) display reads.
                    with store.write("state") as tx:
                        try:
                            caller_row = state_sessions.check_caller(tx, env=env)
                        except StateRefused as err:
                            outcome, ok, signalled, error = (
                                "not_admitted",
                                False,
                                False,
                                f"{err.code}: {err.message}",
                            )
                        else:
                            if not state_sessions.holds(tx, caller_row["id"], "role:primary"):
                                outcome, ok, signalled, error = (
                                    "not_admitted",
                                    False,
                                    False,
                                    f"caller {caller_row['id']!r} does not hold role:primary",
                                )
                            else:
                                cur = tx.execute(
                                    "SELECT state, claim_pid, claim_start, claim_boot FROM messages WHERE id = ?",
                                    (mid,),
                                ).fetchone()
                                if (
                                    cur is None
                                    or cur["state"] != "passing"
                                    or cur["claim_pid"] != claim_pid
                                    or state_process._parse_pid_start(cur["claim_start"]) != expected_start
                                    or cur["claim_boot"] != claim_boot
                                ):
                                    outcome, ok, signalled, error = (
                                        "claim_changed",
                                        False,
                                        False,
                                        "claim_changed_before_signal",
                                    )
                                else:
                                    try:
                                        sender(fd, signal.SIGKILL)
                                    except OSError as err:
                                        if err.errno == errno.ESRCH:
                                            outcome, ok, signalled, error = (
                                                "witness_gone",
                                                False,
                                                False,
                                                "ESRCH_at_signal",
                                            )
                                        else:
                                            code_name = (
                                                errno.errorcode.get(err.errno, str(err.errno))
                                                if err.errno
                                                else type(err).__name__
                                            )
                                            outcome, ok, signalled, error = (
                                                "signal_refused",
                                                False,
                                                False,
                                                f"{code_name}: {err}",
                                            )
    finally:
        try:
            close_fd(fd)
        except OSError:
            pass

    return _finish(outcome, ok=ok, signalled=signalled, error=error)


# ---------------------------------------------------------------------------------------------- stopped (ExecStopPost)

def _normalize_exit_code(raw: Any) -> str | None:
    if raw is None:
        return None
    val = str(raw).strip().lower()
    if not val or val == "0":
        return None
    mapping = {"1": "exited", "2": "killed", "3": "dumped", "exited": "exited", "killed": "killed", "dumped": "dumped"}
    return mapping.get(val, val)


def _normalize_exit_status(raw: Any) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    val = str(raw).strip()
    if not val:
        return None
    try:
        return int(val)
    except ValueError:
        return None


def _attest_stopped_unit(
    *,
    cgroup_file: str | os.PathLike[str] | None = None,
    ns_link: str | os.PathLike[str] | None = None,
    environ: Mapping[str, Any] | None = None,
    config_path: str | os.PathLike[str] | None = None,
) -> tuple[str, str]:
    """Return `(sender, unit_name)` attested from cgroup v2 (`engine` for oc-engine.service, else `job:<unit>`)."""
    from engine import identity

    ns_path = os.fspath(identity.DEFAULT_NS_LINK if ns_link is None else ns_link)
    try:
        ns_target = os.readlink(ns_path)
    except OSError as err:
        raise identity.IdentityRefused("not_attested", f"cannot read cgroup namespace {ns_path}: {err}") from None
    identity.require_system_cgroup_ns(ns_target, ns_path)

    cg_path = Path(os.fspath(identity.DEFAULT_CGROUP_FILE if cgroup_file is None else cgroup_file))
    try:
        lines = cg_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as err:
        raise identity.IdentityRefused("not_attested", f"cannot read cgroup file {cg_path}: {err}") from None
    if len(lines) != 1:
        raise identity.IdentityRefused("not_attested", f"expected single cgroup v2 line, got {len(lines)}")
    match = identity._SYSTEM_UNIT_RE.match(lines[0])
    if match is None:
        raise identity.IdentityRefused("not_attested", f"cgroup is not a system service unit: {lines[0]!r}")
    bare_unit = match.group(1)

    env = os.environ if environ is None else environ
    found = identity._non_empty_session_vars(env)
    if found:
        raise identity.IdentityRefused("not_attested", f"session identity present in system unit {bare_unit}.service")

    unit_name = f"{bare_unit}.service"
    if bare_unit == UNIT:
        return ("engine", unit_name)
    actors = identity.load_non_session_actors(config_path=config_path)
    row = actors.get(unit_name)
    if row is None or "own_failure" not in row["acts"]:
        raise identity.IdentityRefused("not_attested", f"unit {unit_name!r} is not attested for own_failure")
    return (row["id"], unit_name)


# @beacon[
#   id=oc-engine@stopped,
#   slice_labels=opc-mail,opc-engine,opc-engine-check,
#   kind=ast,
#   comment=ExecStopPost= stop report hook (Design §3.15.3/§3.15.4 r18): reads SERVICE_RESULT, EXIT_CODE, EXIT_STATUS, INVOCATION_ID from env and cgroup-attested unit only (zero systemctl show, zero boot id), publishes non-success stops unconditionally, publishes clean exit-0 completed_run all-clears strictly for units declared class='timer_job' in config/field_ownership.toml (never watchdog_daemon or continuous_service), returns action='noop' when completed_run does not publish, and launches oc-engine.service notice pass unit explicitly.,
# ]
def stopped(
    store: Any,
    *,
    env: Mapping[str, Any] | None = None,
    cgroup_file: str | os.PathLike[str] | None = None,
    ns_link: str | os.PathLike[str] | None = None,
    config_path: str | os.PathLike[str] | None = None,
    unit_notices: Any = None,
    launch_unit: Callable[[list[str]], Any] | None = None,
    halt_lock_path: Path | str | None = None,
    oc_sh: Path | str | None = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Run as `ExecStopPost=`: publish non-success fault or timer-job clean exit-0 all-clear via `UnitNotices`."""
    eff_env = os.environ if env is None else env
    sender, unit_name = _attest_stopped_unit(
        cgroup_file=cgroup_file,
        ns_link=ns_link,
        environ=eff_env,
        config_path=config_path,
    )
    svc_result = (str(eff_env.get("SERVICE_RESULT") or "").strip()) or None
    exit_code = _normalize_exit_code(eff_env.get("EXIT_CODE"))
    exit_status = _normalize_exit_status(eff_env.get("EXIT_STATUS"))
    invocation_id = (str(eff_env.get("INVOCATION_ID") or "").strip()) or None
    now = float(clock())

    notices = unit_notices
    if notices is None:
        from engine.supervision import UnitNotices

        notices = UnitNotices

    if svc_result == "success":
        # Only units declared class = "timer_job" in config/field_ownership.toml [[units]] may clear
        # an open fault from ExecStopPost= clean exit-0. Both watchdog_daemon and continuous_service
        # (including oc-phone-links.service) NEVER clear on stop; signal kills or absent exit facts NEVER clear.
        timer_job_names = frozenset(
            row["unit"] for row in _load_unit_registry_rows(config_path=config_path) if row["class"] == "timer_job"
        )
        if unit_name not in timer_job_names or exit_code != "exited" or exit_status != 0:
            return {
                "ok": True,
                "code": 0,
                "unit": unit_name,
                "sender": sender,
                "action": "noop",
                "service_result": svc_result,
                "exit_code": exit_code,
                "exit_status": exit_status,
                "invocation_id": invocation_id,
            }
        # Timer-driven job clean exit 0 writes all-clear strictly if a fault is open (r18 D4-21 (s);
        # Tolerated: a script that traps SIGTERM and exits 0 records an all-clear · accepted under [ap:95BZJ7]).
        fact: dict[str, Any] = {
            "manager": "system",
            "unit": unit_name,
            "meaning": "all_clear",
            "reason": "completed_run",
            "source": "completed_run",
            "sender": sender,
            "invocation_id": invocation_id,
            "service_result": svc_result,
            "exit_code": exit_code,
            "exit_status": exit_status,
            "active_state": None,
            "sub_state": None,
            "error_code": None,
            "native_facts_json": None,
            "observed_at": now,
        }
        with store.write(("state", "supervision")) as tx:
            res = notices.completed_run(tx, fact)
        published = bool(res.get("published")) if isinstance(res, Mapping) else False
        return {
            "ok": True,
            "code": 0,
            "unit": unit_name,
            "sender": sender,
            "action": "all_clear" if published else "noop",
            "result": res,
        }

    # Non-success stop publishes unconditionally (r18 §3.15.4: no equal-cause dedup, no boot id, no revision drop).
    fault_fact: dict[str, Any] = {
        "manager": "system",
        "unit": unit_name,
        "meaning": "fault",
        "reason": "execution_failed",
        "source": "stop",
        "sender": sender,
        "invocation_id": invocation_id,
        "service_result": svc_result,
        "exit_code": exit_code,
        "exit_status": exit_status,
        "active_state": None,
        "sub_state": None,
        "error_code": None,
        "native_facts_json": None,
        "observed_at": now,
    }
    with store.write(("state", "supervision")) as tx:
        res = notices.stopped(tx, fault_fact)

    launch_ok = True
    launch_cmd: list[str] | None = None
    launch_err: str | None = None
    msg_id = res.get("message_id") if isinstance(res, Mapping) else None
    if unit_name == f"{UNIT}.service" and msg_id is not None:
        launch_ok, launch_cmd, launch_err = _launch_engine_notice_pass(
            int(msg_id),
            claims=0,
            launch_unit=launch_unit,
            halt_lock_path=halt_lock_path,
            oc_sh=oc_sh,
        )
    return {
        "ok": launch_ok,
        "code": 0 if launch_ok else 1,
        "unit": unit_name,
        "sender": sender,
        "action": "fault",
        "result": res,
        "message_id": msg_id,
        "launch_cmd": launch_cmd,
        "launch_error": launch_err,
    }


# ---------------------------------------------------------------------------------------------- alert (OnFailure)

# @beacon[
#   id=oc-engine@alert,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=OnFailure= final-failure escalation handler (job:oc-engine-alert, U4-P10 duty 1): reads MONITOR_* environment variables only (zero systemctl show), sends one keyed Mail notice to role:primary (unit-final:system:<unit>:<MONITOR_INVOCATION_ID> or unit-final-unknown:<own INVOCATION_ID>, failing loudly if own INVOCATION_ID is also absent), and launches that notice's own pass unit explicitly (exiting non-zero on launch refusal).,
# ]
def alert(
    store: Any,
    *,
    env: Mapping[str, Any] | None = None,
    launch_unit: Callable[[list[str]], Any] | None = None,
    halt_lock_path: Path | str | None = None,
    oc_sh: Path | str | None = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Send final-failure `notice` from `MONITOR_*` environment vars only and launch its own pass unit."""
    from engine.msg.store import Mail

    eff_env = os.environ if env is None else env
    monitor_unit = (str(eff_env.get("MONITOR_UNIT") or "").strip()) or None
    monitor_inv = (str(eff_env.get("MONITOR_INVOCATION_ID") or "").strip()) or None
    monitor_result = (str(eff_env.get("MONITOR_SERVICE_RESULT") or "").strip()) or None
    monitor_exit_code = _normalize_exit_code(eff_env.get("MONITOR_EXIT_CODE"))
    monitor_exit_status = _normalize_exit_status(eff_env.get("MONITOR_EXIT_STATUS"))
    own_inv = (str(eff_env.get("INVOCATION_ID") or "").strip()) or None

    if monitor_inv is not None:
        unit_label = monitor_unit or f"{UNIT}.service"
        key = f"unit-final:system:{unit_label}:{monitor_inv}"
        body = (
            f"Final failure escalation for {unit_label} (manager=system): "
            f"MONITOR_INVOCATION_ID={monitor_inv}, "
            f"MONITOR_SERVICE_RESULT={monitor_result or 'not known'}, "
            f"MONITOR_EXIT_CODE={monitor_exit_code or 'not known'}, "
            f"MONITOR_EXIT_STATUS={monitor_exit_status if monitor_exit_status is not None else 'not known'}."
        )
    else:
        if own_inv is None:
            msg = "oc-engine-alert: MONITOR_INVOCATION_ID and own INVOCATION_ID are both absent; refusing timestamp key"
            print(msg, file=sys.stderr, flush=True)
            return {"ok": False, "code": 1, "error": "missing_own_invocation_id", "detail": msg}
        key = f"unit-final-unknown:{own_inv}"
        body = (
            f"Final failure escalation for {monitor_unit or f'{UNIT}.service'}: "
            "failed run is not known (systemd invoked oc-engine-alert.service without MONITOR_INVOCATION_ID; "
            f"MONITOR_SERVICE_RESULT={monitor_result or 'not known'}, "
            f"MONITOR_EXIT_CODE={monitor_exit_code or 'not known'}, "
            f"MONITOR_EXIT_STATUS={monitor_exit_status if monitor_exit_status is not None else 'not known'})."
        )

    print(body, file=sys.stderr, flush=True)
    row, created = Mail(store, clock=clock).send(
        kind="notice",
        to="role:primary",
        key=key,
        body=body,
        delivery="steer",
        wake="now",
        attested_actor=True,
        act="notice",
        env=eff_env,
    )
    msg_id = int(row["id"])
    launch_ok, launch_cmd, launch_err = _launch_engine_notice_pass(
        msg_id,
        claims=int(row["claims"]),
        launch_unit=launch_unit,
        halt_lock_path=halt_lock_path,
        oc_sh=oc_sh,
    )
    return {
        "ok": launch_ok,
        "code": 0 if launch_ok else 1,
        "key": key,
        "message_id": msg_id,
        "created": created,
        "body": body,
        "monitor_invocation_id": monitor_inv,
        "launch_cmd": launch_cmd,
        "launch_error": launch_err,
    }


# ---------------------------------------------------------------------------------------------- infra-watch

def _classify_watched_unit(
    wunit: WatchedUnit,
    obs: Mapping[str, Any],
    *,
    now: float,
) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
    """Classify one `systemctl show` observation into `(action, current_fact, final_fact)` per Design §3.15.4."""
    base_fact: dict[str, Any] = {
        "manager": wunit.manager,
        "unit": wunit.name,
        "source": "watch",
        "sender": "job:oc-infra-watch",
        "invocation_id": obs.get("invocation_id"),
        "service_result": obs.get("result"),
        "exit_code": _normalize_exit_code(obs.get("exec_main_code")),
        "exit_status": _normalize_exit_status(obs.get("exec_main_status")),
        "active_state": obs.get("active_state"),
        "sub_state": obs.get("sub_state"),
        "error_code": None,
        "native_facts_json": None,
        "observed_at": now,
    }

    if not obs.get("ok"):
        fault = {
            **base_fact,
            "meaning": "fault",
            "reason": "read_unavailable",
            "invocation_id": None,
            "service_result": None,
            "exit_code": None,
            "exit_status": None,
            "active_state": None,
            "sub_state": None,
            "error_code": str(obs.get("error") or "systemctl_read_failed"),
        }
        return ("read_unavailable", fault, None)

    load_state = obs.get("load_state")
    active_state = obs.get("active_state")
    result_val = obs.get("result")

    if load_state == "not-found":
        return ("fault", {**base_fact, "meaning": "fault", "reason": "unit_missing"}, None)
    if load_state == "masked":
        return ("fault", {**base_fact, "meaning": "fault", "reason": "unit_masked"}, None)

    # Transitional states open and close NOTHING (never judged).
    if active_state in TRANSITIONAL_STATES:
        return ("transitional", None, None)

    if wunit.kind == "continuous_watchdog":
        if active_state == "failed":
            fault = {**base_fact, "meaning": "fault", "reason": "execution_failed"}
            final_fact = {**fault, "final_escalation": True}
            return ("fault", fault, final_fact)
        if active_state == "inactive":
            return ("fault", {**base_fact, "meaning": "fault", "reason": "continuous_inactive"}, None)
        # ActiveState=active NEVER writes an all-clear for watchdog-supervised continuous daemons.
        return ("noop", None, None)

    if wunit.kind == "continuous_service":
        if active_state == "failed":
            fault = {**base_fact, "meaning": "fault", "reason": "execution_failed"}
            final_fact = {**fault, "final_escalation": True}
            return ("fault", fault, final_fact)
        if active_state == "inactive":
            return ("fault", {**base_fact, "meaning": "fault", "reason": "continuous_inactive"}, None)
        if active_state == "active":
            return ("all_clear", {**base_fact, "meaning": "all_clear", "reason": "active"}, None)
        return ("noop", None, None)

    if wunit.kind == "timer":
        if active_state == "active":
            return ("all_clear", {**base_fact, "meaning": "all_clear", "reason": "active"}, None)
        if active_state == "failed":
            fault = {**base_fact, "meaning": "fault", "reason": "execution_failed"}
            final_fact = {**fault, "final_escalation": True}
            return ("fault", fault, final_fact)
        return ("fault", {**base_fact, "meaning": "fault", "reason": "timer_inactive"}, None)

    if wunit.kind == "timer_service":
        if active_state == "failed":
            detail = "killed at its deadline" if result_val == "timeout" else None
            fault = {
                **base_fact,
                "meaning": "fault",
                "reason": "execution_failed",
                **({"detail": detail} if detail else {}),
            }
            final_fact = {**fault, "final_escalation": True}
            return ("fault", fault, final_fact)
        # Timer-driven job .service: inactive/activating/Result=success/empty post-reboot InvocationID
        # open and close NOTHING (all-clear comes strictly from its own exit-0 stop hook).
        return ("noop", None, None)

    return ("noop", None, None)


# @beacon[
#   id=oc-engine@infra_watch,
#   slice_labels=opc-mail,opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Declared-unit infrastructure watch (job:oc-infra-watch, U4-P10 duty 2, Design §5.1 act 11 / §3.15.4): reads [[units]] from config/field_ownership.toml via load_watched_units(), calls systemctl show with zero timeout on each unit's declared manager (never reading its own unit), never judges transitional states, never clears watchdog daemons or timer-job services from state reads, calls locked UnitNotices.observe/final_failure, and launches pass units for oc-engine.service notices.,
# ]
def infra_watch(
    store: Any,
    *,
    units: Sequence[WatchedUnit] | None = None,
    config_path: str | os.PathLike[str] | None = None,
    read_unit: Callable[[str, bool], dict[str, Any]] | None = None,
    unit_notices: Any = None,
    launch_unit: Callable[[list[str]], Any] | None = None,
    halt_lock_path: Path | str | None = None,
    oc_sh: Path | str | None = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Observe declared units from `config/field_ownership.toml` `[[units]]` and publish changes via `UnitNotices`."""
    eff_units = load_watched_units(config_path=config_path) if units is None else units
    for wunit in eff_units:
        if wunit.name in SELF_INFRA_UNITS:
            raise ValueError(f"infra-watch must never read its own unit: {wunit.name}")

    notices = unit_notices
    if notices is None:
        from engine.supervision import UnitNotices

        notices = UnitNotices

    reader = (
        (lambda name, is_user: unit_state(name, user=is_user, properties=INFRA_WATCH_PROPERTIES))
        if read_unit is None
        else read_unit
    )

    now = float(clock())
    observations: list[dict[str, Any]] = []
    published: list[dict[str, Any]] = []
    launch_failures: list[dict[str, Any]] = []

    for wunit in eff_units:
        obs = reader(wunit.name, wunit.manager == "user")
        action, fact, final_fact = _classify_watched_unit(wunit, obs, now=now)
        rec: dict[str, Any] = {
            "unit": wunit.name,
            "manager": wunit.manager,
            "kind": wunit.kind,
            "action": action,
            "observation": obs,
        }

        if fact is not None:
            with store.write(("state", "supervision")) as tx:
                res = notices.observe(tx, fact)
            rec["notice_result"] = res
            msg_id = res.get("message_id") if isinstance(res, Mapping) else None
            was_published = bool(res.get("published", msg_id is not None)) if isinstance(res, Mapping) else False
            if was_published and msg_id is not None:
                published.append({"unit": wunit.name, "message_id": int(msg_id), "meaning": fact["meaning"]})
                if wunit.name == f"{UNIT}.service":
                    ok, cmd, err = _launch_engine_notice_pass(
                        int(msg_id),
                        claims=0,
                        launch_unit=launch_unit,
                        halt_lock_path=halt_lock_path,
                        oc_sh=oc_sh,
                    )
                    if not ok:
                        launch_failures.append({"unit": wunit.name, "message_id": int(msg_id), "cmd": cmd, "error": err})

            # Separate final escalation on ActiveState=failed (only when fault head was newly published/opened).
            if final_fact is not None and was_published:
                with store.write(("state", "supervision")) as tx:
                    final_res = notices.final_failure(tx, {**final_fact, "fault_message_id": msg_id})
                rec["final_result"] = final_res
                f_msg_id = final_res.get("message_id") if isinstance(final_res, Mapping) else None
                f_pub = bool(final_res.get("published", f_msg_id is not None)) if isinstance(final_res, Mapping) else False
                if f_pub and f_msg_id is not None:
                    published.append({"unit": wunit.name, "message_id": int(f_msg_id), "meaning": "final_failure"})
                    if wunit.name == f"{UNIT}.service":
                        ok, cmd, err = _launch_engine_notice_pass(
                            int(f_msg_id),
                            claims=0,
                            launch_unit=launch_unit,
                            halt_lock_path=halt_lock_path,
                            oc_sh=oc_sh,
                        )
                        if not ok:
                            launch_failures.append(
                                {"unit": wunit.name, "message_id": int(f_msg_id), "cmd": cmd, "error": err}
                            )

        observations.append(rec)

    ok_overall = len(launch_failures) == 0
    return {
        "ok": ok_overall,
        "code": 0 if ok_overall else 1,
        "observed": len(observations),
        "observations": observations,
        "published": published,
        "launch_failures": launch_failures,
    }


# ---------------------------------------------------------------------------------------------- status, capture, restart

def _probe_loopback(name: str, host: str, port: int, *, timeout: float = PROBE_TIMEOUT_S) -> dict[str, Any]:
    """Display-only TCP loopback probe: timeout reports 'not known', never healthy or down."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return {"name": name, "target": f"{host}:{port}", "state": "reachable"}
    except (TimeoutError, socket.timeout):
        return {"name": name, "target": f"{host}:{port}", "state": "not known", "detail": "timeout"}
    except OSError as err:
        return {"name": name, "target": f"{host}:{port}", "state": "refused", "detail": str(err)[:160]}


# @beacon[
#   id=oc-engine@status,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Live display-only status (U4-P17): reads systemctl show ActiveState/SubState/Result/NRestarts/InvocationID for oc-engine.service and watched units plus loopback probes (timeout -> not known), with zero heartbeat or freshness fields.,
# ]
def status(
    as_json: bool = False,
    *,
    config_path: str | os.PathLike[str] | None = None,
    read_unit: Callable[[str, bool], dict[str, Any]] | None = None,
    probe: Callable[[str, str, int], dict[str, Any]] | None = None,
) -> int:
    """Print live systemd state for `oc-engine.service` and declared `[[units]]` plus loopback probes."""
    reader = (lambda name, is_user: unit_state(name, user=is_user)) if read_unit is None else read_unit
    prober = _probe_loopback if probe is None else probe

    engine_unit = reader(f"{UNIT}.service", False)
    watched_list = load_watched_units(config_path=config_path)
    watched = [reader(u.name, u.manager == "user") for u in watched_list if u.name != f"{UNIT}.service"]
    probes = [prober(name, host, port) for name, host, port in LOOPBACK_PROBES]

    payload = {
        "schema": "engine-status/2",
        "unit": engine_unit,
        "watched": watched,
        "probes": probes,
    }
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=1))
    else:
        if engine_unit.get("ok"):
            print(
                f"Unit: {UNIT}.service · active={engine_unit.get('active_state')} "
                f"sub={engine_unit.get('sub_state')} result={engine_unit.get('result')} "
                f"restarts={engine_unit.get('n_restarts')} invocation={engine_unit.get('invocation_id') or 'none'}"
            )
        else:
            print(f"Unit: {UNIT}.service · not known ({engine_unit.get('error')})")
        for item in probes:
            detail = f" ({item['detail']})" if item.get("detail") else ""
            print(f"Probe: {item['name']} ({item['target']}) · {item['state']}{detail}")
        faults = [
            w for w in watched
            if not w.get("ok") or w.get("active_state") == "failed" or w.get("load_state") in ("not-found", "masked")
        ]
        print(f"Watched: {len(watched)} unit(s) read live ({len(faults)} fault/unreadable)")
        for w in faults:
            if not w.get("ok"):
                print(f"  {w['unit']}: not known ({w.get('error')})")
            else:
                print(
                    f"  {w['unit']}: load={w.get('load_state')} active={w.get('active_state')} "
                    f"sub={w.get('sub_state')} result={w.get('result')}"
                )
    return 0 if engine_unit.get("ok") and engine_unit.get("active_state") == "active" else 2


def capture_keeper(
    why: str,
    *,
    read_unit: Callable[[str, bool], dict[str, Any]] | None = None,
    **take_kwargs: Any,
) -> dict[str, Any]:
    """Capture stacks from the live `oc-engine.service` MainPID via 8-step pidfd `engine.capture.take`."""
    from engine import capture

    reader = (lambda name, is_user: unit_state(name, user=is_user)) if read_unit is None else read_unit
    unit = reader(f"{UNIT}.service", False)
    facts = {
        "unit": {
            k: unit.get(k)
            for k in ("active_state", "sub_state", "result", "main_pid", "invocation_id", "error")
            if unit.get(k) is not None
        }
    }
    if "read_main_pid" not in take_kwargs and read_unit is not None:
        def _read_main_pid() -> int:
            obs = reader(f"{UNIT}.service", False)
            if not obs.get("ok"):
                raise capture.CaptureBindingError(
                    capture.CAPTURE_NO_MAIN_PID,
                    f"systemctl show {UNIT}.service failed: {obs.get('error') or 'unknown'}",
                )
            pid = obs.get("main_pid")
            if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
                raise capture.CaptureBindingError(
                    capture.CAPTURE_NO_MAIN_PID,
                    f"{UNIT}.service has no live MainPID ({pid!r})",
                )
            return pid

        take_kwargs["read_main_pid"] = _read_main_pid
    return capture.take(why=why, facts=facts, **take_kwargs)


# @beacon[
#   id=oc-engine@restart,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=oc.sh engine restart (U4-P17, F5 §3.15.3:50): captures keeper stacks first, invokes synchronous sudo -n systemctl restart oc-engine.service capturing systemd's exit/job result with zero timeout or poll loop, then reads live systemd ActiveState/SubState/Result/MainPID/InvocationID once and records it in capture.json.,
# ]
def restart(
    *,
    run: Callable[..., Any] | None = None,
    read_unit: Callable[[str, bool], dict[str, Any]] | None = None,
    take_capture: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Capture first, then synchronous `sudo -n systemctl restart oc-engine.service` with zero poll or wait clock."""
    from engine import capture

    captured = capture_keeper("restart", read_unit=read_unit) if take_capture is None else take_capture("restart")
    command = ["sudo", "-n", "systemctl", "restart", f"{UNIT}.service"]
    runner = subprocess.run if run is None else run
    try:
        done = runner(command, capture_output=True, text=True)
        detail = " ".join(((done.stderr or "") + " " + (done.stdout or "")).split())[:300] or None
        restarted: dict[str, Any] = {
            "ok": done.returncode == 0,
            "returncode": int(done.returncode),
            "command": " ".join(command),
            "detail": detail,
        }
    except (OSError, subprocess.SubprocessError) as error:
        restarted = {
            "ok": False,
            "returncode": None,
            "command": " ".join(command),
            "detail": f"{type(error).__name__}: {error}"[:300],
        }

    reader = (lambda name, is_user: unit_state(name, user=is_user)) if read_unit is None else read_unit
    after = reader(f"{UNIT}.service", False)
    restarted["unit"] = after
    restarted["ready_note"] = "activating (not yet ready)" if after.get("active_state") == "activating" else None
    capture.record(captured, restart=restarted)
    return {"capture": captured, "restart": restarted}


def restart_words(result: Mapping[str, Any]) -> str:
    """Concise operator summary of capture + synchronous restart result + live systemd reading."""
    from engine import capture

    lines = [capture.summary(result["capture"])]
    done = result.get("restart")
    if done is not None:
        rc = done.get("returncode")
        rc_tag = f" [exit {rc}]" if rc is not None else ""
        lines.append(
            f"Restarted ({done['command']}{rc_tag})."
            if done.get("ok")
            else f"⚠️ {UNIT} NOT restarted ({done['command']}{rc_tag}): {done.get('detail') or 'failed'}"
        )
        u = done.get("unit") or {}
        if u.get("ok"):
            note = f" · {done['ready_note']}" if done.get("ready_note") else ""
            lines.append(
                f"Unit: active={u.get('active_state')} sub={u.get('sub_state')} "
                f"result={u.get('result')} main_pid={u.get('main_pid')} "
                f"invocation={u.get('invocation_id') or 'none'}{note}"
            )
        else:
            lines.append(f"Unit: not known ({u.get('error')})")
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------- daily pass (act 5)

def daily_dir() -> Path:
    """Run folder root for daily passes (`daily/DP-<UTC stamp>/`), beside the engine store."""
    from engine.store import default_path

    return default_path().parent / "daily"


def _booted() -> float | None:
    try:
        return time.time() - float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return None


# @beacon[
#   id=oc-engine@daily_brief,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Build the Destination 2 act-5 daily pass first message with canonical stable_entry paths, live systemd/Room checks, landed-vs-live drift inspection, and closing stop --close instruction (zero folder scan, heartbeat, or episode memory reads).,
# ]
def daily_brief(run: str, folder: Path, now: float, booted: float | None) -> str:
    """Compose the daily pass's first input (ends with `stop --close` instruction per Design §5.1 act 5)."""
    repo = stable_entry("", origin=__file__)
    scripts = repo / "scripts"
    oc = f"bash {stable_entry('scripts/oc.sh', origin=__file__)}"
    return "\n".join(
        [
            f"Daily pass {run} · run folder {folder}",
            f"Now {_at(now)}" + (f"; this machine booted {_at(booted)}" if booted else "") + ".",
            f"Run every oc_* command as {oc} ‹name›; never python on a script.",
            "",
            "Dan ([ap:ZHTJD0], 2026-12-03): \"just be smart, be smart, be smart. Just look to make sure: "
            "the system is up, that it's documented; the documentation is consistent with the scripts; "
            "the scripts are consistent with the files on disk; the files on disk are consistent with "
            "the databases\" … \"if there are sentinel files listed, they actually exist on disk.\"",
            "",
            "## Where to look",
            "1. Read ✅ A HEALTHY SYSTEM [ap:813C0E] whole; check live unit state via "
            f"`{oc} engine status` and `systemctl list-timers --all` / `systemctl --user list-timers --all`.",
            "2. Check non-systemd / Windows components through their own status commands: OpenCode, "
            "payload proxy, Manager App, Claude host, NEXUS daemon, and Windows Task Scheduler tasks.",
            f"3. Compare documentation, scripts ({scripts}), unit templates ({scripts / 'systemd'}), "
            "installed units, databases, sentinels, Git repos, and archives for drift.",
            "",
            "## Rules & Finish",
            "- You may fix documentation only, never a script; tell the inbox once for real script defects.",
            f"- Write your report to {folder / 'report.md'}.",
            "- This is an act-5 scheduled session with Dan's one-hour bounded-job cutoff ([ap:MGS0KW]).",
            f"- End your handled input with `{oc} card --done --covers M-<id> --close` (stop --close), then end your turn.",
        ]
    )


# @beacon[
#   id=oc-engine@_default_start_daily_seat,
#   slice_labels=opc-engine-check,opc-seat-lifecycle,
#   kind=ast,
#   comment=Start one admitted daily seat through dispatch_two_tx with the explicit run folder on every engine, preserving job attestation, chooser policy and the closing-stop brief.,
# ]
def _default_start_daily_seat(
    *,
    store: Any,
    run_id: str,
    folder: Path,
    brief_text: str,
    env: Mapping[str, Any] | None,
    catalog: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Start one daily session through Unit 2's act-5 `oc_seat.dispatch_two_tx` (`started_by_job='job:oc-engine-daily'`)."""
    import oc_seat
    import oc_seat_posture
    from engine.room import Room

    room = Room.over(store)
    eff_catalog = _load_provider_catalog() if catalog is None else catalog
    choice = oc_seat_posture.choose_seat(
        role="worker",
        program=None,
        agent=DAILY_SEAT.get("agent"),
        model=DAILY_SEAT["model"],
        variant=DAILY_SEAT["effort"],
        neon_allowed=False,
        ladder=None,
        room=room,
        catalog=eff_catalog,
    )
    engine = oc_seat._route_once(choice.agent, choice.model)
    validated = oc_seat._validate_engine_launch_choice(
        engine,
        agent=choice.agent,
        model=choice.model,
        variant=choice.variant,
    )
    eff_model = validated["canonical_model"] if engine in ("claude", "antigravity") else choice.model
    eff_req_model = validated["canonical_model"]
    eff_effort = validated["effort"] if engine in ("claude", "antigravity") else choice.variant
    eff_agent = validated.get("agent") or choice.agent
    eff_cwd = str(folder)
    eff_prompt = oc_seat._compose_system_prompt(engine, mode="quick", agent=eff_agent)
    return oc_seat.dispatch_two_tx(
        store=store,
        room=room,
        engine=engine,
        role="worker",
        program=None,
        socket=None,
        body=brief_text,
        m1_key=f"engine-daily:{run_id}",
        delivery="steer",
        parent=None,
        model=eff_model,
        requested_model=eff_req_model,
        requested_ladder=choice.ladder,
        requested_rung=choice.rung,
        variant=eff_effort,
        title=f"Daily pass {run_id}",
        agent=eff_agent,
        row="MGR_TOOL",
        target=DAILY_SEAT["context_target"],
        no_auto_resume=True,
        close_on_done=1,
        no_wait=True,
        env=env,
        attested_job_start=True,
        catalog=eff_catalog,
        cwd=eff_cwd,
        system_prompt=eff_prompt,
    )


# @beacon[
#   id=oc-engine@daily,
#   slice_labels=opc-engine,opc-addressing,opc-engine-check,
#   kind=ast,
#   comment=oc.sh engine daily (U4-P10 duty 4, Design §5.1 act 5): without --direct delegates to systemctl start oc-engine-daily.service so the unit attests job:oc-engine-daily; --direct reads active daily sessions solely via Room.active_sessions(live=False) for Dan's 1-hour no-data-loss cutoff ([ap:MGS0KW]) via sessions.request_close (reading generation in-tx via Room.session, guarding changed, delegating engine stop outside SQLite tx to shared oc_seat._stop_session_engine, and sending committed-fact primary notice), delegates daily concurrency admission strictly to core I-16 sessions.start (zero private sessions SQL scan), and starts one session with parent=NULL and brief ending in stop --close.,
# ]
def daily(
    now: float | None = None,
    *,
    dry_run: bool = False,
    direct: bool = False,
    store: Any = None,
    run_systemctl: Callable[..., Any] | None = None,
    start_seat: Callable[..., dict[str, Any]] | None = None,
    close_engine: Callable[[Mapping[str, Any]], Any] | None = None,
    env: Mapping[str, Any] | None = None,
    catalog: Mapping[str, Any] | None = None,
    run_root: Path | None = None,
) -> dict[str, Any]:
    """Run the act-5 daily pass via its service (or directly in tests), using Room.active_sessions for cutoffs."""
    ts = float(time.time()) if now is None else float(now)
    root = daily_dir() if run_root is None else Path(run_root)

    if dry_run:
        run_id = datetime.fromtimestamp(ts, timezone.utc).strftime("DP-%Y%m%d-%H%M%S")
        folder = root / run_id
        return {
            "state": "dry run",
            "code": 0,
            "run": run_id,
            "folder": str(folder),
            "session": None,
            "brief": daily_brief(run_id, folder, ts, _booted()),
            "reason": "nothing started, nothing written",
        }

    if not direct:
        cmd = ["sudo", "-n", "systemctl", "start", f"{DAILY}.service"]
        runner = subprocess.run if run_systemctl is None else run_systemctl
        try:
            done = runner(cmd, capture_output=True, text=True)
        except (OSError, subprocess.SubprocessError) as err:
            return {"state": "failed", "code": 1, "command": cmd, "reason": f"{type(err).__name__}: {err}"}
        if done.returncode != 0:
            detail = ((done.stderr or done.stdout or "").strip()[:240]) or f"exit {done.returncode}"
            return {"state": "failed", "code": done.returncode, "command": cmd, "reason": detail}
        return {"state": "delegated", "code": 0, "command": cmd, "reason": f"started {DAILY}.service"}

    import oc_backend
    from engine.msg.store import Mail
    from engine.room import Room
    from engine.state import StateRefused, close_write_modules, sessions as state_sessions
    from engine.store import Store

    eff_env = os.environ if env is None else env

    owned = store is None
    target_store = Store.open() if owned else store
    cutoffs: list[dict[str, Any]] = []
    try:
        # Read active daily rows strictly via Room.active_sessions(live=False) for the 1-hour cutoff only (parked rows
        # hold no process or slot, spec [ap:8A9S5O] rev 14); concurrency admission (open and close-requested-but-alive
        # rows) is owned solely by core I-16 sessions.start.
        room = Room.over(target_store)
        open_ans = room.active_sessions(live=False)
        if not isinstance(open_ans, Mapping) or open_ans.get("ok") is not True:
            err_info = open_ans.get("error") if isinstance(open_ans, Mapping) else {}
            return {
                "state": "failed",
                "code": 1,
                "reason": str((err_info or {}).get("code") or "room_read_failed"),
                "detail": str((err_info or {}).get("message") or "Room.open_sessions failed"),
                "cutoffs": cutoffs,
            }
        open_daily = sorted(
            (
                dict(item)
                for item in (open_ans.get("items") or ())
                if item.get("started_by_job") == "job:oc-engine-daily"
            ),
            key=lambda r: (float(r["started_at"]) if r.get("started_at") is not None else 0.0, str(r.get("id") or "")),
        )
        for row in open_daily:
            sid = str(row["id"])
            if row.get("started_at") is None:
                return {
                    "state": "failed",
                    "code": 1,
                    "reason": "started_at_not_recorded",
                    "session": sid,
                    "cutoffs": cutoffs,
                }
            started_at = float(row["started_at"])
            age_s = ts - started_at
            if age_s >= DAILY_CUTOFF_S:
                # Dan's 1-hour no-data-loss cutoff ([ap:MGS0KW], D4-6): close via attested job:oc-engine-daily.
                close_engine_name = row.get("engine")
                close_generation: int | None = None
                with target_store.write(close_write_modules()) as tx:
                    res = state_sessions.request_close(
                        tx,
                        session=sid,
                        attested_actor=True,
                        env=eff_env,
                        now=ts,
                    )
                    if res.get("changed"):
                        sess_ans = room.session(sid, tx=tx, live=False)
                        if (
                            not isinstance(sess_ans, Mapping)
                            or sess_ans.get("ok") is not True
                            or not isinstance(sess_ans.get("data"), Mapping)
                        ):
                            err_info = sess_ans.get("error") if isinstance(sess_ans, Mapping) else {}
                            raise RuntimeError(
                                f"Room.session({sid!r}, live=False) failed after request_close: "
                                f"{(err_info or {}).get('code')}: {(err_info or {}).get('message')}"
                            )
                        sess_data = sess_ans["data"]
                        close_engine_name = sess_data.get("engine")
                        close_generation = sess_data.get("generation")
                if not res.get("changed"):
                    continue

                close_ts = res.get("close_requested_at")
                stop_ok = False
                stop_result: Any = None
                stop_error: str | None = None
                try:
                    if close_engine is None:
                        import oc_seat

                        oc_seat._stop_session_engine(close_engine_name, sid, close_generation)
                        stop_ok = True
                        stop_result = {"ok": True, "engine": close_engine_name, "generation": close_generation}
                    else:
                        stop_row = {**row, "engine": close_engine_name, "generation": close_generation}
                        stop_result = close_engine(stop_row)
                        if isinstance(stop_result, Mapping):
                            stop_ok = bool(stop_result.get("ok", True))
                            if not stop_ok:
                                stop_error = str(
                                    stop_result.get("error") or stop_result.get("detail") or "engine_stop_failed"
                                )
                        else:
                            stop_ok = True
                except Exception as err:  # noqa: BLE001 — close already committed; report exact stop error in primary notice
                    stop_ok = False
                    stop_error = f"{type(err).__name__}: {err}"

                stop_summary = "stopped" if stop_ok else f"stop_failed ({stop_error})"
                notice_row, _created = Mail(target_store, clock=lambda: ts).send(
                    kind="notice",
                    to="role:primary",
                    key=f"daily-cutoff:{sid}",
                    body=(
                        f"oc-engine-daily one-hour cutoff ([ap:MGS0KW]): committed close for daily session {sid} "
                        f"after {int(age_s)}s (started_by_job='job:oc-engine-daily', close_requested_at={close_ts}); "
                        f"engine_stop={stop_summary}."
                    ),
                    delivery="steer",
                    wake="now",
                    attested_actor=True,
                    act="own_failure",
                    env=eff_env,
                    now=ts,
                )
                cutoffs.append(
                    {
                        "session": sid,
                        "age_s": age_s,
                        "close_requested_at": close_ts,
                        "notice_id": int(notice_row["id"]),
                        "stop_ok": stop_ok,
                        "stop_result": stop_result,
                        "stop_error": stop_error,
                    }
                )

        run_id = datetime.fromtimestamp(ts, timezone.utc).strftime("DP-%Y%m%d-%H%M%S")
        folder = root / run_id
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        brief_text = daily_brief(run_id, folder, ts, _booted())
        (folder / "brief.md").write_text(brief_text + "\n", encoding="utf-8")

        starter = _default_start_daily_seat if start_seat is None else start_seat
        try:
            receipt = starter(
                store=target_store,
                run_id=run_id,
                folder=folder,
                brief_text=brief_text,
                env=eff_env,
                catalog=catalog,
            )
        except (StateRefused, oc_backend.SeatError) as exc:
            code = getattr(exc, "code", None) or "start_refused"
            detail = getattr(exc, "message", None) or str(exc)
            return {
                "state": "refused",
                "code": 1,
                "reason": str(code),
                "detail": str(detail),
                "cutoffs": cutoffs,
            }
        return {
            "state": "started",
            "code": 0,
            "run": run_id,
            "folder": str(folder),
            "session": receipt.get("session"),
            "message_id": receipt.get("message_id"),
            "brief": brief_text,
            "cutoffs": cutoffs,
        }
    finally:
        if owned:
            target_store.close()


# ---------------------------------------------------------------------------------------------- seat-cutoff (SW-1 / act 6b)

# @beacon[
#   id=oc-engine@seat_cutoff,
#   slice_labels=opc-engine,opc-mail,
#   kind=ast,
#   comment=Strictly candidate-only SW-1 cutoff client (job:oc-seat-cutoff, packet-sw1-b [ap:WM6J6C], Design §5.1 act 6b): enumerates Cohort A active standing-seat holders via Room.seat (flag unset, unparked) and Cohort B desk-run rows via Room.active_sessions(role='desk-run', live=False), delegates sole cutoff evaluation to core sessions.request_close(..., attested_actor=True, seat_cutoff=True) over close_write_modules() while reading generation in-tx via Room.session, stops the engine outside SQLite tx via shared oc_seat._stop_session_engine, and sends ONE keyed seat-cutoff:<S> notice to role:primary.,
# ]
def seat_cutoff(
    store: Any,
    *,
    env: Mapping[str, Any] | None = None,
    stop_engine: Callable[[Mapping[str, Any]], Any] | None = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Candidate-only SW-1 cutoff client: delegates every eligibility/cutoff rule to core `sessions.request_close`."""
    from engine.msg.store import Mail
    from engine.room import Room
    from engine.state import StateRefused, close_write_modules, sessions as state_sessions
    from engine.store import StoreError

    eff_env = os.environ if env is None else env
    ts = float(clock())
    room = Room.over(store)

    candidates: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    closed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    # Step (0): bounded candidate enumeration via Room only (zero cutoff math, config read, or passing check).
    for seat_name in SEAT_CUTOFF_STANDING_SEATS:
        ans = room.seat(seat_name)
        if not ans.get("ok"):
            err_info = ans.get("error") or {}
            errors.append(
                {
                    "cohort": "A",
                    "seat": seat_name,
                    "code": str(err_info.get("code") or "room_read_failed"),
                    "message": str(err_info.get("message") or "Room.seat failed"),
                }
            )
            continue
        data = ans.get("data") or {}
        holder = data.get("holder")
        if (
            data.get("status") == "held"
            and holder
            and data.get("close_requested_at") is None
            and data.get("parked_reason") is None
        ):
            sid = str(holder)
            if sid not in seen_ids:
                seen_ids.add(sid)
                candidates.append(
                    {
                        "id": sid,
                        "engine": data.get("engine"),
                        "seat": seat_name,
                        "role": "standing",
                        "cohort": "A",
                    }
                )

    desk_ans = room.active_sessions(role="desk-run", live=False)
    if not desk_ans.get("ok"):
        err_info = desk_ans.get("error") or {}
        errors.append(
            {
                "cohort": "B",
                "role": "desk-run",
                "code": str(err_info.get("code") or "room_read_failed"),
                "message": str(err_info.get("message") or "Room.active_sessions failed"),
            }
        )
    else:
        for item in desk_ans.get("items") or []:
            sid_raw = item.get("id")
            if sid_raw and item.get("close_requested_at") is None:
                sid = str(sid_raw)
                if sid not in seen_ids:
                    seen_ids.add(sid)
                    candidates.append(
                        {
                            "id": sid,
                            "engine": item.get("engine"),
                            "seat": item.get("seat"),
                            "role": item.get("role") or "desk-run",
                            "cohort": "B",
                        }
                    )

    # Step (1)-(3): delegate evaluation strictly to core sessions.request_close (sole evaluator).
    for cand in candidates:
        sid = cand["id"]
        close_engine_name = cand.get("engine")
        close_generation: int | None = None
        try:
            write_mods = close_write_modules()
            with store.write(write_mods) as tx:
                res = state_sessions.request_close(
                    tx,
                    session=sid,
                    attested_actor=True,
                    seat_cutoff=True,
                    env=eff_env,
                    now=ts,
                )
                if res.get("changed"):
                    sess_ans = room.session(sid, tx=tx, live=False)
                    if (
                        not isinstance(sess_ans, Mapping)
                        or sess_ans.get("ok") is not True
                        or not isinstance(sess_ans.get("data"), Mapping)
                    ):
                        err_info = sess_ans.get("error") if isinstance(sess_ans, Mapping) else {}
                        raise RuntimeError(
                            f"Room.session({sid!r}, live=False) failed after request_close: "
                            f"{(err_info or {}).get('code')}: {(err_info or {}).get('message')}"
                        )
                    sess_data = sess_ans["data"]
                    close_engine_name = sess_data.get("engine")
                    close_generation = sess_data.get("generation")
        except StateRefused as err:
            if err.code in SEAT_CUTOFF_SKIPPABLE_CODES:
                skipped.append(
                    {
                        "session": sid,
                        "cohort": cand["cohort"],
                        "seat": cand["seat"],
                        "role": cand["role"],
                        "reason": err.code,
                    }
                )
                continue
            errors.append(
                {
                    "session": sid,
                    "cohort": cand["cohort"],
                    "code": err.code,
                    "message": err.message,
                }
            )
            continue
        except StoreError as err:
            errors.append(
                {
                    "session": sid,
                    "cohort": cand["cohort"],
                    "code": "store_error",
                    "message": str(err),
                }
            )
            continue

        if not res.get("changed"):
            skipped.append(
                {
                    "session": sid,
                    "cohort": cand["cohort"],
                    "seat": cand["seat"],
                    "role": cand["role"],
                    "reason": "already_closed",
                }
            )
            continue

        close_ts = res.get("close_requested_at")

        # Step (2): stop the engine OUTSIDE the SQLite transaction, preserving the committed close on error.
        stop_ok = False
        stop_result: Any = None
        stop_error: str | None = None
        try:
            if stop_engine is None:
                import oc_seat

                oc_seat._stop_session_engine(close_engine_name, sid, close_generation)
                stop_ok = True
                stop_result = {"ok": True, "engine": close_engine_name, "generation": close_generation}
            else:
                stop_row = {**cand, "engine": close_engine_name, "generation": close_generation}
                stop_result = stop_engine(stop_row)
                if isinstance(stop_result, Mapping):
                    stop_ok = bool(stop_result.get("ok", True))
                    if not stop_ok:
                        stop_error = str(stop_result.get("error") or stop_result.get("detail") or "engine_stop_failed")
                else:
                    stop_ok = True
        except Exception as err:  # noqa: BLE001 — close already committed; report exact stop error in primary notice
            stop_ok = False
            stop_error = f"{type(err).__name__}: {err}"

        # Step (3): send ONE keyed notice seat-cutoff:<S> to role:primary reporting close and stop separately.
        stop_summary = "stopped" if stop_ok else f"stop_failed ({stop_error})"
        body = (
            f"SW-1 one-hour seat cutoff (job:oc-seat-cutoff): committed close for session={sid}, "
            f"role={cand['role']}, seat={cand['seat'] or 'none'}, close_requested_at={close_ts}; "
            f"engine_stop={stop_summary}."
        )
        notice_id: int | None = None
        try:
            notice_row, _created = Mail(store, clock=lambda: ts).send(
                kind="notice",
                to="role:primary",
                key=f"seat-cutoff:{sid}",
                body=body,
                delivery="steer",
                wake="now",
                attested_actor=True,
                act="notice",
                env=eff_env,
                now=ts,
            )
            notice_id = int(notice_row["id"])
        except (StateRefused, StoreError) as err:
            code = err.code if isinstance(err, StateRefused) else "store_error"
            msg = err.message if isinstance(err, StateRefused) else str(err)
            errors.append({"session": sid, "cohort": cand["cohort"], "code": code, "message": f"notice failed: {msg}"})

        closed.append(
            {
                "session": sid,
                "cohort": cand["cohort"],
                "role": cand["role"],
                "seat": cand["seat"],
                "close_requested_at": close_ts,
                "stop_ok": stop_ok,
                "stop_result": stop_result,
                "stop_error": stop_error,
                "notice_id": notice_id,
            }
        )

    ok_overall = len(errors) == 0
    return {
        "ok": ok_overall,
        "code": 0 if ok_overall else 1,
        "candidates": len(candidates),
        "closed": closed,
        "skipped": skipped,
        "errors": errors,
    }


# ---------------------------------------------------------------------------------------------- D4-9 Windows duties

def load_windows_watch_config(config_path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Delegate to `engine.windows_duties.load_windows_watch_config`."""
    from engine.windows_duties import load_windows_watch_config as _load

    return _load(config_path=config_path)


def access_heal(
    store: Any,
    *,
    config_path: str | os.PathLike[str] | None = None,
    run_windows: Callable[[Sequence[str]], Mapping[str, Any]] | None = None,
    unit_notices: Any = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """D4-9 Duty 1 (`job:oc-access-heal`): delegate to `engine.windows_duties.access_heal`."""
    from engine.windows_duties import access_heal as _access_heal

    return _access_heal(
        store,
        config_path=config_path,
        run_windows=run_windows,
        unit_notices=unit_notices,
        clock=clock,
    )


def workflowy_tab(
    store: Any,
    *,
    wf_factory: Callable[[], Any] | None = None,
    unit_notices: Any = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """D4-9 Duty 2 (`job:oc-workflowy-tab`): delegate to `engine.windows_duties.workflowy_tab`."""
    from engine.windows_duties import workflowy_tab as _workflowy_tab

    return _workflowy_tab(
        store,
        wf_factory=wf_factory,
        unit_notices=unit_notices,
        clock=clock,
    )


def windows_watch(
    store: Any,
    *,
    config_path: str | os.PathLike[str] | None = None,
    run_windows: Callable[[Sequence[str]], Mapping[str, Any]] | None = None,
    read_nexus: Callable[..., Mapping[str, Any]] | None = None,
    unit_notices: Any = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """D4-9 Duty 3 (`job:oc-windows-watch`): delegate to `engine.windows_duties.windows_watch`."""
    from engine.windows_duties import windows_watch as _windows_watch

    return _windows_watch(
        store,
        config_path=config_path,
        run_windows=run_windows,
        read_nexus=read_nexus,
        unit_notices=unit_notices,
        clock=clock,
    )


# ---------------------------------------------------------------------------------------------- schema activation

# @beacon[
#   id=oc-engine@cmd_schema_apply,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=Floor activation act oc.sh engine schema-apply state: opens the live store under the exclusive maintenance hold, runs state.schema.ensure, and returns the engine_schema readback (v13, unchanged or not_known) as the verdict.,
# ]
def cmd_schema_apply(*, as_json: bool = False) -> int:
    """Apply state under the maintenance hold; report fresh durable floors and restored foreign keys, then close."""
    from engine.state import schema as state_schema
    from engine.store import Store, StoreError, default_path

    receipt: dict[str, Any] = {
        "outcome": "not_known", "row": None, "foreign_keys": None, "error": None,
    }
    try:
        store = Store.open(default_path(), exclusive=True)
    except (StoreError, OSError) as error:
        receipt["outcome"] = "store_in_use" if str(error).startswith("store_in_use:") else "not_known"
        receipt["error"] = f"{type(error).__name__}: {error}"
    else:
        try:
            try:
                state_schema.ensure(store)
            except BaseException as error:  # The readback is required even after an interrupted or committed act.
                receipt["error"] = f"{type(error).__name__}: {error}"
            try:
                rows = store.read(
                    "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name='state'"
                )
                receipt["row"] = list(rows[0]) if rows else None
                receipt["foreign_keys"] = store.read("PRAGMA foreign_keys")[0][0]
                if receipt["foreign_keys"] != 1:
                    raise StoreError("schema readback requires PRAGMA foreign_keys=1")
                if receipt["row"] == [13, 13, 13]:
                    receipt["outcome"] = "v13"
                elif receipt["row"] == [12, 12, 12]:
                    receipt["outcome"] = "unchanged"
                else:
                    raise StoreError(f"unexpected state schema readback: {receipt['row']}")
            except BaseException as error:
                detail = f"{type(error).__name__}: {error}"
                receipt["error"] = f"{receipt['error']}; readback: {detail}" if receipt["error"] else detail
        finally:
            store.close()
    if as_json:
        print(json.dumps(receipt, ensure_ascii=False))
    else:
        print(
            f"schema-apply state: {receipt['outcome']} · row={receipt['row']} "
            f"· foreign_keys={receipt['foreign_keys']}"
            + (f" · error={receipt['error']}" if receipt["error"] else "")
        )
    return 0 if receipt["outcome"] == "v13" else 1


# ---------------------------------------------------------------------------------------------- CLI entry

# @beacon[
#   id=oc-engine@main,
#   slice_labels=opc-engine,opc-runtime-code,opc-engine-check,
#   kind=ast,
#   comment=Destination 2 engine CLI entry boundary: maps StaleBuildError to structured JSON or stderr with exit 75 so RestartPreventExitStatus=75 holds systemd from auto-restarting a stale build.,
# ]
def main(argv: Sequence[str] | None = None) -> int:
    """CLI-only `StaleBuildError` → exit 75 boundary."""
    from engine.store import StaleBuildError

    try:
        return _main(argv)
    except StaleBuildError as error:
        raw_argv = list(sys.argv[1:] if argv is None else argv)
        if "--json" in raw_argv:
            print(json.dumps({"ok": False, "error": {"code": "stale_build", "message": str(error)}}))
        else:
            print(str(error), file=sys.stderr)
        return 75


# @beacon[
#   id=oc-engine@_main,
#   slice_labels=opc-engine,opc-engine-check,opc-runtime-code,
#   kind=ast,
#   comment=Destination 2 engine CLI dispatcher covering keeper/delivery, supervision and Windows duties, capture/restart, daily, install and the closed schema-apply state maintenance act; windows-watch prints its validated executing source commit even in the installed unit's compact output.,
# ]
def _main(argv: Sequence[str] | None = None) -> int:
    """Dispatch engine operator acts; schema-apply owns its exclusive open instead of the ordinary shared open."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass

    parser = argparse.ArgumentParser(prog="oc.sh engine", description=(__doc__ or "").split("\n\n")[0])
    verbs = parser.add_subparsers(dest="verb", required=True)

    run_p = verbs.add_parser("run", help="single-job mail delivery loop (oc-engine.service)")
    run_p.add_argument("--passes", type=int, help="stop after N passes")

    verbs.add_parser("pass", help="run one Mail.step pass by hand (no sd_notify)")

    pass_one_p = verbs.add_parser("pass-one", help="per-claim pass process (U4-P3)")
    pass_one_p.add_argument("message_id", help="message id (N or M-N)")
    pass_one_p.add_argument("--halt-incident", default=None, help="X-13 live halt incident id")
    pass_one_p.add_argument("--json", action="store_true")

    settle_one_p = verbs.add_parser("settle-one", help="OpenCode dead-marked claim settler (U4-P4)")
    settle_one_p.add_argument("message_id", help="message id (N or M-N)")
    settle_one_p.add_argument("--json", action="store_true")

    stop_pass_p = verbs.add_parser("stop-pass", help="pidfd-bound SIGKILL of a passing claim (role:primary)")
    stop_pass_p.add_argument("message_id", help="message id (N or M-N)")
    stop_pass_p.add_argument("--json", action="store_true")

    stopped_p = verbs.add_parser("stopped", help="ExecStopPost= stop report / timer-job exit-0 all-clear")
    stopped_p.add_argument("--json", action="store_true")

    alert_p = verbs.add_parser("alert", help="OnFailure= final-failure alert from MONITOR_* env")
    alert_p.add_argument("--json", action="store_true")

    watch_p = verbs.add_parser("infra-watch", help="declared-unit watch over owner managers")
    watch_p.add_argument("--json", action="store_true")

    status_p = verbs.add_parser("status", help="live systemd status and loopback probes (display only)")
    status_p.add_argument("--json", action="store_true")

    schema_p = verbs.add_parser("schema-apply", help="apply state schema under an exclusive maintenance hold")
    schema_p.add_argument("schema", choices=("state",))
    schema_p.add_argument("--json", action="store_true")

    capture_p = verbs.add_parser("capture", help="capture live keeper stacks via engine.capture")
    capture_p.add_argument("--json", action="store_true")

    restart_p = verbs.add_parser("restart", help="capture first, then synchronous systemctl restart")
    restart_p.add_argument("--json", action="store_true")

    daily_p = verbs.add_parser("daily", help="act-5 daily pass through oc-engine-daily.service")
    daily_p.add_argument("--dry-run", action="store_true")
    daily_p.add_argument("--direct", action="store_true", help="execute directly (for unit ExecStart and tests)")
    daily_p.add_argument("--json", action="store_true")

    cutoff_p = verbs.add_parser("seat-cutoff", help="candidate-only SW-1 one-hour seat cutoff client")
    cutoff_p.add_argument("--json", action="store_true")

    ah_p = verbs.add_parser("access-heal", help="D4-9 Windows Tailscale service and Serve self-heal")
    ah_p.add_argument("--json", action="store_true")

    wt_p = verbs.add_parser("workflowy-tab", help="D4-9 NEXUS Workflowy tab watch and single-attempt recovery")
    wt_p.add_argument("--json", action="store_true")

    ww_p = verbs.add_parser("windows-watch", help="D4-9 Windows-side native infrastructure watch")
    ww_p.add_argument("--json", action="store_true")

    install_p = verbs.add_parser("install", help="install declared Unit 4 systemd units")
    install_p.add_argument("--print", action="store_true", help="print rendered unit texts and commands only")

    args = parser.parse_args(argv)

    if args.verb == "install":
        commands = install_commands()
        if args.print:
            for name in UNITS:
                print(f"# {UNIT_DIR / name}\n{unit_text(name)}")
            for command in commands:
                print("$ " + " ".join(command))
            return 0
        if os.getuid() == 0:
            print("oc.sh engine install: run as the service user (uses sudo -n itself)", file=sys.stderr)
            return 2
        for command in commands:
            done = subprocess.run(
                command,
                input=unit_text(Path(command[3]).name) if len(command) > 3 and command[2] == "tee" else None,
                capture_output=True,
                text=True,
            )
            if done.returncode != 0:
                print(
                    f"oc.sh engine install: {' '.join(command)}: {(done.stderr or done.stdout).strip()[:300]}",
                    file=sys.stderr,
                )
                return 2
        from engine import identity

        try:
            pinned = identity.pinned_init_cgroup_ns()
        except identity.IdentityRefused as error:
            print(f"oc.sh engine install: {NS_PIN_UNIT} pin unreadable after enable --now: {error}", file=sys.stderr)
            return 2
        print(
            f"Installed {', '.join(UNITS)}.\n"
            f"Enabled and started {NS_PIN_UNIT}; pinned PID 1 cgroup namespace {pinned}.\n"
            f"Enabled {UNIT}.service (not started) and timers {', '.join(UNIT_TIMERS)}."
        )
        return 0

    if args.verb == "status":
        return status(as_json=args.json)

    if args.verb == "schema-apply":
        return cmd_schema_apply(as_json=args.json)

    if args.verb in ("capture", "restart"):
        from engine.capture import CAPTURED, PARTIAL

        result = restart() if args.verb == "restart" else {"capture": capture_keeper("by hand")}
        print(json.dumps(result, ensure_ascii=False, indent=1, default=str) if args.json else restart_words(result))
        captured_ok = result["capture"]["outcome"] in (CAPTURED, PARTIAL)
        if args.verb == "capture":
            return 0 if captured_ok else 1
        return 2 if not result["restart"]["ok"] else 0 if captured_ok else 3

    if args.verb == "daily":
        result = daily(dry_run=args.dry_run, direct=args.direct)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=1, default=str))
        elif args.dry_run:
            print(result["brief"])
        else:
            print(f"Daily pass: {result['state']} · {result.get('session') or result.get('reason') or ''}".strip())
        return int(result["code"])

    from engine.store import Store

    with Store.open() as store:
        if args.verb == "run":
            from engine import capture
            from engine.keeper import Keeper

            catalog = _load_provider_catalog()
            keeper = Keeper(store, catalog=catalog)
            keeper.run(
                passes=args.passes,
                out=lambda text: print(text, flush=True),
                arm_capture=lambda: print(capture.arm_words(capture.arm(context=keeper.capture_context)), flush=True),
            )
            return 0

        if args.verb == "pass":
            from engine.keeper import Keeper, line

            catalog = _load_provider_catalog()
            report = Keeper(store, catalog=catalog).run_pass()
            print(line(report))
            return 2 if report["errors"] else 0

        if args.verb == "pass-one":
            from engine.msg.worker import pass_one

            catalog = _load_provider_catalog()
            res = pass_one(store, args.message_id, halt_incident=args.halt_incident, catalog=catalog)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
            else:
                print(f"pass-one M-{res['message_id']}: {res['outcome']}")
            return 0

        if args.verb == "settle-one":
            from engine.msg.worker import settle_one

            res = settle_one(store, args.message_id)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
            else:
                print(f"settle-one M-{res['message_id']}: {res['outcome']}")
            return 0

        if args.verb == "stop-pass":
            res = stop_pass(store, args.message_id)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
            else:
                u = res.get("unit") or {}
                print(
                    f"stop-pass M-{res['message_id']}: {res['outcome']}"
                    + (f" ({res['error']})" if res.get("error") else "")
                    + f" · unit={u.get('active_state')}/{u.get('sub_state')} · i9={res.get('i9_process')}"
                )
            return int(res["code"])

        if args.verb == "stopped":
            res = stopped(store)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
            else:
                print(f"stopped {res['unit']}: {res['action']} (ok={res['ok']})")
            return int(res["code"])

        if args.verb == "alert":
            res = alert(store)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
            else:
                print(f"alert {res.get('key') or res.get('error')}: ok={res['ok']}")
            return int(res["code"])

        if args.verb == "infra-watch":
            res = infra_watch(store)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
            else:
                print(
                    f"infra-watch: observed={res['observed']} published={len(res['published'])} "
                    f"launch_failures={len(res['launch_failures'])}"
                )
            return int(res["code"])

        if args.verb == "seat-cutoff":
            res = seat_cutoff(store)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
            else:
                print(
                    f"seat-cutoff: candidates={res['candidates']} closed={len(res['closed'])} "
                    f"skipped={len(res['skipped'])} errors={len(res['errors'])}"
                )
            return int(res["code"])

        if args.verb == "access-heal":
            res = access_heal(store)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
            else:
                print(f"access-heal: results={len(res['results'])} repairs={len(res['repairs'])}")
            return int(res["code"])

        if args.verb == "workflowy-tab":
            res = workflowy_tab(store)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
            else:
                print(f"workflowy-tab: action={res['action']} launched={res['launched']}")
            return int(res["code"])

        if args.verb == "windows-watch":
            res = windows_watch(store)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
            else:
                source = res.get("companion_source") or {}
                print(f"windows-watch: observed={res['observed']} source commit: {source.get('commit', 'not known')}")
            return int(res["code"])

    return 2


if __name__ == "__main__":
    sys.exit(main())
