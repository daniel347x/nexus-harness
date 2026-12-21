#!/usr/bin/env python3
"""Act 8 crashed-session continuation job (job:oc-session-recover; CH-R / D-3 / Desk D-711).

One-pass scan of open Claude and Neon sessions in engine.sqlite3 via Room:
  - skips standing seats (role:inbox, role:desk, role:allocator) and non-open programs;
  - checks Room.recovery_work(S) in ('owed', 'due') and OS I-9 read_process == 'gone'
    ('not known' or missing witness holds with no host call);
  - sends ONE direct narrow 3-field recovery resume RPC per candidate to the host so
    kernel SO_PEERPIDFD (77) attestation, core next_generation, and F5 X20 decide in core;
  - on already_auto_recovered sends ONE keyed act-2 notice recover-loop:<S>:<g> to role:inbox;
  - installs scripts/systemd/oc-session-recover.{service,timer} as system units.
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
import io
import os
from pathlib import Path
import pwd
import subprocess
import sys
import time
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from claude_headless import client as host_client
from engine.msg.store import Mail
from engine.room import Room
from engine.state import process as proc_mod
from engine.store import Store
import oc_tripwire
import published_source

STANDING_SEATS = frozenset({"role:inbox", "role:desk", "role:allocator"})
TIMER_UNIT = "oc-session-recover.timer"
UNITS = ("oc-session-recover.service", TIMER_UNIT)
SYSTEM_UNIT_DIR = Path("/etc/systemd/system")


def _default_service_path(home: str) -> str:
    """Read the maintained native surface validator; invalid or missing PATH configuration raises visibly."""
    import native_surface

    surface_path = HERE.parent / "config" / "native_surface.toml"
    try:
        base_entries = native_surface._load(surface_path)["path"]["base_posix_path"]
    except native_surface.InventoryError as exc:
        raise RuntimeError(f"{surface_path}: {exc}") from exc
    ordered = [f"{home}/.local/bin", f"{home}/.opencode/bin", *base_entries]
    seen: set[str] = set()
    unique: list[str] = []
    for entry in ordered:
        if entry not in seen:
            seen.add(entry)
            unique.append(entry)
    return ":".join(unique)


def unit_text(
    name: str,
    *,
    user: str | None = None,
    home: str | None = None,
    path_env: str | None = None,
) -> str:
    """Render one session-recover systemd unit template with canonical stable paths."""
    entry = pwd.getpwuid(os.getuid())
    eff_user = user or entry.pw_name
    eff_home = home or entry.pw_dir
    eff_path = path_env or _default_service_path(eff_home)
    return (
        (HERE / "systemd" / name)
        .read_text(encoding="utf-8")
        .replace("@OC_SH@", str(published_source.stable_entry("scripts/oc.sh", origin=__file__)))
        .replace("@USER@", eff_user)
        .replace("@HOME@", eff_home)
        .replace("@PATH@", eff_path)
        .replace("@REPO@", str(published_source.stable_entry("", origin=__file__)))
    )


def _resolve_timer_manager(
    *,
    unit_dir: Path | None = None,
    registry_path: Path | None = None,
) -> tuple[str, Path]:
    """Validate `oc-session-recover.timer` against the ONE unit registry and return `(manager, unit_dir)`."""
    try:
        row = oc_tripwire.check_timer_registry_for_enable(
            TIMER_UNIT,
            registry_path=registry_path,
        )
    except OSError as exc:
        raise ValueError(f"registry_unreadable: {exc}") from exc
    manager = row["manager"]
    template_timer = HERE / "systemd" / TIMER_UNIT
    try:
        oc_tripwire.check_timer_registry_for_enable(
            TIMER_UNIT,
            manager=manager,
            timer_path=template_timer,
            registry_path=registry_path,
        )
    except OSError as exc:
        raise ValueError(f"timer_template_unreadable: {exc}") from exc
    if manager == "system":
        eff_dir = SYSTEM_UNIT_DIR if unit_dir is None else Path(unit_dir)
    elif manager == "user":
        eff_dir = (Path.home() / ".config" / "systemd" / "user") if unit_dir is None else Path(unit_dir)
    else:
        raise ValueError(f"invalid_manager: {manager!r}; expected system or user")
    target_timer = eff_dir / TIMER_UNIT
    parts = target_timer.parts
    for i in range(len(parts) - 1):
        if parts[i] == "systemd" and parts[i + 1] in ("system", "user") and parts[i + 1] != manager:
            raise ValueError(
                f"timer_path_manager_mismatch: {TIMER_UNIT!r} declares manager={manager!r}, "
                f"but {target_timer} implies manager={parts[i + 1]!r}"
            )
    return manager, eff_dir


def _build_install_commands(manager: str, eff_dir: Path) -> list[list[str]]:
    commands: list[list[str]] = []
    if manager == "system":
        for name in UNITS:
            target = eff_dir / name
            commands += [["sudo", "-n", "tee", str(target)], ["sudo", "-n", "chmod", "0644", str(target)]]
        return commands + [
            ["sudo", "-n", "systemctl", "daemon-reload"],
            ["sudo", "-n", "systemctl", "enable", "--now", TIMER_UNIT],
        ]
    if manager == "user":
        commands.append(["mkdir", "-p", str(eff_dir)])
        for name in UNITS:
            target = eff_dir / name
            commands += [["tee", str(target)], ["chmod", "0644", str(target)]]
        return commands + [
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "enable", "--now", TIMER_UNIT],
        ]
    raise ValueError(f"invalid_manager: {manager!r}; expected system or user")


def install_commands(
    unit_dir: Path | None = None,
    *,
    registry_path: Path | None = None,
) -> list[list[str]]:
    """Commands `install` runs for the registry-declared systemd manager: write units, chmod 0644, reload, enable."""
    manager, eff_dir = _resolve_timer_manager(unit_dir=unit_dir, registry_path=registry_path)
    return _build_install_commands(manager, eff_dir)


def install(
    *,
    dry_run: bool = False,
    run: Any = None,
    unit_dir: Path | None = None,
    user: str | None = None,
    home: str | None = None,
    path_env: str | None = None,
    out: Any = None,
    registry_path: Path | None = None,
) -> int:
    """Render and install oc-session-recover.{service,timer} via the ONE unit registry (X-12)."""
    stream = sys.stdout if out is None else out
    manager, eff_dir = _resolve_timer_manager(unit_dir=unit_dir, registry_path=registry_path)
    texts = {name: unit_text(name, user=user, home=home, path_env=path_env) for name in UNITS}
    commands = _build_install_commands(manager, eff_dir)
    if dry_run:
        for name, text in texts.items():
            print(f"# {eff_dir / name}\n{text}", file=stream)
        print("would run:\n" + "\n".join("  " + " ".join(c) for c in commands), file=stream)
        return 0
    runner = run or subprocess.run
    for command in commands:
        name = Path(command[-1]).name if len(command) >= 2 and command[-2] == "tee" else None
        done = runner(command, input=texts[name] if name else None, capture_output=True, text=True)
        if done.returncode != 0:
            err = " ".join((done.stderr or done.stdout or "").split())[:300]
            print(f"install failed ({' '.join(command)}, exit {done.returncode}): {err}", file=stream)
            return 1
    print("oc-session-recover.timer installed and started", file=stream)
    return 0


def _check_process_state(
    row: Mapping[str, Any],
    *,
    proc: Path | None = None,
    boot_id_path: Path | None = None,
) -> str:
    pid = row.get("pid")
    pid_start = row.get("pid_start")
    boot_id = row.get("boot_id")
    if pid is None or pid_start is None or not isinstance(boot_id, str) or not boot_id.strip():
        return "not known"
    kw: dict[str, Any] = {}
    if proc is not None:
        kw["proc"] = proc
    if boot_id_path is not None:
        kw["boot_id_path"] = boot_id_path
    return proc_mod.read_process(pid, pid_start, boot_id, **kw)


def _send_resume_rpc(
    rpc_client: Any,
    engine: str,
    session_id: str,
    generation: int,
    *,
    replace_deaf: bool = False,
) -> Any:
    if engine == "claude":
        if replace_deaf:
            return rpc_client.request(
                "resume",
                execution_id=session_id,
                expect_generation=generation,
                recovery=True,
                replace_deaf=True,
            )
        return rpc_client.request(
            "resume",
            execution_id=session_id,
            expect_generation=generation,
            recovery=True,
        )
    if engine == "antigravity":
        if replace_deaf:
            return rpc_client.request(
                "antigravity",
                operation="resume",
                execution_id=session_id,
                expect_generation=generation,
                recovery=True,
                replace_deaf=True,
            )
        return rpc_client.request(
            "antigravity",
            operation="resume",
            execution_id=session_id,
            expect_generation=generation,
            recovery=True,
        )
    raise ValueError(f"unsupported recovery engine: {engine!r}")


# @beacon[
#   id=oc-session-recover@run_once,
#   slice_labels=opc-claude-host-sessions,opc-session-lifecycle,
#   kind=ast,
#   comment=Read live health().input_not_known once per pass and Room.wake_candidates: replace host-proved deaf generations carrying owed or due work with replace_deaf=True (standing seats kept, non-crash), wake act-stopped sessions only for due non-away/non-flood-held mail (exclude_away_held=True, exclude_flood_held=True) and crash-recover gone sessions for owed or due work. Core owns cause, generation and X20; keyed unsettled Desk notices use the recovery job's existing Mail attestation, without a retry or wait loop.,
# ]
def run_once(
    *,
    store: Store | None = None,
    client: Any = None,
    socket_path: str | Path | None = None,
    proc: Path | None = None,
    boot_id_path: Path | None = None,
    env: Mapping[str, str] | None = None,
    out: Any = None,
) -> tuple[int, list[dict[str, Any]]]:
    """Replace host-proved deaf generations and wake candidates without treating an act as a crash."""
    stream = sys.stdout if out is None else out
    owned_store: Store | None = None
    results: list[dict[str, Any]] = []
    exit_code = 0

    try:
        if store is None:
            owned_store = Store.open()
            active_store = owned_store
        else:
            active_store = store

        room = Room(active_store)
        rpc_client = client if client is not None else host_client.Client(socket_path)
        try:
            health = rpc_client.request("health")
        except (host_client.HostNotSent, host_client.HostReplyLost, OSError) as exc:
            print(f"host_unreachable for deaf discovery: {exc}", file=stream)
            health = {}
        if not isinstance(health, Mapping):
            health = {}
        deaf_streams = health.get("input_not_known")
        if not isinstance(deaf_streams, list):
            deaf_streams = []

        program_open_cache: dict[str, bool] = {}
        replaced_sids: set[str] = set()

        def _resume_one(
            row_info: Mapping[str, Any],
            engine: str,
            sid: str,
            gen: int,
            *,
            replace_deaf: bool = False,
        ) -> bool:
            nonlocal exit_code
            try:
                reply = _send_resume_rpc(rpc_client, engine, sid, gen, replace_deaf=replace_deaf)
            except (host_client.HostNotSent, host_client.HostReplyLost, OSError) as exc:
                print(f"{sid} g{gen}: host_unreachable ({exc})", file=stream)
                results.append(
                    {"session": sid, "generation": gen, "status": "host_unreachable", "detail": str(exc)}
                )
                exit_code = 1
                return False
            except host_client.HostError as exc:
                code = exc.code or "refused"
                print(f"{sid} g{gen}: refused {code}", file=stream)
                entry: dict[str, Any] = {"session": sid, "generation": gen, "status": "refused", "code": code}
                if code == "already_auto_recovered":
                    reason = "crash_loop"
                elif code == "old_generation_stop_stuck":
                    reason = "stop_close_stuck"
                else:
                    reason = code
                if reason in (
                    "crash_loop",
                    "snapshot_missing",
                    "cwd_not_recorded",
                    "effort_not_recorded",
                    "stop_close_stuck",
                ):
                    from oc_seat import escalate_unsettled
                    entry["desk_item"] = escalate_unsettled(
                        sid, reason, store=active_store, row=row_info, detail=str(exc),
                        attested_actor=True, env=env,
                    )
                results.append(entry)
                return False

            new_gen = reply.get("generation") if isinstance(reply, Mapping) else None
            print(f"{sid} g{gen}: resumed -> g{new_gen}", file=stream)
            results.append({"session": sid, "generation": gen, "status": "resumed", "new_generation": new_gen})
            return True

        for entry in deaf_streams:
            if not isinstance(entry, Mapping):
                continue
            dsid = entry.get("execution_id")
            dgen = entry.get("generation")
            dengine = entry.get("engine")
            if (
                not isinstance(dsid, str)
                or not dsid
                or isinstance(dgen, bool)
                or not isinstance(dgen, int)
                or dgen < 1
                or dengine not in ("claude", "antigravity")
            ):
                continue
            sess_ans = room.session(dsid, live=False)
            if sess_ans.get("ok") is not True:
                if sess_ans.get("code") == "not_found":
                    continue
                err = sess_ans.get("error") or sess_ans
                print(
                    f"store_read_error: session({dsid}) -> {err.get('code')}: {err.get('message')}",
                    file=stream,
                )
                return 1, results
            drow = sess_ans["data"]
            if drow.get("purge_state") == "purged":
                continue
            if drow.get("generation") != dgen:
                continue
            dprog = drow.get("program")
            if dprog is not None:
                if dprog not in program_open_cache:
                    prog_ans = room.program(dprog)
                    if prog_ans.get("ok") is not True:
                        err = prog_ans.get("error") or prog_ans
                        print(f"store_read_error: program({dprog}) -> {err.get('code')}: {err.get('message')}", file=stream)
                        return 1, results
                    program_open_cache[dprog] = prog_ans["data"].get("lifecycle") == "open"
                if not program_open_cache[dprog]:
                    continue
            rw_ans = room.recovery_work(dsid)
            if not rw_ans.get("ok"):
                code = rw_ans.get("code") or "store_read_error"
                print(f"store_read_error: recovery_work({dsid}) -> {code}", file=stream)
                return 1, results
            if rw_ans["data"].get("status") not in ("owed", "due"):
                continue
            if drow.get("ended_by_act"):
                from engine.msg.store import _ReadOnlyTxView
                from engine.state import messages as state_messages
                with active_store.read_snapshot() as snapshot:
                    tx = _ReadOnlyTxView(snapshot)
                    addresses = [dsid]
                    if drow.get("holds_seat") == 1 and drow.get("seat") and not room.stood_down(drow, tx=tx):
                        addresses.append(drow["seat"])
                    due = state_messages.due_waiting_messages(
                        tx, addresses, now=time.time(), exclude_warm=True,
                        exclude_away_held=True, exclude_flood_held=True, limit=1,
                    )
                if not due:
                    continue
            if _resume_one(drow, dengine, dsid, dgen, replace_deaf=True):
                replaced_sids.add(dsid)

        candidates = room.wake_candidates()
        if candidates.get("ok") is not True:
            err = candidates.get("error") or candidates
            print(f"store_read_error: wake_candidates -> {err.get('code')}: {err.get('message')}", file=stream)
            return 1, results
        rows = candidates["items"]

        for row in rows:
            sid = str(row["id"])
            if sid in replaced_sids:
                continue
            engine = str(row["engine"])
            gen = row.get("generation")
            if row.get("purge_state") == "purged":
                continue
            ordinary = row["ended_by_act"]
            if not ordinary and row.get("seat") in STANDING_SEATS:
                continue
            prog = row.get("program")
            if prog is not None:
                if prog not in program_open_cache:
                    prog_ans = room.program(prog)
                    if prog_ans.get("ok") is not True:
                        err = prog_ans.get("error") or prog_ans
                        print(f"store_read_error: program({prog}) -> {err.get('code')}: {err.get('message')}", file=stream)
                        return 1, results
                    program_open_cache[prog] = prog_ans["data"].get("lifecycle") == "open"
                if not program_open_cache[prog]:
                    continue

            rw_ans = room.recovery_work(sid)
            if not rw_ans.get("ok"):
                code = rw_ans.get("code") or "store_read_error"
                print(f"store_read_error: recovery_work({sid}) -> {code}", file=stream)
                return 1, results
            rw_status = rw_ans["data"].get("status")
            if rw_status not in ("owed", "due"):
                continue
            if ordinary:
                from engine.msg.store import _ReadOnlyTxView
                from engine.state import messages as state_messages
                with active_store.read_snapshot() as snapshot:
                    tx = _ReadOnlyTxView(snapshot)
                    addresses = [sid]
                    if row["holds_seat"] == 1 and row.get("seat") and not room.stood_down(row, tx=tx):
                        addresses.append(row["seat"])
                    due = state_messages.due_waiting_messages(
                        tx, addresses, now=time.time(), exclude_warm=True,
                        exclude_away_held=True, exclude_flood_held=True, limit=1,
                    )
                if not due:
                    continue

            proc_state = _check_process_state(row, proc=proc, boot_id_path=boot_id_path)
            if proc_state == "alive":
                continue
            if proc_state != "gone" or isinstance(gen, bool) or not isinstance(gen, int) or gen < 1:
                print(f"{sid} g{gen}: held not known", file=stream)
                results.append({"session": sid, "generation": gen, "status": "held", "reason": "not known"})
                continue

            _resume_one(row, engine, sid, gen)

        return exit_code, results
    except Exception as exc:  # noqa: BLE001 — fail-closed store/unexpected error surfaced by name
        print(f"store_read_error: {type(exc).__name__}: {exc}", file=stream)
        return 1, results
    finally:
        if owned_store is not None:
            owned_store.close()


# @beacon[
#   id=opc@oc_session_recover.main,
#   slice_labels=opc-claude-host-sessions,
#   kind=ast,
#   comment=Mail wake and crash continuation entry point over run_once, plus the existing registry-driven installer. A stopped session takes due mail ordinarily; X20 applies only to a crash, and unsettled cases become keyed Desk asks.,
# ]
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="oc.sh session_recover",
        description="Act 8 crashed-session continuation job (job:oc-session-recover).",
    )
    sub = parser.add_subparsers(dest="verb", required=True)

    run_p = sub.add_parser("run", help="run one recovery pass over open Claude and Neon sessions")
    run_p.add_argument("--socket", dest="socket_path", default=None, help="override Claude host Unix socket path")

    inst_p = sub.add_parser("install", help="render and install oc-session-recover.{service,timer} as system units")
    inst_p.add_argument("--dry-run", action="store_true", help="print rendered unit files and commands without installing")

    args = parser.parse_args(argv)
    if args.verb == "run":
        rc, _ = run_once(socket_path=args.socket_path)
        return rc
    if args.verb == "install":
        return install(dry_run=args.dry_run)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
