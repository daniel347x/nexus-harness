#!/usr/bin/env python3
"""Build one service's environment from named sources: the systemd user manager, the names `config/native_surface.toml`
declares for that service, a built `PATH`, and what the start itself sets. Nothing else is copied.

A service never inherits its starter's environment (P5 [ap:QI5PMT] §3.1). What this promises, exactly: a service holds
a name only if the user manager holds it and no runtime's namespace claims it, or the inventory declares it for that
service, or the start site writes it. So no name of a calling session reaches a service, whatever a future version
calls it, unless someone declares it. The build happens at an exec boundary, never in place, because
`/proc/‹pid›/environ` shows a process's environment as it was at its `exec`. Names are recorded, values never.

    python3 scripts/service_env.py --service NAME CMD [ARG ...]   # exec CMD with that environment, one summary line
    python3 scripts/service_env.py --child CMD [ARG ...]          # exec CMD without any runtime's names
    python3 scripts/service_env.py --check --service NAME         # build without starting anything; exit 2 on an error

An unreadable manager is a named fallback (MANAGER_BASE from the starter, `PATH` from the starter, `fallback` true),
never an empty environment and never a refusal. An undeclared service name raises KeyError: a programming error.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

MANAGER_BASE = ("HOME", "LANG", "LOGNAME", "SHELL", "USER", "XDG_RUNTIME_DIR", "XDG_DATA_DIRS",
                "DBUS_SESSION_BUS_ADDRESS", "SSH_AUTH_SOCK")
"""The fixed names source 1 reads from the starter when the user manager cannot be read."""

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

_WSL_INTEROP = Path("/proc/sys/fs/binfmt_misc/WSLInterop")
_PROC_VERSION = Path("/proc/version")
_CMD = "/mnt/c/Windows/System32/cmd.exe"
_WSLPATH = "/usr/bin/wslpath"


def _native_surface():
    """The inventory module, imported where it is needed so `import service_env` survives a broken inventory."""
    import native_surface
    return native_surface


class Built(NamedTuple):
    env: dict[str, str]     # the environment to exec with
    record: dict            # names only: {service, inventory, manager, starter, built, set, fallback, path_skipped}


def _read_manager_env() -> dict[str, str]:
    """`systemctl --user show-environment`, within 5 s, with XDG_RUNTIME_DIR defaulting to /run/user/‹uid›."""
    seed = dict(os.environ)
    seed.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    out = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True,
                         timeout=5, env=seed)
    if out.returncode != 0:
        raise OSError(f"systemctl --user show-environment exited {out.returncode}")
    manager: dict[str, str] = {}
    for line in out.stdout.splitlines():
        name, separator, value = line.partition("=")
        if separator and name:
            manager[name] = value
    if not manager:
        raise OSError("systemctl --user show-environment returned no names")
    return manager


def _is_wsl() -> bool:
    """Both signals, because WSLInterop is absent on this WSL2 host and /proc/version alone is not proof of nothing."""
    try:
        if _WSL_INTEROP.exists():
            return True
    except OSError:
        pass
    try:
        version = _PROC_VERSION.read_text(encoding="utf-8", errors="replace").lower()
    except OSError:
        return False
    return "microsoft" in version or "wsl" in version


def _windows_user_profile() -> Path | None:
    """The active Windows user profile as a WSL path, or None. stdout only: cmd.exe warns about a UNC cwd on stderr."""
    try:
        cmd = _CMD if Path(_CMD).exists() else (shutil.which("cmd.exe") or "")
        if not cmd:
            return None
        out = subprocess.run([cmd, "/c", "echo %USERPROFILE%"], capture_output=True, text=True, env={},
                             stdin=subprocess.DEVNULL, timeout=5)
        if out.returncode != 0:
            return None
        windows_path = out.stdout.strip("\r\n").strip()
        if not windows_path.startswith("\\\\") and ":" not in windows_path:
            return None  # cmd.exe echoed the variable unexpanded, or answered something that is not a path
        converted = subprocess.run([_WSLPATH, "-u", windows_path], capture_output=True, text=True, env={},
                                   stdin=subprocess.DEVNULL, timeout=5)
        unix_path = converted.stdout.strip("\r\n").strip()
        if converted.returncode != 0 or not unix_path:
            return None
        return Path(unix_path)
    except Exception:
        return None


def _path_tail(surface, *, record: dict) -> list[str]:
    """The declared WSL-only tails, existing directories only; a missing or unresolvable entry is named, never a value."""
    config = surface.path_config()
    tail: list[str] = []
    for entry in config["wsl_system_tail"]:
        if Path(entry).is_dir():
            tail.append(entry)
        else:
            record["path_skipped"].append(entry)
    profile = _windows_user_profile()
    for relative in config["windows_user_tail"]:
        if profile is None:
            record["path_skipped"].append(relative)
            continue
        candidate = profile / relative
        if candidate.is_dir():
            tail.append(str(candidate))
        else:
            record["path_skipped"].append(relative)
    return tail


# @beacon[
#   id=service-env@service_environment,
#   slice_labels=opc-runtime-compat,opc-runtime-code,
#   kind=ast,
#   comment=Builds one service's environment from named sources: the systemd user manager (less every name a runtime's namespace claims), the names the inventory declares for it copied from the starter, a built PATH (local bins, the manager's PATH, and on WSL the declared system and Windows-user tails), and what the start passes. Nothing else is copied; an unreadable manager is a named fallback, never a refusal; names are recorded, never values.,
# ]
def service_environment(service: str, *, starter: Mapping[str, str] | None = None,
                        extra: Mapping[str, str] | None = None) -> Built:
    """→ Built(env, record) for one service. KeyError for a service the inventory does not declare."""
    surface = _native_surface()
    declaration = surface.service(service)
    starter_env = dict(os.environ if starter is None else starter)
    record: dict = {"service": service, "inventory": surface.revision(), "manager": [], "starter": [],
                    "built": ["PATH"], "set": [], "fallback": False, "path_skipped": []}
    try:
        manager = {name: value for name, value in _read_manager_env().items()
                   if surface.env_runtime(name) is None}
    except Exception:  # noqa: BLE001 — an unreadable manager is the named fallback, never a failed start
        record["fallback"] = True
        manager = {name: starter_env[name] for name in MANAGER_BASE if name in starter_env}
    record["manager"] = sorted(manager)
    env = dict(manager)
    for name in declaration["starter"]:
        if name in starter_env:
            env[name] = starter_env[name]
            record["starter"].append(name)
    record["starter"].sort()
    home = Path(env.get("HOME") or starter_env.get("HOME") or Path.home())
    seed_path = manager.get("PATH") or starter_env.get("PATH") or ""
    parts = [str(home / ".local/bin"), str(home / ".opencode/bin")]
    parts.extend(seed_path.split(os.pathsep) if seed_path else [])
    if _is_wsl():
        parts.extend(_path_tail(surface, record=record))
    built_path: list[str] = []
    for part in parts:
        if part and part not in built_path:
            built_path.append(part)
    env["PATH"] = os.pathsep.join(built_path)
    if extra:
        for name, value in extra.items():
            env[name] = value
            record["set"].append(name)
        record["set"].sort()
    record["path_skipped"].sort()
    return Built(env=env, record=record)


# @beacon[
#   id=service-env@child_environment,
#   slice_labels=opc-runtime-compat,
#   kind=ast,
#   comment=A parent's environment without every runtime's prefixes and session names, for native children and detached children of commands. A new name in a known namespace is dropped like the rest; everything outside those namespaces is kept, because a native child's parent is a built service already.,
# ]
def child_environment(environ: Mapping[str, str] | None = None) -> tuple[dict[str, str], list[str]]:
    """→ (a copy of `environ` (default os.environ) without any runtime's names, the sorted names it dropped)."""
    source = os.environ if environ is None else environ
    for name, value in source.items():
        if not isinstance(name, str) or not isinstance(value, str):
            raise ValueError("environment names and values must be strings")
    surface = _native_surface()
    dropped = sorted(name for name in source if surface.env_runtime(name) is not None)
    return {name: value for name, value in source.items() if surface.env_runtime(name) is None}, dropped


def summary_line(record: Mapping) -> str:
    """The one names-only line a start writes to its own log. Counts and `fallback`; never a value."""
    return (f'service={record["service"]} inventory={record["inventory"]} manager={len(record["manager"])} '
            f'starter={len(record["starter"])} built={len(record["built"])} set={len(record["set"])} '
            f'fallback={"true" if record["fallback"] else "false"} path_skipped={len(record["path_skipped"])}')


def _usage(problem: str) -> int:
    print(f'service_env.py: {problem}', file=sys.stderr)
    print('usage: service_env.py --service NAME CMD [ARG ...] | --child CMD [ARG ...] | --check --service NAME',
          file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    service = None
    check = False
    child = False
    index = 0
    while index < len(args):
        argument = args[index]
        if argument == "--check":
            check = True
            index += 1
        elif argument == "--child":
            child = True
            index += 1
        elif argument == "--service":
            if index + 1 >= len(args):
                return _usage("--service needs a name")
            service = args[index + 1]
            index += 2
        elif argument in ("-h", "--help"):
            print(__doc__)
            return 0
        else:
            break
    command = args[index:]
    if check:
        if service is None or command:
            return _usage("--check takes exactly one --service NAME and no command")
        try:
            built = service_environment(service)
        except Exception as error:  # noqa: BLE001 — only the inventory and the environment sources can fail here
            if type(error).__name__ == "InventoryError" or isinstance(error, (OSError, KeyError)):
                print(f'{type(error).__name__}: {error}', file=sys.stderr)
                return 2
            raise
        print(summary_line(built.record))
        return 0
    if child:
        if service is not None or not command:
            return _usage("--child takes one command and nothing else")
        env, dropped = child_environment()
        print(f'child dropped={len(dropped)}', file=sys.stderr)
        os.execvpe(command[0], command, env)
        return 0  # unreachable
    if service is not None:
        if not command:
            return _usage("--service needs a command")
        built = service_environment(service)
        print(summary_line(built.record), file=sys.stderr, flush=True)
        os.execvpe(command[0], command, built.env)
        return 0  # unreachable
    return _usage("one mode is required")


if __name__ == '__main__':
    raise SystemExit(main())
