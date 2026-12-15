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

An unreadable user manager, OS passwd entry, or WSL interop check raises ServiceEnvironmentError by name
(fail-closed, with zero starter-environment fallback). An undeclared service name raises KeyError: a programming error.
"""
from __future__ import annotations

import os
import pwd
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple


class ServiceEnvironmentError(RuntimeError):
    """Raised when a required first-class environment source cannot be read."""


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
    """Read `systemctl --user show-environment` with XDG_RUNTIME_DIR defaulting to /run/user/‹uid›."""
    seed = dict(os.environ)
    seed.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        out = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True, env=seed)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ServiceEnvironmentError(f"systemctl --user show-environment failed: {exc}") from exc
    if out.returncode != 0:
        raise ServiceEnvironmentError(f"systemctl --user show-environment exited {out.returncode}")
    manager: dict[str, str] = {}
    for line in out.stdout.splitlines():
        name, separator, value = line.partition("=")
        if separator and name:
            manager[name] = value
    if not manager:
        raise ServiceEnvironmentError("systemctl --user show-environment returned no names")
    return manager


def _is_wsl() -> bool:
    """Both signals, because WSLInterop may be absent on WSL2; non-ENOENT/ENOTDIR errors raise ServiceEnvironmentError."""
    try:
        _WSL_INTEROP.stat()
        return True
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError as exc:
        raise ServiceEnvironmentError(f"cannot stat {_WSL_INTEROP}: {exc}") from exc
    try:
        version = _PROC_VERSION.read_text(encoding="utf-8", errors="replace").lower()
    except OSError as exc:
        raise ServiceEnvironmentError(f"cannot read {_PROC_VERSION}: {exc}") from exc
    return "microsoft" in version or "wsl" in version


def _windows_user_profile() -> Path | None:
    """The active Windows user profile as a WSL path, or None strictly when cmd.exe is not installed."""
    try:
        os.stat(_CMD)
        cmd = _CMD
    except (FileNotFoundError, NotADirectoryError):
        cmd = shutil.which("cmd.exe") or ""
    except OSError as exc:
        raise ServiceEnvironmentError(f"cannot stat {_CMD}: {exc}") from exc
    if not cmd:
        return None
    try:
        out = subprocess.run([cmd, "/c", "echo %USERPROFILE%"], capture_output=True, text=True, env={},
                             stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ServiceEnvironmentError(f"cannot query Windows USERPROFILE via {cmd}: {exc}") from exc
    if out.returncode != 0:
        raise ServiceEnvironmentError(f"cmd.exe USERPROFILE query exited {out.returncode}")
    windows_path = out.stdout.strip("\r\n").strip()
    if not windows_path.startswith("\\\\") and ":" not in windows_path:
        raise ServiceEnvironmentError(f"cmd.exe returned non-path USERPROFILE: {windows_path!r}")
    try:
        converted = subprocess.run([_WSLPATH, "-u", windows_path], capture_output=True, text=True, env={},
                                   stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ServiceEnvironmentError(f"cannot convert Windows USERPROFILE via {_WSLPATH}: {exc}") from exc
    unix_path = converted.stdout.strip("\r\n").strip()
    if converted.returncode != 0 or not unix_path:
        raise ServiceEnvironmentError(f"wslpath exited {converted.returncode} for Windows USERPROFILE")
    return Path(unix_path)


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
#   comment=Builds one service's clean-startup environment fail-closed from systemctl --user show-environment (less runtime namespaces), OS passwd HOME, declared starter names, deterministic PATH (home bins, manager PATH, native_surface base_posix_path, and WSL tails), and explicit extras; raises ServiceEnvironmentError with zero starter fallback.,
# ]
def service_environment(service: str, *, starter: Mapping[str, str] | None = None,
                        extra: Mapping[str, str] | None = None) -> Built:
    """→ Built(env, record) for one service. KeyError for undeclared service; ServiceEnvironmentError on unreadable sources."""
    surface = _native_surface()
    declaration = surface.service(service)
    starter_env = dict(os.environ if starter is None else starter)
    record: dict = {"service": service, "inventory": surface.revision(), "manager": [], "starter": [],
                    "built": ["HOME", "PATH"], "set": [], "fallback": False, "path_skipped": []}
    manager = {name: value for name, value in _read_manager_env().items()
               if surface.env_runtime(name) is None}
    record["manager"] = sorted(manager)
    env = dict(manager)
    for name in declaration["starter"]:
        if name in starter_env:
            env[name] = starter_env[name]
            record["starter"].append(name)
    record["starter"].sort()
    try:
        pw_entry = pwd.getpwuid(os.getuid())
    except (KeyError, OSError) as exc:
        raise ServiceEnvironmentError(f"cannot read OS passwd entry for uid {os.getuid()}: {exc}") from exc
    home_dir = pw_entry.pw_dir.strip() if isinstance(pw_entry.pw_dir, str) else ""
    if not home_dir:
        raise ServiceEnvironmentError(f"OS passwd entry for uid {os.getuid()} has blank home directory")
    env["HOME"] = home_dir
    parts: list[str] = [f"{home_dir}/.local/bin", f"{home_dir}/.opencode/bin"]
    if manager.get("PATH"):
        parts.extend(manager["PATH"].split(os.pathsep))
    parts.extend(surface.path_config()["base_posix_path"])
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
            if type(error).__name__ == "InventoryError" or isinstance(error, (ServiceEnvironmentError, OSError, KeyError)):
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
