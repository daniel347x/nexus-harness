#!/usr/bin/env python3
"""Advisory runtime-compatibility reading and operator review tool (`oc.sh native`).

Each look reads authoritative sources at the act:
  - Systemd system units (`oc-payload-proxy.service`, `oc-manager-app.service`, `oc-engine.service`,
    `oc-base-warm.service`, `oc-upgrade-watch.service`, `oc-tripwire.service`): `systemctl show -p MainPID --value`.
  - `claude-host`: `health.host_pid` verified by I-9 `read_process` on `health.process_witness` over the fixed host socket.
  - `opencode`: HTTP `GET /api/info` `pid` (OpenCode's own native daemon, not systemd).
  - `/proc/<pid>/environ` read at the act (unreadable PID or environ is reported in `unread`, never clean).
  - Advisory verdicts keyed by binary sha256 (no stored verdict gates a launch, rollback, alert, or state decision).

  oc.sh native status [--json]
  oc.sh native probe [--json]
  oc.sh native review RUNTIME [--previous SHA] [--state-root PATH]
"""
from __future__ import annotations

import datetime as dt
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
SYSTEMD_UNITS: dict[str, str] = {
    "payload-proxy": "oc-payload-proxy.service",
    "manager-app": "oc-manager-app.service",
    "engine": "oc-engine.service",
    "base-warm": "oc-base-warm.service",
    "upgrade-watch": "oc-upgrade-watch.service",
    "tripwire": "oc-tripwire.service",
}
DISPLAY_NAMES = {
    "claude-host": "The Claude host",
    "opencode": "The OpenCode service",
    "payload-proxy": "The payload proxy",
    "manager-app": "The Manager App",
    "engine": "The Engine keeper",
    "base-warm": "The base-warm timer unit",
    "upgrade-watch": "The upgrade-watch timer unit",
    "tripwire": "The tripwire service",
}
NAMES_IN_ITEM = 20
CONTEXT_BYTES = 150
DEFAULT_STATE_ROOT = Path.home() / ".local" / "state" / "opencode-companion" / "native-surface"

# Each runtime's installed binary at its fixed path (monkeypatchable in tests; zero env overrides).
BINARY_PATHS: dict[str, Path] = {
    "claude": Path.home() / ".local" / "bin" / "claude",
    "antigravity": Path.home() / ".local" / "bin" / "agy",
    "opencode": Path.home() / ".opencode" / "bin" / "opencode",
}
BINARY_CHECK_RUNTIMES = frozenset({"claude", "antigravity"})
SOURCE_LOCI = ("core/src/shell.ts", "core/src/pty.ts", "core/src/tool/plugin/shell.ts")

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from engine.state.process import read_process  # noqa: E402
import service_env  # noqa: E402 — stdlib only; imports native_surface lazily


def _load_inventory():
    """The inventory of this snapshot. Imported here so `import oc_native` survives a broken inventory file."""
    import native_surface
    return native_surface


def _fetch_host_health() -> dict:
    from claude_headless.client import Client, SOCKET_PATH
    return Client(SOCKET_PATH).request("health", deadline=time.monotonic() + 5.0)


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


