#!/usr/bin/env python3
"""Activate this repo's files without a restart, or restart OpenCode and report when it is ready.

Run through restart_oc_server.sh from PowerShell or WSL. The service is OpenCode's own (`opencode service`,
127.0.0.1:4096, password in ~/.config/opencode/service.json); this script installs the repo's files into
~/.config/opencode and has the service restart itself:

  config/opencode.json → opencode.json (the previous copy kept as opencode.json.bak-prev-sync)
  agents/AGENTS.md     → ~/AGENTS.md, NOT into ~/.config/opencode (any copy left there is removed). The worker
                         instructions. OpenCode reads it as a PROJECT instruction file for every session located
                         in the home folder (every conductor, seat, helper and worker), and never for a session
                         outside home, such as the Manager's in manager-sessions on /mnt/e (Manager-Session-149,
                         [ap:1UAPGC]). The Manager's own prompt is the body of agents/agent/manager.md.
  plugins/*.ts         → plugins/ (discovered by OpenCode itself; copy-only, never deletes an installed file)
  agents/agent/*.md    → agents/ (the cast; copy-only), except a file whose front matter says `backend: claude-code`:
                         it runs only in Claude Code on Max, so it is never installed (an installed copy is
                         removed) and the config check does not expect it (decision D6, [ap:0OP1FK])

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
ran. Every service and proxy command runs without the caller's session identity (service_env.py: a Claude Code
session's CLAUDECODE, CLAUDE_CODE_SESSION_ID, CC_CONTEXT_* …, an OpenCode session's OPENCODE_SESSION_ID), so the new
server and its shells never carry it; one line names what was dropped. The script then waits for a new server process
and a connected Workflowy MCP.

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
from oc_client import oc_call, oc_get, oc_info, oc_status  # noqa: E402  — service auth and OPENCODE_BASE override
from service_env import clean_env  # noqa: E402  — the service's and the proxy's environment, minus session identity
from memory_cap_host import host_argv  # noqa: E402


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


# @beacon[
#   id=oc-server@claude_code_only,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=D6: an agent file whose front matter says backend: claude-code runs only in Claude Code on Max; the installer and the config check skip it (and remove an installed copy), so OpenCode can never bill the Anthropic API for it.,
# ]
def claude_code_only(path: Path) -> bool:
    """True for an agent file whose front matter says `backend: claude-code` (decision D6, [ap:0OP1FK]): it runs only
    in Claude Code on Dan's Max subscription (oc_backend routes it there) and never exists inside OpenCode, so a stray
    `subagent` call by its name fails loudly instead of billing the Anthropic API."""
    text = path.read_text(encoding='utf-8')
    if not text.startswith('---'):
        return False
    m = re.search(r'^backend:\s*(\S+)\s*$', text.split('\n---', 1)[0], re.M)
    return bool(m) and m.group(1).strip('\'"').lower() in ('claude-code', 'claude')


def opencode_agent_files() -> list[Path]:
    """The repo's agent files OpenCode loads: every agents/agent/*.md except the Claude-Code-only ones."""
    return [p for p in sorted((REPO / 'agents/agent').glob('*.md')) if not claude_code_only(p)]


def claude_only_agent_files() -> list[Path]:
    return [p for p in sorted((REPO / 'agents/agent').glob('*.md')) if claude_code_only(p)]


