#!/usr/bin/env python3
"""The one reading of open runtime-compatibility items (P5 [ap:QI5PMT] §7.1).

Each look is a fresh process and judges every item from its own source: one health call to the Claude host (which this
reading makes itself), one `systemctl --user show-environment` read of the manager's names, and one `/proc/‹pid›/environ`
read per running service. Names only, never a value, four small reads kept nowhere. A source it could not read is
listed in `unread`, never read as clean.

  oc.sh native status [--json]   every open item, or the telling that the machine is clean
  oc.sh native probe [--json]    what the calling shell holds that nothing accounts for, by name only

`unknown`, `overflow` (V2a), `check` and `missing` (V3) are the other legs' kinds; this leg judges `service`,
`inventory` and the sources it must read to do so.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

SCHEMA = 1
SHELL_BOOKKEEPING = frozenset({"PWD", "OLDPWD", "SHLVL", "_"})
SERVICES = ("claude-host", "opencode", "payload-proxy", "manager-app")
DISPLAY_NAMES = {"claude-host": "The Claude host", "opencode": "The OpenCode service",
                 "payload-proxy": "The payload proxy", "manager-app": "The Manager App"}
PROXY_PID_NAME = "opencode-payload-proxy/proxy.pid"
APP_PID_NAME = "opencode-companion/transcription-pane.pid"
NAMES_IN_ITEM = 20

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import service_env  # noqa: E402 — stdlib only, and it imports the inventory lazily

MANAGER_BASE = service_env.MANAGER_BASE


def _load_inventory():
    """The inventory of this snapshot. Imported here so `import oc_native` survives a broken inventory file."""
    import native_surface
    return native_surface


def _fetch_host_health() -> dict:
    from claude_headless.client import Client, SOCKET_PATH
    client = Client(Path(os.environ.get("OC_CLAUDE_HOST_SOCKET") or SOCKET_PATH))
    return client.request("health", deadline=time.monotonic() + 5.0)


def _read_manager() -> dict[str, str]:
    return service_env._read_manager_env()


def _read_proc_environ(pid: int) -> dict[str, str]:
    """One process's environment names and values as of its exec. Raises OSError when it cannot be read."""
    raw = Path(f"/proc/{int(pid)}/environ").read_bytes()
    environ: dict[str, str] = {}
    for record in raw.split(b"\0"):
        if not record:
            continue
        name, separator, value = record.partition(b"=")
        if separator:
            environ[name.decode("utf-8", "surrogateescape")] = value.decode("utf-8", "surrogateescape")
    return environ


def _cmdline(pid: int) -> list[str]:
    raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]


def _alive(pid: int) -> bool:
    return Path(f"/proc/{int(pid)}").exists()


def _pid_from(path: Path) -> int | None:
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return pid if pid > 0 and _alive(pid) else None


def _has_script(pid: int, script: str) -> bool:
    try:
        return any(Path(argument).name == script for argument in _cmdline(pid))
    except OSError:
        return False


def _proxy_port() -> str:
    return os.environ.get("OC_PROXY_PORT") or "4097"


def _is_proxy(pid: int) -> bool:
    """The pid file's process is the payload proxy: its argv names the proxy script on a port this machine configured."""
    try:
        arguments = _cmdline(pid)
    except OSError:
        return False
    if not any(Path(argument).name == "oc_payload_proxy.py" for argument in arguments):
        return False
    ports = {_proxy_port(), "4097"}
    return any(arguments[index] == "--port" and index + 1 < len(arguments) and arguments[index + 1] in ports
               for index in range(len(arguments) - 1))


def _service_pids(host_health: dict | None) -> dict[str, int]:
    """Every service running now, by the one place each is named: health, the API, or a pid file checked by cmdline."""
    pids: dict[str, int] = {}
    host_pid = (host_health or {}).get("host_pid")
    if isinstance(host_pid, int) and not isinstance(host_pid, bool) and host_pid > 0 and _alive(host_pid):
        pids["claude-host"] = host_pid
    try:
        import oc_client
        opencode_pid = int(oc_client.oc_info().get("pid") or 0)
    except (OSError, ValueError):
        opencode_pid = 0
    except Exception as error:  # noqa: BLE001 — an API that answered an error still means no readable service
        if type(error).__name__ != "OpenCodeError":
            raise
        opencode_pid = 0
    if opencode_pid > 0 and _alive(opencode_pid):
        pids["opencode"] = opencode_pid
    home = Path(os.path.expanduser("~"))
    proxy_pid = _pid_from(home / ".local/state" / PROXY_PID_NAME)
    if proxy_pid is not None and _is_proxy(proxy_pid):
        pids["payload-proxy"] = proxy_pid
    app_pid = _pid_from(home / ".local/state" / APP_PID_NAME)
    if app_pid is not None and _has_script(app_pid, "server.py"):
        pids["manager-app"] = app_pid
    return pids


