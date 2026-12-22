#!/usr/bin/env python3
"""Activate this repo's files without a restart, or restart OpenCode and report when it is ready.

Run through restart_oc_server.sh from PowerShell or WSL. The service is OpenCode's own (`opencode service`,
127.0.0.1:4096, password in ~/.config/opencode/service.json); this script installs the repo's files into
~/.config/opencode and replaces the service through oc-opencode.service:

  config/opencode.json → opencode.json (the previous copy kept as opencode.json.bak-prev-sync)
  prompt_composer     → ~/AGENTS.md, NOT into ~/.config/opencode (any copy left there is removed): worker
                         doctrine output. Installation does not attest effective native instruction loading.
                         Read actual Location, loaded agent and admitted instruction state separately.
                         Manager profiles use the shared agents/prompts/manager.md source through their
                         declared assembly. Manager-Session-149 [ap:1UAPGC] remains historical source context,
                         not a current loading receipt.
                         → retires /var/lib/opencode-companion/quick-worker/AGENTS.md with missing_ok=True,
                           leaving the existing legacy quick-worker file untouched. The shared worker
                           Location is created by explicit setup, not by an installer or launch fallback.
                           Fresh role doctrine is delivered as a native launch-doctrine entry.
  directory plugin     → rendered config references this repo's plugin bundle; the installer
                          removes legacy copied companion plugins and preserves foreign plugins.
  config/agents.toml   → agents/ (rendered in memory by agent_catalog from agents/prompts/). Claude Code and
                          Antigravity agents are never installed; stale copies are removed by name (D6,
                          [ap:0OP1FK]). Obsolete companion-managed files are removed by their inline header;
                          foreign agent files are preserved.

A Workflowy MCP daemon the config dials but cannot reach is a loud warning, not a refusal (Dan, Manager-Session-185).
Post-start MCP state is separate: a disconnected result returns degraded with exit 0 only when the
initial remote-daemon check was unreachable; other disconnected cases raise.

Routine installation and live-service changes follow acceptance of the candidate config: a
throwaway server on PROBE_PORT (or --port), isolated under HOME=tempdir with its own config/data/state homes and
generated password, prints its listening URL and password on stdout, answers /api/info and /api/agent cleanly, loads
the companion directory plugin RPC with no configuration diagnostic and no failed plugin of ours, and lists every
repo agent. A probe whose only failures identify installed foreign plugins can move those files aside and check
again before the final candidate judgment. A plugin of ours, a configuration diagnostic, or a missing repo agent
still refuses; a later refusal does not undo an earlier move.
The direct warm and default paths have no running-Manager or all-session-idle admission check.
The primary's --after-stop --key KEY operation is a separate stop-gated request.
Then (replace_service): install oc-opencode.service before any stop. The default path reloads the payload proxy via `systemctl reload oc-payload-proxy.service`
when a provider routes through it; --warm leaves the proxy alone. An old service is asked for a PTY handoff.
A ticket selects pidfd and I-9 verified SIGTERM and the exact-exit wait; offline maintenance can select the verified stop
without a ticket too. After a stop, settings and maintenance, it attempts ticket publication and uses
the unit's one start owner. An existing service with no handoff and no required verified stop uses `opencode service stop`;
with no old service, it applies settings and applicable maintenance and starts the unit. Every native service command runs
on an environment built from named sources (service_env.py), so no name of the calling session reaches the new server
or its shells. The unit's --unit-start runs OpenCode's own readiness and sends MAINPID plus READY=1. The start owner
requires MainPID equal to the HTTP pid and its kernel cgroup equal to ControlGroup. The new-pid check follows,
one plugin RPC read verifies the loaded bundle, and GET /api/mcp reports MCP status (asked again, for up to a minute,
while the lazily booting location lists Workflowy's server not yet or as pending).

  --check           the config check alone: installs nothing, restarts nothing. A foreign plugin that fails to load
                    is moved aside, as on the restart, so the check is not blocked by one.
  --activate        probe, then install the same files; reload only if opencode.json changed. No service changes or
                    proxy reload.
  --warm            probe/install, verified pidfd SIGTERM and wait for exit without escalation, then start. Proxy is
                    left alone.
  --start           start through the unit if absent; check containment only if already running. No probe or stop.
  --unit-start      unit ExecStart only: native readiness and MAINPID/READY notification; requires NOTIFY_SOCKET.
  --compact-store   on a planned warm or guarded restart, VACUUM opencode.db while the service is down.
  --port PORT       override the throwaway candidate-probe port (default 4098).
  --receipt-file P  write the Contract C v2 JSON receipt atomically to P.
  --after-stop --key KEY             queue a stop-gated restart request (primary-only; waits for requester's X5 stop).
  --cancel-request ID --reason TEXT  cancel a waiting or ready restart request (requester or primary).
  --recover-run RUN_ID               mark an ended started restart run 'not known' (primary-only; refuses active).
  --request-status [ID]              read one or all restart requests via Room (read-only).
  --drain-ready                      serial unit entry: settle interrupted runs, cancel unrunnable waiting requests,
                                     claim the ready cohort, and execute warm restart strictly outside SQLite.
  --install-restart-unit             install scripts/systemd/oc-opencode-restart.{service,timer} (--unit-dir DIR).
  --store-path PATH                  optional engine.sqlite3 path for stop-gated restart operations.
  (no flag)         the planned restart described above.
  --help            this text. At most one mode; an unknown or second mode is refused (exit 2) before anything runs.
"""
from __future__ import annotations

import argparse
import base64
from collections.abc import Callable, Mapping, Sequence
import fcntl
import json
import math
import os
import pwd
import re
import secrets
import select
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
from typing import Any
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

HOME = Path.home()
REPO = Path(__file__).resolve().parents[1]
BINARY = HOME / '.opencode/bin/opencode'
CONFIG_HOME = HOME / '.config/opencode'
SERVICE_ENV = {'UV_PROJECT_ENVIRONMENT': '.venv-wsl'}   # keeps WSL uv out of Windows-built .venv dirs ([ap:RQZ6AT])
PROBE_PORT = 4098
PROXY_UNIT = 'oc-payload-proxy.service'
RESTART_UNIT = 'oc-opencode-restart.service'
RESTART_TIMER = 'oc-opencode-restart.timer'
RESTART_UNITS = (RESTART_UNIT, RESTART_TIMER)
RESTART_ACTOR_ID = 'job:oc-opencode-restart'
SERVICE_UNIT = 'oc-opencode.service'
SERVICE_START_PROPERTIES = (
    'ActiveState', 'SubState', 'Result', 'MainPID', 'InvocationID', 'ControlGroup', 'ExecMainStatus',
)
SYSTEMD_UNIT_DIR = Path('/etc/systemd/system')
BOOT_ID_PATH = Path('/proc/sys/kernel/random/boot_id')
_ACTIVE_SYSTEMD_STATES = frozenset({'active', 'activating', 'deactivating'})
_SYSTEMD_NATIVE_RESULT_KEYS = ('InvocationID', 'ActiveState', 'Result', 'ExecMainStatus')
# What the throwaway server logs about a config it could not fully use (anything else it logs, e.g. an MCP server
# that cannot connect from the probe's environment, is not a property of the config and does not fail the check).
PROBE_FAILURES = ('message="configuration normalization diagnostic"', 'message="failed to load plugin"')
# OpenCode 2.3+ hands its process daemon (which runs every local shell) to the next server when asked before the stop:
# this route returns a ticket, which the next `opencode service start` reads from a file beside the service
# registration and passes to the new server (OPENCODE_PTY_HANDOFF). That is what OpenCode's own client does
# (client/src/pty-handoff.ts: prepare, publish, environment); `opencode service restart` does not hand off.
PTY_HANDOFF_ROUTE = '/api/experimental/persistent-pty/handoff'

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_catalog  # noqa: E402
from claude_headless import close_task  # noqa: E402
from engine.identity import IdentityRefused  # noqa: E402
from engine.operations import store as ops_store  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused  # noqa: E402
from engine.state.process import capture_witness, read_process  # noqa: E402
from engine.store import Store as EngineStore  # noqa: E402
import prompt_composer  # noqa: E402
import published_source  # noqa: E402
import transport_routes  # noqa: E402
from oc_client import (  # noqa: E402
    OpenCodeError,
    oc_call,
    oc_evict_location,
    oc_get,
    oc_info,
    oc_loaded_locations,
)
import service_env as service_env_module  # noqa: E402  — the one builder of a service's environment (P5 §3.4)
import memory_cap_exec  # noqa: E402
import oc_engine  # noqa: E402

COMPANION_LEGACY_PLUGIN_FILES = frozenset({
    'anthropic-cache-role.ts',
    'command-memory-cap.ts',
    'context-status.ts',
    'delete-guard.ts',
    'mcp-fetch-timeout.ts',
    'openai-usage-tap.ts',
    'readable-prose.ts',
    'relay-leg-guard.ts',
    'runon-safeguard.ts',
    'tool-output-stub.ts',
})
COMPANION_EXPECTED_PLUGIN_IDS = frozenset({
    'opencode-companion.anthropic-cache-role',
    'opencode-companion.command-memory-cap',
    'opencode-companion.context-status',
    'opencode-companion.delete-guard',
    'opencode-companion.mcp-fetch-timeout',
    'opencode-companion.openai-usage-tap',
    'opencode-companion.readable-prose',
    'opencode-companion.relay-leg-guard',
    'opencode-companion.runon-safeguard',
    'opencode-companion.tool-output-guard',
    'opencode-companion.turn-failure-notice',
})
_COMPANION_RUNTIME_PLUGIN_RE = re.compile(r'/opencode-companion/[0-9a-f]{40}/plugins/?$')


