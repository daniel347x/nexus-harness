#!/usr/bin/env python3
"""The one reading of open runtime-compatibility items (P5 [ap:QI5PMT] §7.1).

Each look is a fresh process and judges every item from its own source: one health call to the Claude host (which this
reading makes itself), one `systemctl --user show-environment` read of the manager's names, one `/proc/‹pid›/environ`
read per running service, and at most three small verdict files per installed runtime. Names only, never a value,
four small reads kept nowhere. A source it could not read is listed in `unread`, never read as clean.

  oc.sh native status [--json]   every open item, or the telling that the machine is clean
  oc.sh native probe [--json]    what the calling shell holds that nothing accounts for, by name only
  oc.sh native review RUNTIME    one evidence packet beside the verdict, then the fixed review prompt
  oc.sh native review --apply    start one non-Claude review seat to classify, test, commit and push open unknowns

`unknown`, `overflow` (V2a), `check` and `missing` (V3) are the other legs' kinds; this leg judges `service`,
`inventory` and the sources it must read to do so.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import subprocess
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
CONTEXT_BYTES = 150
DEFAULT_REVIEW_AGENT = "quick-sol61-high"   # non-Fast GPT-6.1 Sol on OpenCode: zero Claude, zero Neon
REVIEW_AGENT_ENV = "OC_NATIVE_REVIEW_AGENT"

# Each runtime's installed binary, one monkeypatchable table so a test names fixture files and nothing hashes the host's
# real binaries. `harness` has no binary. Claude resolves through the launcher's symlink; Antigravity and OpenCode
# honour their documented env overrides.
BINARY_PATHS: dict[str, Path] = {
    "claude": Path(os.path.expanduser("~/.local/bin/claude")),
    "antigravity": Path(os.environ.get("OC_AGY_BIN") or os.path.expanduser("~/.local/bin/agy")),
    "opencode": Path(os.environ.get("OC_OPENCODE_BIN") or os.path.expanduser("~/.opencode/bin/opencode")),
}
# The runtimes whose verdict is keyed by their installed binary's bytes (§6.2). OpenCode's `shell_names` (`UP-19`)
# verdict is keyed by the candidate source tree's digest (§6.3): an exact `check-opencode-<binary sha12>.json` can
# never exist, so its reading falls back to the newest `check-opencode-*.json` and never emits an `unchecked` item
# that nothing could close.
BINARY_CHECK_RUNTIMES = frozenset({"claude", "antigravity"})
SOURCE_LOCI = ("core/src/shell.ts", "core/src/pty.ts", "core/src/tool/plugin/shell.ts")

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


# ───────────────────────────── the installed artifacts and their verdicts ─────────────────────────────

def _state_root(state_root=None) -> Path:
    if state_root is not None:
        return Path(state_root)
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "opencode-companion" / "native-surface"


def _companion_state() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "opencode-companion"


def _iso_utc(at: float) -> str:
    import datetime as dt
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _write_json_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _read_json_file(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def binary_path(runtime: str) -> Path | None:
    """The installed binary's resolved path, or None when there is no binary for this runtime on disk."""
    configured = BINARY_PATHS.get(runtime)
    if configured is None:
        return None
    try:
        resolved = Path(configured).resolve()
    except OSError:
        return None
    return resolved if resolved.is_file() else None