def repo_agents() -> list[str]:
    return [p.stem for p in opencode_agent_files()]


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
    """The plugin filenames this repo installs. Anything else in ~/.config/opencode/plugins/ is not ours."""
    return {p.name for p in (REPO / 'plugins').glob('*.ts')}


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
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Before installing or reloading or restarting: stage the installed files overlaid with the repo's in temp homes and have a throwaway OpenCode on PROBE_PORT load them. Reports configuration diagnostics, failed plugins and missing repo agents; main moves a foreign-plugin-only failure aside and probes again. The running service is untouched.,
# ]
def probe_candidate_config() -> str | None:
    """None if OpenCode accepts the candidate files about to be installed, else what went wrong.

    The staged tree mirrors the install below (copy-only overlay): the installed opencode.json, agents/ and plugins/,
    then the repo's config/opencode.json, plugins/*.ts and agents/agent/*.md on top. (agents/AGENTS.md is not
    config: it installs to ~/AGENTS.md, a plain instruction file OpenCode does not validate.)
    A foreground `opencode serve` with its own config, data and state homes and its own password never reads or writes
    the service's settings, registration or database. It must answer /api/agent with every repo agent, and its warnings
    (--print-logs) must hold no configuration diagnostic and no failed plugin. A foreign-plugin-only failure is moved
    aside by main, which probes again; this function itself only reports. ~5 s.
    """
    root = Path(tempfile.mkdtemp(prefix='oc-config-probe-'))
    cfg = root / 'config' / 'opencode'
    cfg.mkdir(parents=True)
    try:
        if (CONFIG_HOME / 'opencode.json').is_file():
            shutil.copy2(CONFIG_HOME / 'opencode.json', cfg / 'opencode.json')
        for sub in ('agents', 'plugins'):
            if (CONFIG_HOME / sub).is_dir():
                shutil.copytree(CONFIG_HOME / sub, cfg / sub)
        overlay = [(REPO / 'config/opencode.json', cfg / 'opencode.json')]
        overlay += [(p, cfg / 'plugins' / p.name) for p in sorted((REPO / 'plugins').glob('*.ts'))]
        overlay += [(p, cfg / 'agents' / p.name) for p in opencode_agent_files()]
        for p in claude_only_agent_files():              # never staged, as never installed (D6)
            (cfg / 'agents' / p.name).unlink(missing_ok=True)
        for s, d in overlay:
            if s.is_file():
                d.parent.mkdir(parents=True, exist_ok=True)
                d.write_bytes(s.read_bytes())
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
        env = dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'), XDG_DATA_HOME=str(root / 'data'),
                   XDG_STATE_HOME=str(root / 'state'), OPENCODE_PASSWORD=password)
        env.pop('OPENCODE_SERVER_PASSWORD', None)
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
            return '\n  '.join(problems) if problems else None
        finally:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=10)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                os.killpg(proc.pid, signal.SIGKILL)
    finally:
        shutil.rmtree(root, ignore_errors=True)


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
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Signal the exact service incarnation with SIGTERM through its pidfd and wait for exit without a deadline or SIGKILL; native service restart escalates after about five seconds and never hands shells over, so warm replacement and a guarded restart holding a PTY handoff ticket stop the service here instead.,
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
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Warm restart's capability check: ask the exact registered service to hand its process daemon and every shell it runs to the next server (POST /api/experimental/persistent-pty/handoff). Returns the ticket record to publish before the start, or None and the reason the warm restart takes today's path: no route (an older binary), a refusal, a timeout, a malformed or expired ticket, or no daemon running. Never a version check.,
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
#   slice_labels=opc-basic,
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


# @beacon[
#   id=oc-server@install_files,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Shared post-probe installer for activation and restart: copy config and plugins and OpenCode agents plus home worker instructions; retain the previous config and remove global instructions and Claude-only agents. Return whether opencode.json changed so activation reloads only for that change.,
# ]
def install_files() -> bool:
    """The repo's files into ~/.config/opencode, and the worker instructions into ~/AGENTS.md. Copy-only: never
    deletes an installed file, except a global ~/.config/opencode/AGENTS.md, which would reach every session, and an
    installed copy of a Claude-Code-only agent file (claude_code_only), which OpenCode must never run.
    Returns whether opencode.json changed (byte comparison), not whether any other installed file changed."""
    dest = CONFIG_HOME / 'opencode.json'
    data = (REPO / 'config/opencode.json').read_bytes()
    config_changed = not dest.is_file() or dest.read_bytes() != data
    if not config_changed:
        print('Installed opencode.json: already current.', flush=True)
    else:
        if dest.is_file():
            (CONFIG_HOME / 'opencode.json.bak-prev-sync').write_bytes(dest.read_bytes())
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        print('Installed opencode.json (previous copy kept as opencode.json.bak-prev-sync).', flush=True)
    prompt = REPO / 'agents/AGENTS.md'
    if prompt.is_file():
        print(f"Installed ~/AGENTS.md (the worker instructions): {'updated' if copy_if_changed(prompt, HOME / 'AGENTS.md') else 'already current'}.", flush=True)
    stale = CONFIG_HOME / 'AGENTS.md'
    if stale.is_file():
        stale.unlink()
        print('Removed the global ~/.config/opencode/AGENTS.md (it would reach every session, the Manager\'s included).', flush=True)
    for label, files, sub in (('plugins', sorted(REPO.glob('plugins/*.ts')), 'plugins'),
                              ('agents', opencode_agent_files(), 'agents')):
        changed = [p.name for p in files if copy_if_changed(p, CONFIG_HOME / sub / p.name)]
        print(f"Installed {label}: {', '.join(changed) if changed else 'already current'}.", flush=True)
    claude_only = claude_only_agent_files()
    if claude_only:
        removed = []
        for p in claude_only:
            installed = CONFIG_HOME / 'agents' / p.name
            if installed.is_file():
                installed.unlink()
                removed.append(p.name)
        print(f"Not installed (Claude Code only, `backend: claude-code`): {', '.join(p.name for p in claude_only)}"
              + (f"; removed the installed copies of {', '.join(removed)}" if removed else "") + ".", flush=True)
    return config_changed