def http_post(base: str, path: str, password: str, payload: dict | None = None, timeout: float = 5):
    """POST JSON to one /api route of a throwaway server with Basic auth and unwrap RPC/API envelopes."""
    auth = base64.b64encode(f'opencode:{password}'.encode()).decode()
    raw = json.dumps({} if payload is None else payload).encode('utf-8')
    req = urllib.request.Request(
        base + path,
        data=raw,
        method='POST',
        headers={
            'Authorization': f'Basic {auth}',
            'Accept': 'application/json',
            'Content-Type': 'application/json',
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            data = json.load(response)
    except urllib.error.HTTPError as e:
        body = e.read().decode('utf-8', errors='replace').strip()[:2000]
        raise RuntimeError(f'{path} -> HTTP {e.code}: {body or e.reason}') from e
    if isinstance(data, dict) and 'output' in data:
        return data['output']
    return data['data'] if isinstance(data, dict) and 'data' in data else data


# @beacon[
#   id=oc-server@rendered_agent_bytes,
#   slice_labels=opc-agents-prompts,
#   kind=ast,
#   comment=Renders every installable OpenCode agent in memory through agent_catalog with MANAGED_AGENT_HEADER and strict slot-free prompt profiles; Claude Code and Antigravity agents never enter the staged set and no tracked checkout file is mutated.,
# ]
def rendered_agent_bytes() -> dict[str, bytes]:
    """Render OpenCode agent files purely in memory without mutating any tracked checkout file."""
    return {
        f'{spec.name}.md': agent_catalog.render_opencode_agent_md(spec.name)
        for spec in agent_catalog.opencode_agents()
    }


def _is_companion_plugin_entry(entry: object, plugin_dir: Path, canonical_plugins: Path) -> bool:
    if not isinstance(entry, str):
        return False
    stripped = entry.rstrip('/')
    if _COMPANION_RUNTIME_PLUGIN_RE.search(stripped):
        return True
    try:
        resolved = Path(stripped).resolve()
    except OSError:
        return False
    return resolved in {plugin_dir.resolve(), (REPO / 'plugins').resolve(), canonical_plugins.resolve()}


def rendered_opencode_config(plugin_dir: Path) -> bytes:
    """Render opencode.json referencing the candidate/bound plugins/ directory package."""
    cfg = repo_config()
    canonical_plugins = published_source.stable_entry('plugins', origin=__file__)
    existing_plugins = cfg.get('plugins') if isinstance(cfg.get('plugins'), list) else []
    kept = [entry for entry in existing_plugins if not _is_companion_plugin_entry(entry, plugin_dir, canonical_plugins)]
    kept.append(str(plugin_dir.resolve()))
    cfg['plugins'] = kept
    return (json.dumps(cfg, indent=2, ensure_ascii=False) + '\n').encode('utf-8')


def while_opencode_loads(read: Callable[[], Any], loaded: Callable[[Any], bool], *, seconds: float = 60.0) -> Any:
    """Read again while OpenCode 2.5.1 is still loading after it announced readiness (agents, then plugins, arrive
    within about a second); return the first read that `loaded` accepts, or the last one at the deadline.
    An exception from `read` that is not a loading answer propagates at once."""
    deadline = time.monotonic() + seconds
    while True:
        value = read()
        if loaded(value) or time.monotonic() >= deadline:
            return value
        time.sleep(0.25)


def fetch_plugin_source_rpc(*, base: str | None = None, password: str | None = None, timeout: float = 5.0) -> dict:
    """Query POST /api/rpc/opencode-companion.source/status on a throwaway probe or live OpenCode server. Right after a
    start the plugins are still loading and OpenCode answers "RPC is unavailable"; that answer is read again."""
    def read() -> Any:
        try:
            if base is not None and password is not None:
                return http_post(base, '/api/rpc/opencode-companion.source/status', password, {'input': {}}, timeout=timeout)
            raw = oc_call('POST', '/api/rpc/opencode-companion.source/status', {'input': {}}, timeout=int(max(1, round(timeout))))
            return raw['output'] if isinstance(raw, dict) and 'output' in raw else raw
        except (RuntimeError, OpenCodeError) as exc:
            if 'RPC is unavailable' in str(exc):
                return exc
            raise

    result = while_opencode_loads(read, lambda value: not isinstance(value, Exception), seconds=30)
    if isinstance(result, Exception):
        raise result
    if not isinstance(result, dict):
        raise RuntimeError(f'opencode-companion.source/status returned non-object payload: {result!r}')
    return result


def verify_active_plugin_source(
    *,
    expected_commit: str | None = None,
    expected_mode: str | None = None,
    expected_plugin_dir: Path | None = None,
    base: str | None = None,
    password: str | None = None,
) -> dict:
    """Verify the active OpenCode plugin bundle ONCE at the act; any RPC error or mismatch raises visibly."""
    status = fetch_plugin_source_rpc(base=base, password=password, timeout=5.0)
    problems: list[str] = []
    if status.get('schema') != 1:
        problems.append(f"unexpected RPC schema {status.get('schema')!r}")
    loaded_plugins = status.get('plugins')
    if not isinstance(loaded_plugins, list):
        problems.append('RPC payload missing plugins list')
    else:
        missing_ids = sorted(COMPANION_EXPECTED_PLUGIN_IDS - set(loaded_plugins))
        if missing_ids:
            problems.append(f"missing active companion plugin(s): {', '.join(missing_ids)}")
    if expected_plugin_dir is not None:
        actual_dir = status.get('plugin_dir')
        if not isinstance(actual_dir, str) or not actual_dir:
            problems.append('RPC payload missing plugin_dir')
        elif Path(actual_dir).resolve() != Path(expected_plugin_dir).resolve():
            problems.append(
                f"plugin_dir mismatch: expected {Path(expected_plugin_dir).resolve()}, got {actual_dir}"
            )
    actual_source = status.get('companion_source')
    if not isinstance(actual_source, dict):
        problems.append('RPC payload missing companion_source object')
    else:
        if expected_mode is not None:
            actual_mode = actual_source.get('mode')
            if actual_mode != expected_mode:
                problems.append(
                    f"companion_source.mode mismatch: expected {expected_mode!r}, got {actual_mode!r}"
                )
        if expected_commit is not None:
            actual_commit = actual_source.get('commit')
            if actual_commit != expected_commit:
                problems.append(
                    f"companion_source.commit mismatch: expected {expected_commit}, got {actual_commit or 'none'}"
                )
        elif expected_mode == published_source.MODE_CHECKOUT_LOCAL:
            if actual_source.get('commit') is not None:
                problems.append(
                    f"companion_source.commit mismatch: expected None for checkout_local, got {actual_source.get('commit')!r}"
                )
    if problems:
        raise RuntimeError(f"Active OpenCode plugin source verification failed: {'; '.join(problems)}")
    return status


def http_get(base: str, path: str, password: str, timeout: float = 5):
    """GET one /api route of a server with Basic auth → its unwrapped data. An HTTP error carries OpenCode's own
    error body (Manager-Session-089: a bare 'HTTP Error 400' hid the broken file and field)."""
    auth = base64.b64encode(f'opencode:{password}'.encode()).decode()
    req = urllib.request.Request(base + path, headers={'Authorization': f'Basic {auth}', 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            data = json.load(response)
    except urllib.error.HTTPError as e:
        body = e.read().decode('utf-8', errors='replace').strip()[:2000]
        raise RuntimeError(f'{path} -> HTTP {e.code}: {body or e.reason}') from e
    return data['data'] if isinstance(data, dict) and 'data' in data else data


def repo_config() -> dict:
    """The repo's config/opencode.json IS the config (Manager-Session-037): edit it there, commit, restart."""
    source = REPO / 'config/opencode.json'
    try:
        return json.loads(source.read_text(encoding='utf-8'))
    except FileNotFoundError as e:
        raise RuntimeError(f'{source} is missing. Nothing was installed or restarted.') from e
    except ValueError as e:
        raise RuntimeError(f'config/opencode.json is not valid JSON ({e}); fix it in the repo. Nothing was installed or restarted.') from e


def workflowy_gate(cfg: dict) -> tuple[str, int, str, bool] | None:
    """OpenCode is a Streamable-HTTP client of the one Workflowy MCP daemon on Windows. An unreachable daemon is a loud
    warning, never a refusal (Dan, Manager-Session-185: without Workflowy the agents can still be talked to); the
    post-restart check reports the MCP state. → (host, port, label, reachable), or None when the config has no remote
    Workflowy server."""
    wf = cfg.get('mcp', {}).get('servers', {}).get('workflowy', {})
    if wf.get('type') != 'remote':
        print('No remote Workflowy MCP server in the config; no daemon reachability check.', flush=True)
        return None
    u = urlparse(wf.get('url', ''))
    host, port = u.hostname or '127.0.0.1', int(u.port or (443 if u.scheme == 'https' else 80))
    label = f'Workflowy MCP daemon {wf.get("url")}'
    try:
        with socket.create_connection((host, port), timeout=3):
            pass
    except OSError as e:
        print(f'⚠️  WARNING: {label} is not reachable ({e}). Restarting anyway: the agents stay reachable, but '
              'Workflowy MCP will not connect until the daemon runs on Windows (workflowy-mcp --transport http, or any '
              'stdio shim host such as the TypingMind connector); then restart OpenCode again.', flush=True)
        return host, port, label, False
    print(f'Reachable: {label}', flush=True)
    return host, port, label, True


def opencode_agent_files() -> list[Path]:
    """The filenames OpenCode loads, projected from the catalog rather than tracked Markdown files."""
    return [Path(f'{spec.name}.md') for spec in agent_catalog.opencode_agents()]


def claude_only_agent_files() -> list[Path]:
    return [Path(f'{spec.name}.md') for spec in agent_catalog.claude_only_agents()]


def repo_agents() -> list[str]:
    return [spec.name for spec in agent_catalog.opencode_agents()]


def is_companion_managed_agent(path: Path) -> bool:
    """Recognize only regular, non-symlink agent files stamped with the catalog's inline header."""
    if not path.is_file() or path.is_symlink():
        return False
    with path.open('rb') as stream:
        prefix = stream.read(64)
    return prefix.replace(b'\r\n', b'\n').startswith(agent_catalog.MANAGED_AGENT_HEADER.encode('utf-8'))


# @beacon[
#   id=oc-server@_cleanup_agent_files,
#   slice_labels=opc-basic,opc-agents-prompts,
#   kind=ast,
#   comment=Reconciles installed or probe agent files against the catalog-rendered names: unlinks D6-excluded names unconditionally and obsolete regular files carrying MANAGED_AGENT_HEADER, while preserving foreign files and non-excluded symlinks without a sidecar manifest.,
# ]
def _cleanup_agent_files(agents_dir: Path, rendered: dict[str, bytes]) -> list[str]:
    """Apply the same D6 and removed-managed-agent cleanup to installation and throwaway staging."""
    desired = set(rendered)
    excluded = {
        f'{spec.name}.md'
        for spec in (*agent_catalog.claude_only_agents(), *agent_catalog.antigravity_agents())
    }
    removed = []
    for path in sorted(agents_dir.glob('*.md')):
        if path.name not in desired and (path.name in excluded or is_companion_managed_agent(path)):
            path.unlink(missing_ok=True)
            removed.append(path.name)
    return removed


def probe_failures(log_text: str, staged: Path) -> list[str]:
    """The throwaway server's PROBE_FAILURES lines, deduplicated and readable: timestamps, run and span ids dropped,
    the staged config directory shown as ~/.config/opencode. At most ten."""
    seen: list[str] = []
    for line in log_text.splitlines():
        if any(f in line for f in PROBE_FAILURES):
            msg = re.sub(r'^timestamp=\S+ level=\S+ run=\S+ ', '', line)
            msg = re.sub(r' (http\.span|role|ref)=\S+', '', msg).replace(str(staged), '~/.config/opencode')
            if msg not in seen:
                seen.append(msg)
    return seen[:10]


_PLUGIN_FAIL_MESSAGE = 'failed to load plugin'
_LOGFMT_PAIR = re.compile(r'([A-Za-z0-9_.-]+)=("(?:\\.|[^"\\])*"|[^\s"]+)')


def _logfmt_fields(line: str) -> dict[str, str]:
    """Parse one OpenCode logfmt line into key -> unquoted value (OpenCode has no JSON probe log)."""
    out: dict[str, str] = {}
    for match in _LOGFMT_PAIR.finditer(line):
        raw = match.group(2)
        if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
            raw = raw[1:-1].replace('\\"', '"').replace('\\\\', '\\')
        out[match.group(1)] = raw
    return out


def repo_plugin_names() -> set[str]:
    """The plugin filenames/IDs owned by this repo. Anything else in ~/.config/opencode/plugins/ is foreign."""
    return set(COMPANION_LEGACY_PLUGIN_FILES) | {'index.ts', 'source-context.ts', 'opencode-companion.bundle'}


def _foreign_plugin_file(line: str, installed: Path, ours: set[str]) -> Path | None:
    """The one installed file a failed-plugin logfmt line names, when that file is not one of ours."""
    fields = _logfmt_fields(line)
    target = fields.get('target')
    if target:
        marker = '/plugins/'
        if marker in target:
            name = target.rsplit(marker, 1)[1]
            if name in ours or '/' in name or name in ('', '.', '..'):
                return None
            path = installed / name
            return path if path.is_file() else None
    plugin_id = fields.get('plugin.id')
    if not plugin_id:
        return None
    if plugin_id in ours or f'{plugin_id}.ts' in ours or any(Path(name).stem == plugin_id for name in ours):
        return None
    if not installed.is_dir():
        return None
    matches = [p for p in installed.iterdir() if p.is_file() and p.stem == plugin_id and p.name not in ours]
    return matches[0] if len(matches) == 1 else None


def foreign_plugin_files(problem: str) -> list[Path] | None:
    """Installed plugin files to move aside, or None when this failure must still refuse.

    None leaves every file in place: a configuration diagnostic, a repo plugin, an agent that did not load, or a
    plugin failure that cannot be tied to exactly one installed file that is not ours.
    """
    lines = [line.strip() for line in problem.splitlines() if line.strip()]
    if not lines:
        return None
    ours = repo_plugin_names()
    installed = CONFIG_HOME / 'plugins'
    found: list[Path] = []
    seen: set[Path] = set()
    for line in lines:
        if _logfmt_fields(line).get('message') != _PLUGIN_FAIL_MESSAGE:
            return None
        path = _foreign_plugin_file(line, installed, ours)
        if path is None:
            return None
        if path not in seen:
            seen.add(path)
            found.append(path)
    return found or None


# @beacon[
#   id=oc-server@move_aside_foreign_plugins,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Moves installed plugins that are not in the repo, and that were the probe's only load failures, into a dated folder under ~/backups so the restart can continue. A repo plugin or any other failure is left in place.,
# ]
def move_aside_foreign_plugins(problem: str) -> list[Path]:
    """Move the installed files foreign_plugin_files names. Empty when this failure must still refuse."""
    files = foreign_plugin_files(problem)
    if not files:
        return []
    dest_dir = HOME / 'backups' / f'opencode-foreign-plugins-{time.strftime("%Y-%m-%d")}'
    dest_dir.mkdir(parents=True, exist_ok=True)
    moved: list[Path] = []
    for src in files:
        if not src.is_file():
            continue
        dest = dest_dir / src.name
        n = 0
        while dest.exists():
            n += 1
            dest = dest_dir / f'{src.stem}-{time.strftime("%H%M%S")}-{n}{src.suffix}'
        shutil.move(src, dest)
        moved.append(dest)
    return moved


# @beacon[
#   id=oc-server@probe_candidate_config,
#   slice_labels=opc-basic,opc-runtime-code,opc-runtime-compat,opc-agents-prompts,
#   kind=ast,
#   comment=Validates prompt profiles and checks candidate config on an isolated throwaway server (HOME=tempdir, blocking stdout readiness read, /api/info, /api/agent load wait, one plugin RPC read): probes REPO/plugins directly when bound (mode='published') or when checkout_local=False (fail-closed before install_files), and on unbound --check (checkout_local=True) stages a throwaway candidate/ view with copied plugins/, symlinked config/ & scripts/, and published_source.write_checkout_local_manifest, verifying RPC against (expected_mode, expected_commit, expected_plugin_dir).,
# ]
def probe_candidate_config(*, port: int | None = None, checkout_local: bool = False) -> str | None:
    """Validate prompt profiles, then check candidate loading and disabled snapshot capture on a private server."""
    if diagnostics := prompt_composer.check_all_profiles():
        return "prompt profile validation failed:\n  " + "\n  ".join(diagnostics)
    probe_port = PROBE_PORT if port is None else port
    root = Path(tempfile.mkdtemp(prefix='oc-config-probe-'))
    cfg = root / 'config' / 'opencode'
    cfg.mkdir(parents=True)
    try:
        if (CONFIG_HOME / 'opencode.json').is_file():
            shutil.copy2(CONFIG_HOME / 'opencode.json', cfg / 'opencode.json')
        for sub in ('agents', 'plugins'):
            if (CONFIG_HOME / sub).is_dir():
                shutil.copytree(CONFIG_HOME / sub, cfg / sub, symlinks=(sub == 'agents'))
        # Remove only owned legacy companion plugin copies; keep foreign plugins so move_aside_foreign_plugins works.
        if (cfg / 'plugins').is_dir():
            for name in COMPANION_LEGACY_PLUGIN_FILES:
                (cfg / 'plugins' / name).unlink(missing_ok=True)
        bound_ident = published_source.identity_from_file(REPO)
        if bound_ident is not None:
            probe_plugin_dir = (REPO / 'plugins').resolve()
            expected_commit = bound_ident['commit']
            expected_mode = bound_ident.get('mode', published_source.MODE_PUBLISHED)
        elif checkout_local:
            candidate_root = root / 'candidate'
            shutil.copytree(REPO / 'plugins', candidate_root / 'plugins')
            for sub in ('config', 'scripts'):
                src = REPO / sub
                if src.is_dir():
                    (candidate_root / sub).symlink_to(src.resolve())
            candidate_ident = published_source.write_checkout_local_manifest(
                candidate_root,
                checkout=published_source.stable_entry('', origin=REPO),
            )
            probe_plugin_dir = (candidate_root / 'plugins').resolve()
            expected_commit = candidate_ident['commit']
            expected_mode = candidate_ident['mode']
        else:
            probe_plugin_dir = (REPO / 'plugins').resolve()
            expected_commit = None
            expected_mode = published_source.MODE_PUBLISHED
        (cfg / 'opencode.json').write_bytes(rendered_opencode_config(probe_plugin_dir))
        agents_dir = cfg / 'agents'
        agents_dir.mkdir(parents=True, exist_ok=True)
        rendered = rendered_agent_bytes()
        for name, content in rendered.items():
            write_if_changed(content, agents_dir / name)
        _cleanup_agent_files(agents_dir, rendered)
        if subprocess.run(['ss', '-H', '-ltn', f'sport = :{probe_port}'], capture_output=True, text=True, timeout=5).stdout.strip():
            return f'the config-check port {probe_port} is busy; free it and rerun'
        try:
            used, limit = inotify_instances()
        except RuntimeError as exc:
            return str(exc)
        if limit - used < 8:
            # A server that cannot get file watchers answers /api/info but hangs listing its agents (2026-10-20).
            return (f'only {limit - used} of {limit} inotify instances are free ({used} in use, mostly idle `claude -p` '
                    'processes); a new OpenCode server hangs without them. Raise the limit '
                    '(`sudo sysctl fs.inotify.max_user_instances=1024`, persist it in /etc/sysctl.d) or close idle '
                    'Claude processes, then rerun')
        snapshots_off = json.loads((cfg / 'opencode.json').read_text()).get('snapshots') is False
        if snapshots_off:
            initialized = subprocess.run(['git', 'init', '--quiet', str(root)], capture_output=True, text=True, timeout=30)
            if initialized.returncode:
                return f'the private snapshot proof repository could not be initialized: {initialized.stderr.strip()}'
        env = service_env_module.service_environment("opencode", extra={
            'HOME': str(root),
            'XDG_CONFIG_HOME': str(root / 'config'),
            'XDG_DATA_HOME': str(root / 'data'),
        }).env
        with (root / 'probe.log').open('wb') as err_out:
            proc = subprocess.Popen(
                [str(BINARY), 'serve', '--hostname', '127.0.0.1', '--port', str(probe_port),
                 '--print-logs', '--log-level', 'warn'],
                cwd=str(root),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=err_out,
                text=True,
                encoding='utf-8',
                errors='replace',
                start_new_session=True,
            )
        try:
            listening_url: str | None = None
            password: str | None = None
            if proc.stdout is not None:
                for raw_line in proc.stdout:
                    line = raw_line.strip()
                    if line.startswith('server listening on '):
                        listening_url = line.split('server listening on ', 1)[1].strip()
                    elif line.startswith('server password '):
                        password = line.split('server password ', 1)[1].strip()
                    if listening_url and password:
                        break
            if not listening_url or not password:
                proc.wait(timeout=10)
                log = (root / 'probe.log').read_text(errors='replace')[-1500:]
                return f'candidate_not_ready: config-check server exited {proc.returncode} before announcing readiness: {log}'
            base = listening_url.rstrip('/')
            try:
                info = http_get(base, '/api/info', password, timeout=10)
            except (OSError, ValueError, RuntimeError) as exc:
                return f'candidate_not_ready: /api/info failed ({exc})'
            if not isinstance(info, dict) or not info.get('version'):
                return f'candidate_not_ready: /api/info returned no version ({info!r})'
            # OpenCode 2.5.1 announces readiness before it has loaded its agents, and loads them in stages:
            # /api/agent answers [] at first, then the 7 built-ins, then every config agent (measured 12-17:
            # 0 → 7 → 123 within ~0.65 s). Read again until every repo agent is listed, or 60 s pass, then judge
            # (C7 fix-forward: the one-shot read refused every restart with all 116 repo agents "not loaded").
            expected_agents = set(repo_agents())
            try:
                agents = while_opencode_loads(
                    lambda: http_get(base, '/api/agent', password, timeout=120) or [],
                    lambda listed: expected_agents <= {a.get('id') for a in listed if isinstance(a, dict)},
                )
            except RuntimeError as e:
                return str(e).replace(str(cfg), '~/.config/opencode')
            except (OSError, ValueError) as e:
                return f'candidate_not_ready: /api/agent failed ({e})'
            loaded = {a.get('id') for a in agents if isinstance(a, dict)}
            problems = [f'agent file(s) not loaded by OpenCode: {", ".join(m)} (check their frontmatter and model line)'
                        for m in [[a for a in repo_agents() if a not in loaded]] if m]
            problems += probe_failures((root / 'probe.log').read_text(errors='replace'), cfg)
            if not problems:
                try:
                    verify_active_plugin_source(
                        expected_commit=expected_commit,
                        expected_mode=expected_mode,
                        expected_plugin_dir=probe_plugin_dir,
                        base=base,
                        password=password,
                    )
                except (OSError, ValueError, RuntimeError) as exc:
                    problems.append(str(exc))
            if not problems and snapshots_off:
                if problem := probe_snapshot_capture(base, password, root):
                    problems.append(problem)
            return '\n  '.join(problems) if problems else None
        finally:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=10)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    finally:
        shutil.rmtree(root, ignore_errors=True)


# @beacon[
#   id=oc-server@probe_snapshot_capture,
#   slice_labels=opc-opencode-sessions,
#   kind=ast,
#   comment=On the candidate's private Git location, open a session and edit one file between two revert-stage capture attempts. An absent message returns native HTTP 404 after capture; snapshots disabled must write no snapshot and the same session must remain readable. This capture-level proof makes no model call and is not the removed historical diff proof.,
# ]
def probe_snapshot_capture(base: str, password: str, root: Path) -> str | None:
    """Exercise native capture without a model; a full edited-turn and old-diff proof remains an activation check."""
    try:
        session = http_post(base, '/api/session', password, {})
        sid = session['id']
        for text in ('Before the fixture edit.\n', 'After the fixture edit.\n'):
            (root / 'snapshot-proof.txt').write_text(text)
            try:
                http_post(base, f'/api/session/{sid}/revert/stage', password,
                          {'messageID': 'msg_00000000000000000000000000'})
            except RuntimeError as error:
                if not isinstance(error.__cause__, urllib.error.HTTPError) or error.__cause__.code != 404:
                    raise
            else:
                return 'the snapshot capture proof unexpectedly found its absent fixture message'
            if any(path.is_file() for directory in (root / 'data').rglob('snapshot') for path in directory.rglob('*')):
                return 'snapshots are disabled, but the private capture proof wrote a snapshot'
        if http_get(base, f'/api/session/{sid}', password).get('id') != sid:
            return 'the private snapshot capture proof could not read back its open session'
        return None
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        return f'the private snapshot capture proof failed: {error}'


def inotify_instances(*, proc_root: Path = Path('/proc')) -> tuple[int, int]:
    """Return (inotify instances held by this UID, per-user limit); fail closed with inotify_headroom_not_known."""
    limit_path = proc_root / 'sys' / 'fs' / 'inotify' / 'max_user_instances'
    try:
        limit = int(limit_path.read_text(encoding='utf-8').strip())
    except (OSError, ValueError) as exc:
        raise RuntimeError(f'inotify_headroom_not_known: cannot read {limit_path} ({exc})') from exc
    if limit <= 0:
        raise RuntimeError(f'inotify_headroom_not_known: invalid inotify limit {limit}')
    used, uid = 0, os.getuid()
    try:
        entries = list(proc_root.iterdir())
    except OSError as exc:
        raise RuntimeError(f'inotify_headroom_not_known: cannot list {proc_root} ({exc})') from exc
    for proc in entries:
        if not proc.name.isdigit():
            continue
        try:
            st = proc.stat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise RuntimeError(f'inotify_headroom_not_known: cannot stat {proc} ({exc})') from exc
        if st.st_uid != uid:
            continue
        try:
            fds = list((proc / 'fd').iterdir())
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            # Own-UID processes whose fd table is never readable here (`systemd --user` holds CAP_WAKE_ALARM,
            # `(sd-pam)` is non-dumpable) are skipped, as before C7; failing closed on them blocked every restart.
            continue
        except OSError as exc:
            raise RuntimeError(f'inotify_headroom_not_known: cannot list {proc / "fd"} ({exc})') from exc
        for fd in fds:
            try:
                if os.readlink(fd) == 'anon_inode:inotify':
                    used += 1
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise RuntimeError(f'inotify_headroom_not_known: cannot readlink {fd} ({exc})') from exc
    return used, limit


def pty_handoff_sidecar_path() -> Path:
    """Fixed OpenCode client path where opencode service start picks up a published PTY handoff ticket."""
    return HOME / '.local' / 'state' / 'opencode' / 'service.json.pty-handoff'


def service_pid() -> int:
    """OpenCode's live PID strictly from HTTP GET /api/info; HTTP or transport errors raise visibly."""
    info = oc_info()
    if not isinstance(info, dict):
        raise RuntimeError(f'/api/info returned non-object payload: {info!r}')
    raw = info.get('pid')
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise RuntimeError(f'/api/info returned invalid pid: {raw!r}')
    return raw


# @beacon[
#   id=oc-server@stop_service_warm,
#   slice_labels=opc-basic,opc-opencode-sessions,opc-pty,
#   kind=ast,
#   comment=Stops OpenCode via close_task.open_verified_pidfd (I-9 start ticks and boot_id re-verified while holding pidfd), pidfd_send_signal(SIGTERM), and select([fd]) with no timeout or SIGKILL escalation.,
# ]
def stop_service_warm(pid: int, label: str = 'Warm', *, witness: dict | None = None) -> None:
    """SIGTERM via verified pidfd + I-9 witness (start ticks + boot_id), waiting for exact exit."""
    resolved = witness if witness is not None else capture_witness(pid)
    if resolved is None:
        if not (Path('/proc') / str(pid) / 'stat').exists():
            return
        raise RuntimeError(f'{label} stop: process witness for pid {pid} is not known')
    state, fd = close_task.open_verified_pidfd(resolved['pid'], resolved['pid_start'], resolved['boot_id'])
    if state == 'gone':
        return
    if state != 'alive' or fd is None:
        raise RuntimeError(f'{label} stop: pidfd verification for pid {pid} returned {state}')
    try:
        print(f'{label} stop: SIGTERM to OpenCode pid {pid}; waiting for exit (no timeout or SIGKILL).', flush=True)
        try:
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        except ProcessLookupError:
            return
        select.select([fd], [], [])
    finally:
        os.close(fd)


def _is_handoff(value) -> bool:
    """OpenCode's PersistentPty.Handoff: {directory, instanceID, ticket, expiresAt}, as its client validates it."""
    expires = value.get('expiresAt') if isinstance(value, dict) else None
    return (isinstance(value, dict) and all(isinstance(value.get(k), str) for k in ('directory', 'instanceID', 'ticket'))
            and isinstance(expires, (int, float)) and not isinstance(expires, bool) and math.isfinite(expires))


# @beacon[
#   id=oc-server@request_pty_handoff,
#   slice_labels=opc-basic,opc-opencode-sessions,opc-pty,
#   kind=ast,
#   comment=Requests a PTY handoff ticket over OpenCode HTTP with an exact pid check and no service registration fallback; its source URL comes from the single transport_routes.opencode_base owner.,
# ]
def request_pty_handoff(pid: int, timeout: float = 15) -> tuple[dict | None, str]:
    """Request a PTY ticket over HTTP; source URL is the tracked transport origin, not service.json."""
    try:
        info = oc_info()
    except (OSError, ValueError, RuntimeError) as e:
        return None, f'the PTY handoff /api/info check failed ({e})'
    if not isinstance(info, dict) or info.get('pid') != pid:
        return None, f'HTTP /api/info does not name pid {pid}'
    try:
        body = oc_call('POST', PTY_HANDOFF_ROUTE, {}, timeout=int(max(1, round(timeout))))
    except OpenCodeError as e:
        if e.status in (404, 405):
            return None, f'this OpenCode offers no PTY handoff (HTTP {e.status})'
        return None, f'the service refused the PTY handoff (HTTP {e.status}{": " + e.message if e.message else ""})'
    except (OSError, ValueError) as e:
        return None, f'the PTY handoff request failed ({e})'
    if not isinstance(body, dict) or 'handoff' not in body:
        return None, 'the PTY handoff reply has no handoff field'
    handoff = body['handoff']
    if handoff is None:
        return None, 'the service runs no process daemon, so no daemon shell is in flight'
    if not _is_handoff(handoff) or handoff['expiresAt'] <= time.time() * 1000:
        return None, 'the PTY handoff ticket is malformed or already expired'
    url = transport_routes.opencode_base()
    source = {'pid': pid, 'url': url, **({'id': info['id']} if isinstance(info.get('id'), str) else {})}
    return {'source': source, 'handoff': handoff, 'expiresAt': handoff['expiresAt']}, 'PTY handoff prepared'


# @beacon[
#   id=oc-server@publish_pty_handoff,
#   slice_labels=opc-basic,opc-pty,
#   kind=ast,
#   comment=Writes the prepared PTY handoff ticket atomically (mode 0600) to the fixed OpenCode state path for the next opencode service start, without ambient env overrides or service.json reads.,
# ]
def publish_pty_handoff(record: dict) -> str | None:
    """Publish the ticket for `opencode service start` (fixed state path, owner-only, atomic)."""
    if record['expiresAt'] <= time.time() * 1000:
        return 'the PTY handoff ticket expired before the start'
    target = pty_handoff_sidecar_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f'{target.name}.{secrets.token_hex(8)}.tmp')
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(record, handle)
        os.replace(temporary, target)
    except OSError as e:
        return f'the PTY handoff ticket could not be written ({e})'
    finally:
        temporary.unlink(missing_ok=True)
    return None


def running_shell_jobs() -> set[str]:
    """Return running background shell job ids from OpenCode's live HTTP job list; errors raise visibly."""
    items = oc_get('/api/experimental/job?kind=shell', timeout=15)
    return {str(j.get('id')) for j in items or [] if isinstance(j, dict) and j.get('status') == 'running' and j.get('id')}


# @beacon[
#   id=oc-server@report_handoff,
#   slice_labels=opc-pty,
#   kind=ast,
#   comment=After OpenCode starts, reads GET /api/experimental/job?kind=shell once and reports prior background job ID visibility, not completion, continuity or foreground-call recovery; no polling or error swallow.,
# ]
def report_handoff(before: set[str]) -> None:
    """Report one post-start background job list without inferring native continuity or completion."""
    if not before:
        print('PTY handoff: no prior background shell job was listed; '
              'foreground shell-call continuity is not measured here.', flush=True)
        return
    listed = {str(j.get('id')) for j in oc_get('/api/experimental/job?kind=shell', timeout=15) or []
              if isinstance(j, dict)}
    seen = before & listed
    if seen == before:
        print(f'PTY handoff: the new server lists all {len(before)} prior background shell job(s); '
              'this is visibility, not completion or continuity proof.', flush=True)
    else:
        missing = ', '.join(sorted(before - seen))
        print(f'⚠️  PTY handoff: the new server lists {len(seen)} of the {len(before)} background shell job(s) that '
              f'were running; not seen again: {missing}.', flush=True)


def copy_if_changed(src: Path, dst: Path) -> bool:
    data = src.read_bytes()
    if dst.is_file() and dst.read_bytes() == data:
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    return True


def write_if_changed(data: bytes, dst: Path) -> bool:
    """Replace changed bytes atomically with a hidden same-directory temporary file."""
    if dst.is_file() and dst.read_bytes() == data:
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f'.{dst.name}.{secrets.token_hex(8)}.tmp')
    try:
        tmp.write_bytes(data)
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)
    return True


