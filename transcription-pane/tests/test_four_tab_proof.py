"""Four-tab proof: the real Manager App, four headless tabs, two minutes, every Claude list timed at the pane.

The proof line D of the host architecture build ([ap:SH2HD3], contract [ap:HHYXMF] §10) owes: are the App's lists
fast with four tabs open? It runs

- a SCRATCH Claude host, never the live one: by default the stand-in v1 host below, in its own process on a scratch
  Unix socket, serving FOUR_TAB_KEPT synthetic summary rows of about 8 KB (FOUR_TAB_WINDOWED of them active inside
  the week, a few live, Managers by number) with v1 ``list`` semantics: the selection is the host's own
  ``list_view``, run once per distinct query, and pages are slices of it, so the host answers at once;
  with FOUR_TAB_RIG=1, this commit's real host started by line F's rig (``scripts/claude_rig/run.py``'s ``Rig``:
  its tree extract, host wrapper, scratch root and isolation; FOUR_TAB_RIG_READER on|off, default on) on a store of
  the same synthetic records (none live) written by that tree's own ``Store``, measured once its Catalog answers and
  its Reader serves, with its core's and Reader's CPU and the machine's load in the receipt; or a real host someone
  started named by FOUR_TAB_HOST_SOCKET, refused when it is the live socket (``cc-*/host.sock``);
- the real pane: ``server.Handler`` and the real ``static/`` files, in this process, on four ephemeral loopback
  ports (one per tab, so every request is attributable to its tab), all sharing ONE ClaudeFacade whose client
  points at the scratch host, as one pane process serves every tab;
- a headless Chromium this run starts and stops (four_tab_browser.cjs over CDP; the Linux chrome-headless-shell,
  FOUR_TAB_CHROME): three desktop tabs (``/`` in Claude mode) and one phone tab (``/m``), kept open for
  FOUR_TAB_SECONDS (120) of real time. A hidden tab does not poll, so each tab's request counts are the proof.

It measures at the pane, per list (Programs week, Managers, the live set): requests, failures, median, 99th
percentile and slowest, over every page, over the first pages (the ones that walk the host) and over whole list
reads (first page through last, linked by cursor); and the pane's own share: a request's time less the time its
thread spent blocked on the host socket and waiting for another request's shared walk (``_InventoryFlight``, while
it exists) or for the held rows' lock while another request follows the host (``HeldRows``). The held rows fill once
per pane process: with FOUR_TAB_WARM=1 (the default) one first Programs page fills them before the tabs open, timed
and reported apart (``held_fill``), with the host calls of the run counted by kind.

Run it only through the pane's isolated runner (a private HOME: none of Dan's settings), on its own:

    FOUR_TAB_PROOF=1 FOUR_TAB_KEPT=5400 FOUR_TAB_WINDOWED=3400 FOUR_TAB_RECEIPTS=<a folder under oc-scratch> \\
        <python with pytest> transcription-pane/tests/run_isolated_pytest.py \\
        transcription-pane/tests/test_four_tab_proof.py -q -s -k proof

Without FOUR_TAB_PROOF=1 only the stand-in's own selection check runs. No OpenCode service is used (OPENCODE_BASE
points at a closed port), no live socket or port 9911 is opened, and dictation.json is never read or copied.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
import base64
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import pwd
import random
import re
import shutil
import signal
import socket
import socketserver
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit
import uuid

import pytest

HERE = Path(__file__).resolve()
PANE, REPO = HERE.parents[1], HERE.parents[2]
for _path in (PANE, HERE.parent, REPO / 'scripts'):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from claude_headless.host import LIST_SUMMARY_OMITS, list_view  # noqa: E402

# The account's own home from the password database (never $HOME, which the isolated runner made private).
REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
CHROME = Path(os.environ.get('FOUR_TAB_CHROME') or REAL_HOME /
              '.cache/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell')
DEAD_OPENCODE = 'http://127.0.0.1:1'  # nothing listens: every OpenCode read fails at once, never the live service
ROW_BYTES = 8192  # a summary row's size on the wire, today's measured shape
DESKTOP_STORAGE = {'pane_backend_v1': 'claude'}  # app.js K.backend: the desktop in Claude mode, as Dan uses it
LIVE_SOCKET = re.compile(r'(^|/)cc-[^/]*/host\.sock$')
ROUTES = ('programs', 'managers', 'live')


# ---------------------------------------------------------------------------------------------- the stand-in host

def _core(n):
    digits, value = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ', n
    text = ''
    for _ in range(5):
        value, rest = divmod(value, 36)
        text = digits[rest] + text
    return 'P' + text


def synthetic_records(kept, windowed, *, now=None, seed=20261128, managers=360, live=25):
    """Deterministic host records shaped like today's: programs of about a dozen sessions (a Conductor, workers,
    helpers with parents), Managers numbered Manager-Session-N, a few live sessions, the rest ended and proved gone.
    ``windowed`` of them were active within the last 6.5 days; the rest are older (below). Every summary row is
    about ROW_BYTES on the wire; the padding is one shared string, so 100,000 records stay small in memory."""
    rng, now = random.Random(seed), time.time() if now is None else now
    pad = 'x' * 64
    records = []
    windowed = min(windowed, kept)
    # Older work: a fixed band of 1,000 sessions 8 to 85 days old (unsealed programs the pane's 90-day idle scan
    # still shows), then everything else 95 days to 3 years old, which no list of the App selects: so a bigger
    # store grows only irrelevant history and every list's answer keeps its size.
    band = min(1000, kept - windowed)
    # A dozen Managers active this week (one of them live), the rest spread through the older history.
    recent_managers = min(12, managers, max(1, windowed // 12))
    numbers = {7 + k * max(1, windowed // recent_managers): managers - k for k in range(recent_managers)}
    older = max(0, kept - windowed - 5)
    step = max(1, older // max(1, managers - recent_managers))
    numbers.update({windowed + 5 + k * step: managers - recent_managers - k
                    for k in range(min(managers - recent_managers, older // step if older else 0))})
    for i in range(kept):
        native = str(uuid.UUID(int=(seed << 64) + i * 2654435761 % (1 << 64), version=4))
        recent = i < windowed
        is_live = i < live
        stamp = (now - rng.uniform(5, 300) if is_live else now - rng.uniform(120, 6.5 * 86400) if recent else
                 now - rng.uniform(8, 85) * 86400 if i < windowed + band else now - rng.uniform(95, 3 * 365) * 86400)
        manager_number = numbers.get(i)
        program = (i // 12) if manager_number is None else None
        role = ('Manager' if manager_number is not None else
                'Conductor' if i % 12 == 1 else 'helper' if i % 12 in (5, 9) else 'quick' if i % 12 == 3 else 'worker')
        core = _core(program) if program is not None else None
        labels = {'title': (f'Manager-Session-{manager_number}' if manager_number else
                            f'⚖️ Conductor · program {core}' if role == 'Conductor' else f'⚡ {role} · job {i}'),
                  'kind': role.lower()}
        if core:
            labels['program_core'] = core
        if manager_number:
            labels['manager_session'] = str(manager_number)
        record = {'execution_id': 'cc-' + native, 'native_uuid': native, 'role': role, 'generation': 1 + i % 3,
                  'state': ('running' if i % 2 else 'ready') if is_live else 'exited',
                  'owner': 'host' if is_live else 'gone', 'exit_code': None if is_live else 0,
                  'initialized': True, 'cwd': '/home/synthetic/project', 'model': 'claude-opus-5-5', 'effort': 'max',
                  'first_launched_at': stamp - 3600, 'last_input_at': stamp - 60, 'last_activity_at': stamp,
                  'context_generation_started_at': stamp - 1800, 'labels': labels,
                  'program': f'[ap:{core}]' if core else None, 'socket': f'[ap:S{_core(i)[1:]}]',
                  'parent': ('cc-' + records[-1]['native_uuid']) if role == 'helper' and records else None,
                  'account': {'label': 'max-1', 'epoch': 3, 'identity': 'synthetic-account'},
                  'native_session_state': 'running' if is_live and i % 2 else 'idle', 'primary_turn_open': False,
                  'pending_message_uuids': [], 'launch': {'argv': ['claude', '--print']}, 'padding': pad}
        records.append(record)
    size = len(json.dumps(summary_row(records[0]), ensure_ascii=False, separators=(',', ':')).encode())
    pad = 'x' * max(0, ROW_BYTES - size + 64)
    for record in records:
        record['padding'] = pad
    return records


def summary_row(record):
    return {**{k: v for k, v in record.items() if k not in LIST_SUMMARY_OMITS}, 'summary': True}


def build_store(root, kept, windowed):
    """A real host's fixture store: the same synthetic records, written by this tree's own ``Store`` (so its schema is
    the measured host's), none live (a scratch host must adopt no process), no live record read or copied."""
    from claude_headless.store import Store
    records = synthetic_records(kept, windowed, live=0)
    store = Store(Path(root))
    for start in range(0, len(records), 5000):
        with store.batch():
            for record in records[start:start + 5000]:
                store.put('sessions', record['native_uuid'], record)
    store.db.close()
    print(json.dumps({'records': len(records), 'windowed': windowed}), flush=True)


def _cpu_seconds(pid):
    """A process's user + system CPU so far (``/proc/PID/stat``), or None."""
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK')
    except (OSError, ValueError, IndexError, TypeError):
        return None


def _rigs_running():
    try:
        return subprocess.run(['pgrep', '-af', 'claude_rig'], capture_output=True, text=True, timeout=10).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return None


def start_rig_host(kept, windowed, reader, work):
    """Line F's rig host, started the way its driver starts one (``scripts/claude_rig/run.py``'s ``Rig``: this commit's
    tree extracted with ``git archive``, the host wrapper's own copy, its scratch root and socket, its isolation),
    on a fixture store of ``kept`` synthetic records, with the Reader ``reader``; then waits until the Catalog answers
    and the Reader serves. Answers the rig, its first-health seconds and the health it is ready with."""
    import argparse
    sys.path.insert(0, str(REPO / 'scripts' / 'claude_rig'))
    from run import Rig
    args = argparse.Namespace(mode='four-tab', host_ref=os.environ.get('FOUR_TAB_RIG_REF') or None, host_scripts=None,
                              reader=reader, rows=None, split=False, frame_rate=15, hook_every=5, permission_every=10)
    rig = Rig(args)
    built = subprocess.run([sys.executable, str(HERE), '--build-store', str(rig.root), str(kept), str(windowed)],
                           capture_output=True, text=True, timeout=3600, cwd=str(work))
    assert built.returncode == 0, built.stderr[-3000:]
    first, health = rig.start_host()
    deadline, waited = time.monotonic() + 1800, time.monotonic()
    while not (health.get('questions') == 1 and (reader != 'on' or (health.get('reader') or {}).get('state') == 'serving')):
        assert time.monotonic() < deadline, ('the rig host never served the Catalog', health.get('reader'))
        time.sleep(1)
        health = rig.call('health')
    return rig, first, round(time.monotonic() - waited, 1), health


class StandinHost:
    """v1 ``list``/``state``/``health``/``program_activity`` over fixed records, answering at once: each distinct
    selection is planned once with the host's own list_view, ordered by native UUID; a page is a slice of it,
    joined from rows serialized on first use. Cursors are opaque and bound to the plan."""

    IMPLEMENTED = ['list', 'state', 'health', 'program_activity']

    def __init__(self, records):
        self.records = records
        self.by_id = {r['execution_id']: r for r in records}
        self.plans, self.rows, self.lock = {}, {}, threading.Lock()
        self.stats = {}
        activity = {}
        for record in records:
            core = (record.get('labels') or {}).get('program_core')
            if core and record['role'] != 'Manager':
                activity[core] = max(activity.get(core, 0), record['last_activity_at'] * 1000)
        self.activity = activity

    def _row(self, execution, summary):
        key = (execution, summary)
        row = self.rows.get(key)
        if row is None:
            record = self.by_id[execution]
            row = json.dumps(summary_row(record) if summary else record, ensure_ascii=False,
                             separators=(',', ':')).encode()
            self.rows[key] = row
        return row

    def _plan(self, query):
        key = json.dumps(query, sort_keys=True, default=repr)
        with self.lock:
            plan = self.plans.get(key)
            if plan is None:
                selected = list_view(self.records, {k: v for k, v in query.items() if k != 'summary'})
                plan = self.plans[key] = (hashlib.sha256(key.encode()).hexdigest()[:16],
                                          [r['execution_id'] for r in sorted(selected, key=lambda r: r['native_uuid'])])
        return plan

    def answer(self, method, params):
        """The whole reply envelope's bytes."""
        if method == 'list':
            return self.list_page(params)
        if method == 'health':
            result = {'protocol_version': 1, 'implemented': self.IMPLEMENTED, 'list_window_days': 14,
                      'load': {'rows_behind_sets': 0, 'loop_lag_ms_max_60s': 0}}
        elif method == 'program_activity':
            since = params.get('since') if type(params.get('since')) in (int, float) else 0
            result = {'programs': [{'core': c, 'last_at': at} for c, at in self.activity.items() if at >= since],
                      'as_of': time.time() * 1000}
        elif method == 'state':
            record = self.by_id.get(params.get('execution_id'))
            if record is None:
                raise ValueError('unknown exact execution ID')
            result = record
        else:
            raise ValueError('unknown method ' + str(method))
        return json.dumps({'ok': True, 'result': result}, ensure_ascii=False, separators=(',', ':')).encode()

    def list_page(self, params):
        query = {k: v for k, v in params.items() if k not in ('paged', 'cursor', 'limit')}
        tag, ids = self._plan(query)
        summary = query.get('summary') is True
        if params.get('paged') is not True:
            return b'{"ok":true,"result":[' + b','.join(self._row(e, summary) for e in ids) + b']}'
        offset, cursor = 0, params.get('cursor')
        if cursor is not None:
            try:
                got, offset = json.loads(base64.urlsafe_b64decode(str(cursor).encode()))
                if got != tag or type(offset) is not int or not 0 < offset < len(ids):
                    raise ValueError
            except (ValueError, TypeError) as error:
                raise ValueError('invalid or stale list cursor') from error
        limit = params.get('limit', 100)
        limit = limit if type(limit) is int and limit > 0 else 100
        end = min(len(ids), offset + limit)
        more = end < len(ids)
        token = base64.urlsafe_b64encode(json.dumps([tag, end]).encode()).decode() if more else None
        return (b'{"ok":true,"result":{"records":[' + b','.join(self._row(e, summary) for e in ids[offset:end]) +
                b'],"cursor":' + json.dumps(token).encode() + b',"has_more":' + (b'true' if more else b'false') + b'}}')

    def note(self, method, seconds, size):
        entry = self.stats.setdefault(method, {'requests': 0, 'seconds': 0.0, 'bytes': 0, 'max': 0.0})
        entry['requests'] += 1
        entry['seconds'] += seconds
        entry['bytes'] += size
        entry['max'] = max(entry['max'], seconds)


def _exact(connection, length):
    data = bytearray()
    while len(data) < length:
        chunk = connection.recv(min(1 << 20, length - len(data)))
        if not chunk:
            return None
        data.extend(chunk)
    return bytes(data)


class _StandinHandler(socketserver.BaseRequestHandler):
    def handle(self):
        head = _exact(self.request, 8)
        if head is None:
            return  # a connect-only wait (wait_for_host) sends nothing
        request = json.loads(_exact(self.request, struct.unpack('!Q', head)[0]))
        started = time.perf_counter()
        method = request.get('method')
        try:
            body = self.server.host.answer(method, request.get('params') or {})
        except Exception as error:  # noqa: BLE001 - the host's error envelope
            body = json.dumps({'ok': False, 'error': type(error).__name__, 'message': str(error)}).encode()
        self.request.sendall(struct.pack('!Q', len(body)) + body)
        self.server.host.note(method, time.perf_counter() - started, len(body))


class _StandinServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def serve_standin(socket_path, kept, windowed, ready, stats):
    """The stand-in host process: build the records, listen, write READY, serve until SIGTERM, write STATS."""
    host = StandinHost(synthetic_records(kept, windowed))
    server = _StandinServer(socket_path, _StandinHandler)
    server.host = host
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
    Path(ready).write_text(json.dumps({'kept': kept, 'windowed': windowed, 'pid': os.getpid()}))
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
        Path(stats).write_text(json.dumps({'methods': host.stats, 'plans': len(host.plans)}, indent=2))


def test_standin_pages_are_the_v1_selection():
    """The harness measures v1: every query the pane sends pages to exactly list_view's selection, in order."""
    from claude_headless.client import list_all
    records = synthetic_records(300, 180, managers=12, live=5)
    host = StandinHost(records)

    def call(method, **params):
        reply = json.loads(host.answer(method, params))
        return reply['result']

    for query in ({'summary': True, 'window_days': 7}, {'summary': True, 'role': 'Manager'},
                  {'summary': True, 'live': True}, {'summary': True, 'all': True},
                  {'summary': True, 'programs': [_core(3), _core(7)]},
                  {'summary': True, 'execution_ids': [records[4]['execution_id'], 'cc-unknown']}):
        expected = sorted(list_view(records, query), key=lambda r: r['native_uuid'])
        got = list_all(call, **query)
        assert [r['execution_id'] for r in got] == [r['execution_id'] for r in expected], query
        assert got == [summary_row(r) for r in sorted(list_view(records, {k: v for k, v in query.items() if k != 'summary'}),
                                                     key=lambda r: r['native_uuid'])]
    assert 170 <= len(list_all(call, summary=True, window_days=7)) <= 185
    assert abs(len(host.answer('list', {'summary': True, 'execution_ids': [records[9]['execution_id']]})) - ROW_BYTES - 40) < 400
    with pytest.raises(ValueError, match='stale list cursor'):
        host.list_page({'summary': True, 'paged': True, 'cursor': 'bm90IGEgY3Vyc29y'})


# ------------------------------------------------------------------------------------------- the timed pane side

class _Waits(threading.local):
    def __init__(self):
        self.socket = 0.0
        self.shared = 0.0


WAITS = _Waits()


class TimedSocket:
    """The pane's host socket, unchanged, with the time this thread spends blocked on it counted."""

    def __init__(self, real):
        self._real = real

    def __enter__(self):
        self._real.__enter__()
        return self

    def __exit__(self, *exc):
        return self._real.__exit__(*exc)

    def _timed(self, name, *args):
        started = time.perf_counter()
        try:
            return getattr(self._real, name)(*args)
        finally:
            WAITS.socket += time.perf_counter() - started

    def sendall(self, data):
        return self._timed('sendall', data)

    def recv(self, size):
        return self._timed('recv', size)

    def __getattr__(self, name):
        return getattr(self._real, name)


class TimedLock:
    """The held rows' lock, unchanged, with the time this thread waits to take it counted as shared: another request
    is following the host meanwhile, which is that request's host time and own time, not this one's."""

    def __init__(self, real):
        self._real = real

    def acquire(self, *args, **kwargs):
        started = time.perf_counter()
        try:
            return self._real.acquire(*args, **kwargs)
        finally:
            WAITS.shared += time.perf_counter() - started

    def release(self):
        return self._real.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


class Log:
    """Every pane request of the run, and the cursor chains that make whole list reads."""

    CURSOR = re.compile(rb'"nextCursor"\s*:\s*"([^"]+)"')

    def __init__(self):
        self.lock = threading.Lock()
        self.requests, self.walk_of, self.walks = [], {}, {}

    def record(self, tab, path, started, ended, status, host, shared, body, error):
        url = urlsplit(path)
        query = parse_qs(url.query)
        route = None
        if url.path == '/api/claude/sessions':
            route = ('live' if query.get('live') == ['1'] else 'managers' if query.get('role') == ['Manager'] else
                     'programs' if query.get('view', ['week']) == ['week'] else 'programs-' + query['view'][0])
        cursor = (query.get('cursor') or [None])[0]
        found = self.CURSOR.search(body) if route and isinstance(body, (bytes, bytearray)) else None
        entry = {'tab': tab, 'path': url.path, 'route': route, 'continuation': cursor is not None,
                 'started': started, 'seconds': ended - started, 'status': status, 'host': host, 'shared': shared,
                 'own': max(0.0, ended - started - host - shared), 'bytes': len(body) if body else 0, 'error': error}
        with self.lock:
            self.requests.append(entry)
            if route:
                walk = self.walk_of.pop(cursor, None) if cursor else None
                if walk is None:
                    walk = len(self.walks)
                    self.walks[walk] = {'tab': tab, 'route': route, 'started': started, 'ended': ended, 'pages': 0,
                                        'ok': True, 'complete': False}
                state = self.walks[walk]
                state['pages'] += 1
                state['ended'] = ended
                for key in ('seconds', 'own', 'host'):  # the pane's own part of the whole list read
                    state['at_pane_' + key] = state.get('at_pane_' + key, 0.0) + entry[key]
                state['ok'] = state['ok'] and status == 200 and error is None
                if found and status == 200:
                    self.walk_of[found[1].decode()] = walk
                else:
                    state['complete'] = state['ok']


def timed_handler(server_module, tab, log):
    class Timed(server_module.Handler):
        def log_message(self, *args):
            pass  # no access log on stderr: two minutes of four tabs is thousands of lines

        def send_response(self, code, message=None):
            self._four_tab_status = code
            super().send_response(code, message)

        def _send(self, code, body, *args, **kwargs):
            self._four_tab_body = body
            return super()._send(code, body, *args, **kwargs)

        def _timed(self, method):
            WAITS.socket = WAITS.shared = 0.0
            self._four_tab_status = self._four_tab_body = None
            started, error = time.perf_counter(), None
            try:
                method()
            except (BrokenPipeError, ConnectionResetError) as gone:
                error = type(gone).__name__  # the tab gave up first (its own budget): a failure of this list
            finally:
                log.record(tab, self.path, started, time.perf_counter(), self._four_tab_status, WAITS.socket,
                           WAITS.shared, self._four_tab_body, error)

        def do_GET(self):
            self._timed(super().do_GET)

        def do_POST(self):
            self._timed(super().do_POST)

    return Timed


def _percentile(values, fraction):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)] if ordered else None


