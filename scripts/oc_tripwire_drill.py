#!/usr/bin/env python3
"""oc_tripwire_drill.py — `oc.sh tripwire drill`: the sentinel tripwire end to end, touching nothing real.

Runs the real watcher from this checkout against a drill config (`drill = true`, bounded to `scope_pid`),
with dry-run timers, a local `FakeHost` implementing ONLY `interrupt_all` over the framed `!Q` wire
protocol, a fake OpenCode server, and (for the E: phase) a real Windows `oc_tripwire_watch.ps1 -Run`
verified strictly via its user-ACL named pipe (`windows_status`). Moves test sentinels aside without
deleting any real files, checks O9 incident phases, `stop_zone` witnesses, watcher-owned `resume`
(`--incident`, `--kill-pid`, `--force`), kernel `/proc/<pid>/fdinfo` inotify watches, and `pidfd` teardown.
"""
from __future__ import annotations

import base64
import errno
import http.server
import json
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any, Callable

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import oc_tripwire as tw  # noqa: E402

PY = '/usr/bin/python3'
SCRATCH = os.environ.get(
    'OC_TRIPWIRE_DRILL_DIR',
    '/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/sentinel-tripwire/drill',
)
EXT4 = os.environ.get('OC_TRIPWIRE_DRILL_EXT4', '/tmp/opencode/sentinel-tripwire-drill')
WINDIR = os.environ.get('OC_TRIPWIRE_DRILL_WINDIR', '/mnt/c/tmp/sentinel-tripwire')
PASSWORD = 'drill-password'

SLEEPER = '''import json, os, signal, subprocess, sys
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
    signal.pause()
'''

_E_PIPE_PID_RE = re.compile(r'\barmed,\s*pid\s+(\d+)\b')
EXPECT_STOPPED = ('deleter', 'fd_holder')
EXPECT_RUNNING = ('session', 'ocserve', 'oc_shell', 'bystander')


def toml_value(v: Any) -> str:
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


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    """Read exactly n bytes; returns b'' cleanly if peer closes immediately before sending any byte."""
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(min(65536, n - len(buf)))
        if not chunk:
            if not buf:
                return b''
            raise ConnectionError('peer closed mid-frame')
        buf.extend(chunk)
    return bytes(buf)


class FakeHost(threading.Thread):
    """Drill Claude host on AF_UNIX framed 8-byte `!Q` + JSON: implements ONLY `interrupt_all`."""

    def __init__(self, path: str, drill_children: list[str] | tuple[str, ...] = ('cc-drill-busy',)):
        super().__init__(daemon=True)
        self.path = path
        self.drill_children = list(drill_children)
        self.calls: list[dict[str, Any]] = []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(path)
        self.sock.listen(8)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass

    def run(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                try:
                    hdr = _recv_exact(conn, 8)
                    if not hdr:
                        # Connect-then-close SO_PEERCRED probe from read_host_peer_pid
                        continue
                    n = struct.unpack('!Q', hdr)[0]
                    raw = _recv_exact(conn, n)
                    if len(raw) != n:
                        continue
                    req = json.loads(raw.decode('utf-8'))
                    self.calls.append(req)
                    method = req.get('method')
                    if method == 'interrupt_all':
                        reply: dict[str, Any] = {
                            'ok': True,
                            'result': {
                                'ok': True,
                                'interrupted': list(self.drill_children),
                                'errors': [],
                            },
                        }
                    else:
                        reply = {
                            'ok': False,
                            'error': 'unsupported_method',
                            'message': f'FakeHost implements only interrupt_all, not {method!r}',
                        }
                except Exception as error:  # noqa: BLE001
                    reply = {'ok': False, 'error': type(error).__name__, 'message': str(error)}
                data = json.dumps(reply).encode('utf-8')
                try:
                    conn.sendall(struct.pack('!Q', len(data)) + data)
                except OSError:
                    pass


def fake_opencode(server_pid: int | None = None) -> tuple[http.server.ThreadingHTTPServer, list[tuple[str, str, bool]]]:
    calls: list[tuple[str, str, bool]] = []
    want = 'Basic ' + base64.b64encode(f'opencode:{PASSWORD}'.encode()).decode()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code: int, body: Any) -> None:
            data = json.dumps(body).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            authed = self.headers.get('Authorization') == want
            calls.append(('GET', self.path, authed))
            if not authed:
                return self.reply(401, {'error': 'auth'})
            if self.path == '/api/info':
                return self.reply(200, {'pid': server_pid} if server_pid is not None else {})
            if self.path == '/api/session/active':
                return self.reply(200, {'ses_drillbusy': {'status': 'busy'}})
            return self.reply(200, {})

        def do_POST(self) -> None:
            authed = self.headers.get('Authorization') == want
            calls.append(('POST', self.path, authed))
            self.reply(200 if authed else 401, {})

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, calls