# @beacon[
#   id=oc-server@install_files,
#   slice_labels=opc-basic,opc-runtime-code,opc-agents-prompts,
#   kind=ast,
#   comment=Installs rendered config and agents and the retained home worker guidance, then retires only the known managed quick AGENTS file with missing_ok=True; leaves project/legacy instructions and explicit shared Location setup alone, with no quick-file preflight or mkdir fallback. Returns only whether opencode.json changed.,
# ]
def install_files() -> bool:
    """Install config, agents and home guidance; retire the managed quick carrier.

    Shared worker Location creation remains the explicit setup act. This installer
    never creates that Location, plants project instructions or writes a sidecar.
    Legacy quick instructions and foreign plugins retain their existing ownership.
    """
    data = rendered_opencode_config(REPO / 'plugins')
    worker_doctrine = prompt_composer.compose('opencode_worker_doctrine', strict=True)['text'].encode('utf-8')
    dest = CONFIG_HOME / 'opencode.json'
    config_changed = not dest.is_file() or dest.read_bytes() != data
    if not config_changed:
        print('Installed opencode.json: already current.', flush=True)
    else:
        if dest.is_file():
            (CONFIG_HOME / 'opencode.json.bak-prev-sync').write_bytes(dest.read_bytes())
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        print('Installed opencode.json (previous copy kept as opencode.json.bak-prev-sync).', flush=True)
    changed = write_if_changed(worker_doctrine, HOME / 'AGENTS.md')
    print(f"Installed ~/AGENTS.md (the worker instructions): {'updated' if changed else 'already current'}.", flush=True)
    retired_quick = Path(agent_catalog.QUICK_WORKER_DIR) / 'AGENTS.md'
    retired_quick.unlink(missing_ok=True)
    print(f"Retired managed quick doctrine carrier: {retired_quick}.", flush=True)
    stale = CONFIG_HOME / 'AGENTS.md'
    if stale.is_file():
        stale.unlink()
        print('Removed the global ~/.config/opencode/AGENTS.md (it would reach every session, the Manager\'s included).', flush=True)
    plugins_dir = CONFIG_HOME / 'plugins'
    removed_legacy: list[str] = []
    if plugins_dir.is_dir():
        for name in sorted(COMPANION_LEGACY_PLUGIN_FILES):
            legacy = plugins_dir / name
            if legacy.is_file() or legacy.is_symlink():
                legacy.unlink()
                removed_legacy.append(name)
    if removed_legacy:
        print(f"Removed legacy copied companion plugin(s) from ~/.config/opencode/plugins/: {', '.join(removed_legacy)}.", flush=True)
    else:
        print('Legacy copied companion plugins: none present.', flush=True)
    agents_dir = CONFIG_HOME / 'agents'
    rendered = rendered_agent_bytes()
    changed_agents = [
        name for name, content in sorted(rendered.items())
        if write_if_changed(content, agents_dir / name)
    ]
    print(f"Installed agents: {', '.join(changed_agents) if changed_agents else 'already current'}.", flush=True)
    removed = _cleanup_agent_files(agents_dir, rendered)
    print(f"Removed excluded or obsolete companion agents: {', '.join(removed) if removed else 'none present'}.",
          flush=True)
    return config_changed