def _stats(entries, key='seconds'):
    values = [e[key] for e in entries]
    if not values:
        return {'n': 0}
    return {'n': len(values), 'median': round(statistics.median(values), 4),
            'p99': round(_percentile(values, 0.99), 4), 'max': round(max(values), 4)}


def summarize(log, tabs):
    report = {'routes': {}, 'tabs': {}, 'other': {}}
    requests = log.requests
    for route in sorted({e['route'] for e in requests if e['route']}):
        mine = [e for e in requests if e['route'] == route]
        first = [e for e in mine if not e['continuation']]
        walks = [w for w in log.walks.values() if w['route'] == route]
        total = sum(e['seconds'] for e in mine) or 1e-12
        failures = [e for e in mine if e['status'] != 200 or e['error']]
        report['routes'][route] = {
            'requests': len(mine), 'failures': len(failures),
            'failure_kinds': sorted({f"{e['status']}{' ' + e['error'] if e['error'] else ''}" for e in failures}),
            'all_pages': _stats(mine), 'first_pages': _stats(first),
            'first_pages_own': _stats(first, 'own'), 'first_pages_host': _stats(first, 'host'),
            'first_pages_shared_walk': _stats(first, 'shared'),
            # Whole list reads, first page through last: their span (the browser's own work between pages
            # included; a tab's first read repaints per page) and the pane's part of them.
            'walks': {**_stats([{'seconds': w['ended'] - w['started']} for w in walks if w['complete']]),
                      'started': len(walks), 'complete': sum(w['complete'] for w in walks),
                      'pages_median': statistics.median([w['pages'] for w in walks]) if walks else None,
                      'at_pane': _stats([{'seconds': w['at_pane_seconds']} for w in walks if w['complete']]),
                      'at_pane_own': _stats([{'seconds': w['at_pane_own']} for w in walks if w['complete']]),
                      'at_pane_host': _stats([{'seconds': w['at_pane_host']} for w in walks if w['complete']])},
            'own_share': round(sum(e['own'] for e in mine) / total, 4),
            'host_share': round(sum(e['host'] for e in mine) / total, 4),
            'shared_walk_share': round(sum(e['shared'] for e in mine) / total, 4),
            'response_mb': round(sum(e['bytes'] for e in mine) / 1e6, 2)}
    for tab in tabs:
        mine = [e for e in requests if e['tab'] == tab]
        report['tabs'][tab] = {'requests': len(mine), **{route: sum(1 for e in mine if e['route'] == route) for route in ROUTES},
                               **{route + '_first': sum(1 for e in mine if e['route'] == route and not e['continuation'])
                                  for route in ROUTES}}
    paths = {}
    for e in requests:
        if not e['route']:
            paths.setdefault(e['path'], []).append(e)
    report['other'] = {path: {'requests': len(v), 'failures': sum(1 for e in v if e['status'] != 200 or e['error']),
                              'median': round(statistics.median([e['seconds'] for e in v]), 4)}
                       for path, v in sorted(paths.items(), key=lambda kv: -len(kv[1]))[:15]}
    return report