# @beacon[
#   id=oc-native@reading,
#   slice_labels=opc-runtime-compat,opc-engine,
#   kind=ast,
#   comment=The one reading of open runtime-compatibility items, each judged from its own source at every look. V1a's two kinds: a service whose process holds a name outside its accounted set, and an inventory this process could not load; a source it could not read (the host, the manager, a service's /proc entry) is unread, never clean, and `host:native_surface` says the host cannot yet serve its own register.,
# ]
def reading(*, host_health: dict | None = None, now: float | None = None) -> dict:
    """→ the locked six-key reading: {schema, at, inventory, items, unread, runtimes}. Names only, never a value."""
    at = time.time() if now is None else float(now)
    items: list[dict] = []
    unread: set[str] = set()
    surface = None
    inventory_revision = None
    try:
        surface = _load_inventory()
        inventory_revision = surface.revision()
    except Exception as error:  # noqa: BLE001 — the one failure this reading owns is an inventory that does not load
        if not (isinstance(error, OSError) or type(error).__name__ == "InventoryError"):
            raise
        items.append({"key": "inventory", "kind": "inventory", "error": type(error).__name__,
                      "say": f"The inventory this reading judges by does not load ({type(error).__name__}: {error}); "
                             "nothing beside it is judged."})
    if host_health is None:
        try:
            host_health = _fetch_host_health()
        except Exception:  # noqa: BLE001 — an unreadable host is unread, never absent
            host_health = None
    if host_health is None:
        unread.add("host")
    elif "native_surface" not in host_health:
        unread.add("host:native_surface")
    manager = None
    try:
        manager = _read_manager()
    except Exception:  # noqa: BLE001 — an unreadable manager means no service item is judged at this look
        unread.add("manager")
    if surface is not None and manager is not None:
        base_accounted = set(manager) | set(MANAGER_BASE) | {"PATH"} | SHELL_BOOKKEEPING
        pids = _service_pids(host_health)
        for name in SERVICES:
            try:
                declaration = surface.service(name)  # this service's own declaration, never a union of all four
            except KeyError:
                unread.add("inventory")
                continue
            pid = pids.get(name)
            if pid is None:
                continue
            try:
                held = sorted(_read_proc_environ(pid))
            except OSError:
                unread.add(f"service:{name}")
                continue
            accounted = base_accounted | set(declaration["starter"]) | set(declaration["own"])
            unaccounted = [held_name for held_name in held if held_name not in accounted]
            if not unaccounted:
                continue
            agent_names = sum(1 for held_name in unaccounted if surface.env_runtime(held_name) is not None)
            items.append({"key": f"service:{name}", "kind": "service", "pid": pid,
                          "unaccounted": len(unaccounted), "agent_names": agent_names,
                          "names": unaccounted[:NAMES_IN_ITEM],
                          "say": f"{DISPLAY_NAMES[name]} (pid {pid}) holds {len(unaccounted)} name(s) its declaration "
                                 f"does not account for, {agent_names} of them in a runtime's namespace."})
    items.sort(key=lambda item: item["key"])
    return {"schema": SCHEMA, "at": at, "inventory": inventory_revision, "items": items,
            "unread": sorted(unread), "runtimes": {}}


def _probe_accounted(surface) -> set[str]:
    """Every name that is not the calling shell's own: the manager's, the base, the shell's, and the inventory's."""
    try:
        accounted = set(_read_manager())
    except Exception:  # noqa: BLE001 — probe still answers, and says so, when the manager cannot be read
        print("oc_native probe: the user manager is unreadable; judging against MANAGER_BASE only", file=sys.stderr)
        accounted = set(MANAGER_BASE)
    accounted |= set(MANAGER_BASE) | {"PATH"} | SHELL_BOOKKEEPING
    if surface is not None:
        for name in SERVICES:
            try:
                declaration = surface.service(name)
            except KeyError:
                continue
            accounted |= set(declaration["starter"]) | set(declaration["own"])
        for runtime in surface.RUNTIMES:
            for surface_name in ("env", "profile_env"):
                accounted |= set(surface.names(runtime, surface_name))
    return accounted


def probe() -> dict:
    """→ {"unaccounted": sorted names of this shell nothing accounts for, "agent_names": those in a runtime namespace}."""
    try:
        surface = _load_inventory()
    except Exception as error:  # noqa: BLE001 — a broken inventory must not hide the shell's own unaccounted names
        print(f"oc_native probe: the inventory does not load ({type(error).__name__}); "
              "no inventory name is accounted for", file=sys.stderr)
        surface = None
    accounted = _probe_accounted(surface)
    unaccounted = sorted(name for name in os.environ if name not in accounted)
    agent_names = [name for name in unaccounted if surface is not None and surface.env_runtime(name) is not None]
    return {"unaccounted": unaccounted, "agent_names": agent_names}


def _status_text(value: dict) -> str:
    lines = [f"Runtime compatibility: {len(value['items'])} open item(s), {len(value['unread'])} unread source(s); "
             f"inventory {value['inventory'] or '(unreadable)'}"]
    for item in value["items"]:
        lines.append(f"- {item['key']}: {item['say']}")
    if value["unread"]:
        lines.append(f"- unread: {', '.join(value['unread'])} (a reading with unread is not clean)")
    if not value["items"] and not value["unread"]:
        lines.append("- nothing open")
    lines.append("Review a name by committing an entry to config/native_surface.toml on main; docs/native-surface.md.")
    return "\n".join(lines)


def _usage(problem: str | None = None) -> int:
    if problem:
        print(f"oc_native.py: {problem}", file=sys.stderr)
    print("usage: oc_native.py status [--json] | probe [--json]", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        return _usage()
    command, flags = args[0], args[1:]
    as_json = "--json" in flags
    unknown = [flag for flag in flags if flag != "--json"]
    if unknown:
        return _usage(f"unknown argument(s): {', '.join(unknown)}")
    if command == "status":
        try:
            value = reading()
        except Exception as error:  # noqa: BLE001 — a crash that prevented a reading is the one failure status owns
            print(f"oc_native: {type(error).__name__}: {error}", file=sys.stderr)
            return 1
        print(json.dumps(value, ensure_ascii=False) if as_json else _status_text(value))
        return 0
    if command == "probe":
        value = probe()
        if as_json:
            print(json.dumps(value, ensure_ascii=False))
        else:
            for name in value["unaccounted"]:
                print(name)
        return 0
    return _usage(f"unknown command: {command}")


if __name__ == "__main__":
    raise SystemExit(main())
