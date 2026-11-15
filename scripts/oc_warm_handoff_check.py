#!/usr/bin/env python3
"""Live check: a warm restart's PTY handoff keeps a session's background shell running, and the shell's completion
notice still reaches its idle owner. Runs on a throwaway OpenCode service (its own config, data, state and cache
homes, its own port and password); the live service, its config, its proxy and its sessions are never touched.

    python3 scripts/oc_warm_handoff_check.py              # the handoff path: the shell must survive and notify
    python3 scripts/oc_warm_handoff_check.py --foreground # a foreground shell in a running turn (a busy worker's test)
    python3 scripts/oc_warm_handoff_check.py --fallback   # today's path (no handoff), for comparison
    OPENCODE_BIN=/path/to/opencode python3 scripts/oc_warm_handoff_check.py   # another binary (an upgrade candidate)

A fake OpenAI-compatible model served here (no provider, no tokens) answers the first turn with one `shell` call,
background=true: a sleep that writes a file when it ends. The session then goes idle, waiting for the notice. The
restart is opencode_server.py's own warm sequence (request_pty_handoff, running_shell_jobs, stop_service_warm,
ensure_service_settings, publish_pty_handoff, `opencode service start`, report_handoff), aimed at the throwaway
through XDG_* and OPENCODE_BASE. Pass (handoff): the shell's process lives through the restart, its file is written,
and the fake model is called again with the shell's completed notice (the idle owner was woken). Prints PASS or FAIL
and exits 0 or 1; --keep leaves the throwaway home for inspection.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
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
                if '<shell id=' in text and text not in found:
                    found.append(text)
        return found


def port_free(port: int) -> bool:
    out = subprocess.run(['ss', '-H', '-ltn', f'sport = :{port}'], capture_output=True, text=True, timeout=10)
    return not out.stdout.strip()


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def wait_for(what: str, test, timeout: float, step: float = 0.5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = test()
        if value:
            return value
        time.sleep(step)
    raise RuntimeError(f'timed out after {timeout:.0f} s waiting for {what}')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--fallback', action='store_true', help="today's path: restart without a handoff")
    parser.add_argument('--foreground', action='store_true',
                        help='a foreground shell in a running turn instead (a test run inside a busy worker)')
    parser.add_argument('--keep', action='store_true', help='keep the throwaway home')
    parser.add_argument('--port', type=int, default=4111)
    parser.add_argument('--model-port', type=int, default=18911)
    args = parser.parse_args()
    for port in (args.port, args.model_port):
        if not port_free(port):
            sys.exit(f'port {port} is busy')
    root = Path(tempfile.mkdtemp(prefix='oc-handoff-check-', dir='/tmp'))
    work = root / 'work'
    work.mkdir()
    done, pidfile = root / 'done.txt', root / 'shell.pid'
    command = f'echo $$ > {pidfile}; sleep {SLEEP_S}; date +%s > {done}; echo probe-finished'
    cfg = root / 'config/opencode'
    cfg.mkdir(parents=True)
    (cfg / 'opencode.json').write_text(json.dumps({
        '$schema': 'https://opencode.ai/config.json', 'model': 'fake/m1', 'compaction': {'auto': False},
        'permissions': [{'action': '*', 'resource': '*', 'effect': 'allow'}],
        'providers': {'fake': {'name': 'Fake', 'package': '@ai-sdk/openai-compatible',
                               'settings': {'baseURL': f'http://127.0.0.1:{args.model_port}/v1', 'apiKey': 'fake'},
                               'models': {'m1': {'name': 'Fake M1', 'limit': {'context': 100000, 'output': 4096},
                                                 'capabilities': {'tools': True, 'input': ['text'],
                                                                  'output': ['text']}}}}}}))
    os.environ.update(XDG_CONFIG_HOME=str(root / 'config'), XDG_DATA_HOME=str(root / 'data'),
                      XDG_STATE_HOME=str(root / 'state'), XDG_CACHE_HOME=str(root / 'cache'),
                      OPENCODE_DISABLE_MODELS_FETCH='1', OPENCODE_SERVICE_PORT=str(args.port),
                      OPENCODE_BASE=f'http://127.0.0.1:{args.port}')
    for name in ('OPENCODE_PASSWORD', 'OPENCODE_SERVER_PASSWORD', 'OPENCODE_PTY_HANDOFF'):
        os.environ.pop(name, None)
    sys.path.insert(0, str(HERE))
    import opencode_server as server  # after the overrides: oc_client reads OPENCODE_BASE at import
    if os.environ.get('OPENCODE_BIN'):
        server.BINARY = Path(os.environ['OPENCODE_BIN'])
    binary = str(server.BINARY)
    fake = FakeModel(args.model_port, command, background=not args.foreground)
    ok = False
    try:
        for key, value in (('port', str(args.port)), ('hostname', '127.0.0.1')):
            subprocess.run([binary, 'service', 'set', key, value], check=True, capture_output=True, timeout=60)
        started = subprocess.run([binary, 'service', 'start'], capture_output=True, text=True, timeout=120)
        log(f'throwaway service: {started.stdout.strip() or started.stderr.strip()[:300]} (home {root})')
        os.environ['OPENCODE_PASSWORD'] = json.loads((cfg / 'service.json').read_text())['password']
        from oc_client import oc_create_session, oc_get, oc_info, oc_prompt
        old_pid = int(oc_info()['pid'])
        log(f'OpenCode {oc_info().get("version")} pid {old_pid}')
        code, session = oc_create_session(title='handoff probe', model={'providerID': 'fake', 'id': 'm1'},
                                          directory=str(work))
        if code != 200:
            raise RuntimeError(f'session create: HTTP {code} {session}')
        sid = session['id']
        oc_prompt(sid, MARKER)
        shell_pid = int(wait_for('the shell to start', lambda: pidfile.is_file() and pidfile.read_text().strip(), 60))
        if args.foreground:
            busy = sid in (oc_get('/api/session/active') or {})
            log(f'session {sid} {"busy" if busy else "NOT busy"} in a foreground shell call (pid {shell_pid})')
        else:
            wait_for('the session to go idle', lambda: sid not in (oc_get('/api/session/active') or {}), 60)
            log(f'session {sid} idle; background shell pid {shell_pid} running')
        log(f'running shell jobs {sorted(server.running_shell_jobs())}')

        # opencode_server.main()'s warm sequence, step for step.
        t0 = time.monotonic()
        record, why = (None, '--fallback') if args.fallback else server.request_pty_handoff(old_pid)
        handed = server.running_shell_jobs() if record else set()
        if record:
            left = (record['expiresAt'] - time.time() * 1000) / 1000
            log(f'handoff prepared: ticket valid {left:.0f} s, daemon dir {record["handoff"]["directory"]}')
        else:
            log(f'no handoff: {why}')
        server.stop_service_warm(old_pid)
        log(f'old server exited after {time.monotonic() - t0:.1f} s; shell alive: {alive(shell_pid)}')
        server.ensure_service_settings()
        if record and (failed := server.publish_pty_handoff(record)):
            log(f'ticket not published: {failed}')
            record = None
        started = subprocess.run([binary, 'service', 'start'], capture_output=True, text=True, timeout=120)
        new_pid = int(wait_for('a new server', lambda: (server.service_pid() or 0) not in (0, old_pid) and
                               server.service_pid(), 60))
        log(f'new server pid {new_pid} after {time.monotonic() - t0:.1f} s; shell alive: {alive(shell_pid)}')
        if record:
            server.report_handoff(handed)
        survived = alive(shell_pid)
        if args.fallback:
            ok = not survived
            log(f'fallback: the shell was {"cancelled, as today" if ok else "NOT cancelled"}')
        else:
            wait_for('the shell to finish', done.is_file, SLEEP_S + 60)
            log(f'the shell finished and wrote {done.name}')
            notice = wait_for('the completion notice to reach the model',
                              lambda: [n for n in fake.notices() if 'state="completed"' in n], 60)
            log(f'the idle owner was woken with: {notice[0][:160]!r}')
            ok = survived
        held = [m for m in fake.notices() if 'state="cancelled"' in m]
        if held:
            log(f'cancelled notices the model saw: {len(held)}')
        print(('PASS' if ok else 'FAIL') + (' (fallback)' if args.fallback else ' (handoff)'), flush=True)
        return 0 if ok else 1
    except Exception as e:  # noqa: BLE001
        print(f'FAIL: {e}', flush=True)
        return 1
    finally:
        subprocess.run([binary, 'service', 'stop'], capture_output=True, timeout=60)
        fake.server.shutdown()
        try:
            pid = int(pidfile.read_text().strip())
            if alive(pid):
                os.kill(pid, 15)
        except (OSError, ValueError):
            pass
        if args.keep:
            log(f'kept {root}')
        else:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