def _machine(before=None):
    """The workstation's load beside the numbers: load average, and the share of all cores busy since ``before``."""
    entry = {'t': time.time(), 'loadavg': [round(value, 2) for value in os.getloadavg()], 'cores': os.cpu_count()}
    try:
        fields = [int(value) for value in Path('/proc/stat').read_text().split('\n', 1)[0].split()[1:]]
        entry['idle'], entry['total'] = fields[3] + fields[4], sum(fields[:8])
        if before and before.get('total') is not None and entry['total'] > before['total']:
            entry['cores_busy'] = round(1 - (entry['idle'] - before['idle']) / (entry['total'] - before['total']), 3)
    except (OSError, ValueError, IndexError):
        pass
    return entry


def bar(summary):
    """Item 61's bar, per list (never per request): first page p99 at most 1 s, the whole list at the pane at most
    3 s at its slowest, no failures."""
    verdicts = {}
    for route, r in summary['routes'].items():
        first, slowest = r['first_pages'].get('p99'), r['walks']['at_pane'].get('max')
        verdicts[route] = {'first_page_p99': first, 'whole_list_slowest': slowest, 'failures': r['failures'],
                           'met': (r['failures'] == 0 and first is not None and first <= 1.0
                                   and slowest is not None and slowest <= 3.0)}
    return verdicts