def service_env() -> dict[str, str]:
    """The environment of every command that starts, restarts or reconfigures the service, and of the proxy restart:
    ours without the caller's session identity (service_env.SESSION_IDENTITY_ENV). The new server inherits it under
    its registered env (SERVICE_ENV), and every OpenCode shell inherits the server's."""
    return clean_env()[0]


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
    The new proxy starts in service_env(), without the caller's session identity."""
    bases = [((p or {}).get('settings') or {}).get('baseURL', '') for p in (cfg.get('providers') or {}).values()]
    proxied = [b for b in bases if '127.0.0.1' in b or 'localhost' in b]
    if not proxied:
        return
    proxy_sh = REPO / 'proxy/oc_payload_proxy.sh'
    r = subprocess.run(['bash', str(proxy_sh), 'restart'], capture_output=True, text=True, env=service_env())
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
#   id=oc-server@replace_service,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Run the existing guarded or warm replacement in its handoff order: proxy drain if needed, ticket, exact SIGTERM when supported, settings, ticket publication and service start. The spawn leaves the caller's tools slice and strips its session identity; the handoff and returned job set are unchanged.,
# ]
def replace_service(old_pid: int | None, *, warm: bool, cfg: dict) -> tuple[int, set[str] | None]:
    """Stop the service (when one runs) and start it again; wait for the new server process. With a PTY handoff the
    old server's process daemon, and every shell it runs, passes to the new server. → (new pid, the background shell
    jobs handed over, or None when no handoff ran)."""
    label = 'Warm' if warm else 'Restart'
    if dropped := clean_env()[1]:
        print(f"Environment: the caller's session identity is not passed to the service or the proxy "
              f"({', '.join(dropped)}).", flush=True)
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
    stopped = bool(old_pid) and (warm or handoff is not None)
    if stopped:
        stop_service_warm(old_pid, label)
    ensure_service_settings()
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


# @beacon[
#   id=auto-beacon@main-o7pk,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Shared probe and installer. One mode at most (--check, --activate, --warm, --check-managers or none), plus optional --json for a trailing Contract C command receipt (ok, dry_run, degraded, not_run or failed); --help prints the usage and an unknown or second mode exits 2, before the lock or anything else runs. A probe whose only failures are plugins not in this repo moves those files aside and probes again; our plugins and config diagnostics still refuse. Activate reloads only changed config. The guarded restart (no flag) refuses while any session is busy; warm refuses only running OpenCode Managers and leaves the proxy untouched. Both then replace the service through replace_service, which hands every running shell to the new server where the old one offers a PTY handoff and otherwise takes today's path, saying in one line which path ran; after the READY checks one line says whether the new server listed the handed shells. After a config reload and after every restart it runs the strand sweep once, so idle sessions whose background shells it ended are woken.,
# ]
def _receipt_mod():
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import oc_receipt
    return oc_receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='restart_oc_server.sh', description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    for flag in ('--check', '--activate', '--warm', '--check-managers'):
        mode.add_argument(flag, action='store_true', help='see above')
    parser.add_argument('--json', action='store_true',
                        help='emit one compact Contract C JSON receipt as the last line of stdout')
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
    # manager-quick.md is generated from quick-worker/AGENTS.md (its one source) before the config check reads the agents.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import build_manager_quick_agent
    if build_manager_quick_agent.build():
        print('Regenerated agents/agent/manager-quick.md from quick-worker/AGENTS.md (commit it).', flush=True)
    # manager-gpt.md (the GPT Manager) is generated from manager.md plus the GPT overlay in agents/manager-gpt/.
    import build_manager_gpt_agent
    if build_manager_gpt_agent.build():
        print('Regenerated agents/agent/manager-gpt.md from manager.md + agents/manager-gpt/ (commit it).', flush=True)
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
          '(throwaway server, own homes).', flush=True)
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
    pid, handed = replace_service(old_pid, warm=warm, cfg=cfg)
    info = oc_info()
    print(f'OpenCode service: UP (pid {pid}, version {info.get("version")}).', flush=True)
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
