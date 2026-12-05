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
percentile and slowest, over every page, over the first pages and over whole list reads (first page through last,
linked by cursor), and the pane's own share: a request's time less the time its thread spent blocked on the host
socket. Deltas (``since=`` answers) carry their own times, bytes and removed counts, and each tab's steady state
(after the warm-up) must hold no ``delta:false`` full list (design §9).

The optional extensions, each off by default:

- ``FOUR_TAB_WARMUP`` (10 s): every tab is opened, then loads for this long before the measured span, so the first
  full walk is the load and never a steady-state poll. ``FOUR_TAB_SECONDS`` (120) is the measured span after it.
- ``FOUR_TAB_SWEEP=week|retained|both``: several runs at fixed sizes in one invocation and the flatness test of
  design §8 (a delta's p99 within 1.2x): retained 5,400 → 100,000 kept with the week fixed at 3,400, the week
  3,400 → 34,000, or both.
- ``FOUR_TAB_HOST_CALLS=1``: the same size with one tab and with four; the App must ask the host the same a minute
  either way (one follower, not one per tab).
- ``FOUR_TAB_HISTORY_HOLD`` (10 s): ``facade.history_lock`` is held on its own thread while the tabs full-load; a
  timed Manager read under it must answer, and so must each Manager first page that overlaps the hold (≤ 200 ms).
- ``FOUR_TAB_WARM=1`` (the default): the store fills once per pane process before the tabs open, timed and reported
  apart (``store_fill``), with the host calls of the run counted by kind.
- ``FOUR_TAB_SMOKE=1``: a no-browser smoke check that the stand-in host feeds ``facade.claude_list`` — fill, a
  ``since`` delta and the real route's full/delta envelopes — run when the store lands, not part of the proof.

Run it only through the pane's isolated runner (a private HOME: none of Dan's settings), on its own:

    FOUR_TAB_PROOF=1 FOUR_TAB_KEPT=5400 FOUR_TAB_WINDOWED=3400 FOUR_TAB_RECEIPTS=<a folder under oc-scratch> \\
        <python with pytest> transcription-pane/tests/run_isolated_pytest.py \\
        transcription-pane/tests/test_four_tab_proof.py -q -s -k proof

Without FOUR_TAB_PROOF=1 only the stand-in's own selection check and the harness's calculation checks run. No
OpenCode service is used (OPENCODE_BASE points at a closed port), no live socket or port 9911 is opened, and
dictation.json is never read or copied.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
import base64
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
ROUTES = ('programs', 'managers', 'live', 'one-row')
LIST_ROUTES = ('programs', 'managers', 'live')  # the lists item 61 measures; one-row reads are lookups
DELTA_ROUTES = ('programs', 'managers')  # the routes whose steady state must be ``since`` deltas, never full walks
DELTA_P99_SECONDS = 0.100  # design §9: a delta poll's p99 at the pane
FLATNESS_LIMIT = 1.2  # design §8: a delta's time within 1.2x across the size sweeps
FLATNESS_FLOOR = 0.001  # timer noise below 1 ms is not growth (every real delta is far under the 100 ms target)
STEADY_FULL_ALLOWED = 0  # design §9: zero delta:false answers in a tab's steady state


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
    """v1 ``list``/``state``/``health``/``program_activity``/``changes`` over fixed records, answering at once: each
    distinct selection is planned once with the host's own list_view, ordered by native UUID; a page is a slice of
    it, joined from rows serialized on first use. Cursors are opaque and bound to the plan.

    The store is fixed once the host starts, so ``changes`` answers the version probe with the store's head and every
    follow after it with an empty change set: a delta poll in this proof measures the App's own work, never rows."""

    IMPLEMENTED = ['list', 'state', 'health', 'program_activity', 'changes']

    def __init__(self, records):
        self.records = records
        self.by_id = {r['execution_id']: r for r in records}
        self.plans, self.rows, self.lock = {}, {}, threading.Lock()
        self.stats = {}
        self.version, self.store = 1, 'four-tab-standin-store'  # a fixed store's change number never moves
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
                      'questions': 1, 'process_witness': 'four-tab-standin',
                      'load': {'rows_behind_sets': 0, 'loop_lag_ms_max_60s': 0}}
        elif method == 'changes':
            # The follow contract ([ap:HHYXMF] §4): the version probe (``since`` beyond the head) learns the head;
            # a follow from it gets the changes since then, of which a fixed store has none.
            since = params.get('since')
            if type(since) is not int or since < 0:
                raise ValueError('since is a card version (an integer)')
            result = {'rows': [], 'has_more': False, 'version': self.version, 'store': self.store}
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


def test_standin_answers_the_changes_follow():
    """The follower's question ([ap:HHYXMF] §4): the version probe learns the fixed store's head and token, every
    follow after it answers no changes, and health advertises the question it answers."""
    host = StandinHost(synthetic_records(40, 20, managers=3, live=0))
    probe = json.loads(host.answer('changes', {'since': 1 << 62, 'fields': 'card', 'limit': 1}))['result']
    assert probe['rows'] == [] and probe['has_more'] is False
    assert probe['store'] and type(probe['version']) is int
    follow = json.loads(host.answer('changes', {'since': probe['version'], 'fields': 'summary', 'limit': 100}))['result']
    assert follow['rows'] == [] and follow['version'] == probe['version'] and follow['store'] == probe['store']
    health = json.loads(host.answer('health', {}))['result']
    assert health['questions'] == 1 and 'changes' in health['implemented']
    with pytest.raises(ValueError):
        host.answer('changes', {'since': 'soon'})


@pytest.mark.skipif(os.environ.get('FOUR_TAB_SMOKE') != '1',
                    reason='the store smoke check needs a scratch socket and the pane facade (FOUR_TAB_SMOKE=1)')