def artifact_record(runtime: str, *, state_root=None, unread: set | None = None) -> dict | None:
    """The installed binary's `{path, size, mtime_ns, inode, sha256, sha12}`, cached in `artifacts.json`.

    The file is derived: it is read again only when that four-part fingerprint changes, and rewritten by rename. A
    cache that does not parse is reported in `unread` and rebuilt. None when the binary is absent.
    """
    path = binary_path(runtime)
    if path is None:
        return None
    root = _state_root(state_root)
    root.mkdir(parents=True, exist_ok=True)
    cache_path = root / "artifacts.json"
    document = None
    try:
        document = json.loads(cache_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        document = None
    except (OSError, ValueError):
        if unread is not None:
            unread.add("artifacts")
    if not (isinstance(document, dict) and document.get("schema") == 1
            and isinstance(document.get("runtimes"), dict)):
        document = {"schema": 1, "at": _iso_utc(time.time()), "runtimes": {}}
    status = path.stat()
    fingerprint = {"path": str(path), "size": status.st_size,
                   "mtime_ns": status.st_mtime_ns, "inode": status.st_ino}
    record = document["runtimes"].get(runtime)
    if not (isinstance(record, dict) and all(record.get(key) == value for key, value in fingerprint.items())
            and isinstance(record.get("sha256"), str)):
        digest = _sha256(path)
        record = {**fingerprint, "sha256": digest, "sha12": digest[:12]}
        document["runtimes"][runtime] = record
        document["at"] = _iso_utc(time.time())
        _write_json_atomic(cache_path, document)
    return record


def _newest_runtime_verdict(root: Path, runtime: str, unread: set | None = None) -> dict | None:
    """The newest `check-<runtime>-*.json` under `root`, ordered by (st_mtime_ns, name) descending.

    Used where the artifact's identity is not the installed binary's bytes (OpenCode's `UP-19` verdict keys the
    candidate source tree's digest). The newest file that does not parse, or is not an object, is `unread` — never
    silently skipped in favour of an older verdict.
    """
    candidates = []
    for path in root.glob(f"check-{runtime}-*.json"):
        try:
            candidates.append((path.stat().st_mtime_ns, path.name, path))
        except OSError:
            continue
    for _, _, path in sorted(candidates, reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            if unread is not None:
                unread.add(f"verdict:{runtime}")
            return None
        return data
    return None


def installed_verdict(runtime: str, *, state_root=None, unread: set | None = None) -> dict | None:
    """The verdict for the installed artifact; None when there is none (a check item, not unread).

    A verdict file that exists but does not parse is `unread` for that runtime: the verdict may exist and cannot be
    read as absent or as clean. Runtimes outside `BINARY_CHECK_RUNTIMES` are keyed by a digest of something other
    than the installed binary (OpenCode's `UP-19`: the candidate source tree), so their newest verdict is read
    instead of an exact `check-<runtime>-<binary sha12>.json` no writer can create.
    """
    record = artifact_record(runtime, state_root=state_root, unread=unread)
    if record is None:
        return None
    root = _state_root(state_root)
    path = root / f"check-{runtime}-{record['sha12']}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if runtime in BINARY_CHECK_RUNTIMES:
            return None
        return _newest_runtime_verdict(root, runtime, unread)
    except (OSError, ValueError):
        if unread is not None:
            unread.add(f"verdict:{runtime}")
        return None
    return data if isinstance(data, dict) else None


def _unit_active(runtime: str, sha12: str) -> bool:
    """The transient check unit for these bytes is running now, read from systemd, never remembered."""
    unit = f"oc-native-check-{runtime}-{sha12}.service"
    try:
        done = subprocess.run(["systemctl", "--user", "show", "-p", "ActiveState", "--value", unit],
                              capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and done.stdout.strip() in ("active", "activating")


def _check_started(runtime: str, sha12: str) -> bool:
    """The minute check's row memory recorded a start for these bytes (`engine-check.json`, read as optional JSON)."""
    data = _read_json_file(_companion_state() / "engine" / "engine-check.json")
    if data is None:
        return False
    try:
        memory = data["native-surface"]["check_started"][runtime]
    except (KeyError, TypeError):
        return False
    if isinstance(memory, dict):
        return memory.get("sha12") == sha12 or isinstance(memory.get(sha12), str)
    return False


def _check_item(runtime: str, record: dict, verdict: dict | None) -> dict | None:
    """The `check` item while the installed binary has no conclusive verdict (§7.1)."""
    sha12 = record["sha12"]
    if isinstance(verdict, dict) and verdict.get("state") != "inconclusive":
        return None
    if isinstance(verdict, dict):
        state = "inconclusive"
    elif _unit_active(runtime, sha12):
        state = "running"
    elif _check_started(runtime, sha12):
        state = "failed_to_run"
    else:
        state = "unchecked"
    version = (verdict or {}).get("version") or "the installed binary"
    says = {
        "unchecked": f"{runtime} {version} (sha12 {sha12}) has no check verdict yet; a static check is due.",
        "running": f"{runtime} {version} (sha12 {sha12}) is being checked now.",
        "failed_to_run": f"{runtime} {version} (sha12 {sha12}) had a check start that ended without a verdict.",
        "inconclusive": f"{runtime} {version} (sha12 {sha12}) has an inconclusive verdict ({(verdict or {}).get('at')}): "
                        "a required check could not run.",
    }
    return {"key": f"check:{runtime}", "kind": "check", "state": state, "sha12": sha12, "say": says[state]}


def _verdict_only_check_item(runtime: str, record: dict, verdict: dict | None) -> dict | None:
    """A runtime without a static binary check (OpenCode) is never `unchecked`: only an inconclusive verdict is an item."""
    if not isinstance(verdict, dict) or verdict.get("state") != "inconclusive":
        return None
    binary = verdict.get("binary") if isinstance(verdict.get("binary"), dict) else {}
    sha12 = str(binary.get("sha256") or "")[:12] or record["sha12"]
    version = verdict.get("version") or "the installed artifact"
    return {"key": f"check:{runtime}", "kind": "check", "state": "inconclusive", "sha12": sha12,
            "say": f"{runtime} {version} (sha12 {sha12}) has an inconclusive verdict ({verdict.get('at')}): "
                   "a required check could not run."}


def _verdict_items(runtime: str, verdict: dict, surface, at: float) -> list[dict]:
    """The verdict-sourced `unknown` and `missing` items, judged against the inventory this process loaded."""
    items: list[dict] = []
    version = verdict.get("version")
    versions = [version] if isinstance(version, str) and version else []
    first_at = verdict.get("at") or _iso_utc(at)
    for entry in verdict.get("items") or []:
        if not isinstance(entry, dict):
            continue
        surface_name, name, change = entry.get("surface"), entry.get("name"), entry.get("change")
        if not (isinstance(surface_name, str) and isinstance(name, str)):
            continue
        if change == "new" and not surface.known(runtime, surface_name, name):
            items.append({
                "key": f"unknown:{runtime}/{surface_name}/{name}", "kind": "unknown", "runtime": runtime,
                "surface": surface_name, "name": name, "versions": versions, "first_at": first_at,
                "count": 1, "effect": "review", "source": "verdict",
                "say": f"{runtime} {version or '(version unknown)'} has a {surface_name} name the inventory does "
                       f"not know: {name} (first seen {first_at}).",
            })
        elif change == "missing" and (name in surface.names(runtime, surface_name, "consumed")
                                      or name in surface.names(runtime, surface_name, "set")):
            items.append({
                "key": f"missing:{runtime}/{surface_name}/{name}", "kind": "missing", "runtime": runtime,
                "surface": surface_name, "name": name, "versions": versions, "first_at": first_at,
                "count": 1, "effect": "review", "source": "verdict",
                "say": f"{runtime} {version or '(version unknown)'} no longer has {surface_name} {name}, and the "
                       "inventory says the code consumes it.",
            })
    return items


def _artifacts_and_verdicts(items: list[dict], unread: set, surface, at: float) -> dict[str, dict]:
    """Populate `runtimes` and append the `check`, `unknown` (verdict half) and `missing` items; at every look."""
    runtimes: dict[str, dict] = {}
    for runtime in BINARY_PATHS:
        try:
            record = artifact_record(runtime, unread=unread)
        except OSError:
            unread.add("artifacts")
            continue
        if record is None:
            continue
        try:
            verdict = installed_verdict(runtime, unread=unread)
        except OSError:
            unread.add(f"verdict:{runtime}")
            verdict = None
        state = verdict.get("state") if isinstance(verdict, dict) else None
        if runtime in BINARY_CHECK_RUNTIMES:
            runtimes[runtime] = {
                "version": verdict.get("version") if isinstance(verdict, dict) else None,
                "sha12": record["sha12"],
                "verdict": state or "unchecked",
                "checked_at": verdict.get("at") if isinstance(verdict, dict) else None,
            }
            check = _check_item(runtime, record, verdict)
        else:
            # The verdict is keyed by another artifact's digest: nothing can make it `unchecked` or `failed_to_run`.
            runtimes[runtime] = {
                "version": verdict.get("version") if isinstance(verdict, dict) else None,
                "sha12": record["sha12"],
                "verdict": state or "none",
                "checked_at": verdict.get("at") if isinstance(verdict, dict) else None,
            }
            check = _verdict_only_check_item(runtime, record, verdict)
        if check is not None:
            items.append(check)
        if surface is not None and isinstance(verdict, dict):
            items.extend(_verdict_items(runtime, verdict, surface, at))
    return runtimes


# @beacon[
#   id=oc-native@reading,
#   slice_labels=opc-runtime-compat,opc-engine,
#   kind=ast,
#   comment=The one reading of open runtime-compatibility items, each judged from its own source at every look: the host register of unknown native names (an item while the inventory this process loaded does not know it, or while a blocking effect waits on the host's next warm restart), a register that overflowed, a service whose process holds a name outside its accounted set, an inventory this process could not load, an installed binary with no conclusive verdict, and the verdict's own unknown and missing names. A source it could not read (the host, the manager, a service's /proc entry) is unread, never clean; `runtimes` carries each installed binary's version, sha12 and verdict. A runtime without a static binary check (OpenCode) reads its newest source-tree UP-19 verdict as-is and never emits an unchecked check item.,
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
    runtimes = _artifacts_and_verdicts(items, unread, surface, at)
    if surface is not None and isinstance((host_health or {}).get("native_surface"), dict):
        host_items = _host_surface_items(host_health, surface, inventory_revision)
        if host_items:
            # One item per key: the host's own record wins over a verdict's sighting of the same name.
            host_keys = {item["key"] for item in host_items}
            items = [item for item in items if not (item["key"] in host_keys and item["kind"] == "unknown")]
            items.extend(host_items)
    items.sort(key=lambda item: item["key"])
    return {"schema": SCHEMA, "at": at, "inventory": inventory_revision, "items": items,
            "unread": sorted(unread), "runtimes": runtimes}


def _host_surface_items(host_health, surface, inventory_revision) -> list[dict]:
    """The host register's open items: unknown native names and an overflow (P5 §7.1, §5.3). Names only, never a value."""
    host_ns = (host_health or {}).get("native_surface")
    if not isinstance(host_ns, dict):
        return []
    host_inventory = host_ns.get("inventory")
    items: list[dict] = []
    for entry in host_ns.get("unknown") or []:
        if not isinstance(entry, dict):
            continue
        runtime, surface_name, name = entry.get("runtime"), entry.get("surface"), entry.get("name")
        if not (isinstance(runtime, str) and isinstance(surface_name, str) and isinstance(name, str)):
            continue
        effect = entry.get("effect")
        versions = list(entry.get("versions") or [])
        known_here = surface.known(runtime, surface_name, name)
        waiting = effect in ("refuses_collection", "holds_settlement", "refused") and host_inventory != inventory_revision
        if known_here and not waiting:
            continue  # the inventory this process loaded knows it and nothing waits on a restart
        if waiting:
            say = (f"{runtime}/{surface_name}/{name} ({effect}) was unknown to the host; the inventory now knows it: "
                   "reviewed; takes effect at the host's next warm restart.")
        else:
            say = (f"The host recorded an unknown native item, {runtime}/{surface_name}/{name} ({effect}); "
                   "the inventory this reading loaded does not know it.")
        items.append({"key": f"unknown:{runtime}/{surface_name}/{name}", "kind": "unknown",
                      "runtime": runtime, "surface": surface_name, "name": name, "effect": effect,
                      "versions": versions, "first_at": entry.get("first_at"), "count": entry.get("count"),
                      "source": "host", "say": say})
    overflow = (host_ns.get("overflow") or {}).get("count", 0)
    if isinstance(overflow, int) and overflow > 0:
        items.append({"key": "overflow:host", "kind": "overflow", "count": overflow,
                      "say": f"The host native-surface register overflowed ({overflow} record(s) evicted past cap); "
                             "review open items and restart the host."})
    return items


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


def _ascii_context(path: Path, name: str) -> str:
    """About 300 bytes of the artifact's bytes around the name, rendered ASCII and one line (never a value)."""
    try:
        data = path.read_bytes()
    except OSError:
        return "(the artifact could not be read)"
    at = data.find(name.encode("utf-8"))
    if at < 0:
        return "(the name does not appear as plain bytes)"
    chunk = data[max(0, at - CONTEXT_BYTES): at + CONTEXT_BYTES]
    text = "".join(
        chr(b) if 32 <= b <= 126 else (r"\n" if b == 10 else r"\r" if b == 13 else r"\t" if b == 9 else f"\\x{b:02x}")
        for b in chunk
    )
    return text.strip()


def _source_context(path: Path, name: str) -> str | None:
    """The first line that names the literal in the candidate's shell loci, or None."""
    for rel in SOURCE_LOCI:
        try:
            text = (path / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        at = text.find(name)
        if at >= 0:
            start = text.rfind("\n", 0, at) + 1
            end = text.find("\n", at)
            line = text[start:end if end >= 0 else len(text)].strip()
            return f"{rel}: {line[:300]}"
    return None


def _inventory_section(runtime: str, surface_name: str) -> str:
    """The inventory table the item touches, header and first lines, from this checkout's config."""
    path = Path(__file__).resolve().parent.parent / "config" / "native_surface.toml"
    header = f"[surface.{runtime}.{surface_name}]"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return "(the inventory file is unreadable)"
    kept: list[str] = []
    inside = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            if inside:
                break
            inside = stripped == header
            if inside:
                kept.append(line)
            continue
        if inside:
            kept.append(line)
            if len(kept) >= 9:
                break
    return "\n".join(kept) if kept else f"(the inventory has no {header} section)"


def _newest_other_verdict(root: Path, runtime: str, sha12: str) -> dict | None:
    entries = []
    for candidate in root.glob(f"check-{runtime}-*.json"):
        if candidate.stem == f"check-{runtime}-{sha12}":
            continue
        data = _read_json_file(candidate)
        if data is None:
            continue
        try:
            mtime = candidate.stat().st_mtime_ns
        except OSError:
            continue
        entries.append((str(data.get("at") or ""), mtime, data))
    return max(entries)[2] if entries else None


def _fixed_prompt() -> str:
    """The exact fenced `text` block under `## Fixed review prompt` in docs/native-surface.md, read at runtime."""
    path = Path(__file__).resolve().parent.parent / "docs" / "native-surface.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return "(docs/native-surface.md is unreadable; the fixed review prompt is missing)"
    heading = text.find("## Fixed review prompt")
    start = text.find("```", heading if heading >= 0 else 0)
    end = text.find("\n```", start + 3) if start >= 0 else -1
    if start < 0 or end < 0:
        return "(the fixed review prompt is missing from docs/native-surface.md)"
    return text[start:end + 4]


def _artifact_context(artifact_path: Path | None, name: str, *, source: str = "verdict", effect: str | None = None) -> str:
    """Artifact context line for one review item (names/code only, never env values)."""
    if artifact_path is None:
        return f"(recorded at runtime by the host register; effect {effect or 'unknown'})"
    if artifact_path.is_dir():
        return _source_context(artifact_path, name) or "(not found in the candidate's shell loci)"
    context = _ascii_context(artifact_path, name)
    if source == "host" and context == "(the name does not appear as plain bytes)":
        return f"(recorded at runtime by the host register, effect {effect or 'unknown'}; not a plain binary literal)"
    return context


def _host_unknowns_for(runtime: str, host_health: dict | None, surface) -> list[dict]:
    """Open host-register unknown entries for `runtime` that the loaded inventory still does not know."""
    host_ns = (host_health or {}).get("native_surface")
    if not isinstance(host_ns, dict):
        return []
    found: list[dict] = []
    for entry in host_ns.get("unknown") or ():
        if not isinstance(entry, dict) or entry.get("runtime") != runtime:
            continue
        surface_name, name = entry.get("surface"), entry.get("name")
        if not (isinstance(surface_name, str) and isinstance(name, str)):
            continue
        if surface is not None and surface.known(runtime, surface_name, name):
            continue
        found.append(entry)
    return found


def review(runtime: str, *, state_root=None, host_health: dict | None = None, out=print) -> int:
    """Write one evidence packet covering open verdict and host-register items, then print the fixed prompt."""
    if runtime not in BINARY_PATHS:
        print(f"oc_native review: unknown runtime {runtime!r} (known: {', '.join(sorted(BINARY_PATHS))})",
              file=sys.stderr)
        return 1
    surface = None
    inventory_line = "(this process could not load it)"
    try:
        surface = _load_inventory()
        inventory_line = surface.revision()
    except Exception:  # noqa: BLE001 — a review still writes what it can when the inventory does not load
        pass
    if host_health is None:
        try:
            host_health = _fetch_host_health()
        except Exception:  # noqa: BLE001 — offline host still writes any verdict packet
            host_health = None
    host_unknowns = _host_unknowns_for(runtime, host_health, surface)
    record = artifact_record(runtime, state_root=state_root)
    if record is None and not host_unknowns:
        print(f"oc_native review: no binary for {runtime} at {BINARY_PATHS[runtime]}", file=sys.stderr)
        return 1
    verdict = installed_verdict(runtime, state_root=state_root) if record is not None else None
    if verdict is None and not host_unknowns:
        print(f"oc_native review: no verdict for {runtime} sha12 {record['sha12']}; run its check first", file=sys.stderr)
        return 1
    root = _state_root(state_root)
    sha12 = record["sha12"] if record is not None else "host"
    # The verdict's own artifact wins when it is a different one (OpenCode's verdict names the candidate source
    # tree): its sha256 is the packet's identity and, when that path still exists, the context reads real source
    # lines. A Claude verdict whose staged `claude-check-*` path was deleted falls back to the installed binary.
    verdict_binary = (verdict or {}).get("binary") if isinstance((verdict or {}).get("binary"), dict) else {}
    artifact_sha256 = str(verdict_binary.get("sha256") or (record["sha256"] if record is not None else ""))
    artifact_sha12 = artifact_sha256[:12] if artifact_sha256 else "host"
    candidate_path = verdict_binary.get("path")
    artifact_path = (Path(candidate_path) if isinstance(candidate_path, str) and Path(candidate_path).exists()
                     else Path(record["path"]) if record is not None else None)
    lines = [
        f"runtime: {runtime}",
        f"current: {(verdict or {}).get('version') or '(version unknown)'} sha256 {artifact_sha256 or '(no binary)'}",
        (f"verdict: {verdict.get('state')} at {verdict.get('at')} (mode {verdict.get('mode')})"
         if verdict is not None else "verdict: none (host register only)"),
    ]
    previous = _newest_other_verdict(root, runtime, artifact_sha12) if artifact_sha12 != "host" else None
    lines.append(
        f"previous: {previous.get('version') or '(version unknown)'} sha256 "
        f"{(previous.get('binary') or {}).get('sha256', '')}" if previous is not None else "previous: none")
    lines.append(f"inventory: {inventory_line}")
    unclassified: list[tuple[str, dict, str]] = []
    seen: set[tuple] = set()
    candidates = [(None, entry) for entry in (verdict or {}).get("items") or [] if isinstance(entry, dict)]
    for check in (verdict or {}).get("checks") or []:
        if isinstance(check, dict):
            candidates += [(check.get("id"), entry) for entry in check.get("review") or [] if isinstance(entry, dict)]
    for check_id, entry in candidates:
        surface_name, name, change = entry.get("surface"), entry.get("name"), entry.get("change")
        if not (isinstance(surface_name, str) and isinstance(name, str)):
            continue
        if surface is not None:
            if change == "new" and surface.known(runtime, surface_name, name):
                continue
            if change == "missing" and not (name in surface.names(runtime, surface_name, "consumed")
                                            or name in surface.names(runtime, surface_name, "set")):
                continue
        key = (surface_name, name, change)
        if key in seen:
            continue
        seen.add(key)
        unclassified.append((check_id or entry.get("check") or "verdict", entry, "verdict"))
    for entry in host_unknowns:
        surface_name, name = entry["surface"], entry["name"]
        key = (surface_name, name, "new")
        if key in seen:
            continue
        seen.add(key)
        effect = entry.get("effect") or "recorded"
        unclassified.append((f"host:{effect}", {**entry, "change": "new"}, "host"))
    lines.append("")
    lines.append(f"unclassified: {len(unclassified)}")
    for check_id, entry, source in unclassified:
        surface_name, name = entry["surface"], entry["name"]
        context = _artifact_context(artifact_path, name, source=source, effect=entry.get("effect"))
        extra = ""
        if source == "host":
            versions = ", ".join(str(v) for v in (entry.get("versions") or ())) or "unknown"
            extra = f" · versions {versions} · count {entry.get('count', 1)}"
        lines.append("")
        lines.append(f"- {runtime}/{surface_name}/{name} · change {entry.get('change') or 'unknown'} · "
                     f"check {check_id}{extra}")
        lines.append(f"  artifact: {context}")
        lines.append("  inventory:")
        for line in _inventory_section(runtime, surface_name).splitlines():
            lines.append(f"    {line}")
    packet = root / f"review-{runtime}-{sha12}.txt"
    packet.parent.mkdir(parents=True, exist_ok=True)
    packet.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out(f"Review packet: {packet}")
    out("")
    out(_fixed_prompt())
    return 0


def _review_session_busy(session_id: str) -> bool:
    """True while a previously started OpenCode review seat is still turning or owns a running shell."""
    if not isinstance(session_id, str) or not session_id:
        return False
    try:
        import oc_client
        import oc_seat
        ok, active = oc_client.oc_status()
        if ok and session_id in active:
            return True
        shells = oc_client.oc_running_shells(directories=[oc_seat.QUICK_DIR])
        return bool(shells.get(session_id))
    except Exception:  # noqa: BLE001 — unreadable OpenCode lets start_quick report the real admission error
        return False


def _load_keys_file(path: str | Path) -> list[str]:
    raw = Path(path).read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except ValueError:
        return [line.strip() for line in raw.splitlines() if line.strip()]
    if isinstance(data, dict) and isinstance(data.get("keys"), list):
        return [str(k) for k in data["keys"] if isinstance(k, str) and k.strip()]
    if isinstance(data, list):
        return [str(k) for k in data if isinstance(k, str) and k.strip()]
    return []


def _batch_packet_text(targets: list[dict], reading_data: dict, *, state_root=None) -> str:
    """One combined evidence packet for a batch of open unclassified `unknown` items across runtimes."""
    lines = [
        f"inventory: {reading_data.get('inventory') or '(unreadable)'}",
        f"generated_at: {_iso_utc(time.time())}",
        f"unclassified: {len(targets)}",
    ]
    artifacts: dict[str, Path | None] = {}
    for runtime in sorted({str(item.get("runtime") or "") for item in targets if item.get("runtime")}):
        info = (reading_data.get("runtimes") or {}).get(runtime) or {}
        lines.append(f"runtime {runtime}: version {info.get('version') or '(unknown)'} "
                     f"sha12 {info.get('sha12') or '(none)'} verdict {info.get('verdict') or 'none'}")
        record = artifact_record(runtime, state_root=state_root)
        verdict = installed_verdict(runtime, state_root=state_root) if record is not None else None
        verdict_binary = (verdict or {}).get("binary") if isinstance((verdict or {}).get("binary"), dict) else {}
        candidate_path = verdict_binary.get("path")
        artifacts[runtime] = (Path(candidate_path) if isinstance(candidate_path, str) and Path(candidate_path).exists()
                              else Path(record["path"]) if record is not None else None)
    for item in targets:
        runtime = str(item.get("runtime") or "unknown")
        surface_name = str(item.get("surface") or "unknown")
        name = str(item.get("name") or item.get("key") or "unknown")
        source = str(item.get("source") or "unknown")
        effect = str(item.get("effect") or "unknown")
        versions = ", ".join(str(v) for v in (item.get("versions") or ())) or "unknown"
        context = _artifact_context(artifacts.get(runtime), name, source=source, effect=effect)
        lines.append("")
        lines.append(f"- {runtime}/{surface_name}/{name} · source {source} · effect {effect} · "
                     f"versions {versions} · count {item.get('count', 1)}")
        lines.append(f"  say: {item.get('say') or ''}")
        lines.append(f"  artifact: {context}")
        lines.append("  inventory:")
        for line in _inventory_section(runtime, surface_name).splitlines():
            lines.append(f"    {line}")
    return "\n".join(lines) + "\n"


def _auto_review_prompt(session_id: str, packet: Path, targets: list[dict], repo: Path, oc_sh: Path,
                        inventory_rev: str | None, batch_id: str) -> str:
    """Inline assignment for the automated native-surface review seat (non-Claude, non-Neon, zero Workflowy)."""
    keys_block = "\n".join(f"- {item['key']} (source: {item.get('source')}, effect: {item.get('effect')})"
                           for item in targets)
    return "\n".join([
        f"You are a native-surface review seat (session {session_id}). Your whole task is inline below — "
        "there is no Workflowy socket to read or write; do not touch Workflowy.",
        "",
        "**Build no limitation, refusal or safety 'for Dan's own good'.** Classify only what the evidence proves, "
        "edit only `config/native_surface.toml`, and leave out any item that is ambiguous, needs a code/test change, "
        "or fails an existing test.",
        "",
        f"## Batch `{batch_id}` ({len(targets)} open unclassified item(s))",
        f"- Repository: `{repo}`",
        f"- Evidence packet: `{packet}`",
        f"- Expected inventory revision at start: `{inventory_rev or '(unknown)'}`",
        "- Items to classify:",
        keys_block,
        "",
        "## Steps",
        f"1. Read `{repo / 'docs/native-surface.md'}` and the evidence packet `{packet}` in full, then read the "
        f"relevant code under `{repo / 'scripts'}` and `{repo / 'config/native_surface.toml'}` on `main`.",
        "2. For each listed item, decide its `status` (`consumed` with `consumer = \"file::symbol\"`, `ignored` with "
        "a non-empty `why`, `session`, or `set`, plus `version` when known) from the actual code and packet. "
        "If an item cannot be settled from evidence, or requires a code or test change, leave it out — never guess, "
        "and never edit code or test files.",
        "3. If at least one item classifies cleanly:",
        f"   - Run `git -C {repo} fetch origin main` and create your own git worktree on ext4 under "
        f"`$HOME/oc-worktrees/native-review-{batch_id}` on branch `quick/native-review-{batch_id}` from `origin/main` "
        f"(never edit `{repo}`, never `git stash`; scratch under "
        f"`/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/native-review-{batch_id}/`).",
        "   - Edit ONLY `config/native_surface.toml`, adding each classified entry under its "
        "`[surface.<runtime>.<surface>]` table.",
        "   - Run targeted tests in your worktree through the project runner:",
        "     `bash scripts/run_tests.sh scripts/test_native_surface.py scripts/test_native_check.py "
        "scripts/test_oc_native.py scripts/test_native_register.py scripts/test_service_env.py`",
        "     If any entry causes a test failure, remove ONLY that entry, re-run until green, and record it as left out.",
        f"   - Commit ONLY `config/native_surface.toml` (`Inventory: review <N> native-surface item(s) (batch {batch_id})`), "
        "rebase onto latest `origin/main` (stop and report on a real conflict), push `HEAD:main` to `origin`, "
        f"fast-forward `{repo}` `main` if clean, and remove your worktree, branch, and scratch folder.",
        f"   - Verify with `bash {oc_sh} native status` that the inventory loads cleanly and the open count dropped "
        "by the number applied. Restart nothing.",
        "4. Send ONE short notice (1–3 lines, under 500 characters) to the Manager's inbox batch (never interrupting Dan):",
        f"   `bash {oc_sh} steer --manager --asks --file - <<'EOF'`",
        "   State: commit hash (or no commit), count and names committed, any items left out and why, and whether a "
        "Claude host warm restart is owed for any blocking item (`refuses_collection`/`holds_settlement`/`refused`).",
        "5. Do not touch Workflowy, do not run `map.refresh`, do not start Claude or Neon seats, and end your turn.",
    ])


# @beacon[
#   id=oc-native@start_review,
#   slice_labels=opc-runtime-compat,opc-engine,
#   kind=ast,
#   comment=Starts one non-Claude non-Neon review-and-commit seat (default quick-sol61-high) for open unclassified native-surface unknowns, serialized by auto-review.lock and guarded against overlapping active runs; writes one combined review-batch packet covering both host-register and verdict items and invokes oc_seat.start_quick inline with zero Workflowy ceremony.,
# ]
def start_review(*, keys: list[str] | None = None, keys_file: str | Path | None = None,
                 batch: str | None = None, agent: str | None = None, state_root=None,
                 dry_run: bool = False, reader=None, is_busy=None, start_quick=None, out=print) -> dict:
    """Start one review-and-commit seat for open unclassified `unknown` items → status dict."""
    chosen_agent = (agent or os.environ.get(REVIEW_AGENT_ENV) or DEFAULT_REVIEW_AGENT).strip()
    wanted: set[str] | None = None
    explicit = [k for k in (keys or ()) if isinstance(k, str) and k.strip()]
    file_keys: list[str] = []
    if keys_file is not None:
        try:
            file_keys = _load_keys_file(keys_file)
        except OSError as error:
            out(f"Native-surface review: cannot read keys file {keys_file} ({error})")
            return {"state": "error", "reason": str(error), "keys": []}
    if explicit or file_keys:
        wanted = set(explicit) | set(file_keys)

    root = _state_root(state_root)
    record_path = root / "auto-review.json"
    lock_path = root / "auto-review.lock"

    def run_locked() -> dict:
        if not dry_run:
            previous = _read_json_file(record_path)
            prior_sid = (previous or {}).get("session")
            if isinstance(prior_sid, str) and prior_sid and (is_busy or _review_session_busy)(prior_sid):
                out(f"Native-surface review: previous seat {prior_sid} is still running; nothing started")
                return {"state": "busy", "session": prior_sid, "batch": (previous or {}).get("batch"), "keys": []}
        data = (reader or reading)()
        targets = [
            item for item in data.get("items") or ()
            if isinstance(item, dict) and item.get("kind") == "unknown"
            and isinstance(item.get("key"), str) and item["key"]
            and "reviewed; takes effect" not in str(item.get("say") or "")
            and (wanted is None or item["key"] in wanted)
        ]
        targets.sort(key=lambda item: item["key"])
        if not targets:
            out("Native-surface review: nothing open to review")
            if keys_file is not None and not dry_run:
                try:
                    Path(keys_file).unlink(missing_ok=True)
                except OSError:
                    pass
            return {"state": "clean", "keys": []}
        target_keys = [item["key"] for item in targets]
        batch_id = batch or hashlib.sha256("\n".join(target_keys).encode("utf-8")).hexdigest()[:8]
        packet_text = _batch_packet_text(targets, data, state_root=state_root)
        from published_source import stable_entry
        repo = stable_entry("", origin=__file__)
        oc_sh = stable_entry("scripts/oc.sh", origin=__file__)
        packet = root / f"review-batch-{batch_id}.txt"
        if dry_run:
            out(f"Dry run: would start {chosen_agent} for batch {batch_id} ({len(target_keys)} item(s)): "
                f"{', '.join(target_keys)}")
            return {"state": "dry_run", "batch": batch_id, "agent": chosen_agent, "keys": target_keys,
                    "packet": str(packet), "packet_text": packet_text}
        packet.parent.mkdir(parents=True, exist_ok=True)
        tmp = packet.with_name(f".{packet.name}.tmp-{os.getpid()}")
        tmp.write_text(packet_text, encoding="utf-8")
        os.replace(tmp, packet)
        if keys_file is not None:
            try:
                Path(keys_file).unlink(missing_ok=True)
            except OSError:
                pass
        starter = start_quick
        if starter is None:
            import oc_seat
            backend = oc_seat.seat_backend(chosen_agent, None)
            if backend != "opencode":
                out(f"Native-surface review: refusing {chosen_agent} ({backend} backend; only OpenCode agents are allowed)")
                return {"state": "error", "reason": f"unsupported backend {backend}", "keys": target_keys}
            starter = oc_seat.start_quick
        sid = starter(
            agent=chosen_agent,
            socket=None,
            title=f"Native-surface review ({batch_id})",
            lookup_conductor=False,
            launcher="oc_seat.quick",
            row="MGR_TOOL",
            kind="seat",
            first_message=lambda seat_id: _auto_review_prompt(
                seat_id, packet, targets, repo, oc_sh, data.get("inventory"), batch_id),
            socket_result=False,
        )
        _write_json_atomic(record_path, {
            "schema": 1, "batch": batch_id, "session": sid, "agent": chosen_agent,
            "at": _iso_utc(time.time()), "keys": target_keys, "packet": str(packet),
        })
        out(f"Started native-surface review {sid} ({chosen_agent}) for {len(target_keys)} item(s); packet {packet}")
        return {"state": "started", "batch": batch_id, "session": sid, "agent": chosen_agent,
                "keys": target_keys, "packet": str(packet)}

    if dry_run:
        return run_locked()
    root.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            return run_locked()
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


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
    print("usage: oc_native.py status [--json] | probe [--json] | "
          "review RUNTIME [--state-root PATH] | "
          "review --apply [--key KEY ...] [--keys-file PATH] [--batch ID] [--agent AGENT] [--state-root PATH] [--dry-run]",
          file=sys.stderr)
    return 2


def _review_command(flags: list[str]) -> int:
    runtime, state_root, rest = None, None, list(flags)
    apply_mode, dry_run, batch, agent, keys_file = False, False, None, None, None
    keys: list[str] = []
    while rest:
        flag = rest.pop(0)
        if flag == "--apply":
            apply_mode = True
        elif flag == "--dry-run":
            dry_run = True
        elif flag == "--state-root":
            if not rest:
                return _usage("--state-root needs a path")
            state_root = rest.pop(0)
        elif flag.startswith("--state-root="):
            state_root = flag.split("=", 1)[1]
        elif flag == "--batch":
            if not rest:
                return _usage("--batch needs a value")
            batch = rest.pop(0)
        elif flag.startswith("--batch="):
            batch = flag.split("=", 1)[1]
        elif flag == "--agent":
            if not rest:
                return _usage("--agent needs a name")
            agent = rest.pop(0)
        elif flag.startswith("--agent="):
            agent = flag.split("=", 1)[1]
        elif flag == "--keys-file":
            if not rest:
                return _usage("--keys-file needs a path")
            keys_file = rest.pop(0)
        elif flag.startswith("--keys-file="):
            keys_file = flag.split("=", 1)[1]
        elif flag == "--key":
            if not rest:
                return _usage("--key needs a key")
            keys.append(rest.pop(0))
        elif flag.startswith("--key="):
            keys.append(flag.split("=", 1)[1])
        elif flag.startswith("-"):
            return _usage(f"unknown argument(s): {flag}")
        elif runtime is None:
            runtime = flag
        else:
            return _usage(f"unexpected argument: {flag}")
    if apply_mode:
        if runtime is not None:
            return _usage("--apply does not take a positional RUNTIME")
        result = start_review(keys=keys or None, keys_file=keys_file, batch=batch, agent=agent,
                              state_root=state_root, dry_run=dry_run)
        return 1 if result.get("state") == "error" else 0
    if any((dry_run, batch, agent, keys_file, keys)):
        return _usage("--dry-run/--batch/--agent/--key/--keys-file require --apply")
    if runtime is None:
        return _usage("review needs a RUNTIME or --apply")
    return review(runtime, state_root=state_root)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        return _usage()
    command, flags = args[0], args[1:]
    if command == "review":
        return _review_command(flags)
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
