#!/usr/bin/env python3
"""Restart OpenCode with genuine OS detachment and separate readiness checks.

Run through restart_oc_server.sh from PowerShell or WSL. No outer background
shell/sleep is necessary. This program exits; only the server remains running.
"""
import fcntl
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

HOME = Path.home()
REPO = Path(__file__).resolve().parents[1]
PORT = 4096
OUTPUT_TOKEN_MAX = 128_000  # per-turn output cap for every model (clamped to each model's own limit); see spawn_server
BASE = f'http://127.0.0.1:{PORT}'
LOG = Path('/tmp/opencode-serve.log')


def get(path, timeout=5):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as response:
        return json.load(response)


def listen():
    return subprocess.check_output(['ss', '-H', '-ltnp', f'sport = :{PORT}'], text=True, timeout=5).strip()


def servers():
    found = []
    for path in Path('/proc').iterdir():
        if not path.name.isdigit():
            continue
        try:
            if path.stat().st_uid != os.getuid():
                continue
            argv = [s.decode() for s in (path / 'cmdline').read_bytes().split(b'\0') if s]
            if len(argv) < 2 or argv[1] != 'serve' or Path(argv[0]).name != 'opencode':
                continue
            exe = Path(os.readlink(path / 'exe').removesuffix(' (deleted)')).name
            stat = (path / 'stat').read_text().rsplit(')', 1)[1].split()
            if stat[0] != 'Z' and exe == 'opencode' and len(argv) > 1 and argv[1] == 'serve':
                found.append((int(path.name), stat[19], argv))
        except (FileNotFoundError, ProcessLookupError):
            continue
    return found


def workflowy_config():
    cfg = json.loads((HOME / '.config/opencode/opencode.json').read_text())
    mcp = cfg.get('mcp', {})
    return mcp.get('servers', mcp).get('workflowy', {})


# @beacon[
#   id=auto-beacon@sync_opencode_json-hj4o,
#   role=sync_opencode_json,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def sync_opencode_json():
    """The repo's config/opencode.json IS the config (Manager-Session-037): edit it there, commit, restart.

    Synced FIRST, before the reachability gate reads the Workflowy URL from the installed copy. It must
    parse as JSON or the restart refuses (a broken config would take the whole server down). When the
    installed copy differs, the previous one is kept as opencode.json.bak-prev-sync. The Workflowy bearer
    token is not in the repo: the header reads it at boot via {file:.../workflowy-mcp/broker_token}.
    """
    source = REPO / 'config/opencode.json'
    if not source.is_file():
        print('No config/opencode.json in the repo; installed opencode.json left as is.', flush=True)
        return
    data = source.read_bytes()
    try:
        json.loads(data)
    except ValueError as e:
        raise RuntimeError(f'config/opencode.json is not valid JSON ({e}); fix it in the repo. OpenCode was not stopped.') from e
    dest = HOME / '.config/opencode/opencode.json'
    if dest.is_file() and dest.read_bytes() == data:
        print('Synced opencode.json: already current.', flush=True)
        return
    if dest.is_file():
        (dest.parent / 'opencode.json.bak-prev-sync').write_bytes(dest.read_bytes())
    dest.write_bytes(data)
    print('Synced opencode.json (previous copy kept as opencode.json.bak-prev-sync).', flush=True)


# @beacon[
#   id=auto-beacon@spawn_server-okrj,
#   role=spawn_server,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def spawn_server(binary, log=LOG):
    """No background shell can retain the caller's stdout/stderr pipe.

    Every worker subprocess inherits this environment. UV_PROJECT_ENVIRONMENT keeps
    WSL uv out of the Windows-built `.venv` in repos shared over /mnt/e (a bare
    `uv run` used to rebuild it as Linux -- [ap:RQZ6AT]); uv has no config-file
    equivalent (astral-sh/uv#12587), so the launcher pins it. ~/.profile carries
    the same export for interactive shells. Manager-Session-022, 2026-09-22.

    OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX raises the per-turn output cap OpenCode sends
    as max_tokens (default 32,000 -- provider/transform.ts OUTPUT_TOKEN_MAX, the cap that
    killed four Fable spec writes on 2026-09-24). OpenCode sends min(model limit.output,
    this), so 128,000 = the full maximum of Opus 5.5 / Fable 5.1 / Astra and is clamped
    for smaller models. Manager-Session-059, 2026-09-25 (to-do [ap:GQ1MJD]).
    """
    env = dict(os.environ)
    env.setdefault('UV_PROJECT_ENVIRONMENT', '.venv-wsl')
    env.setdefault('OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX', str(OUTPUT_TOKEN_MAX))
    with log.open('ab', buffering=0) as out:
        return subprocess.Popen([str(binary), 'serve', '--port', str(PORT)],
                                cwd=HOME, stdin=subprocess.DEVNULL, env=env,
                                stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True, close_fds=True)