def service_built() -> service_env_module.Built:
    """The one build of the service's environment (P5 §3.4): the user manager's names, the inventory's names for
    `opencode`, and a built PATH; nothing from the caller. A throwaway check patches this to add its own folders."""
    return service_env_module.service_environment("opencode")


def service_env() -> dict[str, str]:
    """The environment of every command that starts, restarts or reconfigures the service, and of the proxy restart.
    The new server inherits it under its registered env (SERVICE_ENV), and every OpenCode shell inherits the server's."""
    return service_built().env


def ensure_service_settings() -> None:
    """Port and hostname from transport_routes.opencode_base, plus the service environment; set what differs. Runs in
    service_env(), like every service command here (`opencode service set` stops the service)."""
    out = subprocess.run([str(BINARY), 'service', 'get'], capture_output=True, text=True, timeout=30, env=service_env())
    try:
        current = json.loads(out.stdout or '{}')
    except ValueError:
        current = {}
    origin = urlparse(transport_routes.opencode_base())
    port = origin.port if origin.port is not None else {'http': 80, 'https': 443}[origin.scheme]
    wanted = [('hostname', origin.hostname), ('port', port)] + [('env', (k, v)) for k, v in SERVICE_ENV.items()]
    for key, value in wanted:
        if key == 'env':
            name, val = value
            if (current.get('env') or {}).get(name) == val:
                continue
            args = ['env', name, val]
        else:
            if current.get(key) == value:
                continue
            args = [key, str(value)]
        r = subprocess.run([str(BINARY), 'service', 'set', *args],
                           capture_output=True, text=True, timeout=30,
                           env=service_env())
        if r.returncode != 0:
            raise RuntimeError(f'opencode service set {" ".join(args)} failed: {(r.stderr or r.stdout).strip()[:300]}')
        print(f'Service setting: {" ".join(args)}', flush=True)


def restart_proxy(cfg: dict) -> None:
    """Reload oc-payload-proxy.service via systemd when any provider routes through the local payload proxy."""
    bases = [((p or {}).get('settings') or {}).get('baseURL', '') for p in (cfg.get('providers') or {}).values()]
    proxied = [b for b in bases if '127.0.0.1' in b or 'localhost' in b]
    if not proxied:
        return
    r = subprocess.run(['systemctl', 'reload', PROXY_UNIT], capture_output=True, text=True)
    last = (r.stdout or r.stderr).strip().splitlines()
    print(f"Payload proxy ({len(proxied)} provider(s) routed): {last[-1] if last else 'reloaded'}", flush=True)
    if r.returncode != 0:
        raise RuntimeError(f'payload proxy reload failed (systemctl reload {PROXY_UNIT}, exit {r.returncode})')


_NON_RESTART_MODES = frozenset({
    '--check', '--activate', '--after-stop', '--cancel-request',
    '--recover-run', '--request-status', '--drain-ready',
    '--install-restart-unit', '--unit-start', '--start', '-h', '--help',
})
_FALLBACK_POWERSHELL = '/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe'


def _resolve_powershell() -> str:
    found = shutil.which('powershell.exe')
    if found:
        return found
    if Path(_FALLBACK_POWERSHELL).is_file():
        return _FALLBACK_POWERSHELL
    return 'powershell.exe'


def _popup_powershell_argv(title: str, text: str) -> list[str]:
    """Build non-blocking powershell.exe argv for a Win32 system-modal topmost MessageBox (161-a)."""
    t = str(text).replace('\x00', '').replace("'", "''")[:1500]
    ttl = str(title).replace('\x00', '').replace("'", "''")[:200]
    ps = f"[void](New-Object -ComObject WScript.Shell).Popup('{t}', 0, '{ttl}', 0x1000 + 0x40)"
    return [_resolve_powershell(), '-NoProfile', '-WindowStyle', 'Hidden', '-Command', ps]


# @beacon[
#   id=oc-server@show_restart_popup,
#   slice_labels=opc-basic,opc-opencode-sessions,
#   kind=ast,
#   comment=Fire-and-forget topmost Windows pop-up via powershell.exe WScript.Shell.Popup (system-modal 0x1000+0x40, never blocking) at terminal restart outcomes; strictly no-op under OC_TEST_ISOLATION=1 or pytest and swallows missing-binary OSError.,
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
    if eff_env.get('OC_TEST_ISOLATION') == '1' or 'PYTEST_CURRENT_TEST' in eff_env:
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