def test_standin_feeds_the_list_store():
    """The harness's integration assumption without a browser: the stand-in host answers the follower's ``changes``
    question, the first Programs read fills ``facade.claude_list``, and a ``since`` poll comes back as a delta
    (empty rows, no removed) — the shape the four-tab run then measures."""
    os.environ['OPENCODE_BASE'], os.environ['OPENCODE_PASSWORD'] = DEAD_OPENCODE, 'four-tab-proof'
    import claude_live as live
    import oc_client
    import server
    from claude_reader import ClaudeReader
    from http.server import ThreadingHTTPServer
    from urllib.parse import quote
    from urllib.request import urlopen
    assert oc_client.OPENCODE_BASE == DEAD_OPENCODE, 'run the smoke check on its own (OpenCode was configured earlier)'
    work = Path(tempfile.mkdtemp(prefix='four-tab-smoke-', dir='/tmp/opencode'))
    (work / 'claude-history').mkdir()
    os.environ['CLAUDE_HISTORY_ROOT'] = str(work / 'claude-history')
    socket_path, ready, stats = str(work / 'h.sock'), work / 'ready.json', work / 'stats.json'
    host = subprocess.Popen([sys.executable, str(HERE), '--standin', socket_path, '600', '400', str(ready), str(stats)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 120
        while not ready.exists():
            assert host.poll() is None and time.monotonic() < deadline, host.stderr.read()[-2000:]
            time.sleep(0.1)
        facade = live.ClaudeFacade(ClaudeReader([]), live.PaneHostClient(socket_path),
                                   command_client=live.PaneManagerClient(socket_path),
                                   universe_state=server._session_universe)
        page = facade.sessions(storeRef=facade.store_ref, view='week')
        store = facade.claude_list
        snapshot = store.snapshot
        assert page['sessions'], 'the first Programs read did not fill the store'
        assert snapshot is not None and snapshot.members.get('week'), 'no week membership published'
        assert store.rows, 'no host records held'
        if hasattr(store, 'answer'):
            delta = store.answer('week', since=snapshot.version)
            assert delta.get('delta') is True, 'a since poll was not a delta'
            assert delta.get('sessions') == [] and delta.get('removed') == []
            assert delta.get('version') == snapshot.version
            full = store.answer('manager' if 'manager' in snapshot.members else 'week')
            assert full.get('delta') is False and full.get('sessions')
        # The same through the real route the tabs use: the timed log must see a full walk, then a delta poll,
        # then a full Manager page — the shapes its summary and steady-state assertions are built on.
        log = Log()
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), timed_handler(server, 'smoke', log))
        httpd.daemon_threads = True
        httpd.claude_reader = facade
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{httpd.server_address[1]}/api/claude/sessions?details=0&native=0'
        try:
            url, page, version = base + '&view=week', None, None
            while url:
                page = json.loads(urlopen(url, timeout=30).read())
                version = page.get('version') or version
                url = (base + '&view=week&cursor=' + quote(page['nextCursor'])) if page.get('nextCursor') else None
            assert page and page['delta'] is False and version
            steady = time.perf_counter()
            delta = json.loads(urlopen(base + '&view=week&since=' + quote(version), timeout=30).read())
            assert delta['delta'] is True and delta['sessions'] == [] and delta['removed'] == []
            manager = json.loads(urlopen(base + '&role=Manager', timeout=30).read())
            assert manager['delta'] is False and manager['sessions']
            summary = summarize(log, ['smoke'], steady_from=steady, seconds=1)
            assert summary['routes']['programs']['delta_polls'] == 1
            assert summary['routes']['programs']['full_after_steady'] == 0
            assert summary['routes']['programs']['first_pages']['n'] == 1
            assert summary['routes']['managers']['first_pages']['n'] == 1
            assert all(entry['walk'] is None for entry in log.requests if entry['delta'] is True)
            assert all(entry['bytes'] > 0 for entry in log.requests if entry['route'])
        finally:
            httpd.shutdown()
            httpd.server_close()
    finally:
        host.terminate()
        try:
            host.wait(20)
        except subprocess.TimeoutExpired:
            host.kill()
        shutil.rmtree(work, ignore_errors=True)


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


ANSWER_CURSOR = re.compile(rb'"nextCursor"\s*:\s*"([^"]+)"')
ANSWER_DELTA = re.compile(rb'"delta"\s*:\s*(true|false)')
ANSWER_VERSION = re.compile(rb'"version"\s*:\s*"([^"]{1,120})"')
ANSWER_REMOVED = re.compile(rb'"removed"\s*:\s*\[(.*?)\]', re.S)


def route_of(path):
    """The route a pane request belongs to, and its parsed query, from the URL alone (the tab's own port names the
    tab). ``one-row`` is the contract's indexed read (rule 8), measured apart from the lists."""
    url = urlsplit(path)
    query = parse_qs(url.query)
    if url.path != '/api/claude/sessions':
        return None, query
    if query.get('live') == ['1']:
        return 'live', query
    if query.get('role') == ['Manager']:
        return 'managers', query
    if query.get('executionId') or query.get('uuid'):
        return 'one-row', query
    view = (query.get('view') or ['week'])[0]
    return ('programs' if view == 'week' else 'programs-' + view), query


