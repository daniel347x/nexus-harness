#!/usr/bin/env python3
"""Live check: a restart's PTY handoff keeps a session's background shell running, and the shell's completion notice
still reaches its idle owner. Runs on a throwaway OpenCode service isolated under `HOME=<tempdir>` (its own config,
data, state and cache homes, its own port and generated password); the live service, its config, its proxy and its
sessions are never touched.

    python3 scripts/oc_warm_handoff_check.py              # --warm's handoff path: the shell must survive and notify
    python3 scripts/oc_warm_handoff_check.py --foreground # a foreground shell in a running turn (a busy worker's test)
    python3 scripts/oc_warm_handoff_check.py --guarded    # the planned (warm=False) restart: an idle owner's shell
    python3 scripts/oc_warm_handoff_check.py --fallback   # restart without a handoff, for comparison
    python3 scripts/oc_warm_handoff_check.py --reload     # a config reload (--activate's POST /api/location/reload)
    python3 scripts/oc_warm_handoff_check.py --opencode-bin /path/to/opencode  # test another binary
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from claude_headless import close_task  # noqa: E402
from engine.state.process import capture_witness, read_process  # noqa: E402

MARKER = 'HANDOFF-PROBE-START'
SLEEP_S = 40


def log(msg: str) -> None:
    print(f'[{time.strftime("%H:%M:%S")}] {msg}', flush=True)


def flat(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return ' '.join(flat(part.get('text', '')) if isinstance(part, dict) else str(part) for part in content)
    return ''


class FakeModel:
    """One OpenAI chat-completions endpoint: the probe turn gets a background shell call, everything else 'ack'."""

    def __init__(self, port: int, command: str, background: bool = True):
        self.requests: list[dict] = []
        self.command = command
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
                model.requests.append(body)
                tools = [((t or {}).get('function') or {}).get('name') for t in body.get('tools') or []]
                messages = body.get('messages') or []
                called = any(m.get('role') == 'tool' or m.get('tool_calls') for m in messages)
                if 'shell' in tools and not called and any(MARKER in flat(m.get('content')) for m in messages):
                    args = json.dumps({'command': model.command, 'description': 'handoff probe sleep',
                                       **({'background': True} if background else {'timeout': 600000})})
                    reply = {'role': 'assistant', 'content': None, 'tool_calls': [
                        {'index': 0, 'id': 'call_probe1', 'type': 'function',
                         'function': {'name': 'shell', 'arguments': args}}]}
                    finish = 'tool_calls'
                else:
                    reply, finish = {'role': 'assistant', 'content': 'ack'}, 'stop'
                usage = {'prompt_tokens': 10, 'completion_tokens': 2, 'total_tokens': 12}
                base = {'id': f'chatcmpl-{len(model.requests)}', 'created': int(time.time()), 'model': 'm1'}
                if body.get('stream'):
                    chunks = [dict(base, object='chat.completion.chunk',
                                   choices=[{'index': 0, 'delta': reply, 'finish_reason': None}]),
                              dict(base, object='chat.completion.chunk',
                                   choices=[{'index': 0, 'delta': {}, 'finish_reason': finish}], usage=usage)]
                    data = b''.join(b'data: ' + json.dumps(c).encode() + b'\n\n' for c in chunks) + b'data: [DONE]\n\n'
                    kind = 'text/event-stream'
                else:
                    message = {k: v for k, v in reply.items() if k != 'tool_calls'} | (
                        {'tool_calls': [{k: v for k, v in c.items() if k != 'index'} for c in reply['tool_calls']]}
                        if reply.get('tool_calls') else {})
                    data = json.dumps(dict(base, object='chat.completion', usage=usage, choices=[
                        {'index': 0, 'message': message, 'finish_reason': finish}])).encode()
                    kind = 'application/json'
                self.send_response(200)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def notices(self) -> list[str]:
        """Background-shell notices the model has been shown (any request after the probe's own tool call)."""
        found = []
        for body in self.requests:
            for m in body.get('messages') or []:
                text = flat(m.get('content'))
                if ('<shell id=' in text or '<background-result kind="shell" id=' in text) and text not in found:
                    found.append(text)
        return found

    def tool_results(self, text: str) -> list[str]:
        """Shell results returned to the turn itself (a foreground call that finished in place) containing `text`."""
        return [flat(m.get('content')) for body in self.requests for m in body.get('messages') or []
                if m.get('role') == 'tool' and text in flat(m.get('content'))]


def port_free(port: int) -> bool:
    out = subprocess.run(['ss', '-H', '-ltn', f'sport = :{port}'], capture_output=True, text=True, timeout=10)
    return not out.stdout.strip()


def witness_alive(witness: dict) -> bool:
    """Judge liveness strictly via I-9 `read_process`; raises visibly on `not known`."""
    state = read_process(witness['pid'], witness['pid_start'], witness['boot_id'])
    if state == 'alive':
        return True
    if state == 'gone':
        return False
    raise RuntimeError(f"I-9 read_process returned 'not known' for pid {witness.get('pid')}")


def stop_witness(witness: dict | None) -> None:
    """Terminate a probe shell via verified pidfd + SIGTERM; never sends raw PID signals."""
    if not witness:
        return
    state, fd = close_task.open_verified_pidfd(witness['pid'], witness['pid_start'], witness['boot_id'])
    if state != 'alive' or fd is None:
        return
    try:
        try:
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        except ProcessLookupError:
            pass
    finally:
        os.close(fd)


def environ_of(pid: int) -> dict[str, str]:
    raw = Path(f'/proc/{pid}/environ').read_bytes().decode(errors='replace')
    return dict(item.split('=', 1) for item in raw.split('\0') if '=' in item)


def clean_environment(new_pid: int, planted: dict[str, str], keep: dict[str, str],
                      registered: tuple[str, str]) -> bool:
    """The new server carries none of the values planted in the caller, keeps the built values, and has registered env."""
    new = environ_of(new_pid)
    leaked = sorted(name for name, value in [*planted.items(), ('OC_ENV_CHECK_KEPT', 'kept')] if new.get(name) == value)
    missing = sorted(name for name, value in keep.items() if new.get(name) != value)
    name, value = registered
    log(f'environment: the new server pid {new_pid} carries {", ".join(leaked) or "none"} of the '
        f'{len(planted)} planted name(s) and the marker; kept {", ".join(keep) if not missing else "all but " + ", ".join(missing)}; '
        f'{name} is the registered one: {new.get(name) == value}')
    return not leaked and not missing and new.get(name) == value


def wait_for(what: str, test, timeout: float, step: float = 0.5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = test()
        if value:
            return value
        time.sleep(step)
    raise RuntimeError(f'timed out after {timeout:.0f} s waiting for {what}')


# @beacon[
#   id=oc-warm-handoff-check@main,
#   slice_labels=opc-pty,opc-runtime-compat,
#   kind=ast,
#   comment=Run the isolated warm-handoff proof under HOME=tempdir with I-9 witness liveness (capture_witness + read_process), verified pidfd cleanup, zero relationship metadata stamps, and zero forbidden env overrides; verify planted runtime/session names are absent while built and registered values survive.,
# ]
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--fallback', action='store_true', help='restart without a handoff')
    parser.add_argument('--foreground', action='store_true',
                        help='a foreground shell in a running turn instead (a test run inside a busy worker)')
    parser.add_argument('--guarded', action='store_true', help='planned (warm=False) restart instead of --warm')
    parser.add_argument('--reload', action='store_true', help='a config reload instead of a restart')
    parser.add_argument('--keep', action='store_true', help='keep the throwaway home')
    parser.add_argument('--port', type=int, default=4111)
    parser.add_argument('--model-port', type=int, default=18911)
    parser.add_argument('--opencode-bin', default=None, help='path to an alternate opencode binary')
    args = parser.parse_args()
    if args.guarded and args.foreground:
        parser.error('--guarded takes no --foreground')
    if args.reload and (args.guarded or args.fallback):
        parser.error('--reload restarts nothing: it takes no --guarded or --fallback')
    for port in (args.port, args.model_port):
        if not port_free(port):
            sys.exit(f'port {port} is busy')
    root = Path(tempfile.mkdtemp(prefix='oc-handoff-check-', dir='/tmp'))
    work = root / 'work'
    work.mkdir()
    done, pidfile = root / 'done.txt', root / 'shell.pid'
    command = f'echo $$ > {pidfile}; sleep {SLEEP_S}; date +%s > {done}; echo probe-finished'
    cfg = root / '.config' / 'opencode'
    cfg.mkdir(parents=True)
    (cfg / 'opencode.json').write_text(json.dumps({
        '$schema': 'https://opencode.ai/config.json', 'model': 'fake/m1', 'compaction': {'auto': False},
        'permissions': [{'action': '*', 'resource': '*', 'effect': 'allow'}],
        'providers': {'fake': {'name': 'Fake', 'package': '@ai-sdk/openai-compatible',
                               'settings': {'baseURL': f'http://127.0.0.1:{args.model_port}/v1', 'apiKey': 'fake'},
                               'models': {'m1': {'name': 'Fake M1', 'limit': {'context': 100000, 'output': 4096},
                                                 'capabilities': {'tools': True, 'input': ['text'],
                                                                  'output': ['text']}}}}}}))

    import opencode_server as server
    import service_env
    import native_surface
    import tomllib

    if args.opencode_bin:
        server.BINARY = Path(args.opencode_bin)
    binary = str(server.BINARY)

    throwaway_extra = {
        'HOME': str(root),
        'XDG_CONFIG_HOME': str(root / '.config'),
        'XDG_DATA_HOME': str(root / '.local' / 'share'),
        'XDG_CACHE_HOME': str(root / '.cache'),
        'OPENCODE_DISABLE_MODELS_FETCH': '1',
    }
    server.HOME = root
    server.CONFIG_HOME = cfg
    server.PORT = args.port
    # The restart sets the service's port, and reads the new server back, at the tracked origin
    # (transport_routes.opencode_base, read at the act by opencode_server and oc_client): point it at the throwaway
    # through a copy of the routes file, or the restart would move the throwaway onto the live service's port.
    import transport_routes
    routes = json.loads(transport_routes.DATA_PATH.read_text(encoding='utf-8'))
    routes['opencode_base'] = f'http://127.0.0.1:{args.port}'
    (root / 'transport_routes.json').write_text(json.dumps(routes), encoding='utf-8')
    transport_routes.DATA_PATH = root / 'transport_routes.json'

    document = tomllib.loads(native_surface.CONFIG_PATH.read_text(encoding='utf-8'))
    identity = {f'{prefix}PROBE': f'fake-{prefix.lower()}probe'
                for table in document['runtime'].values() for prefix in table['env_prefixes']}
    for runtime in native_surface.RUNTIMES:
        identity.update({name: f'fake-{name.lower()}' for name in native_surface.names(runtime, 'env', 'session')})

    dirty_start_env = {
        **os.environ,
        **throwaway_extra,
        **identity,
        'OC_ENV_CHECK_KEPT': 'kept',
        'UV_PROJECT_ENVIRONMENT': '.venv-caller',
    }
    dirty_start_env.pop('OPENCODE_PTY_HANDOFF', None)

    server.service_built = lambda: service_env.service_environment('opencode', extra=throwaway_extra)
    keep = {name: value for name, value in server.service_built().env.items()
            if name in ('PATH', 'HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME')}
    registered = ('UV_PROJECT_ENVIRONMENT', server.SERVICE_ENV['UV_PROJECT_ENVIRONMENT'])
    env_ok = True
    fake = FakeModel(args.model_port, command, background=not args.foreground)
    ok = False
    shell_witness: dict | None = None
    base_url = f'http://127.0.0.1:{args.port}'
    try:
        for key, value in (('port', str(args.port)), ('hostname', '127.0.0.1')):
            subprocess.run([binary, 'service', 'set', key, value], check=True, capture_output=True,
                           timeout=60, env=dirty_start_env)
        started = subprocess.run([binary, 'service', 'start'], capture_output=True, text=True,
                                 timeout=120, env=dirty_start_env)
        log(f'throwaway service: {started.stdout.strip() or started.stderr.strip()[:300]} (home {root})')
        password = json.loads((cfg / 'service.json').read_text(encoding='utf-8'))['password']

        def t_get(path: str, timeout: float = 20.0):
            return server.http_get(base_url, path, password, timeout=timeout)

        def t_post(path: str, payload: dict | None = None, timeout: float = 20.0):
            return server.http_post(base_url, path, password, payload, timeout=timeout)

        def t_call(method: str, path: str, body: dict | None = None, timeout: float = 20.0):
            if method == 'GET':
                return t_get(path, timeout=timeout)
            return t_post(path, body, timeout=timeout)

        server.oc_info = lambda: t_get('/api/info', timeout=20.0)
        server.oc_get = t_get
        server.oc_call = t_call

        info = t_get('/api/info')
        old_pid = int(info['pid'])
        log(f'OpenCode {info.get("version")} pid {old_pid}')
        session = t_post('/api/session', {
            'title': 'handoff probe',
            'model': {'providerID': 'fake', 'id': 'm1'},
            'location': {'directory': str(work)},
        })
        sid = session['id']
        t_post(f'/api/session/{sid}/prompt', {'text': MARKER})
        shell_pid = int(wait_for('the shell to start', lambda: pidfile.is_file() and pidfile.read_text().strip(), 60))
        shell_witness = capture_witness(shell_pid)
        if shell_witness is None:
            raise RuntimeError(f'cannot capture I-9 process witness for probe shell pid {shell_pid}')
        shell_env = environ_of(shell_pid)
        log(f'the shell (old server) has OPENCODE_SESSION_ID={shell_env.get("OPENCODE_SESSION_ID")} (session {sid}) and '
            f'AI_AGENT={shell_env.get("AI_AGENT")}: OpenCode sets the first per shell, the second only when none is '
            'inherited')
        if args.foreground:
            busy = sid in (t_get('/api/session/active') or {})
            log(f'session {sid} {"busy" if busy else "NOT busy"} in a foreground shell call (pid {shell_pid})')
        else:
            wait_for('the session to go idle', lambda: sid not in (t_get('/api/session/active') or {}), 60)
            log(f'session {sid} idle; background shell pid {shell_pid} running')
        log(f'running shell jobs {sorted(server.running_shell_jobs())}')

        t0 = time.monotonic()
        if args.reload:
            t_post('/api/location/reload', {})
            log(f'config reload done after {time.monotonic() - t0:.1f} s; shell alive: {witness_alive(shell_witness)}; '
                f'running shell jobs {sorted(server.running_shell_jobs())}')
        else:
            asked, stop = server.request_pty_handoff, server.stop_service_warm

            def request(pid):
                record, why = (None, '--fallback') if args.fallback else asked(pid)
                if record:
                    left = (record['expiresAt'] - time.time() * 1000) / 1000
                    log(f'handoff prepared: ticket valid {left:.0f} s, daemon dir {record["handoff"]["directory"]}')
                return record, why

            def stopped(pid, label):
                stop(pid, label)
                log(f'old server exited after {time.monotonic() - t0:.1f} s; shell alive: {witness_alive(shell_witness)}')

            server.request_pty_handoff, server.stop_service_warm = request, stopped
            def start_throwaway():
                """The isolated check's native starter, never the production unit."""
                result = subprocess.run([binary, 'service', 'start'], capture_output=True, text=True,
                                        timeout=120, env=server.service_env())
                if result.returncode != 0:
                    raise RuntimeError(f'throwaway service start failed: {(result.stderr or result.stdout).strip()}')
                return server.service_pid()

            new_pid, handed = server.replace_service(old_pid, warm=not args.guarded, cfg={}, start_fn=start_throwaway)
            log(f'new server pid {new_pid} after {time.monotonic() - t0:.1f} s; shell alive: {witness_alive(shell_witness)}')
            env_ok = clean_environment(new_pid, identity, keep, registered)
            if handed is not None:
                server.report_handoff(handed)
        survived = witness_alive(shell_witness)
        if args.fallback:
            ok = not survived
            log(f'fallback: the shell was {"cancelled, as expected" if ok else "NOT cancelled"}')
        else:
            wait_for('the shell to finish', done.is_file, SLEEP_S + 60)
            log(f'the shell finished and wrote {done.name}')
            notice = wait_for('the completion notice to reach the model',
                              lambda: [n for n in fake.notices() if 'state="completed"' in n] or (
                                  fake.tool_results('probe-finished') if args.foreground else []), 60)
            log(f'the owner was given: {notice[0][:160]!r}')
            ok = survived
        held = [m for m in fake.notices() if 'state="cancelled"' in m]
        if held:
            log(f'cancelled notices the model saw: {len(held)}')
        mode = ('reload' if args.reload else ('guarded ' if args.guarded else 'warm ') + (
            'fallback' if args.fallback else 'handoff')) + (', foreground' if args.foreground else '')
        if not env_ok:
            log('the new server did not start in the clean environment')
        ok = ok and env_ok
        print(('PASS' if ok else 'FAIL') + f' ({mode}{"" if args.reload else ", clean environment"})', flush=True)
        return 0 if ok else 1
    except Exception as e:  # noqa: BLE001
        print(f'FAIL: {e}', flush=True)
        return 1
    finally:
        subprocess.run([binary, 'service', 'stop'], capture_output=True, timeout=60,
                       env={**os.environ, **throwaway_extra})
        fake.server.shutdown()
        stop_witness(shell_witness)
        if args.keep:
            log(f'kept {root}')
        else:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