# @beacon[
#   id=auto-beacon@main-o7pk,
#   role=main,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def main():
    lock = open(f'/tmp/opencode-restart-{os.getuid()}.lock', 'a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    binary = HOME / '.opencode/bin/opencode'
    if not binary.is_file():
        raise RuntimeError(f'OpenCode binary missing: {binary}')
    sync_opencode_json()
    wf = workflowy_config()
    if wf.get('type') == 'remote':
        # Single-daemon topology: OpenCode is a Streamable-HTTP CLIENT of the one
        # Workflowy MCP daemon running on Windows. The reachability gate is the
        # daemon URL itself (there is no WSL-side Workflowy process any more).
        from urllib.parse import urlparse
        u = urlparse(wf.get('url', ''))
        host = u.hostname or '127.0.0.1'
        broker_port = int(u.port or (443 if u.scheme == 'https' else 80))
        dest_label = f'Workflowy MCP daemon {wf.get("url")}'
        unreachable_msg = ('Configured Workflowy MCP daemon is not reachable. Start it on Windows '
                           '(workflowy-mcp --transport http, or launch any stdio shim host such as the '
                           'TypingMind connector), then rerun. OpenCode was not stopped.')
    else:
        # Legacy topology: a WSL-side stdio Workflowy MCP that dials the Windows broker.
        env = wf.get('environment', {})
        host = env.get('WORKFLOWY_BROKER_DIAL_HOST', '127.0.0.1')
        broker_port = int(env.get('WORKFLOWY_BROKER_PORT', 8765))
        dest_label = f'Workflowy broker {host}:{broker_port}'
        unreachable_msg = ('Configured broker is not reachable. Start the Windows MCP connector/broker '
                           'first, then rerun. OpenCode was not stopped.')
    print(f'Configured {dest_label}', flush=True)
    # This installation explicitly dials a Windows destination. Do not start
    # OpenCode against an absent remote destination. No failover topology is
    # invented here.
    try:
        with socket.create_connection((host, broker_port), timeout=3):
            pass
    except OSError as e:
        raise RuntimeError(unreachable_msg) from e
    if listen():
        state = get('/session/status')
        if not isinstance(state, dict):
            raise RuntimeError('Cannot establish session-idle state; refusing restart')
        busy = [sid for sid, value in state.items() if value.get('type') not in ('idle',)]
        if busy:
            raise RuntimeError(f'{len(busy)} busy/retrying session(s); finish or interrupt them before restarting')
    old = servers()
    # This machine's doctrine is exactly one server on 4096; never kill an
    # unexpected second server just because it also says "opencode serve".
    for pid, start, argv in old:
        if '--port' not in argv or argv[argv.index('--port') + 1] != str(PORT):
            raise RuntimeError(f'Unexpected OpenCode serve PID {pid}; inspect manually')
        print(f'Stopping OpenCode PID {pid} ...', flush=True)
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 15
        while any(p == pid and s == start for p, s, _ in servers()):
            if time.monotonic() >= deadline:
                raise RuntimeError(f'PID {pid} did not exit; no replacement server launched')
            time.sleep(.15)
    # The listener can outlive the PID by a moment (socket close lag; a bun worker draining). Poll instead
    # of checking once: a one-shot check here made every restart a two-run affair ([ap:U655CW], Manager-Session-031).
    deadline = time.monotonic() + 15
    while listen():
        if time.monotonic() >= deadline:
            raise RuntimeError('Port 4096 remains occupied 15 s after the old server exited; no replacement launched')
        time.sleep(.25)
    # Prompt must be synchronized BEFORE the server reads it.
    source = REPO / 'agents/AGENTS.md'
    if source.is_file():
        dest = HOME / '.config/opencode/AGENTS.md'
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(source.read_bytes())
        print('Synced global AGENTS.md.', flush=True)
    # Plugins likewise (Manager-Session-036): opencode.json loads ./plugins/*.ts from ~/.config/opencode at boot,
    # so the repo copies are synced here and a restart IS the install. Copy-only: never deletes an installed file.
    plugin_src = REPO / 'plugins'
    if plugin_src.is_dir():
        plugin_dest = HOME / '.config/opencode/plugins'
        plugin_dest.mkdir(parents=True, exist_ok=True)
        synced = []
        for src in sorted(plugin_src.glob('*.ts')):
            dst = plugin_dest / src.name
            data = src.read_bytes()
            if not dst.is_file() or dst.read_bytes() != data:
                dst.write_bytes(data)
                synced.append(src.name)
        print(f"Synced plugins: {', '.join(synced) if synced else 'already current'}.", flush=True)
    # The cast likewise (Manager-Session-037): every agents/agent/*.md is copied into ~/.config/opencode/agent,
    # so a new or edited cast file needs only a commit and a restart. Copy-only: never deletes an installed file.
    agent_src = REPO / 'agents/agent'
    if agent_src.is_dir():
        agent_dest = HOME / '.config/opencode/agent'
        agent_dest.mkdir(parents=True, exist_ok=True)
        synced = []
        for src in sorted(agent_src.glob('*.md')):
            dst = agent_dest / src.name
            data = src.read_bytes()
            if not dst.is_file() or dst.read_bytes() != data:
                dst.write_bytes(data)
                synced.append(src.name)
        print(f"Synced cast agents: {', '.join(synced) if synced else 'already current'}.", flush=True)
    # The Payload Extension for OpenCode (Manager-Session-054, [ap:NN279Q]): if opencode.json routes Anthropic through
    # the local proxy (provider.anthropic.options.baseURL on 127.0.0.1), make sure the proxy is running BEFORE the
    # server takes its first Anthropic call — otherwise every Claude call fails with connection refused.
    try:
        cfg = json.loads((REPO / 'config/opencode.json').read_text(encoding='utf-8'))
        base = (((cfg.get('provider') or {}).get('anthropic') or {}).get('options') or {}).get('baseURL', '')
    except Exception:  # noqa: BLE001
        base = ''
    if '127.0.0.1' in base or 'localhost' in base:
        proxy_sh = REPO / 'proxy/oc_payload_proxy.sh'
        r = subprocess.run(['bash', str(proxy_sh), 'start'], capture_output=True, text=True)
        print(f"Payload proxy ({base}): {(r.stdout or r.stderr).strip().splitlines()[-1] if (r.stdout or r.stderr).strip() else 'no output'}", flush=True)
        if r.returncode != 0:
            raise RuntimeError(f'payload proxy failed to start; Anthropic calls would fail. See {proxy_sh}')
    child = spawn_server(binary)
    print(f'Launched detached OpenCode PID {child.pid}; log: {LOG}', flush=True)
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise RuntimeError(f'OpenCode exited {child.returncode}; inspect {LOG}')
        try:
            health = get('/global/health', timeout=3)
            if health.get('healthy'):
                break
        except (OSError, ValueError):
            pass
        time.sleep(.3)
    else:
        raise RuntimeError(f'OpenCode HTTP health not ready; inspect {LOG}')
    print(f'OpenCode HTTP: HEALTHY (PID {child.pid}, version {health.get("version")}).', flush=True)
    # In v1.18.30 /session alone does NOT initialize MCP. Explicitly request the
    # MCP surface and report its independent readiness (no model turn/spend).
    print('Initializing/checking MCP servers (fresh uv install may take time) ...', flush=True)
    status = get('/mcp', timeout=120)
    for name, value in status.items():
        print(f'  MCP {name}: {value.get("status", "unknown")}', flush=True)
    if status.get('workflowy', {}).get('status') != 'connected':
        raise RuntimeError('OpenCode is up, but Workflowy MCP is NOT connected. Inspect /mcp and the server log; do not infer broker readiness from HTTP 200.')
    with socket.create_connection((host, broker_port), timeout=3):
        pass
    print(f'Windows destination TCP: reachable ({dest_label}).', flush=True)
    print('MCP connected is separate from browser-tab registration; verify tabs with system.broker.status when needed.', flush=True)
    print('\nREADY. This command returns; the detached server survives closing PowerShell.')
    print('Attach from PowerShell:')
    print(f'wsl bash -lc "opencode attach {BASE}"')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
        print(f'RESTART FAILED / NOT READY: {e}', file=sys.stderr, flush=True)
        sys.exit(1)