def _format_opencode_restart_popup(
    outcome: str,
    *,
    detail: str = '',
    run_id: str | None = None,
    request_ids: Sequence[str] | None = None,
) -> tuple[str, str]:
    """Format concise terminal restart pop-up (title, body) from the owner's recorded outcome."""
    meta_parts: list[str] = []
    if run_id:
        meta_parts.append(f'Run: {run_id}')
    if request_ids:
        meta_parts.append('Requests: ' + ', '.join(str(r) for r in request_ids))
    meta = ('\n' + ' · '.join(meta_parts)) if meta_parts else ''
    extra = ('\n\n' + detail.strip()) if detail and detail.strip() else ''

    if outcome == 'degraded':
        return (
            'OpenCode restart: DONE, NO WORKFLOWY',
            'OpenCode restarted and its agents can be reached, but Workflowy MCP is not connected '
            f'(its daemon was unreachable). Start the daemon, then restart again.{meta}{extra}',
        )
    if outcome in ('ok', 'completed'):
        return (
            'OpenCode restart: DONE',
            f'OpenCode restarted and is ready.{meta}{extra}',
        )
    if outcome == 'not_run':
        return (
            'OpenCode restart: NOT RUN',
            f'OpenCode restart did not run.{meta}{extra}',
        )
    if outcome == 'timed_out':
        return (
            'OpenCode restart: TIMED OUT',
            f'OpenCode restart timed out.{meta}{extra}',
        )
    if outcome == 'not known':
        return (
            'OpenCode restart: FAILED',
            f'OpenCode restart outcome is not known (error after restart started).{meta}{extra}',
        )
    return (
        'OpenCode restart: FAILED',
        f'OpenCode restart failed.{meta}{extra}',
    )


def _notify_opencode_restart(
    outcome: str,
    *,
    detail: str = '',
    run_id: str | None = None,
    request_ids: Sequence[str] | None = None,
    notifier: Callable[[str, str], Any] | None = None,
    env: Mapping[str, Any] | None = None,
) -> None:
    title, body = _format_opencode_restart_popup(
        outcome,
        detail=detail,
        run_id=run_id,
        request_ids=request_ids,
    )
    if notifier is not None:
        notifier(title, body)
    else:
        show_restart_popup(title, body, env=env)


def _is_direct_restart_argv(raw: Sequence[str]) -> bool:
    for token in raw:
        flag = token.split('=', 1)[0]
        if flag in _NON_RESTART_MODES:
            return False
    return True


def _has_rotatable_opencode_log(data_dir: Path | None = None) -> bool:
    """Return True iff ~/.local/share/opencode/log/opencode.log is a non-empty regular file (never checks mtime)."""
    log_path = (HOME / '.local/share/opencode' if data_dir is None else Path(data_dir)) / 'log' / 'opencode.log'
    if log_path.is_symlink() or not log_path.is_file():
        return False
    try:
        return log_path.stat().st_size > 0
    except OSError:
        return False


# @beacon[
#   id=oc-server@rotate_stopped_opencode_log,
#   slice_labels=opc-opencode-sessions,opc-stores,
#   kind=ast,
#   comment=Design §3.9.7 offline log rotation called ONLY while OpenCode is stopped: atomically replaces ~/.local/share/opencode/log/opencode.log -> opencode.log.1 keeping 1 prior log, no-op if absent/symlink/empty, never by st_mtime.,
# ]
def rotate_stopped_opencode_log(data_dir: Path | None = None) -> dict[str, Any]:
    """Rotate opencode.log -> opencode.log.1 while OpenCode is stopped (1 prior log kept; never checks mtime)."""
    base = HOME / '.local/share/opencode' if data_dir is None else Path(data_dir)
    log_dir = base / 'log'
    current_log = log_dir / 'opencode.log'
    prior_log = log_dir / 'opencode.log.1'
    if current_log.is_symlink() or not current_log.is_file():
        return {'rotated': False, 'reason': 'absent', 'bytes': 0, 'prior_path': str(prior_log)}
    before = current_log.stat().st_size
    if before == 0:
        return {'rotated': False, 'reason': 'empty', 'bytes': 0, 'prior_path': str(prior_log)}
    os.replace(current_log, prior_log)
    print(
        f'OpenCode offline log rotation: {current_log.name} → {prior_log.name} ({before:,} bytes; 1 prior log kept).',
        flush=True,
    )
    return {'rotated': True, 'reason': 'rotated', 'bytes': before, 'prior_path': str(prior_log)}


# @beacon[
#   id=oc-server@maintain_stopped_store,
#   slice_labels=opc-opencode-sessions,opc-stores,
#   kind=ast,
#   comment=At the restart owner's already stopped interval, remove the old snapshot store when snapshots are disabled, rotate ~/.local/share/opencode/log/opencode.log -> opencode.log.1 offline (1 prior log kept, never by st_mtime), and run only a requested offline VACUUM. No session row is deleted and no new scheduler or progress registry is introduced.,
# ]
def maintain_stopped_store(cfg: dict, *, compact_store: bool = False) -> dict[str, Any]:
    """The restart owner calls this only after its exact service stop (or when already stopped), never while running."""
    data = HOME / '.local/share/opencode'
    snapshots = data / 'snapshot'
    snapshots_removed = False
    if cfg.get('snapshots') is False and snapshots.exists():
        started = time.monotonic()
        shutil.rmtree(snapshots)
        snapshots_removed = True
        print(f'OpenCode snapshot store removed while stopped ({time.monotonic() - started:.2f} s).', flush=True)
    log_result = rotate_stopped_opencode_log(data)
    database = data / 'opencode.db'
    compacted = False
    db_before: int | None = None
    db_after: int | None = None
    if compact_store and database.is_file():
        before, started = database.stat().st_size, time.monotonic()
        db_before = before
        connection = sqlite3.connect(database)
        try:
            connection.execute('VACUUM')
        finally:
            connection.close()
        db_after = database.stat().st_size
        compacted = True
        print(f'OpenCode offline VACUUM: {before:,} → {db_after:,} bytes '
              f'({time.monotonic() - started:.2f} s); session rows unchanged.', flush=True)
    return {
        'snapshots_removed': snapshots_removed,
        'log_rotation': log_result,
        'compacted': compacted,
        'db_bytes_before': db_before,
        'db_bytes_after': db_after,
    }


# @beacon[
#   id=oc-server@replace_service,
#   slice_labels=opc-basic,opc-runtime-code,opc-opencode-sessions,opc-pty,opc-runtime-compat,
#   kind=ast,
#   comment=Installs the OpenCode unit before any stop, keeps conditional proxy reload, HTTP handoff, verified pidfd or native stop, settings and offline maintenance, then uses start_service; the isolated check alone supplies start_fn. Preparation and job visibility do not certify native-turn or shell continuity.,
# ]
def replace_service(old_pid: int | None, *, warm: bool, cfg: dict,
                    compact_store: bool = False,
                    start_fn: Callable[[], int] | None = None) -> tuple[int, set[str] | None]:
    """Install the unit, stop the old server, then use the one start owner; start_fn is for the isolated check only."""
    if start_fn is None:
        _install_opencode_unit()
    label = 'Warm' if warm else 'Restart'
    built = service_built()
    print(f"Environment: {service_env_module.summary_line(built.record)}", flush=True)
    if not warm:
        # Before the handoff is asked: the proxy's accepted-call drain has no deadline, the ticket lives 120 s.
        restart_proxy(cfg)
    handoff, why, handed = None, 'no service was running', set()
    if old_pid:
        # Ask the old server for a handoff before its stop; later job visibility is a separate read.
        handoff, why = request_pty_handoff(old_pid)
        handed = running_shell_jobs() if handoff else set()
    maintenance = (
        compact_store
        or (cfg.get('snapshots') is False and (HOME / '.local/share/opencode/snapshot').exists())
        or _has_rotatable_opencode_log()
    )
    stopped = bool(old_pid) and (warm or handoff is not None or maintenance)
    if stopped:
        stop_service_warm(old_pid, label)
    elif old_pid:
        result = subprocess.run([str(BINARY), 'service', 'stop'],
                                capture_output=True, text=True, env=service_env())
        if result.returncode != 0:
            raise RuntimeError(f'opencode service stop failed: {(result.stderr or result.stdout).strip()[:500]}')
    ensure_service_settings()
    if maintenance and (not old_pid or stopped):
        try:
            maintain_stopped_store(cfg, compact_store=compact_store)
        except (OSError, sqlite3.Error) as error:
            print(f'OpenCode offline maintenance failed: {error}. The service will still be started.', flush=True)
    if handoff and (failed := publish_pty_handoff(handoff)):
        handoff, why = None, failed
    if warm:
        print('Warm restart: proxy untouched; native turn recovery is not verified by this wrapper.', flush=True)
    if not old_pid:
        print(f'{label} path: no service was running, so no shell to hand over.', flush=True)
    elif handoff:
        print(f'{label} path: PTY handoff prepared ({len(handed)} prior background job(s)); '
              'new-server job visibility is checked after startup.', flush=True)
    else:
        print(f'{label} path: no PTY handoff ({why}). Shell continuity was not established; '
              'inspect actual job results before repeating work.', flush=True)
    pid = (start_service if start_fn is None else start_fn)()
    if not pid or pid == old_pid:
        raise RuntimeError('OpenCode start exited 0 but GET /api/info did not report a new server PID '
                           f'(got {pid!r}, old {old_pid!r})')
    return pid, (handed if handoff else None)


def _install_opencode_unit() -> None:
    """Use the engine's selected, non-enabling install before any old-server stop."""
    try:
        text = oc_engine.unit_text(SERVICE_UNIT)
        for command in oc_engine.install_commands(unit_names=(SERVICE_UNIT,)):
            done = subprocess.run(command, input=text if command[2] == 'tee' else None,
                                  capture_output=True, text=True)
            if done.returncode != 0:
                raise RuntimeError(f'{" ".join(command)}: {(done.stderr or done.stdout or "").strip()}')
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f'opencode_unit_install_failed: {exc}') from exc


def _read_service_start(returncode: int | None, *, existing_pid: int | None = None) -> int:
    """Read unit and native identity once, normalizing exit status for starts and already-running boot checks."""
    state = oc_engine.unit_state(SERVICE_UNIT, properties=SERVICE_START_PROPERTIES)
    pid = existing_pid
    if pid is None:
        try:
            pid = service_pid()
        except (OSError, ValueError, RuntimeError, OpenCodeError):
            pid = None
    if not state['ok']:
        raise RestartOutcomeUncertainError('opencode_start_not_known: unit read failed')
    if (existing_pid is None and state['active_state'] != 'active'
            and not state['main_pid'] and state['result'] not in (None, 'success')):
        if oc_engine._normalize_exit_status(state['exec_main_status']) == 124:
            raise TimeoutError('opencode_start_timed_out')
        raise RuntimeError('opencode_start_failed')
    if pid and state['main_pid'] != pid:
        raise RuntimeError('server_container_mismatch: MainPID does not equal the native server pid')
    group = state['control_group']
    if not pid or not group:
        raise RestartOutcomeUncertainError('opencode_start_not_known: native pid or ControlGroup unavailable')
    try:
        actual = memory_cap_exec.cgroup(pid)
    except OSError as exc:
        raise RestartOutcomeUncertainError(f'opencode_start_not_known: {exc}') from exc
    if not actual:
        raise RestartOutcomeUncertainError('opencode_start_not_known: kernel cgroup unavailable')
    if actual != group:
        raise RuntimeError('server_container_mismatch: kernel cgroup does not equal ControlGroup')
    if returncode != 0 or state['active_state'] != 'active':
        raise RestartOutcomeUncertainError('opencode_start_not_known: unit start not confirmed active')
    return pid


# @beacon[
#   id=oc-server@start_service,
#   slice_labels=opc-opencode-sessions,opc-runtime-code,
#   kind=ast,
#   comment=The one production OpenCode start: sudo systemctl start with no timeout, then one unit_state and native pid read; requires MainPID and kernel cgroup equality with ControlGroup and maps outcomes onto existing restart exceptions without recovery.,
# ]
def start_service() -> int:
    """Start only oc-opencode.service, then judge its one outcome without a recovery start."""
    try:
        result = subprocess.run(['sudo', '-n', 'systemctl', 'start', SERVICE_UNIT],
                                capture_output=True, text=True)
        returncode = result.returncode
    except (OSError, subprocess.SubprocessError):
        returncode = None
    return _read_service_start(returncode)