def _systemd_main_pid(unit: str) -> int:
    """Authoritative MainPID from `systemctl show -p MainPID --value <unit>`; 0 means inactive, errors raise."""
    done = subprocess.run(
        ["systemctl", "show", "-p", "MainPID", "--value", unit],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()
        raise OSError(f"systemctl show {unit} exited {done.returncode}: {detail}")
    raw = done.stdout.strip()
    try:
        pid = int(raw)
    except ValueError as error:
        raise ValueError(f"systemctl show {unit} returned non-integer MainPID: {raw!r}") from error
    if pid < 0:
        raise ValueError(f"systemctl show {unit} returned negative MainPID: {pid}")
    return pid


def _opencode_pid() -> int:
    """Authoritative OpenCode daemon PID strictly from HTTP GET /api/info (never systemd, never a PID file)."""
    import oc_client
    info = oc_client.oc_info()
    if not isinstance(info, dict):
        raise ValueError(f"/api/info returned non-object payload: {info!r}")
    raw = info.get("pid")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise ValueError(f"/api/info returned invalid pid: {raw!r}")
    return raw


def _claude_host_pid(host_health: dict) -> int | None:
    """Verify `health.host_pid` through I-9 `read_process` on `health.process_witness`."""
    host_pid = host_health.get("host_pid")
    if isinstance(host_pid, bool) or not isinstance(host_pid, int) or host_pid <= 0:
        raise ValueError(f"host health returned invalid host_pid: {host_pid!r}")
    witness = host_health.get("process_witness")
    if not isinstance(witness, dict) or witness.get("pid") != host_pid:
        raise ValueError("host health missing matching I-9 process_witness")
    state = read_process(witness.get("pid"), witness.get("pid_start"), witness.get("boot_id"))
    if state == "alive":
        return host_pid
    if state == "gone":
        return None
    raise ValueError("host process_witness read as not known")


def _service_pids(host_health: dict | None, *, unread: set[str] | None = None) -> dict[str, int]:
    """Authoritative running service PIDs: systemd MainPID, verified host health, and OpenCode HTTP /api/info."""
    import oc_client

    pids: dict[str, int] = {}
    if host_health is not None:
        try:
            host_pid = _claude_host_pid(host_health)
        except (OSError, ValueError):
            if unread is not None:
                unread.add("service:claude-host")
        else:
            if host_pid is not None:
                pids["claude-host"] = host_pid
    try:
        pids["opencode"] = _opencode_pid()
    except (OSError, ValueError, oc_client.OpenCodeError):
        if unread is not None:
            unread.add("service:opencode")
    for service_name, unit_name in SYSTEMD_UNITS.items():
        try:
            pid = _systemd_main_pid(unit_name)
        except (OSError, ValueError, subprocess.SubprocessError):
            if unread is not None:
                unread.add(f"service:{service_name}")
            continue
        if pid > 0:
            pids[service_name] = pid
    return pids


# ───────────────────────────── installed artifacts and advisory verdicts ─────────────────────────────

def _state_root(state_root=None) -> Path:
    if state_root is not None:
        return Path(state_root)
    return Path(DEFAULT_STATE_ROOT)


def _iso_utc(at: float) -> str:
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_verdict_file(path: Path) -> dict:
    """Read and validate one JSON verdict object; raises OSError or ValueError on failure."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: verdict is not a JSON object")
    return data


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
    """The installed binary's `{path, sha256, sha12}`, hashed directly with no cache file."""
    del state_root, unread
    path = binary_path(runtime)
    if path is None:
        return None
    digest = _sha256(path)
    return {"path": str(path), "sha256": digest, "sha12": digest[:12]}


def _newest_verdict_by_at(
    root: Path,
    runtime: str,
    *,
    exclude_sha12: str | None = None,
) -> tuple[dict | None, list[str]]:
    """Select the newest `check-<runtime>-*.json` by recorded `at` (never stat mtime); report unreadable files."""
    entries: list[tuple[str, str, dict]] = []
    unreadable: list[str] = []
    if not root.is_dir():
        return None, unreadable
    for candidate in sorted(root.glob(f"check-{runtime}-*.json")):
        if exclude_sha12 is not None and candidate.stem == f"check-{runtime}-{exclude_sha12}":
            continue
        try:
            data = _read_verdict_file(candidate)
        except (OSError, ValueError) as error:
            unreadable.append(f"{candidate.name}: {type(error).__name__}: {error}")
            continue
        recorded_at = data.get("at")
        if not isinstance(recorded_at, str) or not recorded_at.strip():
            unreadable.append(f"{candidate.name}: missing recorded 'at'")
            continue
        entries.append((recorded_at.strip(), candidate.name, data))
    chosen = max(entries, key=lambda entry: (entry[0], entry[1]))[2] if entries else None
    return chosen, unreadable


def runtime_verdict(runtime: str, *, state_root=None, unread: set | None = None) -> dict | None:
    """Advisory verdict for one installed runtime, or None when none exists; corrupt files mark `unread`."""
    record = artifact_record(runtime, state_root=state_root, unread=unread)
    if record is None:
        return None
    root = _state_root(state_root)
    path = root / f"check-{runtime}-{record['sha12']}.json"
    try:
        return _read_verdict_file(path)
    except FileNotFoundError:
        if runtime in BINARY_CHECK_RUNTIMES:
            return None
        chosen, unreadable = _newest_verdict_by_at(root, runtime)
        if unreadable and unread is not None:
            unread.add(f"verdict:{runtime}")
        return chosen
    except (OSError, ValueError):
        if unread is not None:
            unread.add(f"verdict:{runtime}")
        return None


def _inconclusive_verdict_item(runtime: str, record: dict, verdict: dict | None) -> dict | None:
    """Emit an advisory inconclusive check item when a verdict could not finish a required check."""
    if not isinstance(verdict, dict) or verdict.get("state") != "inconclusive":
        return None
    binary = verdict.get("binary") if isinstance(verdict.get("binary"), dict) else {}
    sha12 = str(binary.get("sha256") or "")[:12] or record["sha12"]
    version = verdict.get("version") or "the installed artifact"
    return {
        "key": f"check:{runtime}",
        "kind": "check",
        "state": "inconclusive",
        "sha12": sha12,
        "say": f"{runtime} {version} (sha12 {sha12}) has an inconclusive verdict ({verdict.get('at')}): "
               "a required check could not run.",
    }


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


def _artifacts_and_verdicts(items: list[dict], unread: set, surface, at: float, *, state_root=None) -> dict[str, dict]:
    """Populate `runtimes` and append advisory verdict `check`, `unknown`, and `missing` items."""
    runtimes: dict[str, dict] = {}
    for runtime in BINARY_PATHS:
        try:
            record = artifact_record(runtime, state_root=state_root, unread=unread)
        except OSError:
            unread.add(f"artifact:{runtime}")
            continue
        if record is None:
            continue
        verdict = runtime_verdict(runtime, state_root=state_root, unread=unread)
        state = verdict.get("state") if isinstance(verdict, dict) else None
        if runtime in BINARY_CHECK_RUNTIMES:
            runtimes[runtime] = {
                "version": verdict.get("version") if isinstance(verdict, dict) else None,
                "sha12": record["sha12"],
                "verdict": state or "unchecked",
                "checked_at": verdict.get("at") if isinstance(verdict, dict) else None,
            }
            if isinstance(verdict, dict):
                check = _inconclusive_verdict_item(runtime, record, verdict)
            elif f"verdict:{runtime}" not in unread:
                check = {
                    "key": f"check:{runtime}",
                    "kind": "check",
                    "state": "unchecked",
                    "sha12": record["sha12"],
                    "say": f"{runtime} the installed binary (sha12 {record['sha12']}) has no check verdict yet; "
                           "a static check is due.",
                }
            else:
                check = None
        else:
            runtimes[runtime] = {
                "version": verdict.get("version") if isinstance(verdict, dict) else None,
                "sha12": record["sha12"],
                "verdict": state or "none",
                "checked_at": verdict.get("at") if isinstance(verdict, dict) else None,
            }
            check = _inconclusive_verdict_item(runtime, record, verdict)
        if check is not None:
            items.append(check)
        if surface is not None and isinstance(verdict, dict):
            items.extend(_verdict_items(runtime, verdict, surface, at))
    return runtimes


# @beacon[
#   id=oc-native@reading,
#   slice_labels=opc-runtime-compat,opc-engine,
#   kind=ast,
#   comment=Advisory runtime-compatibility reading using authoritative PIDs (systemctl show -p MainPID --value for real systemd system units, health.host_pid verified by I-9 witness for claude-host, and GET /api/info pid for opencode), /proc/<pid>/environ read at the act (unreadable PID or environ reported unread, never clean), and static verdicts keyed by binary sha256 or recorded at; advisory only with zero transient check units, row-memory files, host surface register, artifact caches, mtime scans, or env overrides.,
# ]
def reading(*, host_health: dict | None = None, now: float | None = None, state_root=None) -> dict:
    """→ the locked six-key reading: {schema, at, inventory, items, unread, runtimes}. Names only, never a value."""
    from claude_headless.client import HostError

    at = time.time() if now is None else float(now)
    items: list[dict] = []
    unread: set[str] = set()
    surface = None
    inventory_revision = None
    try:
        surface = _load_inventory()
        inventory_revision = surface.revision()
    except Exception as error:  # noqa: BLE001 — handle OSError and InventoryError by name; re-raise anything else
        if not (isinstance(error, OSError) or type(error).__name__ == "InventoryError"):
            raise
        items.append({
            "key": "inventory",
            "kind": "inventory",
            "error": type(error).__name__,
            "say": f"The inventory this reading judges by does not load ({type(error).__name__}: {error}); "
                   "nothing beside it is judged.",
        })
    if host_health is None:
        try:
            host_health = _fetch_host_health()
        except (OSError, HostError, ValueError):
            host_health = None
    if host_health is None:
        unread.add("host")
    manager = None
    try:
        manager = _read_manager()
    except (service_env.ServiceEnvironmentError, OSError):
        unread.add("manager")
    if surface is not None and manager is not None:
        base_accounted = set(manager) | {"HOME", "PATH"} | SHELL_BOOKKEEPING
        pids = _service_pids(host_health, unread=unread)
        checked_services = list(SERVICES) + [name for name in SYSTEMD_UNITS if name not in SERVICES]
        for name in checked_services:
            if name in SERVICES:
                try:
                    declaration = surface.service(name)
                except KeyError:
                    unread.add("inventory")
                    continue
            else:
                if name not in pids:
                    continue
                try:
                    declaration = surface.service(name)
                except KeyError:
                    declaration = {"starter": (), "own": ()}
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
            items.append({
                "key": f"service:{name}",
                "kind": "service",
                "pid": pid,
                "unaccounted": len(unaccounted),
                "agent_names": agent_names,
                "names": unaccounted[:NAMES_IN_ITEM],
                "say": f"{DISPLAY_NAMES[name]} (pid {pid}) holds {len(unaccounted)} name(s) its declaration "
                       f"does not account for, {agent_names} of them in a runtime's namespace.",
            })
    runtimes = _artifacts_and_verdicts(items, unread, surface, at, state_root=state_root)
    items.sort(key=lambda item: item["key"])
    return {
        "schema": SCHEMA,
        "at": at,
        "inventory": inventory_revision,
        "items": items,
        "unread": sorted(unread),
        "runtimes": runtimes,
    }


def _probe_accounted(surface) -> set[str]:
    """Every name accounted for by the user manager, built HOME/PATH, shell bookkeeping, and inventory."""
    try:
        accounted = set(_read_manager())
    except (service_env.ServiceEnvironmentError, OSError):
        print("oc_native probe: the user manager is unreadable; judging against HOME/PATH and inventory only",
              file=sys.stderr)
        accounted = set()
    accounted |= {"HOME", "PATH"} | SHELL_BOOKKEEPING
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
    except Exception as error:  # noqa: BLE001 — handle OSError and InventoryError by name; re-raise anything else
        if not (isinstance(error, OSError) or type(error).__name__ == "InventoryError"):
            raise
        print(f"oc_native probe: the inventory does not load ({type(error).__name__}: {error}); "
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
    except OSError as error:
        return f"(the inventory file is unreadable: {error})"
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


def _select_previous_verdict(
    root: Path,
    runtime: str,
    current_sha12: str,
    *,
    previous: str | None = None,
) -> tuple[dict | None, list[str]]:
    """Select the comparison verdict by explicit `--previous <sha>` or newest recorded `at`; name unreadable verdicts."""
    if previous is not None:
        wanted = previous.strip()
        if not wanted:
            return None, ["previous sha must be non-empty"]
        candidate = root / f"check-{runtime}-{wanted[:12]}.json"
        try:
            data = _read_verdict_file(candidate)
        except FileNotFoundError:
            return None, [f"{candidate.name}: not found"]
        except (OSError, ValueError) as error:
            return None, [f"{candidate.name}: {type(error).__name__}: {error}"]
        actual_sha = str((data.get("binary") or {}).get("sha256") or "")
        if len(wanted) > 12 and not actual_sha.startswith(wanted):
            return None, [f"{candidate.name}: sha256 mismatch (expected prefix {wanted}, got {actual_sha})"]
        return data, []
    return _newest_verdict_by_at(root, runtime, exclude_sha12=current_sha12)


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


def review(runtime: str, *, previous: str | None = None, state_root=None, out=print) -> int:
    """Write one evidence packet beside the verdict and print the fixed prompt with its path. Never a model, never a gate."""
    if runtime not in BINARY_PATHS:
        print(f"oc_native review: unknown runtime {runtime!r} (known: {', '.join(sorted(BINARY_PATHS))})",
              file=sys.stderr)
        return 1
    record = artifact_record(runtime, state_root=state_root)
    if record is None:
        print(f"oc_native review: no binary for {runtime} at {BINARY_PATHS[runtime]}", file=sys.stderr)
        return 1
    unread_verdicts: set[str] = set()
    verdict = runtime_verdict(runtime, state_root=state_root, unread=unread_verdicts)
    if verdict is None:
        if unread_verdicts:
            print(f"oc_native review: verdict for {runtime} sha12 {record['sha12']} is unreadable", file=sys.stderr)
        else:
            print(f"oc_native review: no verdict for {runtime} sha12 {record['sha12']}; run its check first",
                  file=sys.stderr)
        return 1
    root = _state_root(state_root)
    sha12 = record["sha12"]
    verdict_binary = verdict.get("binary") if isinstance(verdict.get("binary"), dict) else {}
    artifact_sha256 = str(verdict_binary.get("sha256") or record["sha256"])
    artifact_sha12 = artifact_sha256[:12]
    candidate_path = verdict_binary.get("path")
    artifact_path = Path(candidate_path) if isinstance(candidate_path, str) and Path(candidate_path).exists() \
        else Path(record["path"])
    lines = [
        f"runtime: {runtime}",
        f"current: {verdict.get('version') or '(version unknown)'} sha256 {artifact_sha256}",
        f"verdict: {verdict.get('state')} at {verdict.get('at')} (mode {verdict.get('mode')})",
    ]
    prev_verdict, unreadable_previous = _select_previous_verdict(root, runtime, artifact_sha12, previous=previous)
    lines.append(
        f"previous: {prev_verdict.get('version') or '(version unknown)'} sha256 "
        f"{(prev_verdict.get('binary') or {}).get('sha256', '')} (at {prev_verdict.get('at')})"
        if prev_verdict is not None else "previous: none"
    )
    if unreadable_previous:
        lines.append("unreadable_verdicts:")
        for note in unreadable_previous:
            lines.append(f"  - {note}")
    try:
        surface = _load_inventory()
        lines.append(f"inventory: {surface.revision()}")
    except Exception as error:  # noqa: BLE001 — print inventory load errors visibly; re-raise programming errors
        if not (isinstance(error, OSError) or type(error).__name__ == "InventoryError"):
            raise
        lines.append(f"inventory: error ({type(error).__name__}: {error})")
    unclassified: list[tuple[str, dict]] = []
    seen: set[tuple] = set()
    candidates = [(None, entry) for entry in verdict.get("items") or [] if isinstance(entry, dict)]
    for check in verdict.get("checks") or []:
        if isinstance(check, dict):
            candidates += [(check.get("id"), entry) for entry in check.get("review") or [] if isinstance(entry, dict)]
    for check_id, entry in candidates:
        surface_name, name = entry.get("surface"), entry.get("name")
        if not (isinstance(surface_name, str) and isinstance(name, str)):
            continue
        key = (surface_name, name, entry.get("change"))
        if key in seen:
            continue
        seen.add(key)
        unclassified.append((check_id or entry.get("check") or "verdict", entry))
    lines.append("")
    lines.append(f"unclassified: {len(unclassified)}")
    for check_id, entry in unclassified:
        surface_name, name = entry["surface"], entry["name"]
        context = (_source_context(artifact_path, name) if artifact_path.is_dir() else _ascii_context(artifact_path, name)) \
            or "(not found in the candidate's shell loci)"
        lines.append("")
        lines.append(f"- {runtime}/{surface_name}/{name} · change {entry.get('change') or 'unknown'} · "
                     f"check {check_id}")
        lines.append(f"  artifact: {context}")
        lines.append("  inventory:")
        for line in _inventory_section(runtime, surface_name).splitlines():
            lines.append(f"    {line}")
    packet = root / f"review-{runtime}-{sha12}.txt"
    packet.parent.mkdir(parents=True, exist_ok=True)
    packet.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out(f"Review packet: {packet}")
    if unreadable_previous:
        for note in unreadable_previous:
            out(f"Unreadable verdict: {note}")
    out("")
    out(_fixed_prompt())
    return 0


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
          "review RUNTIME [--previous SHA] [--state-root PATH]",
          file=sys.stderr)
    return 2


def _review_command(flags: list[str]) -> int:
    runtime, previous, state_root, rest = None, None, None, list(flags)
    while rest:
        flag = rest.pop(0)
        if flag == "--previous":
            if not rest:
                return _usage("--previous needs a sha")
            previous = rest.pop(0)
        elif flag.startswith("--previous="):
            previous = flag.split("=", 1)[1]
        elif flag == "--state-root":
            if not rest:
                return _usage("--state-root needs a path")
            state_root = rest.pop(0)
        elif flag.startswith("--state-root="):
            state_root = flag.split("=", 1)[1]
        elif flag.startswith("-"):
            return _usage(f"unknown argument(s): {flag}")
        elif runtime is None:
            runtime = flag
        else:
            return _usage(f"unexpected argument: {flag}")
    if runtime is None:
        return _usage("review needs a RUNTIME")
    return review(runtime, previous=previous, state_root=state_root)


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
