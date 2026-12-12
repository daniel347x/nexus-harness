#!/usr/bin/env python3
"""Activate this repo's files without a restart, or restart OpenCode and report when it is ready.

Run through restart_oc_server.sh from PowerShell or WSL. The service is OpenCode's own (`opencode service`,
127.0.0.1:4096, password in ~/.config/opencode/service.json); this script installs the repo's files into
~/.config/opencode and has the service restart itself:

  config/opencode.json → opencode.json (the previous copy kept as opencode.json.bak-prev-sync)
  prompt_composer     → ~/AGENTS.md, NOT into ~/.config/opencode (any copy left there is removed). The worker
                         instructions. OpenCode reads it as a PROJECT instruction file for every session located
                         in the home folder (every conductor, seat, helper and worker), and never for a session
                         outside home, such as the Manager's in manager-sessions on /mnt/e (Manager-Session-149,
                          [ap:1UAPGC]). The Manager's own prompt is agents/prompts/manager.md.
                        → ~/.local/share/opencode-companion/quick-worker/AGENTS.md for quick-worker sessions.
  plugins/*.ts         → plugins/ (discovered by OpenCode itself; copy-only, never deletes an installed file)
  config/agents.toml   → agents/ (rendered in memory by agent_catalog from agents/prompts/). Claude Code and
                          Antigravity agents are never installed; stale copies are removed by name (D6,
                          [ap:0OP1FK]). Obsolete companion-managed files are removed by their inline header;
                          foreign agent files are preserved.

A Workflowy MCP daemon the config dials but cannot reach is a loud warning, not a refusal: the restart goes ahead (the
agents stay reachable) and ends "READY WITHOUT WORKFLOWY MCP" (Dan, Manager-Session-185).

Nothing is installed, and the running service is not touched, unless:
  · OpenCode accepts the candidate config: a throwaway server on PROBE_PORT, with its own config, data and state
    homes and its own password, loads it with no configuration diagnostic and no failed plugin of ours, and lists
    every repo agent. A probe whose only failures are plugins that are not in this repo's plugins/*.ts moves those
    installed files aside and checks again; a plugin of ours, a configuration diagnostic, or a missing repo agent
    still refuses, and in that case nothing is moved. (OpenCode does not reject a bad config: it logs a diagnostic
    and DROPS the bad value, or the whole file if the JSON is malformed or fails final validation; an agent file it
    cannot use is left out without a word; an unknown top-level key is ignored silently, which no check here can see.) And
  · no session is running on the live service (the default guarded restart path only).
Then (replace_service): the payload proxy is restarted when a provider routes through it; where the service offers a
PTY handoff (OpenCode 2.3+, an experimental route), the old server is asked for one, stopped with SIGTERM alone, the
service settings (port, hostname, UV_PROJECT_ENVIRONMENT) are checked and `opencode service start` hands the process
daemon, with every shell idle sessions still run, to the new server; otherwise today's path: the settings, then
`opencode service restart`, which ends those shells (the strand sweep wakes their owners). One line says which path
ran. Every service and proxy command runs on an environment built from named sources (service_env.py: the systemd
user manager's names, the inventory's names for `opencode`, a built PATH), so no name of the calling session reaches the
new server or its shells; one names-only line records the build. The script then waits for a new server process and a
connected Workflowy MCP.

  --check      the config check alone: installs nothing, restarts nothing. A foreign plugin that fails to load
               is moved aside, as on the restart, so the check is not blocked by one.
  --warm       probe/install, SIGTERM the service and wait for exit without escalation, then start it. Running
               turns resume at boot; only a running OpenCode Manager refuses. The proxy is left alone. Where the
               service offers a PTY handoff (OpenCode 2.3+, an experimental route), the shells it runs survive: the
               old server hands its process daemon to the new one. Otherwise today's path: in-flight shells are
               cancelled and the strand sweep wakes their idle owners. One line says which path ran.
  --check-managers  read-only Manager-turn check used before upgrading the binary.
  --activate   probe, then install the same files; reload only if opencode.json changed. No session check,
                service changes or proxy restart. Plugins and agents hot-load; existing sessions retain instructions
                they already read. Binary, service environment and the process-wide MCP fetch wrapper need a restart.
  --compact-store  on a planned warm or guarded restart, VACUUM opencode.db while the service is down:
                   once after History's first Keep trim, then only for the census's file_divergent item.
  (no flag)    the guarded restart described above.
  --help       this text. At most one mode; an unknown or second mode is refused (exit 2) before anything runs.
"""
from __future__ import annotations

import argparse
import base64
import fcntl
import json
import math
import os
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
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