def _proc_state(pid: int) -> str:
    """Read single-char process state directly from /proc/<pid>/stat; returns 'GONE' when absent."""
    try:
        raw = open(f'/proc/{pid}/stat', encoding='utf-8').read()
    except (FileNotFoundError, ProcessLookupError):
        return 'GONE'
    rparen = raw.rfind(')')
    if rparen < 0:
        return 'UNKNOWN'
    rest = raw[rparen + 1:].split()
    return rest[0] if rest else 'UNKNOWN'


def _signal_pidfd(pid: int, sig: int) -> bool:
    """Signal pid strictly via os.pidfd_open + oc_tripwire.pidfd_send_signal."""
    try:
        fd = os.pidfd_open(pid)
    except (ProcessLookupError, FileNotFoundError):
        return False
    except OSError as err:
        if err.errno == errno.ESRCH:
            return False
        raise
    try:
        try:
            tw.pidfd_send_signal(fd, sig)
            return True
        except ProcessLookupError:
            return False
        except OSError as err:
            if err.errno == errno.ESRCH:
                return False
            raise
    finally:
        os.close(fd)


def linux_watches_armed(watcher_pid: int, cfg: tw.Config) -> bool:
    """Confirm every drill folder and sentinel appears in /proc/<watcher_pid>/fdinfo inotify watches."""
    try:
        wlist = tw.read_linux_watches(watcher_pid)
    except OSError:
        return False
    watch_keys = {(w['ino'], w['sdev']) for w in wlist}
    for folder in cfg.folders:
        sentinel = cfg.sentinel(folder)
        if not os.path.exists(sentinel):
            return False
        try:
            fst = os.stat(folder)
            sst = os.stat(sentinel)
        except OSError:
            return False
        if (fst.st_ino, tw.kernel_dev_for_stat(fst)) not in watch_keys:
            return False
        if (sst.st_ino, tw.kernel_dev_for_stat(sst)) not in watch_keys:
            return False
    return True


def _read_incident_if_ready(record_path: str) -> dict[str, Any] | None:
    """Read drill incident via read_json_strict; returns it only once notice & popup phases finish."""
    try:
        inc = tw.read_json_strict(record_path)
    except FileNotFoundError:
        return None
    if not isinstance(inc, dict):
        return None
    phases = inc.get('phases') or {}
    notice_st = (phases.get('notice') or {}).get('status')
    popup_st = (phases.get('popup') or {}).get('status')
    if notice_st == 'done' and popup_st in ('done', 'skipped'):
        return inc
    return None


def _parse_e_pipe_pid(lines: list[str]) -> int | None:
    if not lines:
        return None
    m = _E_PIPE_PID_RE.search(lines[0])
    if not m:
        return None
    pid = int(m.group(1))
    return pid if pid > 0 else None


def e_watcher_armed(cfg: tw.Config) -> int | None:
    """Query E: watcher armed status strictly via O9 windows_status (named pipe); returns pid or None."""
    ok, lines = tw.windows_status(cfg)
    if not ok:
        return None
    return _parse_e_pipe_pid(lines)


