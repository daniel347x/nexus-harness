#!/usr/bin/env python3
"""oc_tripwire_drill.py — `oc.sh tripwire drill`: the sentinel tripwire end to end, touching nothing real.

The watcher runs from this checkout against a drill config. Its process universe is the drill's own tree (scope_pid),
its timers are a dry run, its Claude host and OpenCode server are fakes the drill starts, and it sends no steer.
Test sentinels sit on ext4 (/tmp/opencode/sentinel-tripwire-drill/RUN) and on /mnt/e (the scratch folder). The
trip MOVES a test sentinel aside, never deletes one. A dummy tree stands in for the agents, the services and the
deleters; nothing in it deletes anything. The E: phase runs a real Windows watcher, oc_tripwire_watch.ps1, on the
drill's own config and files (C:\\tmp\\sentinel-tripwire\\RUN), its trip command the drill's, never the live one.
--popup shows the real pop-up once (the first E: trip), titled DRILL. It proves: move → freeze time; who was
frozen, exempted and named; the interrupts; the messages; that resume restores it all; and that an E: move, from WSL
and from Windows, trips the halt through the Windows watcher.
"""
from __future__ import annotations

import base64
import http.server
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import oc_tripwire as tw  # noqa: E402

PY = '/usr/bin/python3'
SCRATCH = os.environ.get('OC_TRIPWIRE_DRILL_DIR',
                         '/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/sentinel-tripwire/drill')
EXT4 = os.environ.get('OC_TRIPWIRE_DRILL_EXT4', '/tmp/opencode/sentinel-tripwire-drill')
WINDIR = os.environ.get('OC_TRIPWIRE_DRILL_WINDIR', '/mnt/c/tmp/sentinel-tripwire')   # the Windows watcher's drill files
PASSWORD = 'drill-password'
SLEEPER = '''import json, os, subprocess, sys, time
spec = json.load(open(sys.argv[1]))
os.chdir(spec.get('cwd') or '/')
held = [os.open(d, os.O_RDONLY | os.O_DIRECTORY) for d in spec.get('hold', [])]
for child in spec.get('children', []):
    subprocess.Popen([child['argv0'], '-I', child['script'], child['spec'], *child.get('extra', [])],
                     executable='/usr/bin/python3', stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
with open(spec['pidfile'] + '.tmp', 'w') as f:
    f.write(str(os.getpid()))
os.replace(spec['pidfile'] + '.tmp', spec['pidfile'])
while True:
    time.sleep(3600)
'''
SCRIPTS = ('sleeper.py', 'claude_host.py', 'claude_context_mcp.py', 'oc_payload_proxy.py', 'server.py', 'oc_history.py')
DRILL_PROCESSES = {
    'sessions': [{'name': 'claude session', 'exe': 'claude'},
                 {'name': 'opencode server', 'exe': 'opencode', 'args': ['serve']}],
    'services': [{'name': 'claude host', 'exe': 'python*', 'args': ['/drill-bin/claude_host.py']},
                 {'name': 'payload proxy', 'exe': 'python*', 'args': ['/drill-bin/oc_payload_proxy.py']},
                 {'name': 'manager app', 'exe': 'python*', 'args': ['/drill-bin/server.py']}],
    'session_exempt': [{'name': 'claude context mcp', 'exe': 'python*', 'args': ['/drill-bin/claude_context_mcp.py']}],
    'service_work': [{'name': 'history sweep', 'under': 'manager app', 'args': ['/drill-bin/oc_history.py', 'sweep']}],
}
EXPECT_FROZEN = ('tool_bash', 'tool_sleep', 'oc_shell', 'deleter', 'sweep', 'escaped')
EXPECT_RUNNING = ('host', 'session', 'ctxmcp', 'ocserve', 'proxy', 'app', 'app_poll', 'bystander')


def toml_value(v) -> str:
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return json.dumps(v)
    if isinstance(v, list):
        return '[' + ', '.join(toml_value(x) for x in v) + ']'
    if isinstance(v, dict):
        return '{ ' + ', '.join(f'{k} = {toml_value(x)}' for k, x in v.items()) + ' }'
    raise TypeError(type(v))