# @beacon[
#   id=oc-server@unit_start,
#   slice_labels=opc-opencode-sessions,
#   kind=ast,
#   comment=Unit ExecStart main only: refuses without NOTIFY_SOCKET, runs OpenCode service start on service_env with the existing 120 s bound, reads the native pid, and sends one MAINPID plus READY datagram; no lock, install, probe or stop.,
# ]
def unit_start() -> int:
    """Adapt OpenCode's own readiness to systemd; the child environment never carries NOTIFY_SOCKET."""
    address = os.environ.get('NOTIFY_SOCKET')
    if not address:
        print('--unit-start requires NOTIFY_SOCKET', file=sys.stderr, flush=True)
        return 2
    try:
        result = subprocess.run([str(BINARY), 'service', 'start'],
                                capture_output=True, text=True, timeout=120, env=service_env())
        if result.returncode != 0:
            print((result.stderr or result.stdout).strip(), file=sys.stderr, flush=True)
            return 1
        pid = service_pid()
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify:
            notify.sendto(f'MAINPID={pid}\nREADY=1'.encode(), '\0' + address[1:] if address.startswith('@') else address)
    except subprocess.TimeoutExpired:
        return 124
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, OpenCodeError) as exc:
        print(f'OpenCode unit start failed: {exc}', file=sys.stderr, flush=True)
        return 1
    return 0