class _InotifyWaiter:
    """Level-triggered inotify waiter on one directory (zero sleep, zero polling, zero timeout)."""

    def __init__(self, directory: str, mask: int):
        self.directory = directory
        self.mask = mask
        self.ino: tw.Inotify | None = None

    def __enter__(self) -> '_InotifyWaiter':
        self.ino = tw.Inotify()
        self.ino.add(self.directory, self.mask)
        return self

    def wait(self, predicate: Callable[[], Any]) -> Any:
        assert self.ino is not None
        while True:
            val = predicate()
            if val:
                return val
            self.ino.read(None)

    def __exit__(self, *_exc) -> None:
        if self.ino is not None:
            self.ino.close()
            self.ino = None


def _wait_e_line(stream: Any, prefix: str) -> str | None:
    """Block on the Windows watcher's stdout pipe until a line starting with prefix arrives."""
    for raw in stream:
        line = raw.strip()
        if line.startswith(prefix):
            return line
    return None


def build_drill_config_text(
    *,
    user: str,
    repo: str,
    state_dir: str,
    folders: list[str],
    windows_folders: list[str],
    windows_dir: str,
    trip_script: str,
    distro: str,
    registry_path: str,
    claude_socket: str,
    opencode_base: str,
    scope_pid: int,
    popup: bool = False,
    opencode_password: str = PASSWORD,
) -> str:
    """Render drill.toml on O9's published Config schema (zero legacy process-selector sections)."""
    lines = [
        'mode = "halt"',
        f'sentinel_name = {json.dumps(tw.SENTINEL_NAME)}',
        f'user = {json.dumps(user)}',
        f'repo = {json.dumps(repo)}',
        f'state_dir = {json.dumps(state_dir)}',
        f'folders = {toml_value(folders)}',
        f'windows_folders = {toml_value(windows_folders)}',
        f'windows_dir = {json.dumps(windows_dir)}',
        f'trip_script = {json.dumps(trip_script)}',
        'trip_as_root = false',
        f'distro = {json.dumps(distro)}',
        f'registry_path = {json.dumps(registry_path)}',
        f'claude_socket = {json.dumps(claude_socket)}',
        f'opencode_base = {json.dumps(opencode_base)}',
        '',
        '[drill]',
        f'scope_pid = {scope_pid}',
        f'popup = {toml_value(popup)}',
        f'opencode_password = {json.dumps(opencode_password)}',
    ]
    return '\n'.join(lines) + '\n'


def _find_new_incident_record(incidents_dir: str, before: set[str]) -> str | None:
    for name in sorted(os.listdir(incidents_dir)):
        if name.endswith('.json') and not name.startswith('resume-refusal-') and name not in before:
            return os.path.join(incidents_dir, name)
    return None


