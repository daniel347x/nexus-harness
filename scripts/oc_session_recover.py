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


def _send_resume_rpc(rpc_client: Any, engine: str, session_id: str, generation: int) -> Any:
    if engine == "claude":
        return rpc_client.request(
            "resume",
            execution_id=session_id,
            expect_generation=generation,
            recovery=True,
        )
    if engine == "antigravity":
        return rpc_client.request(
            "antigravity",
            operation="resume",
            execution_id=session_id,
            expect_generation=generation,
            recovery=True,
        )
    raise ValueError(f"unsupported recovery engine: {engine!r}")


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
    """Run one recovery pass over open Claude and Neon sessions."""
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
        claude_ans = room.open_sessions(engine="claude", live=False)
        if claude_ans.get("ok") is not True:
            err = claude_ans.get("error") or claude_ans
            print(f"store_read_error: open_sessions(claude) -> {err.get('code')}: {err.get('message')}", file=stream)
            return 1, results
        neon_ans = room.open_sessions(engine="antigravity", live=False)
        if neon_ans.get("ok") is not True:
            err = neon_ans.get("error") or neon_ans
            print(f"store_read_error: open_sessions(antigravity) -> {err.get('code')}: {err.get('message')}", file=stream)
            return 1, results

        rows = sorted(
            [*claude_ans["items"], *neon_ans["items"]],
            key=lambda r: str(r.get("id") or ""),
        )
        program_open_cache: dict[str, bool] = {}
        rpc_client = client
        mail: Mail | None = None

        for row in rows:
            sid = str(row["id"])
            engine = str(row["engine"])
            gen = row.get("generation")
            if row.get("close_requested_at") is not None:
                continue
            # Logical-open already excludes everyday parks. A standing seat stays excluded from crash recovery,
            # but its idle-parked holder is admitted: this is its one non-crash wake (spec [ap:8A9S5O] rev 14).
            if row.get("seat") in STANDING_SEATS and row.get("parked_reason") != "idle":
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

            proc_state = _check_process_state(row, proc=proc, boot_id_path=boot_id_path)
            if proc_state == "alive":
                continue
            if proc_state != "gone" or isinstance(gen, bool) or not isinstance(gen, int) or gen < 1:
                print(f"{sid} g{gen}: held not known", file=stream)
                results.append({"session": sid, "generation": gen, "status": "held", "reason": "not known"})
                continue

            if rpc_client is None:
                rpc_client = host_client.Client(socket_path)
            try:
                reply = _send_resume_rpc(rpc_client, engine, sid, gen)
            except (host_client.HostNotSent, host_client.HostReplyLost, OSError) as exc:
                print(f"{sid} g{gen}: host_unreachable ({exc})", file=stream)
                results.append(
                    {"session": sid, "generation": gen, "status": "host_unreachable", "detail": str(exc)}
                )
                exit_code = 1
                continue
            except host_client.HostError as exc:
                code = exc.code or "refused"
                print(f"{sid} g{gen}: refused {code}", file=stream)
                entry: dict[str, Any] = {"session": sid, "generation": gen, "status": "refused", "code": code}
                if code == "already_auto_recovered":
                    if mail is None:
                        mail = Mail(active_store)
                    notice_key = f"recover-loop:{sid}:{gen}"
                    notice_body = (
                        f"Session {sid} generation {gen} exited again after automatic recovery; "
                        "automatic recovery stopped and manual review/resume is required."
                    )
                    mail.send(
                        kind="notice",
                        to="role:inbox",
                        key=notice_key,
                        body=notice_body,
                        attested_actor=True,
                        act="notice",
                        env=env,
                    )
                    entry["notice_key"] = notice_key
                results.append(entry)
                continue

            new_gen = reply.get("generation") if isinstance(reply, Mapping) else None
            print(f"{sid} g{gen}: resumed -> g{new_gen}", file=stream)
            results.append({"session": sid, "generation": gen, "status": "resumed", "new_generation": new_gen})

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
#   comment=Crashed-session continuation act (act 8 / CH-R) and the idle-park wake: scans logical-open Claude and Neon sessions via Room (everyday parks excluded; an idle-parked held standing seat admitted, spec [ap:8A9S5O] rev 14, while unparked standing seats stay excluded), checks OS I-9 read_process and Room.recovery_work, sends one narrow 3-field recovery resume RPC per candidate as attested job:oc-session-recover so CH-R and X20 decide in core, emits one keyed recover-loop notice to role:inbox on already_auto_recovered, and installs its systemd unit/timer via X-12 oc_tripwire.check_timer_registry_for_enable deriving manager solely from the ONE unit registry.,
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