def parse_answer(body):
    """The list envelope's delta facts read from its bytes, without decoding megabytes of rows: ``delta`` (None when
    the answer does not say), its ``version`` token and the count of ``removed`` ids."""
    if not isinstance(body, (bytes, bytearray)):
        return {'delta': None, 'version': None, 'removed': None}
    delta = ANSWER_DELTA.search(body)
    version = ANSWER_VERSION.search(body)
    removed = ANSWER_REMOVED.search(body)
    return {'delta': (delta.group(1) == b'true') if delta else None,
            'version': version.group(1).decode('utf-8', 'replace') if version else None,
            'removed': None if removed is None else removed.group(1).count(b'"') // 2}


class Log:
    """Every pane request of the run, and the cursor chains that make whole list reads. A delta answer closes no
    walk: it is one poll, not a page of a full list."""

    CURSOR = ANSWER_CURSOR

    def __init__(self):
        self.lock = threading.Lock()
        self.requests, self.walk_of, self.walks = [], {}, {}

    def record(self, tab, path, started, ended, status, host, shared, body, error):
        url = urlsplit(path)
        route, query = route_of(path)
        cursor = (query.get('cursor') or [None])[0]
        since = (query.get('since') or [None])[0]
        answer = parse_answer(body) if route else {'delta': None, 'version': None, 'removed': None}
        found = self.CURSOR.search(body) if route and isinstance(body, (bytes, bytearray)) else None
        entry = {'tab': tab, 'path': url.path, 'route': route, 'continuation': cursor is not None,
                 'since': since, 'delta': answer['delta'], 'version': answer['version'],
                 'removed': answer['removed'], 'started': started, 'seconds': ended - started, 'status': status,
                 'host': host, 'shared': shared, 'own': max(0.0, ended - started - host - shared),
                 'bytes': len(body) if body else 0, 'error': error, 'walk': None}
        with self.lock:
            self.requests.append(entry)
            if route and answer['delta'] is not True:  # deltas are polls; only a full answer pages a walk
                walk = self.walk_of.pop(cursor, None) if cursor else None
                if walk is None:
                    walk = len(self.walks)
                    self.walks[walk] = {'tab': tab, 'route': route, 'started': started, 'ended': ended,
                                        'pages': 0, 'ok': True, 'complete': False}
                entry['walk'] = walk
                state = self.walks[walk]
                state['pages'] += 1
                state['ended'] = ended
                for key in ('seconds', 'own', 'host'):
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


CUT_SECONDS = 2.0  # a request answered nothing because the tabs closed: it ended this close to the run's last one


def _steady_full(entries, walks, steady_from):
    """Per tab, the full (``delta:false``) answers whose whole walk began after the tab's steady state began: zero in
    a build where every steady-state poll is a ``since`` answer. The boundary is the browser's warm-up end when it
    reports one, else the tab's first completed walk on this route (a restart walk after steady is a violation)."""
    counts = {}
    for tab in sorted({e['tab'] for e in entries}):
        mine = [e for e in entries if e['tab'] == tab]
        boundary = steady_from
        if boundary is None:
            ends = [walks[e['walk']]['ended'] for e in mine
                    if e['walk'] is not None and walks[e['walk']]['complete']]
            boundary = min(ends) if ends else None
        counts[tab] = sum(1 for e in mine if e['delta'] is False and e['walk'] is not None and
                          (boundary is None or walks[e['walk']]['started'] >= boundary))
    return counts


def summarize(log, tabs, steady_from=None, seconds=None):
    report = {'routes': {}, 'tabs': {}, 'other': {},
              'steady': {'from': steady_from, 'seconds': seconds}}
    requests = log.requests
    last = max((e['started'] + e['seconds'] for e in requests), default=0.0)
    for route in sorted({e['route'] for e in requests if e['route']}):
        mine = [e for e in requests if e['route'] == route]
        first = [e for e in mine if not e['continuation'] and e['walk'] is not None]  # full walks' first pages
        delta = [e for e in mine if e['delta'] is True]
        full = [e for e in mine if e['delta'] is False]
        walks = [w for w in log.walks.values() if w['route'] == route]
        total = sum(e['seconds'] for e in mine) or 1e-12
        # Cut by the run's end: no status sent and no error, because the browser closed its tabs (the window ended),
        # never a refusal or a tab giving up (those carry a status or an error, and stay failures).
        cut = [e for e in mine if e['status'] is None and not e['error']
               and last - (e['started'] + e['seconds']) <= CUT_SECONDS]
        failures = [e for e in mine if (e['status'] != 200 or e['error']) and e not in cut]
        steady_full = _steady_full(mine, log.walks, steady_from)
        report['routes'][route] = {
            'requests': len(mine), 'failures': len(failures), 'cut_at_end': len(cut),
            'failure_kinds': sorted({f"{e['status']}{' ' + e['error'] if e['error'] else ''}" for e in failures}),
            'all_pages': _stats(mine), 'first_pages': _stats(first),
            'first_pages_own': _stats(first, 'own'), 'first_pages_host': _stats(first, 'host'),
            'first_pages_shared_walk': _stats(first, 'shared'),
            'delta_polls': len(delta), 'delta': _stats(delta), 'delta_bytes': _stats(delta, 'bytes'),
            'delta_removed': sum(e['removed'] or 0 for e in delta),
            'full_answers': _stats(full), 'full_bytes': _stats(full, 'bytes'),
            'answers_without_delta': sum(1 for e in mine if e['delta'] is None),
            'full_after_steady': sum(steady_full.values()), 'full_after_steady_by_tab': steady_full,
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
                               **{route + '_first': sum(1 for e in mine if e['route'] == route and not e['continuation']
                                                         and e['walk'] is not None) for route in ROUTES},
                               **{route + '_delta': sum(1 for e in mine if e['route'] == route and e['delta'] is True)
                                  for route in ROUTES},
                               'delta_polls': sum(1 for e in mine if e['delta'] is True),
                               'full_after_steady': sum(r['full_after_steady_by_tab'].get(tab, 0)
                                                        for r in report['routes'].values())}
    paths = {}
    for e in requests:
        if not e['route']:
            paths.setdefault(e['path'], []).append(e)
    report['other'] = {path: {'requests': len(v), 'failures': sum(1 for e in v if e['status'] != 200 or e['error']),
                              'median': round(statistics.median([e['seconds'] for e in v]), 4)}
                       for path, v in sorted(paths.items(), key=lambda kv: -len(kv[1]))[:15]}
    all_delta = [e for e in requests if e['delta'] is True]
    report['delta'] = {'polls': len(all_delta), 'seconds': _stats(all_delta), 'bytes': _stats(all_delta, 'bytes')}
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
    """Design §9's targets, per list (never per request): first page p99 at most 1 s, the whole list at the pane at
    most 3 s at its slowest, no failures; and for the ``since`` lists a delta poll's p99 at most 100 ms with zero
    full (``delta:false``) answers in a tab's steady state."""
    verdicts = {}
    for route, r in summary['routes'].items():
        if route not in LIST_ROUTES:
            continue
        first, slowest = r['first_pages'].get('p99'), r['walks']['at_pane'].get('max')
        delta_p99 = r['delta'].get('p99') if r.get('delta_polls') else None
        needs_delta, needs_steady = route in DELTA_ROUTES, route in DELTA_ROUTES
        verdicts[route] = {
            'first_page_p99': first, 'whole_list_slowest': slowest, 'failures': r['failures'],
            'delta_polls': r.get('delta_polls', 0), 'delta_p99': delta_p99,
            'full_after_steady': r.get('full_after_steady'),
            'met': (r['failures'] == 0 and first is not None and first <= 1.0
                    and slowest is not None and slowest <= 3.0
                    and (not needs_delta or (delta_p99 is not None and delta_p99 <= DELTA_P99_SECONDS))
                    and (not needs_steady or r.get('full_after_steady') == STEADY_FULL_ALLOWED))}
    return verdicts


# ------------------------------------------------------------------- the harness's own calculations (unit-tested)

SWEEP_SIZES = {
    # design §8/§9: the delta's time stays within 1.2x while the retained store grows and while the week grows.
    # 'both' reuses the shared low run for each comparison, never duplicating it.
    'retained': [('retained-1', {'kept': 5400, 'windowed': 3400}),
                 ('retained-2', {'kept': 100000, 'windowed': 3400})],
    'week': [('week-1', {'kept': 5400, 'windowed': 3400}),
             ('week-2', {'kept': 34000, 'windowed': 34000})],
    'both': [('retained-1', {'kept': 5400, 'windowed': 3400}),
             ('retained-2', {'kept': 100000, 'windowed': 3400}),
             ('week-2', {'kept': 34000, 'windowed': 34000})],
}


def sweep_configs(mode, base):
    """The size configs one invocation runs: the base proof alone, or a sweep's fixed pairs (its low point is the
    design's 5,400 kept / 3,400 in the week, so runs compare like with like across invocations)."""
    mode = (mode or '').strip().lower()
    if not mode:
        return [dict(base, label='base')]
    if mode not in SWEEP_SIZES:
        raise ValueError(f'FOUR_TAB_SWEEP must be one of {", ".join(SWEEP_SIZES)} (or empty), not {mode!r}')
    return [dict(config, label=label) for label, config in SWEEP_SIZES[mode]]


def flatness(low, high, limit=FLATNESS_LIMIT, floor=FLATNESS_FLOOR):
    """A delta's p99 at the larger size over its p99 at the smaller: at most ``limit``. A sub-millisecond pair is
    timer noise (the floor keeps 0.4 ms vs 0.6 ms from reading as growth); every real delta is under 100 ms."""
    if low is None or high is None:
        return {'low': low, 'high': high, 'ratio': None, 'met': None}
    ratio = max(high, floor) / max(low, floor)
    return {'low': low, 'high': high, 'ratio': round(ratio, 3), 'limit': limit, 'met': ratio <= limit}


def host_calls_per_minute(calls, seconds):
    """The App's host calls a minute over a run, in total and by kind."""
    minutes = max(0.0, seconds) / 60
    total = sum(calls.values())
    return {'calls': total, 'minutes': round(minutes, 3),
            'per_minute': round(total / minutes, 2) if minutes else None,
            'by_kind': {kind: round(count / minutes, 2) if minutes else None
                        for kind, count in sorted(calls.items())}}


def compare_host_rates(one, four, limit=1.25, slack=2.0):
    """One tab against four: the same host rate (within a quarter, or two calls a minute, either way)."""
    a, b = one.get('per_minute'), four.get('per_minute')
    if a is None or b is None:
        return {'one': a, 'four': b, 'ratio': None, 'met': None}
    return {'one': a, 'four': b, 'ratio': round(b / a, 3) if a else None, 'limit': limit, 'slack': slack,
            'met': b <= a * limit + slack and a <= b * limit + slack}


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
             f"windowed {report['host'].get('windowed')} · {report['seconds']} s measured + "
             f"{report.get('warmup')} s warm-up · commit {report['commit'][:12]} "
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
        if r.get('delta_polls'):
            d, db = r['delta'], r['delta_bytes']
            lines.append(f"{route:<10} delta polls {r['delta_polls']}: median {d.get('median', 0):.4f} "
                         f"p99 {d.get('p99', 0):.4f} max {d.get('max', 0):.4f} s · bytes median "
                         f"{db.get('median', 0):,.0f} p99 {db.get('p99', 0):,.0f} · removed {r['delta_removed']} · "
                         f"full answers {r['full_answers'].get('n', 0)} · full after steady "
                         f"{r.get('full_after_steady')} over {len(r.get('full_after_steady_by_tab') or ())} tabs")
    for route, r in report['summary']['routes'].items():
        p, o = r['walks']['at_pane'], r['walks']['at_pane_own']
        if p.get('n'):
            lines.append(f"{route:<10} whole list at the pane: median {p['median']:.3f} p99 {p['p99']:.3f} max {p['max']:.3f}"
                         f" · its own part: median {o['median']:.3f} p99 {o['p99']:.3f} max {o['max']:.3f}")
    for route, verdict in (report.get('bar') or {}).items():
        lines.append(f"{route:<10} design §9: {'MET' if verdict['met'] else 'MISSED'} (first page p99 "
                     f"{verdict['first_page_p99']}, whole list at the pane slowest {verdict['whole_list_slowest']}, "
                     f"failures {verdict['failures']}, delta p99 {verdict['delta_p99']} over "
                     f"{verdict['delta_polls']} polls, full after steady {verdict['full_after_steady']}; cut by the "
                     f"run's end, not failures: {report['summary']['routes'][route].get('cut_at_end', 0)})")
    host = report['host']
    if host.get('cpu_seconds'):
        refreshes = report['summary']['routes'].get('programs', {}).get('first_pages', {}).get('n') or 0
        reader_cpu = host['cpu_seconds'].get('reader')
        lines.append(f"host CPU over the run: core {host['cpu_seconds'].get('core')} s, Reader {reader_cpu} s"
                     + (f" ({reader_cpu / refreshes:.2f} s per Programs refresh at most, {refreshes} refreshes)"
                        if reader_cpu and refreshes else '')
                     + f"; Reader at end: {json.dumps(host.get('reader_at_end'))}")
    fill = report.get('store_fill')
    if fill:
        lines.append(f"store filled before the tabs opened: one first Programs page in {fill['seconds']} s "
                     f"({fill.get('store_rows')} rows held; views {fill.get('store_views')}; host calls "
                     f"{json.dumps(fill['host_calls'], sort_keys=True)}"
                     f"{'; error ' + fill['error'] if fill['error'] else ''})")
    if report.get('host_calls') is not None:
        rate = report.get('host_rate') or {}
        lines.append(f"host calls during the tabs' run: {json.dumps(report['host_calls'], sort_keys=True)} = "
                     f"{rate.get('per_minute')} a minute ({json.dumps(rate.get('by_kind') or {}, sort_keys=True)})"
                     + (f"; held at the end: {json.dumps(report['store_end'])}" if report.get('store_end') else ''))
    hold = report.get('history_lock_hold')
    if hold:
        lines.append(f"history_lock: held {hold.get('seconds')} s from {hold.get('requested')} (acquired "
                     f"{hold.get('acquired')}, released {hold.get('released')}); timed Manager read under it: "
                     f"{hold.get('manager_probe_seconds')} s ({hold.get('manager_probe_rows')} rows"
                     f"{', error ' + hold['manager_probe_error'] if hold.get('manager_probe_error') else ''}); "
                     f"browser Manager first pages overlapping: {hold.get('browser_manager_pages')} with slowest "
                     f"{hold.get('browser_manager_slowest')} s")
    machine = report.get('machine') or {}
    if machine:
        lines.append(f"machine: load {machine['before'].get('loadavg')} → {machine['after'].get('loadavg')} on "
                     f"{machine['after'].get('cores')} cores, {machine['after'].get('cores_busy')} of all cores busy "
                     f"during the run; rigs running before: {len(report.get('rigs_running_before') or [])}")
    for name, sweep in (report.get('sweeps') or {}).items():
        for route, item in sweep.items():
            if not isinstance(item, dict) or item.get('met') is None:
                continue
            lines.append(f"sweep {name} · {route}: delta p99 {item['low']} → {item['high']} s = {item['ratio']}x "
                         f"({'flat' if item['met'] else 'GREW'}; design §8 allows {item['limit']}x)")
    for label, item in (report.get('host_rate_comparison') or {}).items():
        if not isinstance(item, dict) or item.get('met') is None:
            continue
        lines.append(f"host rate {label}: one tab {item['one']} a minute, four tabs {item['four']} a minute "
                     f"(ratio {item['ratio']}; {'same' if item['met'] else 'DIFFERENT'})")
    lines.append('per tab: ' + ' · '.join(
        f"{tab}: {t['requests']} requests (programs {t['programs_first']} full + {t['programs_delta']} delta, "
        f"managers {t['managers_first']} + {t['managers_delta']}, live {t['live']}), full after steady "
        f"{t['full_after_steady']}" for tab, t in report['summary']['tabs'].items()))
    return '\n'.join(lines)


# @beacon[
#   id=opc-pane-tests@test_four_tab_proof,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The four-tab proof's runner: a scratch host (the stand-in v1 host, or a real one by socket, never the live one), the real pane on four ephemeral ports sharing one ClaudeFacade, headless tabs for a warm-up plus a measured span; per list requests, failures, medians, p99s, the pane's own share, delta polls with their bytes, whole-list walks, and the zero full lists a steady state allows; optional size sweeps, one-tab versus four host rates, and a history_lock holder. FOUR_TAB_PROOF=1 through run_isolated_pytest.py only.,
# ]
@pytest.mark.skipif(os.environ.get('FOUR_TAB_PROOF') != '1', reason='the four-tab proof runs only when asked (FOUR_TAB_PROOF=1)')
def test_four_tab_proof():
    seconds = float(os.environ.get('FOUR_TAB_SECONDS', '120'))
    warmup = float(os.environ.get('FOUR_TAB_WARMUP', '10'))
    assert warmup >= 1, 'the steady-state proof needs a warm-up before its measured span (FOUR_TAB_WARMUP)'
    kept, windowed = int(os.environ.get('FOUR_TAB_KEPT', '5400')), int(os.environ.get('FOUR_TAB_WINDOWED', '3400'))
    receipts = Path(os.environ.get('FOUR_TAB_RECEIPTS') or tempfile.mkdtemp(prefix='four-tab-'))
    receipts.mkdir(parents=True, exist_ok=True)
    real_socket = os.environ.get('FOUR_TAB_HOST_SOCKET')
    if real_socket and (LIVE_SOCKET.search(real_socket) or real_socket == f'/tmp/opencode/cc-{os.getuid()}/host.sock'):
        pytest.fail('refused: FOUR_TAB_HOST_SOCKET names the live host socket; start a scratch host (line F rig)')
    assert CHROME.is_file(), f'headless Chromium missing: {CHROME} (set FOUR_TAB_CHROME)'
    private = Path(os.environ['HOME'])  # the isolated runner's private home, removed by the runner
    assert private != REAL_HOME, 'run through transcription-pane/tests/run_isolated_pytest.py (a private HOME)'
    os.environ['OPENCODE_BASE'], os.environ['OPENCODE_PASSWORD'] = DEAD_OPENCODE, 'four-tab-proof'
    history_root = Path(tempfile.mkdtemp(prefix='four-tab-history-', dir='/tmp/opencode'))
    os.environ['CLAUDE_HISTORY_ROOT'] = str(history_root)  # one root for every run: pane modules may cache it
    sweep = os.environ.get('FOUR_TAB_SWEEP', '')
    configs = sweep_configs(sweep, {'kept': kept, 'windowed': windowed})
    tab_counts = [1, 4] if os.environ.get('FOUR_TAB_HOST_CALLS') == '1' else [4]
    if real_socket:
        assert len(configs) * len(tab_counts) == 1, 'a real host socket serves one run; no sweep or one-tab pair'
    runs, logs = [], []
    base = {'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            'commit': _git('rev-parse', 'HEAD') or '?', 'tree': _git('rev-parse', 'HEAD^{tree}') or '?',
            'dirty': bool(_git('status', '--porcelain', '--untracked-files=no')),
            'command': 'FOUR_TAB_PROOF=1 ' + ' '.join(f'{k}={v}' for k, v in sorted(os.environ.items())
                                                       if k.startswith('FOUR_TAB_') and k != 'FOUR_TAB_PROOF')
                       + ' ' + ' '.join(sys.argv)}
    try:
        for config in configs:
            for count in tab_counts:
                label = f"{config['label']}-{count}tab"
                run, log = _run_once(config, _tabs_for(count), seconds, warmup, receipts=receipts, label=label, base=base)
                runs.append(run)
                logs.append((label, log))
    finally:
        shutil.rmtree(history_root, ignore_errors=True)
    report = {**base, 'seconds': seconds, 'warmup': warmup, 'sweep': sweep or None,
              'tab_counts': tab_counts, 'runs': runs}
    by_label = {run['label']: run for run in runs}
    if sweep:
        report['sweeps'] = _sweep_results(sweep, by_label)
    if len(tab_counts) > 1:
        report['host_rate_comparison'] = _host_rate_results(by_label, configs)
    if len(runs) == 1:  # one run's own top-level fields, so a single-run receipt reads exactly as before
        report.update({key: value for key, value in runs[0].items() if key not in report})
    (receipts / 'receipt.json').write_text(json.dumps(report, indent=2, default=str) + '\n')
    (receipts / 'requests.jsonl').write_text(''.join(
        json.dumps({**entry, **({} if len(runs) == 1 else {'run': label})}) + '\n'
        for label, log in logs for entry in log.requests))
    text = _combined_text(report, runs)
    (receipts / 'summary.txt').write_text(text + '\n')
    print('\n' + text, flush=True)
    _assert_runs(report, seconds, logs)


def _combined_text(report, runs):
    """Combined multi-run summary, skipping sweep metadata entries ('low'/'high') and unmeasured comparisons."""
    text = '\n\n'.join(_text(run) for run in runs)
    for name, sweep_result in (report.get('sweeps') or {}).items():
        for route, item in sweep_result.items():
            if not isinstance(item, dict) or item.get('met') is None:
                continue
            text += (f"\nsweep {name} · {route}: delta p99 {item['low']} → {item['high']} s = {item['ratio']}x "
                     f"({'flat' if item['met'] else 'GREW'}; design §8 allows {item['limit']}x)")
    for label, item in (report.get('host_rate_comparison') or {}).items():
        if not isinstance(item, dict) or item.get('met') is None:
            continue
        text += (f"\nhost rate {label}: one tab {item['one']} a minute, four tabs {item['four']} a minute "
                 f"(ratio {item['ratio']}; {'same' if item['met'] else 'DIFFERENT'})")
    return text


def _tabs_for(count):
    """The tabs a run opens: `count` desktops, and the phone at four (the App's three real tabs and the phone)."""
    names = ['desktop-1', 'desktop-2', 'desktop-3'][:max(1, min(3, count))]
    return names + (['phone'] if count >= 4 else [])


def _store_state(facade):
    """The App list store's held state for the receipt: host records, published views and the version token."""
    store = getattr(facade, 'claude_list', None)
    if store is None:
        return None
    snapshot = getattr(store, 'snapshot', None)
    return {'rows': len(getattr(store, 'rows', {}) or {}),
            'views': {name: len(ids) for name, ids in (snapshot.members.items() if snapshot is not None else ())},
            'version': snapshot.version if snapshot is not None else getattr(store, 'version', None),
            'host': dict(getattr(store, 'host', {}) or {})}


def _begin_history_hold(facade, seconds):
    """Take ``facade.history_lock`` for ``seconds`` on its own thread and say when: the Manager list must answer
    while the conversation lane is held (design §9). None when there is no such lock or no hold is asked."""
    lock = getattr(facade, 'history_lock', None)
    if lock is None or seconds <= 0:
        return None, None
    hold = {'seconds': seconds, 'requested': None, 'acquired': None, 'released': None}
    entered = threading.Event()

    def watched():
        hold['requested'] = time.perf_counter()
        with lock:
            hold['acquired'] = time.perf_counter()
            entered.set()
            time.sleep(seconds)
        hold['released'] = time.perf_counter()

    thread = threading.Thread(target=watched, daemon=True, name='history-lock-holder')
    thread.start()
    entered.wait(10)
    return thread, hold


def _run_once(config, names, seconds, warmup, *, receipts, label, base):
    """One measured run: its own scratch host, one real pane process whose ports name the tabs, ``names`` headless
    tabs open for ``warmup`` seconds of load then ``seconds`` of measured steady state. Returns its report and log
    and writes the run's own receipts; the caller compares runs and asserts."""
    kept, windowed = config['kept'], config['windowed']
    run = {**{key: base[key] for key in ('started_utc', 'commit', 'tree', 'dirty', 'command')},
           'label': label, 'config': dict(config), 'seconds': seconds, 'warmup': warmup}
    rig_mode, reader = os.environ.get('FOUR_TAB_RIG') == '1', os.environ.get('FOUR_TAB_RIG_READER', 'on')
    private = Path(os.environ['HOME'])
    work = Path(tempfile.mkdtemp(prefix=f'ftp-{label}-', dir='/tmp/opencode'))
    profile = private / f'four-tab-chrome-{label}'
    standin = rig = facade = None
    servers = []

    def _close_follower():
        store = getattr(facade, 'claude_list', None)
        if store is None:
            return
        store.close()
        thread = getattr(store, 'thread', None)
        if thread is not None and thread.is_alive():
            thread.join(15)

    try:
        if rig_mode:
            run['rigs_running_before'] = _rigs_running()  # full-scale rigs run one at a time on this machine
            rig, first, catalog_wait, ready = start_rig_host(kept, windowed, reader, work)
            socket_path = str(rig.socket)
            run['host'] = {'kind': 'rig', 'kept': kept, 'windowed': windowed, 'row_bytes': ROW_BYTES,
                           'reader': reader, 'first_health_s': first, 'catalog_wait_s': catalog_wait,
                           'host_tree': rig.result.get('host_tree'), 'catalog': ready.get('catalog'),
                           'questions': ready.get('questions'), 'reader_at_start': ready.get('reader')}
        elif os.environ.get('FOUR_TAB_HOST_SOCKET'):
            socket_path = os.environ['FOUR_TAB_HOST_SOCKET']
            run['host'] = {'kind': 'real', 'socket': socket_path}
        else:
            socket_path = str(work / 'h.sock')
            ready, stats = work / 'ready.json', work / 'standin-stats.json'
            standin = subprocess.Popen([sys.executable, str(HERE), '--standin', socket_path, str(kept), str(windowed),
                                        str(ready), str(stats)], stdout=subprocess.DEVNULL,
                                       stderr=open(work / 'standin.log', 'wb'))
            deadline = time.monotonic() + 600
            while not ready.exists():
                assert standin.poll() is None and time.monotonic() < deadline, (work / 'standin.log').read_text()[-2000:]
                time.sleep(0.2)
            run['host'] = {'kind': 'stand-in', 'kept': kept, 'windowed': windowed, 'row_bytes': ROW_BYTES}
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

        host_calls, real_call = {}, live.PaneHostClient.call

        def counted_call(client, method, **params):
            kind = (method + (' window' if 'window_days' in params else ' programs' if 'programs' in params else
                              ' ids' if 'execution_ids' in params else ' live' if params.get('live') else
                              ' role' if 'role' in params else '') + (' page' if params.get('cursor') else ''))
            host_calls[kind] = host_calls.get(kind, 0) + 1
            return real_call(client, method, **params)
        log = Log()
        with patch.object(live, 'connect_host_socket', timed_connect), \
                patch.object(live.PaneHostClient, 'call', counted_call):
            facade = live.ClaudeFacade(ClaudeReader([]), live.PaneHostClient(socket_path),
                                       command_client=live.PaneManagerClient(socket_path),
                                       names=claude_launch.SessionNames(), universe_state=server._session_universe)
            store = getattr(facade, 'claude_list', None)
            if store is not None and os.environ.get('FOUR_TAB_WARM', '1') == '1':
                # The store fills once per pane process: filled before the tabs open, timed as one first Programs
                # page, and reported beside the steady state the tabs measure.
                started = time.perf_counter()
                try:
                    page, fill_error = facade.sessions(storeRef=facade.store_ref, view='week'), None
                except Exception as error:  # noqa: BLE001 - reported; the run goes on
                    page, fill_error = None, repr(error)
                state = _store_state(facade) or {}
                run['store_fill'] = {'seconds': round(time.perf_counter() - started, 3), 'error': fill_error,
                                     'first_page_rows': len((page or {}).get('sessions') or ()),
                                     'host_calls': dict(host_calls), 'store_rows': state.get('rows'),
                                     'store_views': sorted(state.get('views') or ())}
                host_calls.clear()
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
            hold_thread, hold = _begin_history_hold(facade, float(os.environ.get('FOUR_TAB_HISTORY_HOLD', '10')))
            if hold is not None and hold.get('acquired'):
                # The clean bar: a normal Manager list read, timed while the conversation lane is held.
                started = time.perf_counter()
                try:
                    manager_page = facade.sessions(storeRef=facade.store_ref, role='Manager')
                    hold['manager_probe_rows'] = len(manager_page.get('sessions') or ())
                    hold['manager_probe_error'] = None
                except Exception as error:  # noqa: BLE001 - reported, never fatal here
                    hold['manager_probe_rows'], hold['manager_probe_error'] = None, repr(error)
                hold['manager_probe_seconds'] = round(time.perf_counter() - started, 4)
            browser_out = work / 'browser.json'
            cpu = os.times()
            machine_before = _machine()
            processes = {}
            if rig is not None:
                processes = {'core': rig.host.pid, 'reader': ((rig.call('health').get('reader') or {}).get('pid'))}
            cpu_before = {name: _cpu_seconds(pid) for name, pid in processes.items()}
            wall_launch, perf_launch = time.time(), time.perf_counter()
            started = time.monotonic()
            driver = None
            try:
                driver = subprocess.run(['node', str(HERE.parent / 'four_tab_browser.cjs'), str(CHROME),
                                         str(profile), str(_free_port()), str(seconds), str(browser_out),
                                         json.dumps(tabs), str(warmup)], capture_output=True, text=True,
                                        timeout=warmup + seconds + 120)
            finally:
                wall = time.monotonic() - started
                for httpd in servers:
                    httpd.shutdown()
                    httpd.server_close()
                servers = []
                _close_follower()
            used = os.times()
            run['machine'] = {'before': machine_before, 'after': _machine(machine_before)}
            if rig is not None:
                after = rig.call('health')
                spent = {name: (round(_cpu_seconds(pid) - cpu_before[name], 2)
                                if cpu_before.get(name) is not None and _cpu_seconds(pid) is not None else None)
                         for name, pid in processes.items()}
                run['host'].update(cpu_seconds=spent, reader_at_end=after.get('reader'), verbs=after.get('verbs'),
                                   pids=processes)
            if hold_thread is not None:
                hold_thread.join(1)
        browser = json.loads(browser_out.read_text()) if browser_out.exists() else {
            'error': driver.stderr[-2000:] if driver is not None else 'the driver did not finish'}
        steady_from = None
        if isinstance(browser.get('steadyFrom'), (int, float)):
            steady_from = perf_launch + (browser['steadyFrom'] / 1000.0 - wall_launch)
        if hold is not None and hold.get('acquired'):
            # The browser's own Manager first pages that overlapped the hold: the list must answer during it.
            window = (hold['acquired'], hold.get('released') or time.perf_counter())
            overlap = [e for e in log.requests if e['route'] == 'managers' and not e['continuation']
                       and e['walk'] is not None and e['status'] == 200 and e['error'] is None
                       and e['started'] <= window[1] and e['started'] + e['seconds'] >= window[0]]
            hold['browser_manager_pages'] = len(overlap)
            hold['browser_manager_slowest'] = round(max((e['seconds'] for e in overlap), default=0.0), 4)
        run.update(tabs=tabs, wall_seconds=round(wall, 1),
                   pane_cpu_seconds=round((used.user - cpu.user) + (used.system - cpu.system), 1),
                   summary=summarize(log, names, steady_from=steady_from, seconds=seconds),
                   browser={k: browser.get(k) for k in ('error', 'tabs', 'samples', 'steadyFrom', 'opened', 'ended',
                                                        'warm', 'seconds')},
                   driver_exit=driver.returncode if driver is not None else None,
                   host_calls=dict(host_calls), steady_from=steady_from, history_lock_hold=hold)
        run['host_rate'] = host_calls_per_minute(run['host_calls'], wall)
        run['store_end'] = _store_state(facade)
        run['bar'] = bar(run['summary'])
        if standin is not None:
            standin.send_signal(signal.SIGTERM)
            standin.wait(30)
            standin = None
            run['host']['served'] = json.loads(stats.read_text()) if stats.exists() else None
        (receipts / f'receipt-{label}.json').write_text(json.dumps(run, indent=2, default=str) + '\n')
        (receipts / f'requests-{label}.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in log.requests))
        text = _text(run)
        (receipts / f'summary-{label}.txt').write_text(text + '\n')
        print('\n' + text, flush=True)
        return run, log
    finally:
        _close_follower()
        if standin is not None:
            standin.kill()
            standin.wait(10)
        if rig is not None:
            try:
                tail = (rig.scratch / 'host.log').read_bytes()[-20000:]
                (receipts / f'rig-host-{label}.log.tail').write_bytes(tail)
            except OSError:
                pass
            rig.stop_host()
            rig.close()
            shutil.rmtree(rig.scratch, ignore_errors=True)
        for httpd in servers:
            try:
                httpd.shutdown()
                httpd.server_close()
            except OSError:
                pass
        _stop_own_chrome(work / 'browser.json.pid', profile)
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(profile, ignore_errors=True)


def _sweep_results(mode, by_label, tab_count=4):
    """Design §8's flatness across the sweep: the larger size's delta p99 over the low size's, per route and pooled.
    ``retained`` grows the store under a fixed week; ``week`` grows the week (and the store with it)."""
    pairs = {'retained': [('retained', 'retained-1', 'retained-2')],
             'week': [('week', 'week-1', 'week-2')],
             'both': [('retained', 'retained-1', 'retained-2'), ('week', 'retained-1', 'week-2')]}[mode]
    results = {}
    for name, low_label, high_label in pairs:
        low, high = by_label.get(f'{low_label}-{tab_count}tab'), by_label.get(f'{high_label}-{tab_count}tab')
        if low is None or high is None:
            continue
        sweep = {'low': low['config'], 'high': high['config']}
        for route in DELTA_ROUTES:
            sweep[route] = flatness(low['summary']['routes'].get(route, {}).get('delta', {}).get('p99'),
                                    high['summary']['routes'].get(route, {}).get('delta', {}).get('p99'))
        sweep['all'] = flatness(low['summary'].get('delta', {}).get('seconds', {}).get('p99'),
                                high['summary'].get('delta', {}).get('seconds', {}).get('p99'))
        results[name] = sweep
    return results


def _host_rate_results(by_label, configs):
    """One tab against four at the same size: the host must be asked the same a minute either way."""
    results = {}
    for config in configs:
        one, four = by_label.get(f"{config['label']}-1tab"), by_label.get(f"{config['label']}-4tab")
        if one is None or four is None:
            continue
        results[config['label']] = compare_host_rates(one.get('host_rate') or {}, four.get('host_rate') or {})
    return results


def _assert_runs(report, seconds, logs):
    """The proof's own assertions: live tabs, the design §9 bar, no steady-state full list, and the Manager list
    answering under the history_lock holder."""
    by_label = dict(logs)
    for run in report['runs']:
        label = run['label']
        assert run['browser'].get('error') is None, (label, run['browser'].get('error'))
        begun, ended = run['browser'].get('steadyFrom'), run['browser'].get('ended')
        assert begun and ended and ended - begun >= seconds * 1000 * 0.95, (
            label, 'the measured steady span was short', begun, ended)
        for name, counts in run['summary']['tabs'].items():
            wanted = {'managers_first': 1, 'managers_delta': 1}
            if name != 'phone':
                wanted.update(programs_first=1, programs_delta=1)
            assert all(counts.get(key, 0) >= minimum for key, minimum in wanted.items()), (label, name, counts)
            times = [e['started'] for e in by_label[label].requests if e['tab'] == name and e['route']]
            assert max(times) - min(times) >= min(0.75 * seconds, seconds - 10), (label, name, 'stopped polling')
        for route in DELTA_ROUTES:
            summary = run['summary']['routes'].get(route)
            if summary is None:
                continue
            assert summary['delta_polls'] > 0, (label, route, 'no since polls: is B2 in this build?')
            assert summary['full_after_steady'] == STEADY_FULL_ALLOWED, (
                label, route, 'full lists in steady state', summary['full_after_steady_by_tab'])
        assert all(verdict['met'] for verdict in run['bar'].values()), (label, run['bar'])
        hold = run.get('history_lock_hold')
        if hold and hold.get('acquired'):
            assert hold.get('manager_probe_error') is None, (label, hold.get('manager_probe_error'))
            assert hold['manager_probe_seconds'] <= 0.2, (label, 'Manager list under history_lock', hold)
            assert hold.get('browser_manager_slowest', 0.0) <= 0.2, (label, 'browser Manager list under history_lock', hold)
    for name, sweep in (report.get('sweeps') or {}).items():
        for route, item in sweep.items():
            if isinstance(item, dict) and item.get('met') is not None:
                assert item['met'], (name, route, item)
    for label, item in (report.get('host_rate_comparison') or {}).items():
        assert item.get('met') is not False, (label, item)


# --------------------------------------------------------------- the harness's own calculations (no browser run)

def _entry(tab='desktop-1', route='programs', started=0.0, seconds=0.01, status=200, delta=None,
           continuation=False, walk=None, body_bytes=0, error=None, removed=None):
    return {'tab': tab, 'path': '/api/claude/sessions', 'route': route, 'continuation': continuation,
            'since': None, 'delta': delta, 'version': None, 'removed': removed, 'started': started,
            'seconds': seconds, 'status': status, 'host': 0.0, 'shared': 0.0, 'own': seconds,
            'bytes': body_bytes, 'error': error, 'walk': walk}


def test_proof_routes_and_answer_facts():
    """A request's route, and a list answer's delta facts, are read from the URL and the envelope without decoding
    its rows: the harness's own accounting, pinned without a browser."""
    assert route_of('/api/claude/sessions?details=0&native=0&view=week')[0] == 'programs'
    assert route_of('/api/claude/sessions?details=0&native=0&view=month')[0] == 'programs-month'
    assert route_of('/api/claude/sessions?role=Manager&since=x')[0] == 'managers'
    assert route_of('/api/claude/sessions?live=1')[0] == 'live'
    assert route_of('/api/claude/sessions?executionId=cc-1&view=week')[0] == 'one-row'
    assert route_of('/api/claude/sessions?uuid=abc')[0] == 'one-row'
    assert route_of('/api/other')[0] is None
    assert parse_answer(b'{"sessions":[{"executionId":"cc-1"}],"delta":false,"hasMore":true,'
                        b'"nextCursor":"abc","version":"deadbeef.7"}') == {
        'delta': False, 'version': 'deadbeef.7', 'removed': None}
    assert parse_answer(b'{"sessions":[],"removed":["cc-a","cc-b"],"delta":true,"version":"deadbeef.9"}') == {
        'delta': True, 'version': 'deadbeef.9', 'removed': 2}
    assert parse_answer(b'{"error":"x","status":"failed"}') == {'delta': None, 'version': None, 'removed': None}
    assert parse_answer(None)['delta'] is None
    assert parse_answer(b'{"removed":[],"delta":true}')['removed'] == 0


def test_proof_walks_page_full_answers_only():
    """A full list's pages are one walk (cursor-linked); a delta answer is a poll and starts no walk."""
    log = Log()
    log.record('desktop-1', '/api/claude/sessions?view=week', 0.0, 0.10, 200, 0.0, 0.0,
               b'{"sessions":[],"delta":false,"nextCursor":"c1","hasMore":true}', None)
    log.record('desktop-1', '/api/claude/sessions?view=week&cursor=c1', 0.10, 0.20, 200, 0.0, 0.0,
               b'{"sessions":[],"delta":false,"nextCursor":null,"hasMore":false}', None)
    log.record('desktop-1', '/api/claude/sessions?view=week&since=deadbeef.2', 0.3, 0.31, 200, 0.0, 0.0,
               b'{"sessions":[],"delta":true,"removed":[],"version":"deadbeef.3"}', None)
    assert len(log.walks) == 1 and log.walks[0]['complete'] and log.walks[0]['pages'] == 2
    assert [e['delta'] for e in log.requests] == [False, False, True]
    assert log.requests[2]['walk'] is None and log.requests[0]['walk'] == log.requests[1]['walk'] == 0


def test_proof_summary_delta_bytes_and_steady_full_lists():
    """Deltas are counted with their bytes; a full walk that began before steady is the load, and one that begins
    after it is exactly the violation 'zero delta:false full lists in each tab's steady state' names."""
    log = Log()
    log.record('desktop-1', '/api/claude/sessions?view=week', 1.0, 1.2, 200, 0, 0,
               b'{"sessions":[1],"delta":false,"nextCursor":"c1","hasMore":true}', None)
    log.record('desktop-1', '/api/claude/sessions?view=week&cursor=c1', 1.2, 1.5, 200, 0, 0,
               b'{"sessions":[2],"delta":false,"nextCursor":null,"hasMore":false}', None)
    for at in (2.0, 5.0, 8.0):
        log.record('desktop-1', '/api/claude/sessions?view=week&since=v.1', at, at + 0.05, 200, 0, 0,
                   b'{"sessions":[],"removed":["cc-x"],"delta":true,"version":"v.2"}', None)
    log.record('desktop-1', '/api/claude/sessions?view=week', 11.0, 11.4, 200, 0, 0,
               b'{"sessions":[],"delta":false,"nextCursor":null,"hasMore":false}', None)
    summary = summarize(log, ['desktop-1'], steady_from=1.9, seconds=120)
    route = summary['routes']['programs']
    assert route['delta_polls'] == 3 and route['delta_bytes']['n'] == 3
    assert route['first_pages']['n'] == 2, 'only full walks have first pages; a delta is not one'
    assert route['delta_bytes']['median'] > 0 and route['delta_removed'] == 3
    assert route['full_after_steady'] == 1
    assert route['full_after_steady_by_tab'] == {'desktop-1': 1}
    assert route['walks']['complete'] == 2
    assert summary['tabs']['desktop-1']['programs_delta'] == 3
    assert summary['tabs']['desktop-1']['full_after_steady'] == 1
    assert summary['delta']['polls'] == 3
    # No browser boundary reported: the tab's first completed walk ends the load instead.
    assert summarize(log, ['desktop-1'], steady_from=None)['routes']['programs']['full_after_steady'] == 1


def _route_summary(**overrides):
    fields = {'failures': 0, 'first_pages': {'p99': 0.2}, 'walks': {'at_pane': {'max': 0.6}},
              'delta_polls': 40, 'delta': {'p99': 0.03}, 'full_after_steady': 0}
    fields.update(overrides)
    return fields


def test_proof_bar_requires_delta_flatness_and_no_steady_full_list():
    """Design §9's bar: 1 s first page, 3 s whole list, no failures; for the since lists a 100 ms delta p99 and zero
    full answers in steady state. ``live`` stays out of the delta/steady rules (the contract keeps it full-only)."""
    good = {'routes': {'programs': _route_summary(), 'managers': _route_summary(),
                       'live': _route_summary(delta_polls=0, delta={})}}
    verdicts = bar(good)
    assert verdicts['programs']['met'] and verdicts['managers']['met'] and verdicts['live']['met']
    assert not bar({'routes': {'programs': _route_summary(delta={'p99': 0.25})}})['programs']['met']
    assert not bar({'routes': {'programs': _route_summary(delta_polls=0, delta={})}})['programs']['met']
    assert not bar({'routes': {'programs': _route_summary(full_after_steady=1)}})['programs']['met']
    assert not bar({'routes': {'programs': _route_summary(failures=1)}})['programs']['met']
    assert not bar({'routes': {'programs': _route_summary(first_pages={'p99': 1.5})}})['programs']['met']
    assert not bar({'routes': {'programs': _route_summary(walks={'at_pane': {'max': 3.5}})}})['programs']['met']


def test_proof_sweep_configs_and_flatness():
    """The two size sweeps design §8 names, and the 1.2x flatness its targets are checked with (a sub-millisecond
    pair is timer noise, never growth)."""
    base = {'kept': 5400, 'windowed': 3400}
    assert sweep_configs('', base) == [dict(base, label='base')]
    assert [(c['kept'], c['windowed']) for c in sweep_configs('week', base)] == [(5400, 3400), (34000, 34000)]
    assert [(c['kept'], c['windowed']) for c in sweep_configs('retained', base)] == [(5400, 3400), (100000, 3400)]
    assert [(c['kept'], c['windowed']) for c in sweep_configs('both', base)] == [
        (5400, 3400), (100000, 3400), (34000, 34000)]
    with pytest.raises(ValueError):
        sweep_configs('month', base)
    assert flatness(0.020, 0.023)['met']
    assert not flatness(0.020, 0.031)['met']
    assert flatness(0.0004, 0.0006)['met']  # under the 1 ms floor: timer noise
    assert flatness(0.0, 0.0)['met']
    assert flatness(None, 0.1)['met'] is None


def test_proof_host_call_rates_one_versus_four():
    """Host calls a minute, and the one-tab against four-tab comparison: the same within a quarter or two calls."""
    rate = host_calls_per_minute({'changes': 120, 'health': 12}, 120)
    assert rate['calls'] == 132 and rate['per_minute'] == 66.0
    assert rate['by_kind'] == {'changes': 60.0, 'health': 6.0}
    assert compare_host_rates({'per_minute': 66.0}, {'per_minute': 68.0})['met']
    assert not compare_host_rates({'per_minute': 66.0}, {'per_minute': 120.0})['met']
    assert compare_host_rates({'per_minute': 2.0}, {'per_minute': 4.0})['met']  # the two-call slack
    assert compare_host_rates({'per_minute': None}, {'per_minute': 1.0})['met'] is None
    assert _tabs_for(1) == ['desktop-1'] and _tabs_for(4) == ['desktop-1', 'desktop-2', 'desktop-3', 'phone']


def test_proof_sweep_and_host_rate_comparisons():
    """The cross-run comparisons: a sweep's flatness per route (a grown week's delta p99 over the low size's) and
    one tab against four at the same size."""
    def run(label, kept, windowed, program_p99, manager_p99, per_minute):
        return {'label': label, 'config': {'kept': kept, 'windowed': windowed, 'label': label},
                'summary': {'routes': {'programs': {'delta': {'p99': program_p99}},
                                       'managers': {'delta': {'p99': manager_p99}}},
                            'delta': {'seconds': {'p99': min(program_p99, manager_p99)}}},
                'host_rate': {'per_minute': per_minute}}
    by_label = {
        'retained-1-4tab': run('retained-1-4tab', 5400, 3400, 0.020, 0.020, 66),
        'retained-2-4tab': run('retained-2-4tab', 100000, 3400, 0.023, 0.021, 67),
        'week-1-4tab': run('week-1-4tab', 5400, 3400, 0.020, 0.020, 66),
        'week-2-4tab': run('week-2-4tab', 34000, 34000, 0.030, 0.020, 66),
        'base-1tab': run('base-1tab', 5400, 3400, 0.020, 0.020, 64),
        'base-4tab': run('base-4tab', 5400, 3400, 0.020, 0.020, 67),
    }
    retained = _sweep_results('retained', by_label)
    assert retained['retained']['programs']['met'] and retained['retained']['managers']['met']
    week = _sweep_results('week', by_label)
    assert not week['week']['programs']['met'] and week['week']['managers']['met']
    both = _sweep_results('both', by_label)
    assert both['retained']['programs']['met'] and not both['week']['programs']['met']  # one shared low run
    assert _host_rate_results(by_label, [{'label': 'base'}])['base']['met']
    assert _host_rate_results(by_label, [{'label': 'missing'}]) == {}
    # Combined summary formatting skips sweep metadata ('low'/'high') and unmeasured (met: None) routes without KeyError.
    unmeasured = {'week': {'low': {'kept': 5400, 'windowed': 3400}, 'high': {'kept': 34000, 'windowed': 34000},
                           'programs': flatness(0.02, None), 'managers': flatness(0.02, 0.021)}}
    combined = _combined_text({'sweeps': {**both, **unmeasured},
                               'host_rate_comparison': _host_rate_results(by_label, [{'label': 'base'}])}, [])
    assert 'sweep retained · programs:' in combined
    assert 'sweep week · managers:' in combined
    assert 'sweep week · programs:' not in combined
    assert 'sweep retained · low:' not in combined and 'sweep retained · high:' not in combined
    assert 'host rate base:' in combined


def test_proof_follower_close_stops_thread_cleanly():
    """Closing a run's ClaudeList follower exits its thread before the next run patches PaneHostClient.call."""
    import claude_live as live
    from claude_reader import ClaudeReader
    from unittest.mock import patch

    calls = []
    entered = threading.Event()

    def fake_call(client, method, **params):
        calls.append(method)
        entered.set()
        if method == 'health':
            return {'ok': True, 'questions': False, 'process_witness': 'w1', 'list_window_days': 7}
        return {'sessions': [], 'has_more': False}

    facade = live.ClaudeFacade(ClaudeReader([]), live.PaneHostClient('/tmp/opencode/nonexistent-f2.sock'))
    with patch.object(live.PaneHostClient, 'call', fake_call):
        facade.claude_list.clock = lambda: 1000.0
        facade.claude_list.last_asked = 1000.0
        facade.claude_list._start()
        assert entered.wait(5), 'follower thread started and issued a call'
        facade.claude_list.close()
        facade.claude_list.thread.join(5)
        assert not facade.claude_list.thread.is_alive()
        count_after_close = len(calls)
        time.sleep(0.05)
        assert len(calls) == count_after_close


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