def _start_if_absent() -> int:
    """Boot uses the existing restart lock and the same containment comparison, with no probe or old stop."""
    with open(f'/tmp/opencode-restart-{os.getuid()}.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            pid = service_pid()
        except urllib.error.URLError as exc:
            if not isinstance(exc.reason, ConnectionRefusedError):
                raise
            pid = None
        except ConnectionRefusedError:
            pid = None
        if pid:
            pid = _read_service_start(0, existing_pid=pid)
        else:
            _install_opencode_unit()
            pid = start_service()
        print(f'OpenCode service: running in {SERVICE_UNIT} (pid {pid}).', flush=True)
    return 0


def _receipt_mod():
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import oc_receipt
    return oc_receipt


def _extract_receipt_file(raw: list[str]) -> str | None:
    for idx, token in enumerate(raw):
        if token == '--receipt-file' and idx + 1 < len(raw):
            return raw[idx + 1]
        if token.startswith('--receipt-file='):
            return token.split('=', 1)[1] or None
    return None


class RestartOutcomeUncertainError(RuntimeError):
    """Raised when warm restart outcome became uncertain after replacement started."""


def _read_kernel_boot_id(boot_id_path: Path | str = BOOT_ID_PATH) -> str:
    """Read Linux kernel boot_id directly from /proc/sys/kernel/random/boot_id."""
    path = Path(boot_id_path)
    try:
        value = path.read_text(encoding='utf-8').strip()
    except OSError as exc:
        raise RuntimeError(f'kernel_boot_id_unavailable: cannot read {path} ({exc})') from exc
    if not value:
        raise RuntimeError(f'kernel_boot_id_unavailable: empty boot_id at {path}')
    return value


def read_restart_unit_systemd_state(
    unit: str = RESTART_UNIT,
    *,
    runner: Callable[..., Any] | None = None,
) -> dict[str, str]:
    """Query systemd for one unit's InvocationID, ActiveState, Result, and ExecMainStatus."""
    run_fn = subprocess.run if runner is None else runner
    done = run_fn(
        [
            'systemctl',
            'show',
            '-p',
            'InvocationID',
            '-p',
            'ActiveState',
            '-p',
            'Result',
            '-p',
            'ExecMainStatus',
            unit,
        ],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or '').strip()[:300]
        raise RuntimeError(f'systemctl show {unit} failed (exit {done.returncode}): {detail}')
    props: dict[str, str] = {}
    for line in (done.stdout or '').splitlines():
        if '=' in line:
            k, v = line.split('=', 1)
            props[k.strip()] = v.strip()
    return props


def _open_store_if_needed(store: EngineStore | None, store_path: str | Path | None) -> tuple[EngineStore, bool]:
    if store is not None:
        return store, False
    return EngineStore.open(store_path), True


def _default_restart_unit_path(home: str) -> str:
    """Build deterministic POSIX PATH from config/native_surface.toml plus user local bin."""
    surface_path = REPO / 'config' / 'native_surface.toml'
    base_entries: list[str] = ['/usr/local/sbin', '/usr/local/bin', '/usr/sbin', '/usr/bin', '/sbin', '/bin']
    if surface_path.is_file():
        data = tomllib.loads(surface_path.read_text(encoding='utf-8'))
        cfg_base = data.get('path', {}).get('base_posix_path')
        if isinstance(cfg_base, list) and all(isinstance(p, str) and p for p in cfg_base):
            base_entries = list(cfg_base)
    ordered = [f'{home}/.local/bin', *base_entries]
    seen: set[str] = set()
    unique: list[str] = []
    for entry in ordered:
        if entry not in seen:
            seen.add(entry)
            unique.append(entry)
    return ':'.join(unique)


def render_restart_unit_text(
    name: str,
    *,
    user: str | None = None,
    home: str | None = None,
    path_env: str | None = None,
) -> str:
    """Render one oc-opencode-restart systemd template with canonical stable paths."""
    entry = pwd.getpwuid(os.getuid())
    eff_user = user or entry.pw_name
    eff_home = home or entry.pw_dir
    eff_path = path_env or _default_restart_unit_path(eff_home)
    template = Path(__file__).resolve().parent / 'systemd' / name
    return (
        template.read_text(encoding='utf-8')
        .replace('@OC_SH@', str(published_source.stable_entry('scripts/oc.sh', origin=__file__)))
        .replace('@USER@', eff_user)
        .replace('@HOME@', eff_home)
        .replace('@PATH@', eff_path)
        .replace('@REPO@', str(published_source.stable_entry('', origin=__file__)))
    )


# @beacon[
#   id=oc-server@request_restart_after_stop,
#   slice_labels=opc-basic,opc-opencode-sessions,opc-engine,
#   kind=ast,
#   comment=Primary-only stop-gated OpenCode restart request client (--after-stop --key) delegating to engine.operations.store.create_opencode_restart_request.,
# ]
def request_restart_after_stop(
    *,
    key: str,
    store: EngineStore | None = None,
    store_path: str | Path | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Queue a stop-gated OpenCode restart request idempotently for role:primary."""
    active_store, owned = _open_store_if_needed(store, store_path)
    try:
        row, created = ops_store.create_opencode_restart_request(
            active_store,
            request_id=key,
            caller=caller,
            env=env,
            now=now,
        )
        return {**row, 'created': created}
    finally:
        if owned:
            active_store.close()


# @beacon[
#   id=oc-server@cancel_restart_request,
#   slice_labels=opc-basic,opc-opencode-sessions,opc-engine,
#   kind=ast,
#   comment=Requester-or-primary stop-gated OpenCode restart cancellation client (--cancel-request ID --reason TEXT) delegating to engine.operations.store.cancel_opencode_restart_request.,
# ]
def cancel_restart_request(
    *,
    request_id: str,
    reason: str,
    store: EngineStore | None = None,
    store_path: str | Path | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Cancel a waiting or ready stop-gated OpenCode restart request."""
    active_store, owned = _open_store_if_needed(store, store_path)
    try:
        return ops_store.cancel_opencode_restart_request(
            active_store,
            request_id=request_id,
            reason=reason,
            caller=caller,
            env=env,
            now=now,
        )
    finally:
        if owned:
            active_store.close()


# @beacon[
#   id=oc-server@recover_restart_run,
#   slice_labels=opc-basic,opc-opencode-sessions,opc-engine,
#   kind=ast,
#   comment=Primary-only explicit recovery client (--recover-run RUN_ID): reads kernel boot_id and systemctl show for oc-opencode-restart.service, refuses still-active runs, and marks ended started runs 'not known' via engine.operations.store.recover_opencode_restart_run.,
# ]
def recover_restart_run(
    *,
    run_id: str,
    store: EngineStore | None = None,
    store_path: str | Path | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    boot_id_path: Path | str = BOOT_ID_PATH,
    systemd_reader: Callable[[str], Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    """Mark an ended started OpenCode restart run 'not known' after reading kernel boot_id and systemd state."""
    current_boot_id = _read_kernel_boot_id(boot_id_path)
    reader = read_restart_unit_systemd_state if systemd_reader is None else systemd_reader
    props = dict(reader(RESTART_UNIT))
    inv = str(props.get('InvocationID', '') or '').strip()
    active_state = str(props.get('ActiveState', '') or '').strip()
    active_invocation_id = inv if (inv and active_state in _ACTIVE_SYSTEMD_STATES) else None
    native_result: dict[str, str] | None = None
    rid_clean = run_id.strip() if isinstance(run_id, str) else ''
    if inv and inv == rid_clean:
        facts = {
            k: str(props[k]).strip()
            for k in _SYSTEMD_NATIVE_RESULT_KEYS
            if k in props and str(props[k]).strip() != ''
        }
        if any(k in facts for k in ('ActiveState', 'Result', 'ExecMainStatus')):
            native_result = facts

    active_store, owned = _open_store_if_needed(store, store_path)
    try:
        return ops_store.recover_opencode_restart_run(
            active_store,
            run_id=run_id,
            current_boot_id=current_boot_id,
            active_invocation_id=active_invocation_id,
            native_result=native_result,
            caller=caller,
            env=env,
            now=now,
        )
    finally:
        if owned:
            active_store.close()


# @beacon[
#   id=oc-server@read_restart_request_status,
#   slice_labels=opc-basic,opc-opencode-sessions,opc-room-api,
#   kind=ast,
#   comment=Read-only stop-gated OpenCode restart status client (--request-status [ID]) querying exclusively through Room.over(store).opencode_restart_request(s) with zero direct SQL.,
# ]
def read_restart_request_status(
    *,
    request_id: str | None = None,
    store: EngineStore | None = None,
    store_path: str | Path | None = None,
) -> dict[str, Any]:
    """Read one or all stop-gated OpenCode restart requests exclusively through Room."""
    active_store, owned = _open_store_if_needed(store, store_path)
    try:
        room = Room.over(active_store)
        if request_id is not None and request_id != '':
            ans = room.opencode_restart_request(request_id)
            if not ans.get('ok'):
                raise StateRefused(str(ans.get('code') or 'store_read_error'), str(ans.get('message') or ''))
            return dict(ans['data'])
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            ans = room.opencode_restart_requests(cursor=cursor)
            if not ans.get('ok'):
                raise StateRefused(str(ans.get('code') or 'store_read_error'), str(ans.get('message') or ''))
            items.extend(ans['items'])
            if not ans.get('more'):
                break
            cursor = ans.get('cursor')
            if not cursor:
                break
        return {'items': items}
    finally:
        if owned:
            active_store.close()


def _list_waiting_restart_requests(room: Room) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        ans = room.opencode_restart_requests(admission_state='waiting', cursor=cursor)
        if not ans.get('ok'):
            raise StateRefused(str(ans.get('code') or 'store_read_error'), str(ans.get('message') or ''))
        items.extend(ans['items'])
        if not ans.get('more'):
            break
        cursor = ans.get('cursor')
        if not cursor:
            break
    return items


# @beacon[
#   id=oc-server@drain_ready_opencode_restarts,
#   slice_labels=opc-basic,opc-opencode-sessions,opc-engine,
#   kind=ast,
#   comment=Serial restart executor settles interrupted runs and cancels waiting requesters only on the recorded act-stop cause, purge or witnessed disappearance. Claim the ready cohort in one short transaction, restart through the separate OpenCode unit outside SQLite, and record one honest terminal outcome and notice.,
# ]
def drain_ready_opencode_restarts(
    *,
    invocation_id: str | None = None,
    store: EngineStore | None = None,
    store_path: str | Path | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    boot_id_path: Path | str = BOOT_ID_PATH,
    proc_root: Path | None = None,
    restart_runner: Callable[[], Any] | None = None,
    notifier: Callable[[str, str], Any] | None = None,
) -> dict[str, Any]:
    """Execute one serial oc-opencode-restart.service drain pass with all restart I/O outside SQLite."""
    eff_env = os.environ if env is None else env
    raw_inv = invocation_id if invocation_id is not None else eff_env.get('INVOCATION_ID', '')
    inv_id = str(raw_inv or '').strip()
    if not inv_id:
        raise StateRefused('invalid_argument', 'INVOCATION_ID (or --invocation-id) is required for --drain-ready')
    boot_id = _read_kernel_boot_id(boot_id_path)

    active_store, owned = _open_store_if_needed(store, store_path)
    try:
        # 1. Mark any preceding still-'started' run 'not known' without re-executing it.
        interrupted = ops_store.mark_interrupted_opencode_restart_runs(
            active_store,
            current_run_id=inv_id,
            current_boot_id=boot_id,
            now=now,
        )

        # 2. Preflight waiting requesters via Room + I-9 read_process; never guess on 'not known'.
        room = Room.over(active_store)
        waiting = _list_waiting_restart_requests(room)
        preflight_gone: dict[str, int] = {}
        seen_requesters: set[str] = set()
        for req in waiting:
            sid = str(req.get('requested_by') or '').strip()
            if not sid or sid in seen_requesters:
                continue
            seen_requesters.add(sid)
            sans = room.session(sid, live=False)
            if not sans.get('ok'):
                continue
            sdata = sans['data']
            if sdata.get('engine') not in ('claude', 'antigravity'):
                continue
            if sdata.get('ended_by_act') or sdata.get('purge_state') == 'purged':
                continue
            gen = sdata.get('generation')
            if isinstance(gen, bool) or not isinstance(gen, int) or gen < 1:
                continue
            rp_kwargs: dict[str, Any] = {'boot_id_path': Path(boot_id_path)}
            if proc_root is not None:
                rp_kwargs['proc'] = Path(proc_root)
            pstate = read_process(sdata.get('pid'), sdata.get('pid_start'), sdata.get('boot_id'), **rp_kwargs)
            if pstate == 'gone':
                preflight_gone[sid] = gen

        cancelled = ops_store.cancel_unrunnable_waiting_restart_requests(
            active_store,
            cancelled_by=RESTART_ACTOR_ID,
            preflight_gone=preflight_gone,
            now=now,
        )

        # 3. Atomically claim the complete visible ready cohort in one short tx.
        claimed = ops_store.claim_ready_opencode_restart_cohort(
            active_store,
            run_id=inv_id,
            boot_id=boot_id,
            now=now,
        )
        if claimed is None:
            return {
                'status': 'noop',
                'run_id': inv_id,
                'boot_id': boot_id,
                'interrupted_runs': [r['id'] for r in interrupted],
                'cancelled_requests': [r['id'] for r in cancelled],
                'request_ids': [],
                'run': None,
            }

        request_ids = list(claimed['request_ids'])

        # 4. Strictly OUTSIDE any SQLite transaction, execute warm restart once.
        restart_started = False
        service_outcome: str | None = None

        def _mark_started() -> None:
            nonlocal restart_started
            restart_started = True

        def _record_outcome(value: str) -> None:
            nonlocal service_outcome
            service_outcome = value

        def _default_warm_runner() -> int:
            warm_args = argparse.Namespace(
                check=False,
                activate=False,
                warm=True,
                json=False,
                receipt_file=None,
                port=None,
                compact_store=False,
            )
            return _run_service_operation(
                warm_args,
                on_restart_start=_mark_started,
                on_outcome=_record_outcome,
            )

        runner = _default_warm_runner if restart_runner is None else restart_runner
        outcome_state: str
        answer: dict[str, Any]
        popup_outcome: str | None = None
        try:
            res = runner()
        except BlockingIOError:
            outcome_state = 'not known' if restart_started else 'refused'
            popup_outcome = 'not known' if restart_started else 'not_run'
            answer = {
                'request_ids': request_ids,
                'exit_code': 1,
                'error': 'another restart is running (lock held)',
            }
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            outcome_state = 'not known'
            popup_outcome = 'timed_out'
            answer = {'request_ids': request_ids, 'exit_code': 1, 'error': str(exc)}
        except RestartOutcomeUncertainError as exc:
            outcome_state = 'not known'
            popup_outcome = 'not known'
            answer = {'request_ids': request_ids, 'exit_code': 1, 'error': str(exc)}
        except (OSError, urllib.error.URLError, subprocess.SubprocessError, OpenCodeError) as exc:
            outcome_state = 'not known'
            popup_outcome = 'not known'
            answer = {'request_ids': request_ids, 'exit_code': 1, 'error': str(exc)}
        except (ValueError, RuntimeError) as exc:
            outcome_state = 'not known' if restart_started else 'refused'
            popup_outcome = 'not known' if restart_started else 'failed'
            answer = {'request_ids': request_ids, 'exit_code': 1, 'error': str(exc)}
        else:
            if isinstance(res, Mapping):
                explicit_state = res.get('state')
                exit_code = int(res.get('exit_code', 0 if explicit_state == 'completed' else 1))
                if explicit_state in ('completed', 'refused', 'not known'):
                    outcome_state = str(explicit_state)
                elif exit_code == 0:
                    outcome_state = 'completed'
                else:
                    outcome_state = 'refused'
                answer = {'request_ids': request_ids, 'exit_code': exit_code}
                if res.get('receipt') is not None:
                    answer['receipt'] = res['receipt']
                if res.get('error') is not None:
                    answer['error'] = str(res['error'])
                receipt_outcome = (
                    res.get('outcome')
                    or (res['receipt'].get('outcome') if isinstance(res.get('receipt'), Mapping) else None)
                )
                if outcome_state == 'completed':
                    popup_outcome = 'degraded' if receipt_outcome == 'degraded' else 'ok'
                elif receipt_outcome in ('not_run', 'timed_out'):
                    popup_outcome = str(receipt_outcome)
                elif outcome_state == 'not known':
                    popup_outcome = 'not known'
                else:
                    popup_outcome = 'failed'
            else:
                exit_code = 0 if res is None else int(res)
                if exit_code == 0:
                    outcome_state = 'completed'
                    popup_outcome = 'degraded' if service_outcome == 'degraded' else 'ok'
                    answer = {'request_ids': request_ids, 'exit_code': 0}
                else:
                    outcome_state = 'refused'
                    popup_outcome = 'failed'
                    answer = {
                        'request_ids': request_ids,
                        'exit_code': exit_code,
                        'error': f'warm restart exited with code {exit_code}',
                    }

        finished = ops_store.finish_opencode_restart_run(
            active_store,
            run_id=inv_id,
            state=outcome_state,
            answer=answer,
            now=now,
        )
        _notify_opencode_restart(
            popup_outcome or outcome_state,
            detail=str(answer.get('error') or ''),
            run_id=inv_id,
            request_ids=request_ids,
            notifier=notifier,
            env=eff_env,
        )
        return {
            'status': outcome_state,
            'run_id': inv_id,
            'boot_id': boot_id,
            'interrupted_runs': [r['id'] for r in interrupted],
            'cancelled_requests': [r['id'] for r in cancelled],
            'request_ids': request_ids,
            'answer': answer,
            'run': finished,
        }
    finally:
        if owned:
            active_store.close()


# @beacon[
#   id=oc-server@install_restart_unit,
#   slice_labels=opc-basic,opc-opencode-sessions,
#   kind=ast,
#   comment=Renders and installs scripts/systemd/oc-opencode-restart.{service,timer} with @REPO@/@OC_SH@ substitution into --unit-dir (atomic local write) or /etc/systemd/system (sudo -n tee/chmod); never invokes systemctl.,
# ]
def install_restart_unit(
    *,
    unit_dir: Path | str | None = None,
    dry_run: bool = False,
    user: str | None = None,
    home: str | None = None,
    path_env: str | None = None,
    runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Render and install oc-opencode-restart.{service,timer}; never invokes systemctl."""
    texts = {
        name: render_restart_unit_text(name, user=user, home=home, path_env=path_env)
        for name in RESTART_UNITS
    }
    dest_dir = SYSTEMD_UNIT_DIR if unit_dir is None else Path(unit_dir)
    written_paths = [str(dest_dir / name) for name in RESTART_UNITS]
    if dry_run:
        return {
            'unit_dir': str(dest_dir),
            'units': written_paths,
            'dry_run': True,
            'rendered': texts,
        }
    if unit_dir is not None:
        dest_dir.mkdir(parents=True, exist_ok=True)
        for name in RESTART_UNITS:
            target = dest_dir / name
            data = texts[name].encode('utf-8')
            tmp = target.with_name(f'.{target.name}.{secrets.token_hex(8)}.tmp')
            try:
                tmp.write_bytes(data)
                os.chmod(tmp, 0o644)
                os.replace(tmp, target)
            finally:
                tmp.unlink(missing_ok=True)
        return {'unit_dir': str(dest_dir), 'units': written_paths, 'dry_run': False}

    run_fn = subprocess.run if runner is None else runner
    for name in RESTART_UNITS:
        target = dest_dir / name
        for cmd, stdin_data in (
            (['sudo', '-n', 'tee', str(target)], texts[name]),
            (['sudo', '-n', 'chmod', '0644', str(target)], None),
        ):
            done = run_fn(cmd, input=stdin_data, capture_output=True, text=True)
            if done.returncode != 0:
                err = ' '.join((done.stderr or done.stdout or '').split())[:300]
                raise RuntimeError(f"install failed ({' '.join(cmd)}, exit {done.returncode}): {err}")
    return {'unit_dir': str(dest_dir), 'units': written_paths, 'dry_run': False}


MCP_SETTLE_S = 60.0
"""How long the restart keeps asking GET /api/mcp while Workflowy's server has no settled state."""


def read_mcp_states(settle_s: float = MCP_SETTLE_S, *, get=None, sleep=time.sleep,
                    clock=time.monotonic) -> dict[str, str | None]:
    """Each MCP server's status from GET /api/mcp, once Workflowy's has settled or `settle_s` has passed.

    A location boots lazily, and OpenCode 2.6 lists its MCP servers only once they register, after the server already
    answers: an answer without a `workflowy` entry, or with it `pending`, is asked again. Any other state (connected,
    failed, disabled, needs_auth, ...) is returned as read."""
    get = oc_get if get is None else get
    end = clock() + settle_s
    while True:
        states = {s.get('name'): (s.get('status') or {}).get('status') for s in (get('/api/mcp', timeout=60) or [])}
        if states.get('workflowy') not in (None, 'pending') or clock() >= end:
            return states
        sleep(1.0)


def _directory_vanished(directory: str) -> bool:
    """True strictly when the host path is absent (ENOENT/ENOTDIR); live paths and EACCES stay False."""
    try:
        os.stat(directory)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


# @beacon[
#   id=oc-server@reload_active_locations,
#   slice_labels=opc-basic,opc-runtime-code,opc-opencode-sessions,
#   kind=ast,
#   comment=Sole --activate config-reload owner: reads cached Locations via oc_loaded_locations, evicts strictly host-absent directories (os.stat ENOENT/ENOTDIR only; never live or EACCES) via oc_evict_location, and invokes POST /api/location/reload once with zero retries or 503 swallows.,
# ]
def reload_active_locations() -> list[str]:
    """Evict cached OpenCode Locations whose directories no longer exist on disk, then reload once."""
    loaded = oc_loaded_locations(get=oc_get)
    evicted: list[str] = []
    seen: set[str] = set()
    for directory in loaded:
        if directory in seen:
            continue
        seen.add(directory)
        if _directory_vanished(directory):
            oc_evict_location(directory, call=oc_call)
            evicted.append(directory)
    oc_call('POST', '/api/location/reload')
    return evicted


def _run_service_operation(
    args: argparse.Namespace,
    *,
    on_restart_start: Callable[[], None] | None = None,
    on_outcome: Callable[[str], None] | None = None,
) -> int:
    """Execute the existing service path; distinguish installation, native loading and MCP connection state."""
    check_only, activate, warm = args.check, args.activate, args.warm
    want_json, receipt_file = args.json, args.receipt_file
    lock = open(f'/tmp/opencode-restart-{os.getuid()}.lock', 'a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if not BINARY.is_file():
        raise RuntimeError(f'OpenCode binary missing: {BINARY}')
    cfg = {} if activate else repo_config()
    bound_source = published_source.identity_from_file(__file__)
    expected_commit = bound_source['commit'] if bound_source else None
    expected_mode = bound_source.get('mode', published_source.MODE_PUBLISHED) if bound_source else None
    gate = None if check_only or activate else workflowy_gate(cfg)

    def _run_probe() -> str | None:
        kwargs: dict[str, Any] = {}
        if args.port is not None:
            kwargs['port'] = args.port
        if check_only:
            kwargs['checkout_local'] = True
        return probe_candidate_config(**kwargs)

    problem = _run_probe()
    moved: list[Path] = []
    if problem:
        moved = move_aside_foreign_plugins(problem)
        if moved:
            folder = moved[0].parent
            try:
                shown = '~/' + folder.relative_to(HOME).as_posix() + '/'
            except ValueError:
                shown = str(folder) + '/'
            print(f'⚠️  Moved aside foreign plugin(s) that failed to load (not in this repo): '
                  f'{", ".join(p.name for p in moved)} → {shown} The restart continues.', flush=True)
            problem = _run_probe()
    if problem:
        note = (' Foreign plugins that failed to load were moved aside first; this remaining failure still refuses.'
                if moved else '')
        raise RuntimeError('OpenCode would REJECT the candidate config, so nothing was '
                           f'installed and the running service is untouched.{note} Fix it in the repo and rerun.\n  {problem}')
    print(f'Config check: the candidate config loads cleanly with all {len(repo_agents())} repo agents '
          '(throwaway server, own homes, directory plugin RPC verified).', flush=True)
    if check_only:
        if want_json or receipt_file:
            _receipt_mod().emit_receipt('dry_run', receipt_file=receipt_file)
        return 0

    if activate:
        config_changed = install_files()
        if config_changed:
            try:
                evicted = reload_active_locations()
            except (OSError, RuntimeError, ValueError) as e:
                raise RuntimeError(f'Files were installed, but config reload completion was not confirmed: {e}. '
                                   'OpenCode and the proxy were not restarted.') from e
            if evicted:
                print(
                    f"Evicted {len(evicted)} vanished cached OpenCode Location(s) before reload: {', '.join(evicted)}.",
                    flush=True,
                )
            print('Reloaded OpenCode once: opencode.json changed (POST /api/location/reload).', flush=True)
        else:
            print('No reload: opencode.json is unchanged.', flush=True)
        rpc_status = verify_active_plugin_source(
            expected_commit=expected_commit,
            expected_mode=expected_mode,
            expected_plugin_dir=(REPO / 'plugins').resolve(),
        )
        active_commit = (rpc_status.get('companion_source') or {}).get('commit')
        print(
            f"Active companion plugin RPC: commit={active_commit[:8] if active_commit else 'unbound'} "
            f"plugins={len(rpc_status.get('plugins') or [])} dir={rpc_status.get('plugin_dir')}.",
            flush=True,
        )
        print('Installation does not attest effective native instruction loading. '
              'Read actual Location, loaded agent and admitted instruction state separately.', flush=True)
        print('No OpenCode restart; proxy untouched. Still requires a real OpenCode restart: binary upgrades and service '
              'environment changes. Proxy code needs only a '
              'proxy reload.', flush=True)
        if want_json or receipt_file:
            _receipt_mod().emit_receipt('ok', receipt_file=receipt_file)
        return 0

    try:
        old_pid: int | None = service_pid()
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ConnectionRefusedError):
            old_pid = None
        else:
            raise
    except ConnectionRefusedError:
        old_pid = None

    install_files()
    if on_restart_start is not None:
        on_restart_start()
    pid, handed = replace_service(old_pid, warm=warm, cfg=cfg, compact_store=args.compact_store)
    info = oc_info()
    print(f'OpenCode service: UP (pid {pid}, version {info.get("version")}).', flush=True)
    rpc_status = verify_active_plugin_source(
        expected_commit=expected_commit,
        expected_mode=expected_mode,
        expected_plugin_dir=(REPO / 'plugins').resolve(),
    )
    active_commit = (rpc_status.get('companion_source') or {}).get('commit')
    print(
        f"Active companion plugin RPC: commit={active_commit[:8] if active_commit else 'unbound'} "
        f"plugins={len(rpc_status.get('plugins') or [])} dir={rpc_status.get('plugin_dir')}.",
        flush=True,
    )
    print('Checking MCP servers ...', flush=True)
    states = read_mcp_states()
    for name, st in states.items():
        print(f'  MCP {name}: {st}', flush=True)
    if handed is not None:
        report_handoff(handed)
    if states.get('workflowy') != 'connected':
        if gate and not gate[3]:
            print(f'\nREADY WITHOUT WORKFLOWY MCP: OpenCode is up (pid {pid}) and its agents can be reached, but '
                  f'Workflowy MCP is {states.get("workflowy") or "absent"} because {gate[2]} was not reachable. Start '
                  "the daemon on Windows, inspect the affected Location's MCP state, and reconnect if it remains disconnected.",
                  flush=True)
            if want_json or receipt_file:
                _receipt_mod().emit_receipt('degraded', receipt_file=receipt_file)
            if on_outcome is not None:
                on_outcome('degraded')
            return 0
        raise RuntimeError('OpenCode is up, but Workflowy MCP is NOT connected. Inspect /api/mcp; do not infer '
                           'daemon readiness from HTTP 200.')
    if gate:
        try:
            with socket.create_connection(gate[:2], timeout=3):
                pass
            print(f'Windows destination TCP: reachable ({gate[2]}).', flush=True)
        except OSError as e:
            print(f'⚠️  Windows destination TCP: not reachable from here ({gate[2]}: {e}), though OpenCode reports '
                  'Workflowy MCP connected.', flush=True)
    print('MCP connected is separate from browser-tab registration; verify tabs with system.broker.status when needed.', flush=True)
    print('\nREADY. Attach from PowerShell (plain `opencode` attaches to the service):')
    print('wsl bash -lc "opencode"')
    if want_json or receipt_file:
        _receipt_mod().emit_receipt('ok', receipt_file=receipt_file)
    if on_outcome is not None:
        on_outcome('ok')
    return 0


# @beacon[
#   id=auto-beacon@main-o7pk,
#   slice_labels=opc-basic,opc-runtime-code,opc-opencode-sessions,
#   kind=ast,
#   comment=Owns candidate probe, install, activate, warm and guarded replacement, unit-only readiness (--unit-start), non-replacing boot start (--start), and stop-gated restart request modes without active-list refusals, strand sweeps or recovery starts.,
# ]
def main(
    argv: list[str] | None = None,
    *,
    notifier: Callable[[str, str], Any] | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog='restart_oc_server.sh', description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    for flag in ('--check', '--activate', '--warm', '--unit-start', '--start'):
        mode.add_argument(flag, action='store_true', help='see above')
    mode.add_argument('--after-stop', action='store_true',
                      help='queue a stop-gated restart request (primary-only; requires --key)')
    mode.add_argument('--cancel-request', default=None, metavar='ID',
                      help='cancel a waiting or ready restart request (requires --reason)')
    mode.add_argument('--recover-run', default=None, metavar='RUN_ID',
                      help='mark an ended started restart run not known (primary-only)')
    mode.add_argument('--request-status', nargs='?', const='', default=None, metavar='ID',
                      help='read one or all stop-gated restart requests via Room')
    mode.add_argument('--drain-ready', action='store_true',
                      help='serial unit entry: drain ready cohort and run warm restart outside SQLite')
    mode.add_argument('--install-restart-unit', action='store_true',
                      help='render and install oc-opencode-restart.{service,timer}')
    parser.add_argument('--key', default=None, help='stable request key for --after-stop')
    parser.add_argument('--reason', default=None, help='cancellation reason for --cancel-request')
    parser.add_argument('--invocation-id', default=None,
                        help='explicit systemd INVOCATION_ID override for --drain-ready')
    parser.add_argument('--store-path', default=None,
                        help='optional engine.sqlite3 path for stop-gated restart operations')
    parser.add_argument('--unit-dir', default=None,
                        help='optional target directory for --install-restart-unit (default /etc/systemd/system)')
    parser.add_argument('--json', action='store_true',
                        help='emit one compact JSON object on stdout')
    parser.add_argument('--receipt-file', default=None,
                        help='write the Contract C v2 JSON receipt atomically to this path')
    parser.add_argument('--port', type=int, default=None,
                        help='override the throwaway candidate-probe port (default 4098)')
    parser.add_argument('--compact-store', action='store_true',
                        help='at a planned restart, run the one offline VACUUM after the first Keep trim')
    args = parser.parse_args(argv)  # --help exits 0; an unknown or conflicting flag exits 2, before anything runs

    if args.after_stop and not args.key:
        parser.error('--after-stop requires --key KEY')
    if args.key is not None and not args.after_stop:
        parser.error('--key is only valid with --after-stop')
    if args.cancel_request is not None and not args.reason:
        parser.error('--cancel-request requires --reason TEXT')
    if args.reason is not None and args.cancel_request is None:
        parser.error('--reason is only valid with --cancel-request')
    if args.invocation_id is not None and not args.drain_ready:
        parser.error('--invocation-id is only valid with --drain-ready')
    if args.unit_dir is not None and not args.install_restart_unit:
        parser.error('--unit-dir is only valid with --install-restart-unit')

    if args.unit_start:
        return unit_start()
    if args.start:
        return _start_if_absent()

    if args.after_stop:
        res = request_restart_after_stop(key=args.key, store_path=args.store_path)
        if args.json:
            print(json.dumps(res, sort_keys=True), flush=True)
        else:
            print(
                f"id={res['id']} admission_state={res['admission_state']} created={res['created']} "
                f"requested_by={res['requested_by']} requested_at={res['requested_at']}",
                flush=True,
            )
        return 0

    if args.cancel_request is not None:
        res = cancel_restart_request(request_id=args.cancel_request, reason=args.reason, store_path=args.store_path)
        if args.json:
            print(json.dumps(res, sort_keys=True), flush=True)
        else:
            print(
                f"id={res['id']} admission_state={res['admission_state']} changed={res['changed']} "
                f"cancel_reason={res['cancel_reason']}",
                flush=True,
            )
        return 0

    if args.recover_run is not None:
        res = recover_restart_run(run_id=args.recover_run, store_path=args.store_path)
        if args.json:
            print(json.dumps(res, sort_keys=True), flush=True)
        else:
            print(
                f"run_id={res['id']} state={res['state']} boot_id={res['boot_id']} "
                f"finished_at={res['finished_at']}",
                flush=True,
            )
        return 0

    if args.request_status is not None:
        res = read_restart_request_status(request_id=args.request_status or None, store_path=args.store_path)
        if args.json:
            print(json.dumps(res, sort_keys=True), flush=True)
        elif 'items' in res:
            if not res['items']:
                print('No OpenCode restart requests.', flush=True)
            else:
                for item in res['items']:
                    print(
                        f"id={item['id']} admission_state={item['admission_state']} "
                        f"effective_state={item['effective_state']} requested_by={item['requested_by']} "
                        f"run_id={item['run_id']}",
                        flush=True,
                    )
        else:
            print(
                f"id={res['id']} admission_state={res['admission_state']} "
                f"effective_state={res['effective_state']} requested_by={res['requested_by']} "
                f"run_id={res['run_id']}",
                flush=True,
            )
        return 0

    if args.drain_ready:
        res = drain_ready_opencode_restarts(
            invocation_id=args.invocation_id,
            store_path=args.store_path,
            notifier=notifier,
        )
        if args.json:
            print(json.dumps(res, sort_keys=True), flush=True)
        else:
            print(
                f"status={res['status']} run_id={res['run_id']} request_ids={res['request_ids']}",
                flush=True,
            )
        return 0 if res['status'] in ('noop', 'completed') else 1

    if args.install_restart_unit:
        res = install_restart_unit(unit_dir=args.unit_dir)
        if args.json:
            print(json.dumps(res, sort_keys=True), flush=True)
        else:
            print(f"Installed OpenCode restart units in {res['unit_dir']}: {', '.join(res['units'])}", flush=True)
        return 0

    direct_outcome: str | None = None

    def _record_direct_outcome(value: str) -> None:
        nonlocal direct_outcome
        direct_outcome = value

    rc = _run_service_operation(args, on_outcome=_record_direct_outcome)
    if not args.check and not args.activate and direct_outcome is not None:
        _notify_opencode_restart(direct_outcome, notifier=notifier)
    return rc


def cli_main(
    argv: list[str] | None = None,
    *,
    notifier: Callable[[str, str], Any] | None = None,
) -> int:
    raw = sys.argv[1:] if argv is None else list(argv)
    want_json = '--json' in raw
    receipt_file = _extract_receipt_file(raw)
    direct_restart = _is_direct_restart_argv(raw)
    try:
        return main(argv, notifier=notifier)
    except BlockingIOError:
        msg = 'another restart is running (lock held)'
        print(f'RESTART FAILED / NOT READY: {msg}', file=sys.stderr, flush=True)
        if want_json or receipt_file:
            rec = _receipt_mod()
            rec.emit_receipt('not_run', receipt_file=receipt_file, error=rec.make_error('operation_failed', msg))
        if direct_restart:
            _notify_opencode_restart('not_run', detail=msg, notifier=notifier)
        return 1
    except (TimeoutError, subprocess.TimeoutExpired) as e:
        print(f'RESTART FAILED / NOT READY: {e}', file=sys.stderr, flush=True)
        if want_json or receipt_file:
            rec = _receipt_mod()
            rec.emit_receipt('failed', receipt_file=receipt_file, error=rec.make_error(e))
        if direct_restart:
            _notify_opencode_restart('timed_out', detail=str(e), notifier=notifier)
        return 1
    except (StateRefused, IdentityRefused) as e:
        print(f'{e.code}: {e.message}', file=sys.stderr, flush=True)
        if receipt_file:
            rec = _receipt_mod()
            rec.emit_receipt('failed', receipt_file=receipt_file, error=rec.make_error(e))
        if direct_restart:
            _notify_opencode_restart('failed', detail=f'{e.code}: {e.message}', notifier=notifier)
        return 1
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, OpenCodeError) as e:
        print(f'RESTART FAILED / NOT READY: {e}', file=sys.stderr, flush=True)
        if want_json or receipt_file:
            rec = _receipt_mod()
            rec.emit_receipt('failed', receipt_file=receipt_file, error=rec.make_error(e))
        if direct_restart:
            _notify_opencode_restart('failed', detail=str(e), notifier=notifier)
        return 1


if __name__ == '__main__':
    sys.exit(cli_main())