HOME = Path.home()
REPO = Path(__file__).resolve().parents[1]
BINARY = HOME / '.opencode/bin/opencode'
CONFIG_HOME = HOME / '.config/opencode'
HOSTNAME, PORT = '127.0.0.1', int(os.environ.get('OPENCODE_SERVICE_PORT', '4096'))  # scratch service override
SERVICE_ENV = {'UV_PROJECT_ENVIRONMENT': '.venv-wsl'}   # keeps WSL uv out of Windows-built .venv dirs ([ap:RQZ6AT])
PROBE_PORT = int(os.environ.get('OPENCODE_PROBE_PORT', '4098'))  # override for isolated scratch checks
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
import prompt_composer  # noqa: E402
import published_source  # noqa: E402
from oc_client import oc_call, oc_get, oc_info, oc_status  # noqa: E402  — service auth and OPENCODE_BASE override
import service_env as service_env_module  # noqa: E402  — the one builder of a service's environment (P5 §3.4)
from memory_cap_host import host_argv  # noqa: E402

COMPANION_LEGACY_PLUGIN_FILES = frozenset({
    'anthropic-cache-role.ts',
    'billing-identity.ts',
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
    'opencode-companion.billing-identity',
    'opencode-companion.command-memory-cap',
    'opencode-companion.context-status',
    'opencode-companion.delete-guard',
    'opencode-companion.mcp-fetch-timeout',
    'opencode-companion.openai-usage-tap',
    'opencode-companion.readable-prose',
    'opencode-companion.relay-leg-guard',
    'opencode-companion.retired-conductor-guard',
    'opencode-companion.runon-safeguard',
    'opencode-companion.tool-output-guard',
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


def fetch_plugin_source_rpc(*, base: str | None = None, password: str | None = None, timeout: float = 5.0) -> dict:
    """Query POST /api/rpc/opencode-companion.source/status on a throwaway probe or live OpenCode server."""
    if base is not None and password is not None:
        result = http_post(base, '/api/rpc/opencode-companion.source/status', password, {'input': {}}, timeout=timeout)
    else:
        raw = oc_call('POST', '/api/rpc/opencode-companion.source/status', {'input': {}}, timeout=int(max(1, round(timeout))))
        result = raw['output'] if isinstance(raw, dict) and 'output' in raw else raw
    if not isinstance(result, dict):
        raise RuntimeError(f'opencode-companion.source/status returned non-object payload: {result!r}')
    return result


def verify_active_plugin_source(
    *,
    expected_commit: str | None = None,
    expected_plugin_dir: Path | None = None,
    base: str | None = None,
    password: str | None = None,
    wait_seconds: float = 15.0,
    poll_interval: float = 0.5,
    require_unbound: bool = False,
) -> dict:
    """Verify the active OpenCode plugin bundle reports all 11 plugins, expected plugin_dir, and expected commit."""
    deadline = time.monotonic() + max(0.0, wait_seconds)
    last_error = 'opencode-companion.source/status RPC did not answer'
    while True:
        try:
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
            if expected_commit is not None:
                actual_commit = actual_source.get('commit') if isinstance(actual_source, dict) else None
                if actual_commit != expected_commit:
                    problems.append(
                        f"companion_source.commit mismatch: expected {expected_commit}, got {actual_commit or 'none'}"
                    )
            elif require_unbound and actual_source is not None:
                problems.append(f"expected unbound companion_source=None for --check, got {actual_source!r}")
            if not problems:
                return status
            last_error = '; '.join(problems)
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
        if time.monotonic() >= deadline:
            raise RuntimeError(f'Active OpenCode plugin source verification failed: {last_error}')
        time.sleep(poll_interval)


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
#   comment=Strictly validates all prompt profiles before probing atomically staged catalog agents on the throwaway server; preserves D6 cleanup and foreign files, verifies agents and plugin source identity, and proves disabled snapshots stay absent. Slot faults or profile diagnostics refuse before spawn; no live service or tracked file changes.,
# ]
def probe_candidate_config() -> str | None:
    """Validate prompt profiles, then check candidate loading and disabled snapshot capture on a private server."""
    if diagnostics := prompt_composer.check_all_profiles():
        return "prompt profile validation failed:\n  " + "\n  ".join(diagnostics)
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
        (cfg / 'opencode.json').write_bytes(rendered_opencode_config(REPO / 'plugins'))
        agents_dir = cfg / 'agents'
        agents_dir.mkdir(parents=True, exist_ok=True)
        rendered = rendered_agent_bytes()
        for name, content in rendered.items():
            write_if_changed(content, agents_dir / name)
        _cleanup_agent_files(agents_dir, rendered)
        if subprocess.run(['ss', '-H', '-ltn', f'sport = :{PROBE_PORT}'], capture_output=True, text=True, timeout=5).stdout.strip():
            return f'the config-check port {PROBE_PORT} is busy; free it and rerun'
        used, limit = inotify_instances()
        if limit and limit - used < 8:
            # A server that cannot get file watchers answers /api/info but hangs listing its agents (2026-10-20).
            return (f'only {limit - used} of {limit} inotify instances are free ({used} in use, mostly idle `claude -p` '
                    'processes); a new OpenCode server hangs without them. Raise the limit '
                    '(`sudo sysctl fs.inotify.max_user_instances=1024`, persist it in /etc/sysctl.d) or close idle '
                    'Claude processes, then rerun')
        password = secrets.token_urlsafe(24)
        snapshots_off = json.loads((cfg / 'opencode.json').read_text()).get('snapshots') is False
        if snapshots_off:
            initialized = subprocess.run(['git', 'init', '--quiet', str(root)], capture_output=True, text=True, timeout=30)
            if initialized.returncode:
                return f'the private snapshot proof repository could not be initialized: {initialized.stderr.strip()}'
        env = service_env_module.service_environment("opencode", extra={
            'XDG_CONFIG_HOME': str(root / 'config'), 'XDG_DATA_HOME': str(root / 'data'),
            'XDG_STATE_HOME': str(root / 'state'), 'OPENCODE_PASSWORD': password}).env
        with (root / 'probe.log').open('wb') as out:
            proc = subprocess.Popen([str(BINARY), 'serve', '--hostname', '127.0.0.1', '--port', str(PROBE_PORT),
                                     '--print-logs', '--log-level', 'warn'],
                                    cwd=str(root), env=env, stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=subprocess.STDOUT, start_new_session=True)
        base = f'http://127.0.0.1:{PROBE_PORT}'
        try:
            deadline = time.monotonic() + 40
            while True:
                if proc.poll() is not None:
                    log = (root / 'probe.log').read_text(errors='replace')[-1500:]
                    return f'the config-check server exited {proc.returncode}: {log}'
                try:
                    if http_get(base, '/api/info', password, timeout=2).get('version'):
                        break
                except (OSError, ValueError, RuntimeError):
                    pass
                if time.monotonic() >= deadline:
                    return 'the config-check server never answered /api/info (40 s)'
                time.sleep(.25)
            agents: list = []
            slow = 0
            for _ in range(4):                      # a location boots lazily: the first answer can be empty or slow
                try:
                    agents = http_get(base, '/api/agent', password, timeout=120) or []
                except RuntimeError as e:
                    return str(e).replace(str(cfg), '~/.config/opencode')
                except OSError:                     # a slow boot is not a bad config: wait again
                    slow += 1
                    print(f'  config-check server slow to list its agents (try {slow}); waiting again ...', flush=True)
                    continue
                if agents:
                    break
                time.sleep(2)
            if not agents and slow:
                return 'the config-check server never listed its agents (4 tries, up to 120 s each)'
            loaded = {a.get('id') for a in agents if isinstance(a, dict)}
            problems = [f'agent file(s) not loaded by OpenCode: {", ".join(m)} (check their frontmatter and model line)'
                        for m in [[a for a in repo_agents() if a not in loaded]] if m]
            time.sleep(1.5)                         # let the boot-time warnings reach the log
            problems += probe_failures((root / 'probe.log').read_text(errors='replace'), cfg)
            if not problems:
                bound_ident = published_source.identity_from_file(__file__)
                try:
                    verify_active_plugin_source(
                        expected_commit=bound_ident['commit'] if bound_ident else None,
                        expected_plugin_dir=(REPO / 'plugins').resolve(),
                        base=base,
                        password=password,
                        wait_seconds=10.0,
                        require_unbound=(bound_ident is None),
                    )
                except RuntimeError as exc:
                    problems.append(str(exc))
            if not problems and snapshots_off:
                if problem := probe_snapshot_capture(base, password, root):
                    problems.append(problem)
            return '\n  '.join(problems) if problems else None
        finally:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=10)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                os.killpg(proc.pid, signal.SIGKILL)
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


def inotify_instances() -> tuple[int, int]:
    """→ (inotify instances this user's processes hold, the per-user limit); (0, 0) when unreadable."""
    try:
        limit = int(Path('/proc/sys/fs/inotify/max_user_instances').read_text().strip())
    except (OSError, ValueError):
        return 0, 0
    used, uid = 0, os.getuid()
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if proc.stat().st_uid != uid:
                continue
            for fd in (proc / 'fd').iterdir():
                try:
                    if os.readlink(fd) == 'anon_inode:inotify':
                        used += 1
                except OSError:
                    pass
        except OSError:
            pass
    return used, limit


def service_registration() -> Path:
    """OpenCode's own record of the running service ({id, version, url, pid, password}), where its client reads it."""
    return Path(os.environ.get('XDG_STATE_HOME') or HOME / '.local/state') / 'opencode/service.json'


def service_pid(*, registered: bool = False) -> int | None:
    """The API's service PID; warm restarts also read its registration when HTTP cannot answer."""
    try:
        return int(oc_info().get('pid') or 0) or None
    except Exception:  # noqa: BLE001
        if registered:
            try:
                pid = int(json.loads(service_registration().read_text())['pid'])
                os.kill(pid, 0)
                return pid
            except (FileNotFoundError, ProcessLookupError):
                pass
        return None


# @beacon[
#   id=oc-server@check_running_managers,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read active OpenCode sessions through the shared client and refuse genuine running Managers before warm restart or upgrade; connection refused means no service, not a running Manager. HTTP errors and timeouts still refuse. Manager-quick and Claude Managers stay outside this check.,
# ]
def check_running_managers() -> None:
    """Refuse a running Manager or an unreadable service, but permit an absent service to be restored."""
    from oc_running import is_manager_session
    managers = []
    try:
        for sid in oc_get('/api/session/active') or {}:
            session = oc_get(f'/api/session/{sid}')
            if is_manager_session(session):
                managers.append(f'{sid} ({session.get("agent")}: {session.get("title") or "untitled"})')
    except urllib.error.URLError as error:
        if not isinstance(error.reason, ConnectionRefusedError):
            raise
        print('No OpenCode service is running (connection refused).', flush=True)
        return
    if managers:
        raise RuntimeError('OpenCode Manager turn running: ' + ', '.join(managers) + '. End that Manager turn, then '
                           'rerun --warm (or queue `oc.sh restart --warm` as its last action). Other sessions may keep running.')


# @beacon[
#   id=oc-server@stop_service_warm,
#   slice_labels=opc-basic,opc-opencode-sessions,opc-pty,
#   kind=ast,
#   comment=Stop the exact OpenCode service incarnation with pidfd SIGTERM and an unbounded exit wait; warm replacement and guarded PTY handoff use this instead of native restart escalation. Persistent conversations survive process exit and native boot owns suspended-turn recovery.,
# ]
def stop_service_warm(pid: int, label: str = 'Warm') -> None:
    """SIGTERM only, with an unbounded exit wait; a pidfd remains exact if the numeric PID is reused."""
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return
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
#   comment=Ask the exact registered OpenCode service (its service.json pid and url) for a PTY handoff ticket: POST /api/experimental/persistent-pty/handoff with the registration's Basic auth, then check the ticket's four fields and that it has not expired (it lives about 120 s). Returns the ticket for publication after the stop and the service settings, or the reason there is none (no route, null: no process daemon, refusal, timeout, malformed, expired). Shell continuity is separate from session existence.,
# ]
def request_pty_handoff(pid: int, timeout: float = 15) -> tuple[dict | None, str]:
    """→ (record, why). The record is what OpenCode's own client publishes for its next start (client/src/
    pty-handoff.ts): {source: {id, pid, url}, handoff, expiresAt}. None means no handoff, and `why` says why."""
    try:
        reg = json.loads(service_registration().read_text())
    except (OSError, ValueError) as e:
        return None, f'the service registration is unreadable ({e})'
    if not isinstance(reg, dict) or reg.get('pid') != pid or not isinstance(reg.get('url'), str):
        return None, f'the service registration does not name pid {pid}'
    headers = {'Accept': 'application/json', 'Content-Type': 'application/json'}
    if isinstance(reg.get('password'), str):
        headers['Authorization'] = 'Basic ' + base64.b64encode(f'opencode:{reg["password"]}'.encode()).decode()
    req = urllib.request.Request(reg['url'].rstrip('/') + PTY_HANDOFF_ROUTE, data=b'', method='POST', headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = json.load(response)
    except urllib.error.HTTPError as e:
        if e.code in (404, 405):
            return None, f'this OpenCode offers no PTY handoff (HTTP {e.code})'
        detail = e.read().decode('utf-8', errors='replace').strip()[:200]
        return None, f'the service refused the PTY handoff (HTTP {e.code}{": " + detail if detail else ""})'
    except (OSError, ValueError) as e:  # URLError, a timeout, a reset, unreadable JSON
        return None, f'the PTY handoff request failed ({e})'
    if not isinstance(body, dict) or 'handoff' not in body:
        return None, 'the PTY handoff reply has no handoff field'
    handoff = body['handoff']
    if handoff is None:
        return None, 'the service runs no process daemon, so no daemon shell is in flight'
    if not _is_handoff(handoff) or handoff['expiresAt'] <= time.time() * 1000:
        return None, 'the PTY handoff ticket is malformed or already expired'
    source = {'pid': pid, 'url': reg['url'], **({'id': reg['id']} if isinstance(reg.get('id'), str) else {})}
    return {'source': source, 'handoff': handoff, 'expiresAt': handoff['expiresAt']}, 'PTY handoff prepared'


# @beacon[
#   id=oc-server@publish_pty_handoff,
#   slice_labels=opc-basic,opc-pty,
#   kind=ast,
#   comment=Write the prepared handoff ticket where the next opencode service start reads it (registration path + .pty-handoff, OpenCode's client format, owner-only, atomic). Called after the stop and the service settings because opencode service set stops the service through a client path that deletes this file. Returns None when published, else why not (an expired ticket, a write error).,
# ]
def publish_pty_handoff(record: dict) -> str | None:
    """Publish the ticket for `opencode service start` (its Service.ensure passes it to the new server)."""
    if record['expiresAt'] <= time.time() * 1000:
        return 'the PTY handoff ticket expired before the start'
    target = Path(str(service_registration()) + '.pty-handoff')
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
    """The ids of the background shell jobs the service runs now (its live job list, as oc_strands reads it; a
    foreground call in a running turn is not listed there); empty if unreadable."""
    try:
        items = oc_get('/api/experimental/job?kind=shell', timeout=15)
    except Exception:  # noqa: BLE001
        return set()
    return {str(j.get('id')) for j in items or [] if isinstance(j, dict) and j.get('status') == 'running' and j.get('id')}


# @beacon[
#   id=oc-server@report_handoff,
#   slice_labels=opc-pty,
#   kind=ast,
#   comment=After the new OpenCode service starts, polls its shell job list for up to 30 s and prints one line: whether every background shell job the old server ran (running_shell_jobs, read before the stop) is listed again, or which were not seen (finished during the restart, or lost; the strand sweep wakes their owners). Foreground shell calls are handed over too but no job list shows them.,
# ]
def report_handoff(before: set[str], wait_s: float = 30) -> None:
    """After the start: does the new server list again (taken over) the background shell jobs the old one ran? One
    line; a job it does not list either finished during the restart or was lost, and the strand sweep notifies any
    lost. Foreground calls in running turns are handed over too, but no job list shows them."""
    if not before:
        print('PTY handoff: no background shell job was running (foreground shell calls are handed over too; no job '
              'list shows them).', flush=True)
        return
    deadline, seen = time.monotonic() + wait_s, set()
    while True:
        try:
            listed = {str(j.get('id')) for j in oc_get('/api/experimental/job?kind=shell', timeout=15) or []
                      if isinstance(j, dict)}
        except Exception:  # noqa: BLE001
            listed = set()
        seen |= before & listed
        if seen == before or time.monotonic() >= deadline:
            break
        time.sleep(1)
    if seen == before:
        print(f'PTY handoff: the new server took over all {len(before)} background shell job(s).', flush=True)
    else:
        missing = ', '.join(sorted(before - seen))
        print(f'⚠️  PTY handoff: the new server lists {len(seen)} of the {len(before)} background shell job(s) that '
              f'were running; not seen again: {missing} (finished during the restart, or lost: the strand sweep '
              'notifies any lost).', flush=True)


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
#   comment=Installs rendered config and atomically writes strict composer outputs to ~/AGENTS.md and the managed quick-worker doctrine file plus catalog-rendered agents; preserves D6 and obsolete-header cleanup, foreign files and legacy plugin removal without a sidecar. Returns only whether opencode.json changed.,
# ]
def install_files() -> bool:
    """Install rendered config, agents and both marker-free composer-owned runtime doctrine files.
    Deletes the 11 legacy copied companion plugins while preserving foreign plugins; writes no sidecar manifest."""
    dest = CONFIG_HOME / 'opencode.json'
    data = rendered_opencode_config(REPO / 'plugins')
    config_changed = not dest.is_file() or dest.read_bytes() != data
    if not config_changed:
        print('Installed opencode.json: already current.', flush=True)
    else:
        if dest.is_file():
            (CONFIG_HOME / 'opencode.json.bak-prev-sync').write_bytes(dest.read_bytes())
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        print('Installed opencode.json (previous copy kept as opencode.json.bak-prev-sync).', flush=True)
    worker_doctrine = prompt_composer.compose('opencode_worker_doctrine', strict=True)['text'].encode('utf-8')
    quick_doctrine = prompt_composer.compose('opencode_quick_doctrine', strict=True)['text'].encode('utf-8')
    quick_path = HOME / '.local' / 'share' / 'opencode-companion' / 'quick-worker' / 'AGENTS.md'
    for label, data, destination in (
        ('~/AGENTS.md (the worker instructions)', worker_doctrine, HOME / 'AGENTS.md'),
        ('managed quick-worker/AGENTS.md', quick_doctrine, quick_path),
    ):
        changed = write_if_changed(data, destination)
        print(f"Installed {label}: {'updated' if changed else 'already current'}.", flush=True)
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
    """Port, hostname and environment of the service, as this machine expects them; set what differs. Runs in
    service_env(), like every service command here (`opencode service set` stops the service)."""
    out = subprocess.run([str(BINARY), 'service', 'get'], capture_output=True, text=True, timeout=30, env=service_env())
    try:
        current = json.loads(out.stdout or '{}')
    except ValueError:
        current = {}
    wanted = [('hostname', HOSTNAME), ('port', PORT)] + [('env', (k, v)) for k, v in SERVICE_ENV.items()]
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
        r = subprocess.run(host_argv([str(BINARY), 'service', 'set', *args]),
                           capture_output=True, text=True, timeout=30,
                           env=service_env())
        if r.returncode != 0:
            raise RuntimeError(f'opencode service set {" ".join(args)} failed: {(r.stderr or r.stdout).strip()[:300]}')
        print(f'Service setting: {" ".join(args)}', flush=True)


def restart_proxy(cfg: dict) -> None:
    """The payload proxy ([ap:NN279Q]) must be up before the first model call of any provider routed through it.
    Restart activates current proxy code via the shell's warm handoff and unbounded accepted-call drain.
    Legacy stop/start waits for whole-incarnation release and exact newcomer readiness.
    Preserve the shell's actual unchanged-or-DOWN outcome on failure; no native session action here.
    The new proxy builds its own environment at its start line (`service_env.py --service payload-proxy`)."""
    bases = [((p or {}).get('settings') or {}).get('baseURL', '') for p in (cfg.get('providers') or {}).values()]
    proxied = [b for b in bases if '127.0.0.1' in b or 'localhost' in b]
    if not proxied:
        return
    proxy_sh = REPO / 'proxy/oc_payload_proxy.sh'
    r = subprocess.run(['bash', str(proxy_sh), 'restart'], capture_output=True, text=True)
    last = (r.stdout or r.stderr).strip().splitlines()
    print(f"Payload proxy ({len(proxied)} provider(s) routed): {last[-1] if last else 'no output'}", flush=True)
    if r.returncode != 0:
        raise RuntimeError(f'payload proxy restart failed; see the lifecycle outcome above and {proxy_sh}')


def sweep_strands(what: str) -> None:
    """A restart without a PTY handoff (and, on OpenCode 2.2.x, a config reload) ends background shells without waking
    their idle owners: run the strand sweep once now (oc_strands.after_lifecycle, ~12 s), so a planned operation wakes
    them at once; its timer covers the rest. After a handoff, and after a 2.3+ reload, which keeps the shells, it
    still runs, for any shell they did not keep. Never fails the operation."""
    try:
        import oc_strands
        oc_strands.after_lifecycle(what, out=lambda line: print(line, flush=True))
    except Exception as e:  # noqa: BLE001
        print(f'⚠️  Strand sweep after the {what} did not run ({e}); `oc.sh strands --wake` runs it.', flush=True)


# @beacon[
#   id=oc-server@maintain_stopped_store,
#   slice_labels=opc-opencode-sessions,opc-stores,
#   kind=ast,
#   comment=At the restart owner's already stopped interval, remove the old snapshot store when snapshots are disabled and run only a requested offline VACUUM. No session row is deleted and no new scheduler or progress registry is introduced. The Manager requests the first compaction after the Keep trim and later ones only for file_divergent.,
# ]
def maintain_stopped_store(cfg: dict, *, compact_store: bool = False) -> None:
    """The restart owner calls this only after its exact service stop, never on activation or a config-only check."""
    data = HOME / '.local/share/opencode'
    snapshots = data / 'snapshot'
    if cfg.get('snapshots') is False and snapshots.exists():
        started = time.monotonic()
        shutil.rmtree(snapshots)
        print(f'OpenCode snapshot store removed while stopped ({time.monotonic() - started:.2f} s).', flush=True)
    database = data / 'opencode.db'
    if compact_store and database.is_file():
        before, started = database.stat().st_size, time.monotonic()
        connection = sqlite3.connect(database)
        try:
            connection.execute('VACUUM')
        finally:
            connection.close()
        print(f'OpenCode offline VACUUM: {before:,} → {database.stat().st_size:,} bytes '
              f'({time.monotonic() - started:.2f} s); session rows unchanged.', flush=True)


# @beacon[
#   id=oc-server@replace_service,
#   slice_labels=opc-basic,opc-runtime-code,opc-opencode-sessions,opc-pty,opc-runtime-compat,
#   kind=ast,
#   comment=Replace the service in proxy-before-handoff exact-stop settings offline-maintenance ticket-publication and start order, on the environment service_built builds for it (the user manager, the inventory's names, a built PATH; reported by name only). Snapshot removal or a requested VACUUM gets a stopped interval even without a handoff; a maintenance failure is reported but never leaves the service down. Warm keeps the proxy and native boot resumes turns.,
# ]
def replace_service(old_pid: int | None, *, warm: bool, cfg: dict,
                    compact_store: bool = False) -> tuple[int, set[str] | None]:
    """Stop the service (when one runs) and start it again; wait for the new server process. With a PTY handoff the
    old server's process daemon, and every shell it runs, passes to the new server. → (new pid, the background shell
    jobs handed over, or None when no handoff ran). Requested offline maintenance stays inside this stopped interval."""
    label = 'Warm' if warm else 'Restart'
    built = service_built()
    print(f"Environment: {service_env_module.summary_line(built.record)}", flush=True)
    if not warm:
        # Before the handoff is asked: the proxy's accepted-call drain has no deadline, the ticket lives 120 s.
        restart_proxy(cfg)
    handoff, why, handed = None, 'no service was running', set()
    if old_pid:
        # The handoff is asked of the old server before its stop; its shells then outlive it in the process daemon.
        handoff, why = request_pty_handoff(old_pid)
        handed = running_shell_jobs() if handoff else set()
    # Our SIGTERM-only stop (`service restart` would SIGKILL after ~5 s and clear the ticket): always on warm, and on
    # the guarded restart whenever a ticket is prepared. `service set` can stop the service too: settings come after.
    maintenance = compact_store or (cfg.get('snapshots') is False and (HOME / '.local/share/opencode/snapshot').exists())
    stopped = bool(old_pid) and (warm or handoff is not None or maintenance)
    if stopped:
        stop_service_warm(old_pid, label)
    ensure_service_settings()
    if maintenance:
        try:
            maintain_stopped_store(cfg, compact_store=compact_store)
        except (OSError, sqlite3.Error) as error:
            print(f'OpenCode offline maintenance failed: {error}. The service will still be started.', flush=True)
    # Published only now: `opencode service set` (above) stops the service through a path that deletes the ticket.
    if handoff and (failed := publish_pty_handoff(handoff)):
        handoff, why = None, failed
    if warm:
        print('Warm restart: proxy untouched; interrupted turns resume automatically at boot.', flush=True)
    if not old_pid:
        print(f'{label} path: no service was running, so no shell to hand over.', flush=True)
    elif handoff:
        print(f'{label} path: PTY handoff. The new server takes over the process daemon and every shell it runs '
              f'({len(handed)} background job(s) among them); they keep running.', flush=True)
    else:
        print(f'{label} path: no PTY handoff ({why}). In-flight shells are cancelled and may need to be redone; the '
              'strand sweep wakes their idle owners.', flush=True)
    verb = 'restart' if old_pid and not stopped else 'start'
    r = subprocess.run(host_argv([str(BINARY), 'service', verb]),
                       capture_output=True, text=True, timeout=120, env=service_env())
    if r.stderr.startswith("Command memory cap:"):
        print(r.stderr.splitlines()[0], file=sys.stderr, flush=True)
    if r.returncode != 0:
        raise RuntimeError(f'opencode service {verb} failed: {(r.stderr or r.stdout).strip()[:500]}')
    print(f'opencode service {verb}: {(r.stdout or r.stderr).strip()[:200] or "ok"}', flush=True)
    deadline = time.monotonic() + 60
    while True:
        pid = service_pid()
        if pid and pid != old_pid:
            return pid, (handed if handoff else None)
        if time.monotonic() >= deadline:
            raise RuntimeError('the service did not come back with a new server process within 60 s; '
                               'inspect `opencode service status`')
        time.sleep(.5)


def _receipt_mod():
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import oc_receipt
    return oc_receipt


# @beacon[
#   id=auto-beacon@main-o7pk,
#   slice_labels=opc-basic,opc-runtime-code,opc-opencode-sessions,
#   kind=ast,
#   comment=Own the candidate probe and published-source activate warm or guarded service path, including the snapshot capture proof and an optional planned offline compaction. Activation reloads only changed config and never maintains stores; warm checks running Managers and guarded checks active executions. Keep HTTP MCP and shell continuity readbacks separate.,
# ]
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='restart_oc_server.sh', description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    for flag in ('--check', '--activate', '--warm', '--check-managers'):
        mode.add_argument(flag, action='store_true', help='see above')
    parser.add_argument('--json', action='store_true',
                         help='emit one compact Contract C JSON receipt as the last line of stdout')
    parser.add_argument('--compact-store', action='store_true',
                        help='at a planned restart, run the one offline VACUUM after the first Keep trim')
    args = parser.parse_args(argv)  # --help exits 0; an unknown or conflicting flag exits 2, before anything runs
    check_only, activate, warm, want_json = args.check, args.activate, args.warm, args.json
    if args.check_managers:
        check_running_managers()
        if want_json:
            _receipt_mod().emit_receipt('ok')
        return 0
    lock = open(f'/tmp/opencode-restart-{os.getuid()}.lock', 'a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if not BINARY.is_file():
        raise RuntimeError(f'OpenCode binary missing: {BINARY}')
    # Activation lets the existing probe diagnose even malformed JSON before anything is installed.
    # The restart path still reads the config first for its daemon/proxy checks.
    cfg = {} if activate else repo_config()
    bound_source = published_source.identity_from_file(__file__)
    expected_commit = bound_source['commit'] if bound_source else None
    gate = None if check_only or activate else workflowy_gate(cfg)
    problem = probe_candidate_config()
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
            problem = probe_candidate_config()
    if problem:
        note = (' Foreign plugins that failed to load were moved aside first; this remaining failure still refuses.'
                if moved else '')
        raise RuntimeError('OpenCode would REJECT the candidate config, so nothing was '
                           f'installed and the running service is untouched.{note} Fix it in the repo and rerun.\n  {problem}')
    print(f'Config check: the candidate config loads cleanly with all {len(repo_agents())} repo agents '
          '(throwaway server, own homes, directory plugin RPC verified).', flush=True)
    if check_only:
        if want_json:
            _receipt_mod().emit_receipt('dry_run')
        return 0

    if activate:
        config_changed = install_files()
        if config_changed:
            try:
                oc_call('POST', '/api/location/reload')
            except (OSError, RuntimeError) as e:
                raise RuntimeError(f'Files were installed, but config reload completion was not confirmed: {e}. '
                                   'OpenCode and the proxy were not restarted.') from e
            print('Reloaded OpenCode once: opencode.json changed (POST /api/location/reload).', flush=True)
            sweep_strands('config reload')
        else:
            print('No reload: opencode.json is unchanged.', flush=True)
        rpc_status = verify_active_plugin_source(
            expected_commit=expected_commit,
            expected_plugin_dir=(REPO / 'plugins').resolve(),
            wait_seconds=15.0,
        )
        active_commit = (rpc_status.get('companion_source') or {}).get('commit')
        print(
            f"Active companion plugin RPC: commit={active_commit[:8] if active_commit else 'unbound'} "
            f"plugins={len(rpc_status.get('plugins') or [])} dir={rpc_status.get('plugin_dir')}.",
            flush=True,
        )
        fetch_src = rpc_status.get('mcp_fetch_wrapper_source')
        fetch_commit = fetch_src.get('commit') if isinstance(fetch_src, dict) else fetch_src
        if expected_commit and fetch_commit != expected_commit:
            print(
                f"Note: mcp-fetch-timeout's process-wide fetch wrapper stays on {fetch_commit!r} "
                f"(target {expected_commit[:8]}) until a warm or guarded OpenCode service replacement.",
                flush=True,
            )
        print('Plugins and agent files hot-load automatically; agent updates reach running sessions at their next turn. '
              '~/AGENTS.md reaches new sessions; existing sessions keep instructions they already read.', flush=True)
        print('No OpenCode restart; proxy untouched. Still requires a real OpenCode restart: binary upgrades, service '
              'environment changes, and the process-wide mcp-fetch-timeout fetch wrapper. Proxy code needs only a '
              'proxy restart.', flush=True)
        if want_json:
            _receipt_mod().emit_receipt('ok')
        return 0

    old_pid = service_pid(registered=True) if warm else service_pid()
    if old_pid:
        if warm:
            check_running_managers()
        else:
            ok, active = oc_status()
            if not ok:
                raise RuntimeError('Cannot establish whether a session is running (/api/session/active); refusing restart')
            if active:
                raise RuntimeError(f'{len(active)} session(s) running: {", ".join(sorted(active))}; finish or interrupt '
                                   'them before restarting. Nothing was installed or restarted.')
    install_files()
    pid, handed = replace_service(old_pid, warm=warm, cfg=cfg, compact_store=args.compact_store)
    info = oc_info()
    print(f'OpenCode service: UP (pid {pid}, version {info.get("version")}).', flush=True)
    rpc_status = verify_active_plugin_source(
        expected_commit=expected_commit,
        expected_plugin_dir=(REPO / 'plugins').resolve(),
        wait_seconds=15.0,
    )
    active_commit = (rpc_status.get('companion_source') or {}).get('commit')
    print(
        f"Active companion plugin RPC: commit={active_commit[:8] if active_commit else 'unbound'} "
        f"plugins={len(rpc_status.get('plugins') or [])} dir={rpc_status.get('plugin_dir')}.",
        flush=True,
    )
    print('Checking MCP servers (a fresh uv install may take time) ...', flush=True)
    deadline = time.monotonic() + 120
    states: dict = {}
    while time.monotonic() < deadline:
        try:
            states = {s.get('name'): (s.get('status') or {}).get('status') for s in (oc_get('/api/mcp', timeout=60) or [])}
        except Exception:  # noqa: BLE001
            states = {}
        if states.get('workflowy') == 'connected':
            break
        time.sleep(2)
    for name, st in states.items():
        print(f'  MCP {name}: {st}', flush=True)
    if handed is not None:
        report_handoff(handed)
    sweep_strands('warm restart' if warm else 'restart')
    if states.get('workflowy') != 'connected':
        if gate and not gate[3]:
            # The daemon was down before the restart: the restart itself succeeded, and says plainly what is missing.
            print(f'\nREADY WITHOUT WORKFLOWY MCP: OpenCode is up (pid {pid}) and its agents can be reached, but '
                  f'Workflowy MCP is {states.get("workflowy") or "absent"} because {gate[2]} was not reachable. Start '
                  'the daemon on Windows, then restart OpenCode again.', flush=True)
            if want_json:
                _receipt_mod().emit_receipt('degraded')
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
    if want_json:
        _receipt_mod().emit_receipt('ok')
    return 0


def cli_main(argv: list[str] | None = None) -> int:
    raw = sys.argv[1:] if argv is None else list(argv)
    want_json = '--json' in raw
    try:
        return main(argv)
    except BlockingIOError:
        msg = 'another restart is running (lock held)'
        print(f'RESTART FAILED / NOT READY: {msg}', file=sys.stderr, flush=True)
        if want_json:
            rec = _receipt_mod()
            rec.emit_receipt('not_run', error=rec.make_error('operation_failed', msg))
        return 1
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
        print(f'RESTART FAILED / NOT READY: {e}', file=sys.stderr, flush=True)
        if want_json:
            rec = _receipt_mod()
            rec.emit_receipt('failed', error=rec.make_error(e))
        return 1


if __name__ == '__main__':
    sys.exit(cli_main())