def _git(*args):
    try:
        return subprocess.run(['git', '-C', str(REPO), *args], capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def _text(report):
    lines = [f"four-tab proof · {report['host']['kind']} host · kept {report['host'].get('kept')} · "
             f"windowed {report['host'].get('windowed')} · {report['seconds']} s · commit {report['commit'][:12]} "
             f"tree {report['tree'][:12]}{' (dirty)' if report['dirty'] else ''}"]
    lines.append(f"{'list':<10} {'reqs':>6} {'fail':>5} {'median':>8} {'p99':>8} {'max':>8} │ {'first':>5} "
                 f"{'median':>8} {'p99':>8} {'max':>8} │ own median {'p99':>8} │ walks {'median':>8} {'p99':>8} "
                 f"{'max':>8} │ own/host/shared share")
    for route, r in report['summary']['routes'].items():
        a, f, o, w = r['all_pages'], r['first_pages'], r['first_pages_own'], r['walks']
        lines.append(f"{route:<10} {r['requests']:>6} {r['failures']:>5} {a.get('median', 0):>8.3f} {a.get('p99', 0):>8.3f} "
                     f"{a.get('max', 0):>8.3f} │ {f['n']:>5} {f.get('median', 0):>8.3f} {f.get('p99', 0):>8.3f} "
                     f"{f.get('max', 0):>8.3f} │ {o.get('median', 0):>10.3f} {o.get('p99', 0):>8.3f} │ "
                     f"{w.get('complete', 0):>5} {w.get('median', 0) or 0:>8.3f} {w.get('p99', 0) or 0:>8.3f} "
                     f"{w.get('max', 0) or 0:>8.3f} │ {r['own_share']:.2f}/{r['host_share']:.2f}/{r['shared_walk_share']:.2f}")
    for route, r in report['summary']['routes'].items():
        p, o = r['walks']['at_pane'], r['walks']['at_pane_own']
        if p.get('n'):
            lines.append(f"{route:<10} whole list at the pane: median {p['median']:.3f} p99 {p['p99']:.3f} max {p['max']:.3f}"
                         f" · its own part: median {o['median']:.3f} p99 {o['p99']:.3f} max {o['max']:.3f}")
    for route, verdict in (report.get('bar') or {}).items():
        lines.append(f"{route:<10} item 61: {'MET' if verdict['met'] else 'MISSED'} (first page p99 "
                     f"{verdict['first_page_p99']}, whole list at the pane slowest {verdict['whole_list_slowest']}, "
                     f"failures {verdict['failures']})")
    host = report['host']
    if host.get('cpu_seconds'):
        refreshes = report['summary']['routes'].get('programs', {}).get('first_pages', {}).get('n') or 0
        reader_cpu = host['cpu_seconds'].get('reader')
        lines.append(f"host CPU over the run: core {host['cpu_seconds'].get('core')} s, Reader {reader_cpu} s"
                     + (f" ({reader_cpu / refreshes:.2f} s per Programs refresh at most, {refreshes} refreshes)"
                        if reader_cpu and refreshes else '')
                     + f"; Reader at end: {json.dumps(host.get('reader_at_end'))}")
    fill = report.get('held_fill')
    if fill:
        lines.append(f"held rows filled before the tabs opened: one first Programs page in {fill['seconds']} s "
                     f"({fill['held_rows']} rows held; host calls {json.dumps(fill['host_calls'], sort_keys=True)}"
                     f"{'; error ' + fill['error'] if fill['error'] else ''})")
    if report.get('host_calls') is not None:
        lines.append(f"host calls during the tabs' run: {json.dumps(report['host_calls'], sort_keys=True)}"
                     + (f"; held at the end: {json.dumps(report['held_end'])}" if report.get('held_end') else ''))
    machine = report.get('machine') or {}
    if machine:
        lines.append(f"machine: load {machine['before'].get('loadavg')} → {machine['after'].get('loadavg')} on "
                     f"{machine['after'].get('cores')} cores, {machine['after'].get('cores_busy')} of all cores busy "
                     f"during the run; rigs running before: {len(report.get('rigs_running_before') or [])}")
    lines.append('per tab: ' + ' · '.join(f"{tab}: {t['requests']} requests (programs {t['programs_first']}, "
                                          f"managers {t['managers_first']}, live {t['live_first']} lists)"
                                          for tab, t in report['summary']['tabs'].items()))
    return '\n'.join(lines)


# @beacon[
#   id=opc-pane-tests@test_four_tab_proof,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The four-tab proof's runner: a scratch host (the stand-in v1 host, or a real one by socket, never the live one), the real pane on four ephemeral ports sharing one ClaudeFacade, four headless tabs for two minutes; per list (Programs week, Managers, live) requests, failures, median, p99, slowest and the pane's own share, with receipts. FOUR_TAB_PROOF=1 through run_isolated_pytest.py only.,
# ]
@pytest.mark.skipif(os.environ.get('FOUR_TAB_PROOF') != '1', reason='the four-tab proof runs only when asked (FOUR_TAB_PROOF=1)')
def test_four_tab_proof():
    seconds = float(os.environ.get('FOUR_TAB_SECONDS', '120'))
    kept, windowed = int(os.environ.get('FOUR_TAB_KEPT', '5400')), int(os.environ.get('FOUR_TAB_WINDOWED', '3400'))
    receipts = Path(os.environ.get('FOUR_TAB_RECEIPTS') or tempfile.mkdtemp(prefix='four-tab-'))
    receipts.mkdir(parents=True, exist_ok=True)
    real_socket = os.environ.get('FOUR_TAB_HOST_SOCKET')
    if real_socket and (LIVE_SOCKET.search(real_socket) or real_socket == f'/tmp/opencode/cc-{os.getuid()}/host.sock'):
        pytest.fail('refused: FOUR_TAB_HOST_SOCKET names the live host socket; start a scratch host (line F rig)')
    assert CHROME.is_file(), f'headless Chromium missing: {CHROME} (set FOUR_TAB_CHROME)'
    private = Path(os.environ['HOME'])  # the isolated runner's private home, removed by the runner
    assert private != REAL_HOME, 'run through transcription-pane/tests/run_isolated_pytest.py (a private HOME)'
    work = Path(tempfile.mkdtemp(prefix='ftp-', dir='/tmp/opencode'))
    (work / 'claude-history').mkdir()
    os.environ['OPENCODE_BASE'], os.environ['OPENCODE_PASSWORD'] = DEAD_OPENCODE, 'four-tab-proof'
    os.environ['CLAUDE_HISTORY_ROOT'] = str(work / 'claude-history')
    standin = rig = None
    rig_mode, reader = os.environ.get('FOUR_TAB_RIG') == '1', os.environ.get('FOUR_TAB_RIG_READER', 'on')
    report = {'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'seconds': seconds,
              'commit': _git('rev-parse', 'HEAD') or '?', 'tree': _git('rev-parse', 'HEAD^{tree}') or '?',
              'dirty': bool(_git('status', '--porcelain', '--untracked-files=no')),
              'command': 'FOUR_TAB_PROOF=1 ' + ' '.join(f'{k}={v}' for k, v in sorted(os.environ.items())
                                                         if k.startswith('FOUR_TAB_') and k != 'FOUR_TAB_PROOF')
                         + ' ' + ' '.join(sys.argv)}
    try:
        if rig_mode:
            report['rigs_running_before'] = _rigs_running()  # full-scale rigs run one at a time on this machine
            rig, first, catalog_wait, ready = start_rig_host(kept, windowed, reader, work)
            socket_path = str(rig.socket)
            report['host'] = {'kind': 'rig', 'kept': kept, 'windowed': windowed, 'row_bytes': ROW_BYTES,
                              'reader': reader, 'first_health_s': first, 'catalog_wait_s': catalog_wait,
                              'host_tree': rig.result.get('host_tree'), 'catalog': ready.get('catalog'),
                              'questions': ready.get('questions'), 'reader_at_start': ready.get('reader')}
        elif real_socket:
            socket_path = real_socket
            report['host'] = {'kind': 'real', 'socket': socket_path}
        else:
            socket_path = str(work / 'h.sock')
            ready, stats = work / 'ready.json', work / 'standin-stats.json'
            standin = subprocess.Popen([sys.executable, str(HERE), '--standin', socket_path, str(kept), str(windowed),
                                        str(ready), str(stats)], stdout=subprocess.DEVNULL, stderr=open(work / 'standin.log', 'wb'))
            deadline = time.monotonic() + 600
            while not ready.exists():
                assert standin.poll() is None and time.monotonic() < deadline, (work / 'standin.log').read_text()[-2000:]
                time.sleep(0.2)
            report['host'] = {'kind': 'stand-in', 'kept': kept, 'windowed': windowed, 'row_bytes': ROW_BYTES}
        import oc_client
        assert oc_client.OPENCODE_BASE == DEAD_OPENCODE, 'run the four-tab proof on its own (OpenCode was configured earlier)'
        import claude_launch
        import claude_live as live
        import server
        from claude_reader import ClaudeReader
        from http.server import ThreadingHTTPServer
        from unittest.mock import patch
        real_connect = live.connect_host_socket

        def timed_connect(*args, **kwargs):
            started = time.perf_counter()
            try:
                connection, gap = real_connect(*args, **kwargs)
            finally:
                WAITS.socket += time.perf_counter() - started
            return TimedSocket(connection), gap

        class TimedEvent(threading.Event):
            def wait(self, timeout=None):
                started = time.perf_counter()
                try:
                    return super().wait(timeout)
                finally:
                    WAITS.shared += time.perf_counter() - started

        flight = contextlib.nullcontext()
        if hasattr(live, '_InventoryFlight'):  # the shared walk, while it exists: its waiters' time is not the pane's own
            class TimedFlight(live._InventoryFlight):
                def __init__(self, client, started):
                    super().__init__(client, started)
                    self.done = TimedEvent()

            flight = patch.object(live, '_InventoryFlight', TimedFlight)
        host_calls, real_call = {}, live.PaneHostClient.call

        def counted_call(client, method, **params):
            kind = (method + (' window' if 'window_days' in params else ' programs' if 'programs' in params else
                              ' ids' if 'execution_ids' in params else ' live' if params.get('live') else
                              ' role' if 'role' in params else '') + (' page' if params.get('cursor') else ''))
            host_calls[kind] = host_calls.get(kind, 0) + 1
            return real_call(client, method, **params)
        log = Log()
        names = ['desktop-1', 'desktop-2', 'desktop-3', 'phone']
        with patch.object(live, 'connect_host_socket', timed_connect), flight, \
                patch.object(live.PaneHostClient, 'call', counted_call):
            facade = live.ClaudeFacade(ClaudeReader([]), live.PaneHostClient(socket_path),
                                       command_client=live.PaneManagerClient(socket_path),
                                       names=claude_launch.SessionNames(), universe_state=server._session_universe)
            held = getattr(facade, 'held_rows', None)
            if held is not None:  # a request waiting while another one follows the host: not the pane's own time
                held.lock = TimedLock(held.lock)
            if held is not None and os.environ.get('FOUR_TAB_WARM', '1') == '1':
                # The held rows fill once per pane process (and once per host process): filled before the tabs open,
                # timed as one first Programs page, and reported beside the steady state the tabs measure.
                started = time.perf_counter()
                try:
                    page, fill_error = facade.sessions(storeRef=facade.store_ref, view='week'), None
                except Exception as error:  # noqa: BLE001 - reported; the run goes on
                    page, fill_error = None, repr(error)
                report['held_fill'] = {'seconds': round(time.perf_counter() - started, 3), 'error': fill_error,
                                       'first_page_rows': len((page or {}).get('sessions') or ()),
                                       'host_calls': dict(host_calls), 'held_rows': len(held.rows)}
                host_calls.clear()
            servers = []
            for name in names:
                httpd = ThreadingHTTPServer(('127.0.0.1', 0), timed_handler(server, name, log))
                httpd.daemon_threads = True
                httpd.claude_reader = facade
                assert httpd.server_address[1] != 9911
                threading.Thread(target=httpd.serve_forever, daemon=True).start()
                servers.append(httpd)
            tabs = [{'name': name, 'url': f'http://127.0.0.1:{httpd.server_address[1]}/' + ('m' if name == 'phone' else ''),
                     'storage': {} if name == 'phone' else DESKTOP_STORAGE, 'phone': name == 'phone'}
                    for name, httpd in zip(names, servers)]
            browser_out = work / 'browser.json'
            cpu = os.times()
            machine_before = _machine()
            processes = {}
            if rig is not None:
                processes = {'core': rig.host.pid, 'reader': ((rig.call('health').get('reader') or {}).get('pid'))}
            cpu_before = {name: _cpu_seconds(pid) for name, pid in processes.items()}
            started = time.monotonic()
            try:
                driver = subprocess.run(['node', str(HERE.parent / 'four_tab_browser.cjs'), str(CHROME),
                                         str(private / 'four-tab-chrome'), str(_free_port()), str(seconds),
                                         str(browser_out), json.dumps(tabs)], capture_output=True, text=True,
                                        timeout=seconds + 120)
            finally:
                wall = time.monotonic() - started
                for httpd in servers:
                    httpd.shutdown()
                    httpd.server_close()
            used = os.times()
            report['machine'] = {'before': machine_before, 'after': _machine(machine_before)}
            if rig is not None:
                after = rig.call('health')
                spent = {name: (round(_cpu_seconds(pid) - cpu_before[name], 2)
                                if cpu_before.get(name) is not None and _cpu_seconds(pid) is not None else None)
                         for name, pid in processes.items()}
                report['host'].update(cpu_seconds=spent, reader_at_end=after.get('reader'), verbs=after.get('verbs'),
                                      pids=processes)
        browser = json.loads(browser_out.read_text()) if browser_out.exists() else {'error': driver.stderr[-2000:]}
        report.update(tabs=tabs, wall_seconds=round(wall, 1),
                      pane_cpu_seconds=round((used.user - cpu.user) + (used.system - cpu.system), 1),
                      summary=summarize(log, names), browser={k: browser.get(k) for k in ('error', 'tabs', 'samples')},
                      driver_exit=driver.returncode, host_calls=dict(host_calls))
        if held is not None:
            report['held_end'] = {'rows': len(held.rows), 'windows': sorted(held.windows),
                                  'programs': len(held.programs), 'version': held.version}
        report['bar'] = bar(report['summary'])
        if standin is not None:
            standin.send_signal(signal.SIGTERM)
            standin.wait(30)
            standin = None
            report['host']['served'] = json.loads(stats.read_text()) if stats.exists() else None
        (receipts / 'receipt.json').write_text(json.dumps(report, indent=2, default=str) + '\n')
        (receipts / 'requests.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in log.requests))
        text = _text(report)
        (receipts / 'summary.txt').write_text(text + '\n')
        print('\n' + text, flush=True)
        assert browser.get('error') is None, browser.get('error')
        # A hidden tab does not poll: every tab must have listed on its own cadence through the whole span.
        for name, counts in report['summary']['tabs'].items():
            wanted = {'managers_first': seconds / 20} if name == 'phone' else {
                'programs_first': 2, 'managers_first': 2, 'live_first': seconds / 10}
            assert all(counts[key] >= minimum for key, minimum in wanted.items()), (name, counts)
            times = [e['started'] for e in log.requests if e['tab'] == name and e['route']]
            assert max(times) - min(times) >= min(0.75 * seconds, seconds - 10), (name, 'stopped polling',
                                                                                   max(times) - min(times))
    finally:
        if standin is not None:
            standin.kill()
            standin.wait(10)
        if rig is not None:
            try:
                log = (rig.scratch / 'host.log').read_bytes()[-20000:]
                (receipts / 'rig-host.log.tail').write_bytes(log)
            except OSError:
                pass
            rig.stop_host()
            rig.close()
            shutil.rmtree(rig.scratch, ignore_errors=True)
        _stop_own_chrome(work / 'browser.json.pid', private / 'four-tab-chrome')
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(private / 'four-tab-chrome', ignore_errors=True)


def _stop_own_chrome(pid_file, profile):
    """If the driver died before closing it, stop the one Chromium it started: by its PID, checked by this run's
    own profile path on its command line (never by pattern)."""
    try:
        pid = int(pid_file.read_text())
        command = Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0', b' ')
    except (OSError, ValueError):
        return
    if ('--user-data-dir=' + str(profile)).encode() in command:
        os.kill(pid, signal.SIGKILL)


if __name__ == '__main__' and len(sys.argv) == 7 and sys.argv[1] == '--standin':
    serve_standin(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), sys.argv[5], sys.argv[6])
elif __name__ == '__main__' and len(sys.argv) == 5 and sys.argv[1] == '--build-store':
    build_store(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