class FakeHost(threading.Thread):
    """The Claude host's wire format on a drill socket: `list` (one busy, one idle session) and `interrupt`."""

    def __init__(self, path: str, busy_pid: int):
        super().__init__(daemon=True)
        self.path, self.busy_pid, self.calls = path, busy_pid, []
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(path)
        self.sock.listen(8)

    def rows(self):
        base = {'owner': 'host', 'state': 'ready', 'generation': 1, 'role': 'worker'}
        return [{**base, 'execution_id': 'cc-drill-busy', 'pid': self.busy_pid, 'native_session_state': 'running',
                 'primary_turn_open': True, 'labels': {'program': '[ap:DRILL]', 'title': 'drill busy session'}},
                {**base, 'execution_id': 'cc-drill-idle', 'pid': None, 'native_session_state': 'idle',
                 'primary_turn_open': False, 'labels': {'title': 'drill idle session'}}]

    def run(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                try:
                    n = struct.unpack('!Q', conn.recv(8, socket.MSG_WAITALL))[0]
                    req = json.loads(conn.recv(n, socket.MSG_WAITALL))
                    self.calls.append(req)
                    if req['method'] == 'list':
                        result = {'records': self.rows(), 'has_more': False, 'cursor': None}
                    elif req['method'] == 'interrupt':
                        result = {'state': 'replied', 'request_id': f"drill-{len(self.calls)}"}
                    else:
                        raise ValueError('unknown method')
                    reply = {'ok': True, 'result': result}
                except Exception as error:  # noqa: BLE001
                    reply = {'ok': False, 'error': type(error).__name__, 'message': str(error)}
                data = json.dumps(reply).encode()
                conn.sendall(struct.pack('!Q', len(data)) + data)


def fake_opencode() -> tuple[http.server.ThreadingHTTPServer, list]:
    calls: list = []
    want = 'Basic ' + base64.b64encode(f'opencode:{PASSWORD}'.encode()).decode()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            calls.append(('GET', self.path, self.headers.get('Authorization') == want))
            if self.headers.get('Authorization') != want:
                return self.reply(401, {'error': 'auth'})
            self.reply(200, {'ses_drillbusy': {'status': 'busy'}} if self.path == '/api/session/active' else {})

        def do_POST(self):
            calls.append(('POST', self.path, self.headers.get('Authorization') == want))
            self.reply(200 if self.headers.get('Authorization') == want else 401, {})

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, calls


def state_of(pid: int) -> str:
    p = tw.read_proc(pid)
    return p.state if p else 'GONE'


def wait_for(predicate, timeout: float, step: float = 0.05):
    end = time.time() + timeout
    while time.time() < end:
        value = predicate()
        if value:
            return value
        time.sleep(step)
    return None


# @beacon[
#   id=oc-tripwire@drill,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=`oc.sh tripwire drill`: builds test sentinels (ext4 and /mnt/e), a fake Claude host and OpenCode server and a dummy agent/service/deleter tree, runs the real watcher from this checkout scoped to that tree, trips it by MOVING a sentinel aside, then checks move→freeze time, frozen/exempt/named, interrupts, both messages (drill and real-trip sample), the History halt flag, resume (refusal, then --kill-culprits); then the E: phase: a real Windows watcher on the drill's own config sees a move made from WSL and one made in Windows, each freezing the dummy tree and naming the E: deleter, with resume --force and --kill-culprits. Writes report.json/md; deletes nothing.,
# ]
def main(popup_once: bool = False) -> int:
    run = tw.stamp()
    ext4 = os.path.join(EXT4, run)
    edir = os.path.join(SCRATCH, run)
    home = os.path.join(ext4, 'home')
    folders = [home, os.path.join(home, '.config'), os.path.join(home, '.ssh')]
    efolder = os.path.join(edir, 'e-repo')
    for d in folders + [efolder, os.path.join(ext4, 'aside'), os.path.join(edir, 'aside'), os.path.join(edir, 'specs'),
                        os.path.join(edir, 'pids'), os.path.join(ext4, 'state'), os.path.join(edir, 'drill-bin')]:
        os.makedirs(d, exist_ok=True)
    bindir = os.path.join(edir, 'drill-bin')
    for name in SCRIPTS:
        with open(os.path.join(bindir, name), 'w') as f:
            f.write(SLEEPER)
    report: dict = {'run': run, 'ext4': ext4, 'scratch': edir, 'checks': {}}

    def spec(role, cwd='/', hold=(), children=()):
        path = os.path.join(edir, 'specs', role + '.json')
        with open(path, 'w') as f:
            json.dump({'cwd': cwd, 'hold': list(hold), 'children': list(children),
                       'pidfile': os.path.join(edir, 'pids', role)}, f)
        return path

    def child(role, argv0, script, extra=(), **kw):
        return {'argv0': argv0, 'script': os.path.join(bindir, script), 'spec': spec(role, **kw), 'extra': list(extra)}

    tool_sleep = child('tool_sleep', 'sleep', 'sleeper.py')
    tool_bash = child('tool_bash', 'bash', 'sleeper.py', children=[tool_sleep])
    ctxmcp = child('ctxmcp', 'python3', 'claude_context_mcp.py')
    session = child('session', 'claude', 'sleeper.py', children=[ctxmcp, tool_bash])
    deleter = child('deleter', 'rm', 'sleeper.py', extra=['-rf', home], cwd=folders[1], hold=[folders[1]])
    oc_shell = child('oc_shell', 'bash', 'sleeper.py', children=[deleter])
    sweep = child('sweep', 'python3', 'oc_history.py', extra=['sweep'])
    app_poll = child('app_poll', 'bash', 'sleeper.py')
    top = {
        'host': child('host', 'python3', 'claude_host.py', children=[session]),
        'ocserve': child('ocserve', 'opencode', 'sleeper.py', extra=['serve'], children=[oc_shell]),
        'proxy': child('proxy', 'python3', 'oc_payload_proxy.py'),
        'app': child('app', 'python3', 'server.py', children=[app_poll, sweep]),
        'escaped': child('escaped', 'rm', 'sleeper.py', extra=['-r', folders[2]]),
        'bystander': child('bystander', 'sleep', 'sleeper.py', cwd='/tmp'),
    }
    started = []
    for role, c in top.items():
        started.append(subprocess.Popen([c['argv0'], '-I', c['script'], c['spec'], *c['extra']], executable=PY,
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    roles = EXPECT_FROZEN + EXPECT_RUNNING
    pids = wait_for(lambda: {r: int(open(os.path.join(edir, 'pids', r)).read()) for r in roles}
                    if all(os.path.exists(os.path.join(edir, 'pids', r)) for r in roles) else None, 20)
    if not pids:
        print('drill: the dummy tree did not come up')
        return 1
    report['pids'] = pids
    host = FakeHost(os.path.join(ext4, 'host.sock'), pids['session'])
    host.start()
    server, oc_calls = fake_opencode()
    for folder in folders:
        with open(os.path.join(folder, tw.SENTINEL_NAME), 'w') as f:
            f.write(tw.SENTINEL_TEXT)
    esentinel = os.path.join(efolder, tw.WINDOWS_SENTINEL_NAME)
    with open(esentinel, 'w') as f:
        f.write(tw.SENTINEL_TEXT)
    wdir = os.path.join(WINDIR, run)
    config = os.path.join(edir, 'drill.toml')
    lines = [f'mode = "halt"', f'sentinel_name = "{tw.SENTINEL_NAME}"', f'user = "{os.environ.get("USER", "daniel347x")}"',
             f'repo = {json.dumps(os.path.dirname(HERE))}', f'state_dir = {json.dumps(os.path.join(ext4, "state"))}',
             f'folders = {toml_value(folders)}', f'windows_folders = {toml_value([efolder])}',
             f'windows_dir = {json.dumps(wdir)}', f'trip_script = {json.dumps(os.path.join(HERE, "oc_tripwire.py"))}',
             'trip_as_root = false', f'distro = {json.dumps(os.environ.get("WSL_DISTRO_NAME") or "Ubuntu")}',
             f'claude_socket = {json.dumps(host.path)}',
             f'opencode_base = "http://127.0.0.1:{server.server_address[1]}"', '', '[processes]']
    lines += [f'{k} = {toml_value(v)}' for k, v in DRILL_PROCESSES.items()]
    lines += ['', '[drill]', f'scope_pid = {os.getpid()}', 'popup = false',
              f'opencode_password = "{PASSWORD}"']
    with open(config, 'w') as f:
        f.write('\n'.join(lines) + '\n')
    cfg = tw.load_config(config)
    watcher = subprocess.Popen([PY, '-I', os.path.join(HERE, 'oc_tripwire.py'), '--config', config, 'watch'],
                               stdout=subprocess.DEVNULL, stderr=open(os.path.join(edir, 'watcher.stderr'), 'w'))
    armed_path = os.path.join(cfg.state_dir, 'armed.json')
    armed = wait_for(lambda: tw.read_json(armed_path), 10)
    report['armed'] = armed
    report['checks']['armed: every sentinel present and folder watched'] = bool(armed) and all(
        r['present'] and r['folder_watched'] for r in armed['sentinels'])
    time.sleep(0.5)

    # --- the trip: move the ext4 test sentinel aside (never delete)
    src = os.path.join(folders[1], tw.SENTINEL_NAME)
    t_move = time.time()
    os.rename(src, os.path.join(ext4, 'aside', tw.SENTINEL_NAME + '.moved'))
    incidents = os.path.join(cfg.state_dir, 'incidents')
    record = wait_for(lambda: next((os.path.join(incidents, n) for n in os.listdir(incidents) if n.endswith('.json')),
                                   None), 10, 0.01)
    incident = wait_for(lambda: (lambda d: d if d and d.get('aftermath_done') else None)(tw.read_json(record)), 60, 0.1)
    if not incident:
        print('drill: no incident recorded')
        return 1
    report['move_to_event_ms'] = round((incident['trips'][0]['at_epoch'] - t_move) * 1000, 1)
    report['move_to_frozen_ms'] = round((incident['freeze_done_epoch'] - t_move) * 1000, 1)
    states = {r: state_of(p) for r, p in pids.items()}
    report['states_after_trip'] = states
    c = report['checks']
    c['move → frozen under 1000 ms'] = report['move_to_frozen_ms'] < 1000
    c['frozen: tool trees, the OpenCode shell and deleter, History sweep, the escaped deleter'] = all(
        states[r] == 'T' for r in EXPECT_FROZEN)
    c['exempt and running: host, sessions, context MCP, OpenCode server, proxy, App, its poll, bystander'] = all(
        states[r] != 'T' for r in EXPECT_RUNNING)
    c['watcher itself not frozen'] = state_of(watcher.pid) != 'T'
    culprits = incident.get('culprits') or []
    report['culprits'] = culprits
    c['culprit named: the dummy deleter (rm -rf, cwd and open dir handle in the folder)'] = bool(
        culprits) and culprits[0]['pid'] == pids['deleter']
    c['the escaped deleter is named too'] = any(x['pid'] == pids['escaped'] for x in culprits)
    inter = incident.get('interrupts') or {}
    claude_ids = [x['execution_id'] for x in (inter.get('claude') or {}).get('interrupted') or []]
    c['Claude: the busy turn interrupted through the host, the idle one not'] = claude_ids == ['cc-drill-busy']
    c['OpenCode: the busy session interrupted with the cached password'] = any(
        m == 'POST' and p == '/api/session/ses_drillbusy/interrupt' and ok for m, p, ok in oc_calls)
    timers = incident.get('timers') or {}
    report['timer_dry_run'] = timers.get('commands')
    c['timers: dry run only, nothing stopped'] = not timers.get('stopped') and not timers.get('frozen') and 'dry_run' in timers
    c['History sweep sees the halt'] = bool(tw.halt_in_force(cfg.state_path))
    manager_md = record[:-5] + '.manager.md'
    drill_message = open(manager_md).read() if os.path.exists(manager_md) else ''
    report['drill_message'] = drill_message
    c['drill Manager message composed, says DRILL and authorizes nothing'] = (
        'THIS IS A DRILL' in drill_message and 'authorizes nothing' in drill_message and tw.FOLLOW_UP in drill_message)
    c['no steer sent in the drill'] = (incident.get('manager') or {}).get('sent') is False
    real_cfg = tw.load_config(config)
    real_cfg.drill = False
    _, _, real_message = tw.compose_messages(real_cfg, incident)
    with open(os.path.join(edir, 'real-trip-message.sample.md'), 'w') as f:
        f.write(real_message)
    report['real_trip_message_sample'] = real_message
    c['real-trip message carries Dan ruling, his words and the fork commands'] = (
        tw.FOLLOW_UP in real_message and tw.DAN_WORDS in real_message and '--fork-self' in real_message
        and '--forklift' in real_message and 'DRILL' not in real_message)
    report['popup'] = incident.get('popup')
    c['pop-up composed, titled DRILL (with --popup the one pop-up comes from the first E: trip)'] = (
        (incident.get('popup') or {}).get('title', '').startswith('DRILL'))

    # --- resume: refused while the culprit lives, then --kill-culprits
    run_cli = [PY, '-I', os.path.join(HERE, 'oc_tripwire.py'), '--config', config, 'resume']
    refused = subprocess.run(run_cli, capture_output=True, text=True, timeout=60)
    c['resume refuses while the culprit is alive'] = refused.returncode == 3
    resumed = subprocess.run(run_cli + ['--kill-culprits'], capture_output=True, text=True, timeout=60)
    report['resume_output'] = resumed.stdout
    time.sleep(0.5)
    after = {r: state_of(p) for r, p in pids.items()}
    report['states_after_resume'] = after
    c['resume: culprit trees killed (deleter, its shell, the escaped one)'] = all(
        after[r] in ('GONE', 'Z') for r in ('deleter', 'oc_shell', 'escaped'))
    c['resume: every other frozen process continued'] = all(after[r] in ('S', 'R') for r in ('tool_bash', 'tool_sleep', 'sweep'))
    c['resume: sentinel put back and state armed'] = os.path.exists(src) and not tw.halt_in_force(cfg.state_path)
    rearmed = wait_for(lambda: (lambda a: a if a and all(r['present'] and r['folder_watched'] for r in a['sentinels'])
                                else None)(tw.read_json(armed_path)), 10)
    c['watcher re-armed on the restored sentinel'] = bool(rearmed)

    # --- the E: side: a real Windows watcher on this drill's config sees a move from WSL, then one from Windows
    e = report['e_drive'] = {}
    tw.write_windows_config(tw.load_config(config))
    e_del = child('e_deleter', 'rm', 'sleeper.py', extra=['-rf', efolder], cwd=efolder, hold=[efolder])
    started.append(subprocess.Popen([e_del['argv0'], '-I', e_del['script'], e_del['spec'], *e_del['extra']], executable=PY,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    pidfile = os.path.join(edir, 'pids', 'e_deleter')
    pids['e_deleter'] = wait_for(lambda: int(open(pidfile).read()) if os.path.exists(pidfile) else None, 15)
    ps1 = tw.to_windows(os.path.join(HERE, 'windows', tw.WINDOWS_SCRIPT))
    wcfg = tw.to_windows(os.path.join(wdir, 'config.json'))
    started.append(subprocess.Popen(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File',
                                     ps1, '-Run', '-Config', wcfg, '-ExitAfterSeconds', '300'], cwd='/mnt/c',
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    wstate = os.path.join(wdir, 'state.json')

    def e_armed():
        d = tw.read_json(wstate)
        return d if d and d.get('sentinels') and all(r.get('present') and r.get('watched') for r in d['sentinels']) else None

    c['E: the Windows watcher armed on the test sentinel'] = bool(wait_for(e_armed, 40, 0.2))
    if popup_once:      # the one drill pop-up comes from the first E: trip (the watcher reloads its config at once)
        with open(config) as f:
            text = f.read()
        with open(config, 'w') as f:
            f.write(text.replace('popup = false', 'popup = true'))
        time.sleep(1.0)

    def e_trip(label, mover):
        before = set(os.listdir(incidents))
        t_move = mover()
        rec = wait_for(lambda: next((os.path.join(incidents, n) for n in os.listdir(incidents)
                                     if n.endswith('.json') and n not in before), None), 20, 0.01)
        inc = rec and wait_for(lambda: (lambda d: d if d and d.get('aftermath_done') else None)(tw.read_json(rec)), 60, 0.1)
        if not inc:
            e[label] = {'error': 'no incident'}
            return False
        st = {r: state_of(pids[r]) for r in ('tool_bash', 'tool_sleep', 'sweep', 'e_deleter', 'host', 'session', 'ocserve',
                                             'proxy', 'app', 'bystander')}
        e[label] = {'move_to_frozen_ms': round((inc['freeze_done_epoch'] - t_move) * 1000, 1), 'how': inc['trips'][0]['how'],
                    'inbox_to_frozen_ms': round((inc['freeze_done_epoch'] - inc['trips'][0]['at_epoch']) * 1000, 1),
                    't_move': t_move,
                    'frozen': len(inc['frozen']), 'states': st, 'culprit': (inc.get('culprits') or [{}])[0].get('pid'),
                    'popup': (inc.get('popup') or {}).get('result'), 'message': inc['record_path'][:-5] + '.manager.md'}
        return (all(st[r] == 'T' for r in ('tool_bash', 'tool_sleep', 'sweep', 'e_deleter'))
                and all(st[r] != 'T' for r in ('host', 'session', 'ocserve', 'proxy', 'app', 'bystander'))
                and e[label]['culprit'] == pids['e_deleter'])

    def move_from_wsl():
        t = time.time()
        os.rename(esentinel, os.path.join(edir, 'aside', tw.WINDOWS_SENTINEL_NAME + '.moved-from-wsl'))
        return t

    def move_from_windows():
        src, dst = tw.to_windows(esentinel), tw.to_windows(os.path.join(edir, 'aside', tw.WINDOWS_SENTINEL_NAME + '.moved-from-windows'))
        r = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                            f"$t=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds(); Move-Item -LiteralPath '{src}' "
                            f"-Destination '{dst}'; $t"], capture_output=True, text=True, cwd='/mnt/c', timeout=60)
        return int(r.stdout.strip().splitlines()[-1]) / 1000.0

    c['E: a move from WSL trips the halt through the Windows watcher (dummy tree frozen, deleter named)'] = e_trip('from_wsl', move_from_wsl)
    again = subprocess.run(run_cli + ['--force'], capture_output=True, text=True, timeout=60)
    c['E: resume --force continues everything and puts the E: sentinel back'] = (
        again.returncode == 0 and os.path.exists(esentinel) and state_of(pids['e_deleter']) in ('S', 'R'))
    c['E: the Windows watcher re-armed on the restored sentinel'] = bool(wait_for(e_armed, 30, 0.2))
    time.sleep(1.0)
    c['E: a move made in Windows trips the halt too'] = e_trip('from_windows', move_from_windows)
    last = subprocess.run(run_cli + ['--kill-culprits'], capture_output=True, text=True, timeout=60)
    time.sleep(0.5)
    c['E: resume --kill-culprits kills the E: deleter, continues the rest, restores the sentinel'] = (
        last.returncode == 0 and state_of(pids['e_deleter']) in ('GONE', 'Z') and os.path.exists(esentinel)
        and all(state_of(pids[r]) in ('S', 'R') for r in ('tool_bash', 'tool_sleep', 'sweep')))
    try:
        e['windows_log'] = [line for line in open(os.path.join(wdir, 'watch.log'), encoding='utf-8-sig').read().splitlines()
                            if 'TRIP' in line or 'armed' in line][-8:]
    except OSError:
        e['windows_log'] = []
    # Windows' clock is not WSL's (seen ~0.4 s apart), so a move made in Windows is timed in same-clock pieces:
    # the move to the watcher's TRIP line and its forwarding (Windows clock), then inbox → frozen (WSL clock).
    win = e.get('from_windows') or {}
    trip_lines = [ln for ln in e['windows_log'] if 'TRIP . mode' in ln]
    fwd_lines = [ln for ln in e['windows_log'] if 'forwarded to WSL in' in ln]
    if win.get('t_move') and trip_lines and fwd_lines:
        seen = time.mktime(time.strptime(trip_lines[-1][:19], '%Y-%m-%dT%H:%M:%S')) - time.timezone + int(trip_lines[-1][20:23]) / 1000
        win['windows_detect_ms'] = round((seen - win['t_move']) * 1000, 1)
        win['forward_ms'] = int(fwd_lines[-1].split('forwarded to WSL in ')[1].split(' ms')[0])
        win['move_to_frozen_ms_bound'] = round(win['windows_detect_ms'] + win['forward_ms'] + win['inbox_to_frozen_ms'], 1)
        win['move_to_frozen_ms'] = None   # the cross-clock difference is not a measurement
    drill_e_message = open(e['from_wsl']['message']).read() if os.path.exists(e.get('from_wsl', {}).get('message', '')) else ''
    c['E: drill message says DRILL and authorizes nothing'] = 'THIS IS A DRILL' in drill_e_message and 'authorizes nothing' in drill_e_message
    if popup_once:
        c['E: the drill pop-up shown once (the first E: trip only)'] = (
            e['from_wsl'].get('popup') == 'shown' and e['from_windows'].get('popup') == 'not shown (drill)')
    wpid = (tw.read_json(wstate) or {}).get('pid')
    if wpid:
        subprocess.run(['taskkill.exe', '/PID', str(wpid), '/F'], capture_output=True, timeout=30)

    # --- teardown: stop what the drill started (its own processes only); delete nothing
    for p in [watcher] + started:
        try:
            p.send_signal(signal.SIGTERM)
        except OSError:
            pass
    for r, pid in pids.items():
        if state_of(pid) not in ('GONE', 'Z'):
            try:
                os.kill(pid, signal.SIGCONT)
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
    server.shutdown()
    report['passed'] = all(c.values())
    with open(os.path.join(edir, 'report.json'), 'w') as f:
        json.dump(report, f, indent=1, default=str)
    md = [f"# Tripwire drill {run}: {'PASSED' if report['passed'] else 'FAILED'}", '',
          f"move → event {report['move_to_event_ms']} ms · move → frozen {report['move_to_frozen_ms']} ms", '']
    md += [f"- {'✅' if ok else '❌'} {name}" for name, ok in c.items()]
    md += ['', 'E: ' + ' · '.join(f"{k}: move → frozen {v.get('move_to_frozen_ms') or 'at most ' + str(v.get('move_to_frozen_ms_bound'))} ms ({v.get('how')})"
                                   for k, v in report['e_drive'].items() if isinstance(v, dict) and 'how' in v),
           *[f'    {line}' for line in report['e_drive'].get('windows_log', [])], '', '## Culprits',
           *[f"- {x['pid']} `{x['argv']}`: {'; '.join(x['reasons'])}" for x in culprits],
           '', '## Timer dry run', *[f'- `{x}`' for x in report['timer_dry_run'] or []],
           '', '## Drill message to the Manager (not sent)', '', drill_message,
           '', '## Real-trip message (sample, not sent)', '', real_message]
    with open(os.path.join(edir, 'report.md'), 'w') as f:
        f.write('\n'.join(md) + '\n')
    print('\n'.join(md[:len(c) + 6]))
    print(f"report: {os.path.join(edir, 'report.md')}")
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main(popup_once='--popup' in sys.argv))