# @beacon[
#   id=oc-tripwire@drill,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=End-to-end tripwire drill (`oc.sh tripwire drill`; honors OC_TRIPWIRE_DRILL_{DIR,EXT4,WINDIR}): runs real O9 Watcher (drill=true, scope_pid-bounded) against interrupt_all-only FakeHost, fake OpenCode (/api/info + /interrupt), and real Windows oc_tripwire_watch.ps1 -Run, verifying fdinfo watches, stop_zone witnesses, dry-run timers, watcher-owned resume (--incident --kill-pid/--force), E: named-pipe status, and pidfd teardown.,
# ]
def main(popup_once: bool = False) -> int:
    run = tw.stamp()
    ext4 = os.path.join(EXT4, run)
    edir = os.path.join(SCRATCH, run)
    home = os.path.join(ext4, 'home')
    folders = [home, os.path.join(home, '.config'), os.path.join(home, '.ssh')]
    efolder = os.path.join(edir, 'e-repo')
    pids_dir = os.path.join(edir, 'pids')
    state_dir = os.path.join(ext4, 'state')
    incidents = os.path.join(state_dir, 'incidents')
    bindir = os.path.join(edir, 'drill-bin')
    for d in folders + [
        efolder,
        os.path.join(ext4, 'aside'),
        os.path.join(edir, 'aside'),
        os.path.join(edir, 'specs'),
        pids_dir,
        state_dir,
        incidents,
        bindir,
    ]:
        os.makedirs(d, exist_ok=True)
    sleeper_script = os.path.join(bindir, 'sleeper.py')
    with open(sleeper_script, 'w', encoding='utf-8') as f:
        f.write(SLEEPER)

    report: dict[str, Any] = {'run': run, 'ext4': ext4, 'scratch': edir, 'checks': {}}
    started: list[subprocess.Popen] = []
    watcher: subprocess.Popen | None = None
    watcher_err = None
    host: FakeHost | None = None
    server: http.server.ThreadingHTTPServer | None = None
    pids: dict[str, int] = {}
    wpid: int | None = None

    def spec(role: str, cwd: str = '/', hold: tuple[str, ...] | list[str] = (), children: list[dict[str, Any]] = ()) -> str:
        path = os.path.join(edir, 'specs', role + '.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(
                {'cwd': cwd, 'hold': list(hold), 'children': list(children), 'pidfile': os.path.join(pids_dir, role)},
                f,
            )
        return path

    def child(role: str, argv0: str, extra: tuple[str, ...] | list[str] = (), **kw: Any) -> dict[str, Any]:
        return {'argv0': argv0, 'script': sleeper_script, 'spec': spec(role, **kw), 'extra': list(extra)}

    try:
        # Dummy tree aligned with O9 stop_zone rules:
        # - FakeHost binds in this process (host_pid == scope_pid == os.getpid()), so direct children
        #   (`session`, `ocserve`, `bystander`) are spared as direct children of host_pid / ocserve / non-zone;
        # - `deleter` (cwd+fd in folders[1]) and `fd_holder` (open dir fd in folders[1]) sit beneath `oc_shell`
        #   under `ocserve`, so both are descendants of scope_pid with ppid != host_pid and match the zone.
        deleter = child('deleter', 'rm', extra=['-rf', home], cwd=folders[1], hold=[folders[1]])
        fd_holder = child('fd_holder', 'python3', cwd='/tmp', hold=[folders[1]])
        oc_shell = child('oc_shell', 'bash', cwd='/tmp', children=[deleter, fd_holder])
        top = {
            'session': child('session', 'claude', cwd=folders[1]),
            'ocserve': child('ocserve', 'opencode', extra=['serve'], cwd='/tmp', children=[oc_shell]),
            'bystander': child('bystander', 'sleep', cwd='/tmp'),
        }
        roles = EXPECT_STOPPED + EXPECT_RUNNING
        with _InotifyWaiter(pids_dir, tw.IN_MOVED_TO | tw.IN_CLOSE_WRITE | tw.IN_ONLYDIR) as pw:
            for cspec in top.values():
                started.append(
                    subprocess.Popen(
                        [cspec['argv0'], '-I', cspec['script'], cspec['spec'], *cspec['extra']],
                        executable=PY,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                )
            pids = pw.wait(
                lambda: {r: int(open(os.path.join(pids_dir, r), encoding='utf-8').read()) for r in roles}
                if all(os.path.exists(os.path.join(pids_dir, r)) for r in roles)
                else None
            )
        report['pids'] = pids

        host = FakeHost(os.path.join(ext4, 'host.sock'), drill_children=('cc-drill-busy',))
        host.start()
        server, oc_calls = fake_opencode(server_pid=pids['ocserve'])

        for folder in folders:
            with open(os.path.join(folder, tw.SENTINEL_NAME), 'w', encoding='utf-8') as f:
                f.write(tw.SENTINEL_TEXT)
        esentinel = os.path.join(efolder, tw.WINDOWS_SENTINEL_NAME)
        with open(esentinel, 'w', encoding='utf-8') as f:
            f.write(tw.SENTINEL_TEXT)

        wdir = os.path.join(WINDIR, run)
        config = os.path.join(edir, 'drill.toml')
        repo_root = os.path.dirname(HERE)
        config_text = build_drill_config_text(
            user=os.environ.get('USER', 'daniel347x'),
            repo=repo_root,
            state_dir=state_dir,
            folders=folders,
            windows_folders=[efolder],
            windows_dir=wdir,
            trip_script=os.path.join(HERE, 'oc_tripwire.py'),
            distro=os.environ.get('WSL_DISTRO_NAME') or 'Ubuntu',
            registry_path=os.path.join(repo_root, 'config', 'field_ownership.toml'),
            claude_socket=host.path,
            opencode_base=f'http://127.0.0.1:{server.server_address[1]}',
            scope_pid=os.getpid(),
            popup=False,
        )
        with open(config, 'w', encoding='utf-8') as f:
            f.write(config_text)
        cfg = tw.load_config(config)

        watcher_err = open(os.path.join(edir, 'watcher.stderr'), 'w', encoding='utf-8')
        with _InotifyWaiter(state_dir, tw.IN_MODIFY | tw.IN_CLOSE_WRITE | tw.IN_CREATE | tw.IN_MOVED_TO | tw.IN_ONLYDIR) as sw:
            watcher = subprocess.Popen(
                [PY, '-I', os.path.join(HERE, 'oc_tripwire.py'), '--config', config, 'watch'],
                stdout=subprocess.DEVNULL,
                stderr=watcher_err,
            )
            armed_ok = sw.wait(lambda: linux_watches_armed(watcher.pid, cfg))
        c = report['checks']
        c['armed: every Linux sentinel present and folder watched via /proc/<pid>/fdinfo'] = bool(armed_ok)

        # --- Linux trip: move one ext4 test sentinel aside (never delete)
        src = os.path.join(folders[1], tw.SENTINEL_NAME)
        before_incidents = set(os.listdir(incidents))
        with _InotifyWaiter(incidents, tw.IN_MOVED_TO | tw.IN_CLOSE_WRITE | tw.IN_ONLYDIR) as iw:
            t_move = time.time()
            os.rename(src, os.path.join(ext4, 'aside', tw.SENTINEL_NAME + '.moved'))
            record = iw.wait(lambda: _find_new_incident_record(incidents, before_incidents))
            incident = iw.wait(lambda: _read_incident_if_ready(record))

        phases = incident.get('phases') or {}
        report['incident_id'] = incident['id']
        report['move_to_event_ms'] = round((incident['trips'][0]['at_epoch'] - t_move) * 1000, 1)
        report['move_to_opened_ms'] = round((incident['opened_epoch'] - t_move) * 1000, 1)
        states = {r: _proc_state(p) for r, p in pids.items()}
        report['states_after_trip'] = states

        stop_zone = phases.get('stop_zone') or {}
        witnesses = stop_zone.get('witnesses') or []
        report['witnesses'] = witnesses
        stopped_pids = {w['pid'] for w in witnesses if w.get('status') == 'stopped'}

        c['stopped: zone deleter and open-dir fd holder (SIGSTOP via pidfd)'] = all(
            states[r] == 'T' for r in EXPECT_STOPPED
        )
        c['exempt and running: host direct child session, OpenCode server, non-zone shell & bystander'] = all(
            states[r] != 'T' for r in EXPECT_RUNNING
        )
        c['watcher itself not frozen'] = _proc_state(watcher.pid) != 'T'
        c['stop_zone witnesses record deleter and fd_holder'] = (
            pids['deleter'] in stopped_pids and pids['fd_holder'] in stopped_pids
        )
        inter = phases.get('interrupt') or {}
        claude_ids = list((inter.get('claude') or {}).get('interrupted') or [])
        c['Claude: interrupt_all called once over FakeHost (no legacy RPCs)'] = (
            claude_ids == ['cc-drill-busy']
            and bool(host.calls)
            and all(call.get('method') == 'interrupt_all' for call in host.calls)
        )
        c['OpenCode: busy session interrupted with configured password'] = (
            (inter.get('opencode') or {}).get('interrupted') == ['ses_drillbusy']
            and any(m == 'POST' and p == '/api/session/ses_drillbusy/interrupt' and ok for m, p, ok in oc_calls)
        )
        timers = phases.get('pause_timers') or {}
        report['timer_dry_run'] = timers
        c['timers: dry run only, nothing stopped or frozen'] = (
            timers.get('dry_run') is True and not timers.get('stopped') and not timers.get('frozen')
        )
        c['drill writes no halt.lock'] = tw.halt_in_force(cfg.halt_lock_path) is None

        manager_md = record[:-5] + '.manager.md'
        drill_message = open(manager_md, encoding='utf-8').read() if os.path.exists(manager_md) else ''
        report['drill_message'] = drill_message
        c['drill Manager message composed, says DRILL and authorizes nothing'] = (
            'THIS IS A DRILL' in drill_message and 'authorizes nothing' in drill_message and tw.FOLLOW_UP in drill_message
        )
        c['notice phase marked drill (no live Mail sent)'] = (phases.get('notice') or {}).get('drill') is True

        real_cfg = tw.load_config(config)
        real_cfg.drill = False
        _, _, real_message = tw.compose_messages(real_cfg, incident)
        with open(os.path.join(edir, 'real-trip-message.sample.md'), 'w', encoding='utf-8') as f:
            f.write(real_message)
        report['real_trip_message_sample'] = real_message
        c['real-trip message carries Dan ruling, his words and the fork commands'] = (
            tw.FOLLOW_UP in real_message
            and tw.DAN_WORDS in real_message
            and '--fork-self' in real_message
            and '--forklift' not in real_message
            and '--row FORKLIFT.seed_launch' in real_message
            and 'DRILL' not in real_message
        )
        report['popup'] = phases.get('popup')
        c['pop-up composed, titled DRILL (with --popup shown once on first E: trip)'] = (
            (phases.get('popup') or {}).get('title', '').startswith('DRILL')
        )

        # --- Watcher-owned resume: refused while alive witnesses have no fate, then --kill-pid + --force
        run_cli = [PY, '-I', os.path.join(HERE, 'oc_tripwire.py'), '--config', config, 'resume', '--incident', incident['id']]
        refused = subprocess.run(run_cli, capture_output=True, text=True)
        c['resume refuses (exit 3) while stopped zone witnesses are alive'] = refused.returncode == 3

        resumed = subprocess.run(
            run_cli + ['--kill-pid', str(pids['deleter']), '--force'],
            capture_output=True,
            text=True,
        )
        report['resume_output'] = resumed.stdout
        after = {r: _proc_state(p) for r, p in pids.items()}
        report['states_after_resume'] = after
        c['resume: --kill-pid kills deleter via pidfd'] = resumed.returncode == 0 and after['deleter'] in ('GONE', 'Z')
        c['resume: --force continues remaining stopped zone witness'] = after['fd_holder'] in ('S', 'R')
        c['resume: sentinel restored and Linux watcher re-armed via fdinfo'] = (
            os.path.exists(src) and linux_watches_armed(watcher.pid, cfg)
        )

        # --- E: side: real Windows watcher on drill config verified strictly via named pipe (windows_status)
        e: dict[str, Any] = {}
        report['e_drive'] = e
        tw.write_windows_config(tw.load_config(config))

        e_deleter = child('e_deleter', 'rm', extra=['-rf', efolder], cwd=efolder, hold=[efolder])
        e_parent = child('e_parent', 'bash', cwd='/tmp', children=[e_deleter])
        with _InotifyWaiter(pids_dir, tw.IN_MOVED_TO | tw.IN_CLOSE_WRITE | tw.IN_ONLYDIR) as pw:
            started.append(
                subprocess.Popen(
                    [e_parent['argv0'], '-I', e_parent['script'], e_parent['spec'], *e_parent['extra']],
                    executable=PY,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            )
            e_pids = pw.wait(
                lambda: {
                    'e_parent': int(open(os.path.join(pids_dir, 'e_parent'), encoding='utf-8').read()),
                    'e_deleter': int(open(os.path.join(pids_dir, 'e_deleter'), encoding='utf-8').read()),
                }
                if all(os.path.exists(os.path.join(pids_dir, r)) for r in ('e_parent', 'e_deleter'))
                else None
            )
        pids.update(e_pids)

        ps1 = tw.to_windows(os.path.join(HERE, 'windows', tw.WINDOWS_SCRIPT))
        wcfg = tw.to_windows(os.path.join(wdir, 'config.json'))
        e_proc = subprocess.Popen(
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', ps1, '-Run', '-Config', wcfg],
            cwd='/mnt/c',
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        started.append(e_proc)
        _wait_e_line(e_proc.stdout, 'READY ')
        wpid = e_watcher_armed(cfg)
        c['E: Windows watcher armed on test sentinel (verified via named pipe windows_status)'] = bool(wpid)

        if popup_once:
            log_path = os.path.join(state_dir, 'tripwire.log')
            before_size = os.path.getsize(log_path) if os.path.exists(log_path) else 0
            with _InotifyWaiter(state_dir, tw.IN_MODIFY | tw.IN_CLOSE_WRITE | tw.IN_ONLYDIR) as cw:
                with open(config, encoding='utf-8') as f:
                    text = f.read()
                tw.write_atomic(config, text.replace('popup = false', 'popup = true'))
                cw.wait(lambda: os.path.exists(log_path) and os.path.getsize(log_path) > before_size)

        def e_trip(label: str, mover: Callable[[], float]) -> tuple[bool, str | None]:
            before = set(os.listdir(incidents))
            with _InotifyWaiter(incidents, tw.IN_MOVED_TO | tw.IN_CLOSE_WRITE | tw.IN_ONLYDIR) as iw:
                t_mv = mover()
                rec = iw.wait(lambda: _find_new_incident_record(incidents, before))
                inc = iw.wait(lambda: _read_incident_if_ready(rec))
            inc_phases = inc.get('phases') or {}
            inc_witnesses = (inc_phases.get('stop_zone') or {}).get('witnesses') or []
            inc_stopped = {w['pid'] for w in inc_witnesses if w.get('status') == 'stopped'}
            st = {r: _proc_state(pids[r]) for r in ('e_deleter', 'session', 'ocserve', 'bystander')}
            e[label] = {
                'incident_id': inc['id'],
                'how': inc['trips'][0]['how'],
                't_move': t_mv,
                'opened_ms': round((inc['opened_epoch'] - t_mv) * 1000, 1),
                'states': st,
                'witness_pids': sorted(inc_stopped),
                'popup': (inc_phases.get('popup') or {}).get('result'),
                'message': inc['record_path'][:-5] + '.manager.md',
            }
            ok = (
                st['e_deleter'] == 'T'
                and all(st[r] != 'T' for r in ('session', 'ocserve', 'bystander'))
                and pids['e_deleter'] in inc_stopped
            )
            return ok, inc['id']

        def move_from_wsl() -> float:
            t = time.time()
            os.rename(esentinel, os.path.join(edir, 'aside', tw.WINDOWS_SENTINEL_NAME + '.moved-from-wsl'))
            return t

        def move_from_windows() -> float:
            src_w = tw.to_windows(esentinel)
            dst_w = tw.to_windows(os.path.join(edir, 'aside', tw.WINDOWS_SENTINEL_NAME + '.moved-from-windows'))
            r = subprocess.run(
                [
                    'powershell.exe',
                    '-NoProfile',
                    '-NonInteractive',
                    '-Command',
                    f"$t=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds(); Move-Item -LiteralPath '{src_w}' "
                    f"-Destination '{dst_w}'; $t",
                ],
                capture_output=True,
                text=True,
                cwd='/mnt/c',
            )
            return int(r.stdout.strip().splitlines()[-1]) / 1000.0

        ok_wsl, iid_wsl = e_trip('from_wsl', move_from_wsl)
        c['E: move from WSL trips halt through Windows watcher (e_deleter stopped as witness)'] = ok_wsl
        again = subprocess.run(
            [PY, '-I', os.path.join(HERE, 'oc_tripwire.py'), '--config', config, 'resume', '--incident', iid_wsl, '--force'],
            capture_output=True,
            text=True,
        )
        c['E: resume --force continues e_deleter and puts E: sentinel back'] = (
            again.returncode == 0 and os.path.exists(esentinel) and _proc_state(pids['e_deleter']) in ('S', 'R')
        )
        _wait_e_line(e_proc.stdout, 'RESTORED ')
        c['E: Windows watcher remains armed on restored sentinel (named pipe)'] = bool(e_watcher_armed(cfg))

        ok_win, iid_win = e_trip('from_windows', move_from_windows)
        c['E: move made in Windows trips halt too'] = ok_win
        last = subprocess.run(
            [
                PY,
                '-I',
                os.path.join(HERE, 'oc_tripwire.py'),
                '--config',
                config,
                'resume',
                '--incident',
                iid_win,
                '--kill-pid',
                str(pids['e_deleter']),
            ],
            capture_output=True,
            text=True,
        )
        c['E: resume --kill-pid kills E: deleter and restores sentinel'] = (
            last.returncode == 0
            and _proc_state(pids['e_deleter']) in ('GONE', 'Z')
            and os.path.exists(esentinel)
        )
        try:
            e['windows_log'] = [
                line
                for line in open(os.path.join(wdir, 'watch.log'), encoding='utf-8-sig').read().splitlines()
                if 'TRIP' in line or 'armed' in line or 'pipe listening' in line
            ][-8:]
        except OSError:
            e['windows_log'] = []

        drill_e_message = (
            open(e['from_wsl']['message'], encoding='utf-8').read()
            if os.path.exists(e.get('from_wsl', {}).get('message', ''))
            else ''
        )
        c['E: drill message says DRILL and authorizes nothing'] = (
            'THIS IS A DRILL' in drill_e_message and 'authorizes nothing' in drill_e_message
        )
        if popup_once:
            c['E: drill pop-up shown once (first E: trip only)'] = (
                e['from_wsl'].get('popup') == 'shown' and e['from_windows'].get('popup') == 'not shown (drill)'
            )

        wpid = e_watcher_armed(cfg) or wpid
        if wpid:
            subprocess.run(['taskkill.exe', '/PID', str(wpid), '/F'], capture_output=True)
            wpid = None

        report['passed'] = all(c.values())
        with open(os.path.join(edir, 'report.json'), 'w', encoding='utf-8') as f:
            json.dump(report, f, indent=1, default=str)
        md = [
            f"# Tripwire drill {run}: {'PASSED' if report['passed'] else 'FAILED'}",
            '',
            f"move → event {report['move_to_event_ms']} ms · move → opened {report['move_to_opened_ms']} ms",
            '',
            *[f"- {'✅' if ok else '❌'} {name}" for name, ok in c.items()],
            '',
            '## Zone witnesses',
            *[f"- PID {w['pid']} ({w.get('matched_path')}) · {w.get('status')}" for w in witnesses],
            '',
            '## Drill message to the Manager (not sent)',
            '',
            drill_message,
            '',
            '## Real-trip message (sample, not sent)',
            '',
            real_message,
        ]
        with open(os.path.join(edir, 'report.md'), 'w', encoding='utf-8') as f:
            f.write('\n'.join(md) + '\n')
        print('\n'.join(md[:len(c) + 5]))
        print(f"report: {os.path.join(edir, 'report.md')}")
        return 0 if report['passed'] else 1
    finally:
        if wpid:
            try:
                subprocess.run(['taskkill.exe', '/PID', str(wpid), '/F'], capture_output=True)
            except OSError:
                pass
        for proc in ([watcher] if watcher is not None else []) + started:
            if proc.poll() is None:
                _signal_pidfd(proc.pid, signal.SIGTERM)
        for pid in pids.values():
            if _proc_state(pid) not in ('GONE', 'Z'):
                _signal_pidfd(pid, signal.SIGCONT)
                _signal_pidfd(pid, signal.SIGTERM)
        if watcher_err is not None:
            watcher_err.close()
        if host is not None:
            host.close()
        if server is not None:
            server.shutdown()


if __name__ == '__main__':
    raise SystemExit(main(popup_once='--popup' in sys.argv))
