#!/usr/bin/env python3
"""The host read path's load measurement (P1 [ap:NQ6Z23] §7): one probe, run before (R0) and after (R2's early mode,
R7) the build, on a scratch host only.

The scratch host has its own state root and socket, started the real way (``claude_host.py start``, the Reader on),
with the caller's CLAUDE*, CC_CONTEXT_* and AGY_CONTEXT_* names removed; the live host is never called. Before it
starts, its store receives the agy_* tables of ``--source``, a copy of the live host.sqlite3 (the newest backup
snapshot restored by ``oc.sh backup restore F --from SNAPSHOT --to FOLDER``, or a ``sqlite3 .backup`` of the live file
opened ``mode=ro``). Every copied execution record is made inert in the copy: its run_dir points into the scratch root
and its pid, process witness and channels are cleared, so reconstruction never opens a live run folder's lock or
attaches a live frontend; it reconstructs as ended (owner ``gone``), stored only. Every other row is copied as it is.

The load, ten minutes, all concurrent, each request on its own connection through the real front door and carrying
this probe's caller label (``neon_read_load``):

    20 waiters            state on 20 stored executions, one each per 5 s
    3 App-like readers    state + verified native conversation projection + state on one execution each, per 0.6 s
    1 keeper feed         changes, pages of 200, per 5 s
    History catch-up      changes from 0, then every execution's verified native conversation and inputs, as fast as answers come
    memory ingest         the same reads over the Manager-role executions (select by role), continuous
    inventory reads       list by socket + select by program, 2 a minute
    prefix resolves       resolve, 10 a minute; a host that does not advertise it gets today's client path instead
                          (oc_agy.resolve_id: the changes feed paged until the prefix is matched)
    the unfiltered list   one attempt a minute; the before-run sends it once only, at minute 5
    one real Neon seat    three turns: a context call, one tool call, and one background command that finishes
                          after its last Stop (one delayed-evidence candidate)
    one real Claude seat  its state (Reader) and health (core), per second: the control
    one broad test run    the full suite by the standing recipe, from minute 0, stopped at minute 10 if still running

The App-like readers and the History and memory callers also project each execution's verified native conversation
through the shared on-disk adapter (``claude_headless.agy_context.native_entries_range`` over
``adapters.agy_transcript``): the typed source row's committed offset and file identity are checked against the raw
``transcript_full.jsonl`` before any entry is read. That projection stays in the caller and never enters the host.

Readings: the scratch host's health every 10 s (loop lag, slow steps with their operation and caller, busy time, the
verbs by operation and by caller, health.reader, health.antigravity's reads_on, observer, backfill and
card_computes_on_read where present), every caller's own latencies and reply sizes, and agy_meta.version read from the
scratch store (read-only). Health shows only its newest 20 slow steps, so their list is also polled every second
(``steps``): T2 reads every slow step's operation and caller (P2 rev 2.6 §7 M6, "If no"), and a burst of more than
20 between two 10 s readings is no longer lost. The verdict is one JSON file:
``{commit, tree, source_snapshot, mode, thresholds, readings, pass}``, ``thresholds`` holding T1 to T10 of §7, each
with its figure and whether it is met.

The before-run records and asserts nothing (``pass: null``); run it with the interpreter scripts/run_tests.sh uses
(the test venv: the scratch host runs under it), from a checkout at the commit it measures:

    python scripts/lifecycle_probes/neon_read_load.py --source /path/to/restored/host.sqlite3 \\
        --work /tmp/opencode/2250HK/r0/load --output docs/measurements/neon-read-load/before-COMMIT.json

An after-run asserts every threshold, sends the unfiltered list every minute and exits 1 when one fails:

    python scripts/lifecycle_probes/neon_read_load.py --assert --source /path/to/restored/host.sqlite3 \\
        --work /tmp/opencode/2250HK/r7/load --output docs/measurements/neon-read-load/after-COMMIT.json

``--work`` must be on ext4 (the scratch host's socket and channels); the probe removes the scratch host's state root
when it ends unless ``--keep``. It closes its own two seats and stops its own host; nothing else is signalled.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import uuid

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

LABEL = 'neon_read_load'
RUN_S = 600
MIB = 1 << 20
STORED_OPERATIONS = ('state', 'card', 'list', 'changes', 'select', 'inputs', 'turn_reply', 'receipt',
                     'resolve', 'delivery')
PAGED_OPERATIONS = ('list', 'changes', 'select', 'inputs')
SESSION_NAMES = ('CLAUDE', 'CC_CONTEXT_', 'AGY_CONTEXT_')
NEON_SYSTEM = ('You are a lifecycle test fixture on a scratch host, not a repository worker. Follow each user message '
               'exactly, use only the tools it names, do nothing else, and never read or write Workflowy.')
FORCE_DECIDER = {'kind': 'dan', 'ref': 'lifecycle_probe:neon_read_load', 'attested': False}
BROAD_RUN = ['bash', 'scripts/run_tests.sh', '--parallel', '8', 'scripts', '--ignore=scripts/test_opencode_server.py',
             '--ignore=scripts/oc_mcp_silence_test.py']
THRESHOLDS = {
    'T1': 'no core-loop stall of 2 s or more, and load.loop_lag_ms_max_60s under 500 ms in 99% of samples',
    'T2': 'no slow step (the recorder\'s 50 ms floor) attributed to a stored Neon operation',
    'T3': 'every multi-row read page <= 1 MiB with at least one row; no mutation reply refused; '
          'health.antigravity.card_computes_on_read stays 0',
    'T4': 'every unfiltered list answered unfiltered_list in <= 50 ms',
    'T5': 'across a 120 s window with the Neon seat idle, agy_meta.version unchanged',
    'T6': 'Reader p99 per stored operation <= 250 ms; zero Reader busy refusals',
    'T7': 'Claude control p99: state <= 100 ms, health <= 100 ms',
    'T8': 'History catch-up finishes inside the ten minutes',
    'T9': 'the core\'s busy fraction under 20%, as the mean over the run',
    'T10': 'no slow step attributed to the observer\'s tick or its apply; health.antigravity.observer.loop_ms_max '
           '<= 20 ms; observer.worker reads running throughout',
}


def utc(at=None):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(at if at is not None else time.time()))


def p99(values):
    """Nearest-rank 99th percentile; None when empty."""
    ordered = sorted(values)
    return round(ordered[max(0, -(-99 * len(ordered) // 100) - 1)], 3) if ordered else None


def _recv(conn, length):
    data = bytearray()
    while len(data) < length:
        chunk = conn.recv(min(1 << 20, length - len(data)))
        if not chunk:
            raise ConnectionError('the host closed the connection before its reply ended')
        data.extend(chunk)
    return bytes(data)


class Recorder:
    """Every request this probe makes: who, what, when, how long, how big, and its outcome."""

    def __init__(self):
        self.rows, self.lock, self.t0 = [], threading.Lock(), None

    def add(self, **row):
        with self.lock:
            self.rows.append(row)

    def by(self, kind=None, op=None):
        return [r for r in self.rows if (kind is None or r['kind'] == kind) and (op is None or r['op'] == op)]


class Host:
    """The scratch host's socket: one framed request per connection, timed and recorded."""

    def __init__(self, path, recorder):
        self.path, self.recorder = str(path), recorder

    def ask(self, kind, method, timeout=300, **params):
        op = params.get('operation') if method == 'antigravity' else method
        body = json.dumps({'method': method, 'params': params, 'caller': LABEL}).encode()
        started_wall, started = time.time(), time.monotonic()
        row = {'kind': kind, 'method': method, 'op': op, 'at': started_wall}
        try:
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(timeout)
                conn.connect(self.path)
                conn.sendall(struct.pack('!Q', len(body)) + body)
                raw = _recv(conn, struct.unpack('!Q', _recv(conn, 8))[0])
            row['ms'] = round((time.monotonic() - started) * 1000, 3)
            row['bytes'] = len(raw)
            reply = json.loads(raw)
        except (OSError, ValueError) as error:
            row.update(ms=round((time.monotonic() - started) * 1000, 3), ok=False, code='transport',
                       error=f'{type(error).__name__}: {error}'[:200])
            self.recorder.add(**row)
            return False, row
        row['ok'] = bool(reply.get('ok'))
        if row['ok']:
            result = reply.get('result')
            rows = _rows(op, result)
            if rows is not None:
                row['rows'] = rows
            self.recorder.add(**row)
            return True, result
        error = reply.get('error')
        row['code'] = (reply.get('code') or (error.get('code') if isinstance(error, dict) else None)
                       or (error if isinstance(error, str) else None))
        row['error'] = str(reply.get('message') or (error.get('message') if isinstance(error, dict) else ''))[:200]
        self.recorder.add(**row)
        return False, row


def _rows(op, result):
    if op == 'list' and isinstance(result, list):
        return len(result)
    if isinstance(result, dict):
        for key in ('rows', 'inputs', 'records'):
            if isinstance(result.get(key), list):
                return len(result[key])
    return None


# -- the scratch host ------------------------------------------------------------------------------------------------

def populate(source, root):
    """The host's own schema (its Store, opened and closed), then the source's agy_* tables row for row, with every
    execution record made inert (module docstring). Answers what was copied."""
    from claude_headless.store import Store
    root.mkdir(parents=True, exist_ok=True)
    Store(root).db.close()
    runs = root / 'inert-runs'
    db = sqlite3.connect(f"file:{root / 'host.sqlite3'}", uri=True)
    try:
        db.execute('ATTACH DATABASE ? AS src', (f'file:{source}?mode=ro',))
        copied = {}
        names = [n for (n,) in db.execute(r"SELECT name FROM src.sqlite_master WHERE type='table' AND name LIKE "
                                          r"'agy\_%' ESCAPE '\' ORDER BY name")]
        for name in names:
            mine = [c[1] for c in db.execute(f'PRAGMA main.table_info({name})')]
            theirs = {c[1] for c in db.execute(f'PRAGMA src.table_info({name})')}
            if not mine:
                copied[name] = 'absent in this host schema: not copied'
                continue
            columns = ','.join(c for c in mine if c in theirs)
            db.execute(f'DELETE FROM main.{name}')
            db.execute(f'INSERT INTO main.{name}({columns}) SELECT {columns} FROM src.{name}')
            copied[name] = db.execute(f'SELECT count(*) FROM main.{name}').fetchone()[0]
        inert = db.execute(
            "UPDATE main.agy_sessions SET run_dir=? || host_uuid, "
            "body_json=json_set(body_json, '$.pid', json('null'), '$.process_witness', json('null'), "
            "'$.channels', json('null'))", (str(runs) + '/',)).rowcount
        db.commit()
        db.execute('DETACH DATABASE src')
    finally:
        db.close()
    return {'tables': copied, 'executions_made_inert': inert}


def scratch_env(sock):
    """This probe's children: no caller session names, and the scratch host's socket."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(SESSION_NAMES)}
    env['OC_CLAUDE_HOST_SOCKET'] = str(sock)
    return env


def store_version(root):
    with sqlite3.connect(f"file:{root / 'host.sqlite3'}?mode=ro", uri=True, timeout=5) as db:
        row = db.execute("SELECT value FROM agy_meta WHERE key='version'").fetchone()
    return int(row[0]) if row else 0


def typed_row(kind: str, row) -> dict:
    """One typed Neon control row rehydrated through its codec; no legacy body-table fallback."""
    from claude_headless import agy_control
    return agy_control.decode(kind, row) if row is not None else {}


def typed_get(path: Path, host_uuid: str, kind: str, key: str = "") -> dict:
    """One typed control row from the scratch host's store, or {}."""
    from claude_headless import agy_control
    table, where, args = agy_control.location(kind, host_uuid, key)
    with sqlite3.connect(f"file:{Path(path)}?mode=ro", uri=True, timeout=5) as db:
        return typed_row(kind, db.execute(f"SELECT * FROM {table} WHERE {where}", args).fetchone())


class ReadOnlyStore:
    """The one Store read the source-verified native projection needs, on the scratch host's read-only store."""

    def __init__(self, path):
        self.path = Path(path)

    def agy_get(self, kind, host_uuid, key=''):
        from claude_headless import agy_control
        table, where, args = agy_control.location(kind, host_uuid, key)
        with sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=5) as db:
            return typed_row(kind, db.execute(f"SELECT * FROM {table} WHERE {where}", args).fetchone())


def native_entries(path: Path, record: dict | None) -> list[dict]:
    """One execution's verified native conversation entries from the shared on-disk adapter."""
    if not record:
        return []
    from claude_headless.agy_context import native_entries_range
    return native_entries_range(ReadOnlyStore(path), record)


def sample_population(root, seed=7):
    """Executions to read: 20 for the waiters, 3 for the App-like readers, sockets and programs for the inventory,
    all from the copied store."""
    with sqlite3.connect(f"file:{root / 'host.sqlite3'}?mode=ro", uri=True) as db:
        ids = ['agy-' + h for (h,) in db.execute(
            "SELECT host_uuid FROM agy_sessions ORDER BY host_uuid")]
        with_sources = {'agy-' + h for (h,) in db.execute('SELECT DISTINCT host_uuid FROM agy_sources')}
        sockets = [s for (s,) in db.execute('SELECT socket FROM agy_versions WHERE socket IS NOT NULL '
                                            'GROUP BY socket ORDER BY count(*) DESC LIMIT 20')]
        programs = [p for (p,) in db.execute('SELECT program FROM agy_versions WHERE program IS NOT NULL '
                                             'GROUP BY program ORDER BY count(*) DESC LIMIT 20')]
    rng = random.Random(seed)
    rich = sorted(with_sources & set(ids)) or ids
    pick = rng.sample(rich, min(23, len(rich)))
    while len(pick) < 23 and ids:
        pick.append(rng.choice(ids))
    return {'executions': len(ids), 'with_source_rows': len(with_sources), 'waiters': pick[:20], 'app': pick[20:23],
            'sockets': sockets, 'programs': programs, 'all': ids}


# -- the load ---------------------------------------------------------------------------------------------------------

class Load:
    def __init__(self, args, host, root, population, recorder):
        self.args, self.host, self.root, self.pop, self.rec = args, host, root, population, recorder
        self.stop = threading.Event()
        self.t0 = None
        self.history = {'started_at': None, 'finished_at': None, 'executions': 0, 'pages': 0, 'error': None}
        self.memory = {'laps': 0, 'executions': 0}
        self.resolve_path = None
        self.unfiltered = []
        self.versions = []
        self.health = []
        self.steps = []
        self.claude = {'execution_id': None, 'error': None}
        self.neon = {'execution_id': None, 'turns': [], 'error': None, 'idle_since': None, 'background_done_at': None}
        self.native = {'reads': 0, 'rows': 0, 'errors': 0}
        self.broad = {}
        self.mutations = []

    def due(self, every, phase=0.0):
        """Sleep until the next tick of a fixed schedule; False once the run is over."""
        while not self.stop.is_set():
            now = time.monotonic() - self.t0
            wait = every - ((now - phase) % every) if now >= phase else phase - now
            if self.stop.wait(wait):
                return False
            return True
        return False

    def worker(self, name, body):
        def run():
            try:
                body()
            except Exception as error:  # a caller's crash is a reading, never the run's end
                self.rec.add(kind=name, op='crash', at=time.time(), ok=False, code='probe',
                             error=f'{type(error).__name__}: {error}'[:300], ms=0)
        thread = threading.Thread(target=run, name=name, daemon=True)
        thread.start()
        return thread

    # the callers of §7's table
    def waiter(self, eid, phase):
        while self.due(5.0, phase):
            self.host.ask('waiter', 'antigravity', operation='state', execution_id=eid)

    def native_read(self, eid, tally=None):
        """One execution's verified native conversation through the shared adapter (the caller-side read)."""
        try:
            record = typed_get(self.root / 'host.sqlite3', eid[4:], 'execution')
            rows = native_entries(self.root / 'host.sqlite3', record)
        except (OSError, ValueError, sqlite3.Error, KeyError):
            rows, self.native['errors'] = [], self.native['errors'] + 1
        self.native['reads'] += 1
        self.native['rows'] += len(rows)
        if tally is not None:
            tally['native_rows'] = tally.get('native_rows', 0) + len(rows)
        return rows

    def app_reader(self, eid, phase):
        while self.due(0.6, phase):
            self.host.ask('app', 'antigravity', operation='state', execution_id=eid)
            self.native_read(eid)
            self.host.ask('app', 'antigravity', operation='state', execution_id=eid)

    def keeper(self):
        since = 0
        while self.due(5.0):
            ok, page = self.host.ask('keeper', 'antigravity', operation='changes', since=since, limit=200)
            if ok and isinstance(page, dict) and isinstance(page.get('version'), int):
                since = page['version']

    def drain(self, kind, eid, tally):
        """One execution's verified native conversation through the adapter, then its stored inputs."""
        self.native_read(eid, tally)
        self.host.ask(kind, 'antigravity', operation='inputs', execution_id=eid)
        tally['pages'] = tally.get('pages', 0) + 1

    def history_catch_up(self):
        h = self.history
        h['started_at'] = time.monotonic() - self.t0
        ids, since = [], 0
        while not self.stop.is_set():
            ok, page = self.host.ask('history', 'antigravity', operation='changes', since=since, limit=200)
            if not ok:
                h['error'] = page.get('error')
                return
            ids += [r.get('execution_id') for r in page.get('rows') or [] if r.get('execution_id')]
            since = page.get('version', since)
            if not page.get('has_more'):
                break
        for eid in dict.fromkeys(ids):
            if self.stop.is_set():
                return
            self.drain('history', eid, h)
            h['executions'] += 1
        if not self.stop.is_set():
            h['finished_at'] = time.monotonic() - self.t0

    def memory_ingest(self):
        while not self.stop.is_set():
            ok, answer = self.host.ask('memory', 'antigravity', operation='select', by='role', value='Manager')
            rows = (answer.get('rows') if ok and isinstance(answer, dict) else None) or []
            for row in rows:
                if self.stop.is_set():
                    return
                self.drain('memory', row.get('execution_id'), self.memory)
                self.memory['executions'] += 1
            self.memory['laps'] += 1
            if not rows and self.stop.wait(5):
                return

    def inventory(self):
        n = 0
        while self.due(30.0, 7.0):
            sock = self.pop['sockets'][n % len(self.pop['sockets'])] if self.pop['sockets'] else None
            program = self.pop['programs'][n % len(self.pop['programs'])] if self.pop['programs'] else None
            if sock:
                self.host.ask('inventory', 'antigravity', operation='list', socket=sock)
            if program:
                self.host.ask('inventory', 'antigravity', operation='select', by='program', value=program)
            n += 1

    def resolver(self, advertised):
        rng = random.Random(11)
        while self.due(6.0, 3.0):
            eid = rng.choice(self.pop['all'])
            prefix = eid[4:12]
            if 'resolve' in advertised:
                self.resolve_path = 'resolve'
                self.host.ask('resolve', 'antigravity', operation='resolve', prefix=prefix)
                continue
            # Today's client path (oc_agy.resolve_id at f352a022): the stored changes feed, paged to its end.
            self.resolve_path = 'changes feed (oc_agy.resolve_id; the host advertises no resolve)'
            since, started, found = 0, time.monotonic(), False
            while not self.stop.is_set():
                ok, page = self.host.ask('resolve', 'antigravity', operation='changes', since=since, limit=200)
                if not ok:
                    break
                found = found or any(str(r.get('execution_id', ''))[4:].replace('-', '').startswith(prefix)
                                     for r in page.get('rows') or [])
                since = page.get('version', since)
                if not page.get('has_more'):
                    break
            self.rec.add(kind='resolve', op='resolve (today: whole changes feed)', at=time.time(),
                         ms=round((time.monotonic() - started) * 1000, 3), ok=found)

    def unfiltered_list(self, once_at):
        """The unfiltered antigravity list: once a minute, or (the before-run) once only, at minute 5."""
        while self.due(60.0, once_at if once_at is not None else 30.0):
            ok, answer = self.host.ask('unfiltered', 'antigravity', operation='list')
            last = self.rec.by('unfiltered')[-1]
            self.unfiltered.append({'at_s': round(time.monotonic() - self.t0, 1), 'ms': last['ms'],
                                    'ok': ok, 'code': last.get('code'), 'bytes': last.get('bytes'),
                                    'rows': last.get('rows')})
            if once_at is not None:
                return

    def claude_control(self):
        import oc_backend
        import oc_claude
        from engine.meta import vocab
        labels, _ = vocab.claude(vocab.Start("probe"), quick=True, result_required="false", lifecycle_probe=LABEL)
        work = self.root.parent / 'claude-seat'
        work.mkdir(parents=True, exist_ok=True)
        try:
            started = oc_claude.start(
                model='claude-haiku-5-5', effort='low', role='worker', cwd=str(work),
                system_prompt='You are a lifecycle control fixture on a scratch host. Reply with one word.',
                prompt='Reply with the single word: ok', agent='quick-haiku55-low', enforce_quota=False,
                labels=labels,
                host=oc_backend.connect(self.host.path), out=lambda *a, **k: None, ready_budget=240)
            eid = self.claude['execution_id'] = started['execution_id']
            self.mutations.append({'what': 'claude launch', 'ok': True})
        except Exception as error:
            self.claude['error'] = f'{type(error).__name__}: {error}'[:300]
            self.mutations.append({'what': 'claude launch', 'ok': False, 'error': self.claude['error']})
            return
        while self.due(1.0):
            self.host.ask('claude', 'state', execution_id=eid)
            self.host.ask('claude', 'health')

    def neon_seat(self):
        """Three turns: a context call, one tool call, one background command that finishes after its last Stop."""
        from claude_headless.antigravity import idle_blocker
        from engine.meta import vocab
        labels, _ = vocab.antigravity(vocab.Start("probe"), quick=True, result_required="false", lifecycle_probe=LABEL)
        n = self.neon
        eid = n['execution_id'] = 'agy-' + str(uuid.uuid4())
        ok, answer = self.host.ask('neon', 'antigravity', operation='launch', host_uuid=eid[4:],
                                   model='gemini-4-neon', effort='xhigh', agent='quick-neon-xhigh',
                                   system_prompt=NEON_SYSTEM, doctrine_source='neon_read_load.py', role='worker',
                                   program=None, socket=None, parent=None,
                                   labels=labels)
        self.mutations.append({'what': 'neon launch', 'ok': ok, **({} if ok else {'error': answer.get('error')})})
        if not ok:
            n['error'] = 'launch refused: ' + str(answer.get('error'))
            return
        record = self.wait_for(lambda: self.neon_ready(idle_blocker), 240)
        if not record:
            n['error'] = 'the Neon seat never became ready'
            return
        workspace = Path(record['cwd'])
        done = workspace / 'BACKGROUND-DONE'
        prompts = [
            'Call your context_status tool exactly once. Then reply with the single word: one.',
            'Use the native run_command tool once to run exactly: echo two\nThen reply with the single word: two.',
            ('Use the native run_command tool once, with WaitMsBeforeAsync set to 1000, to run exactly this command as '
             f'a background task: sleep 45; echo three > {done}\nThen finish your own turn at once, while that task '
             'is still running. Do not poll it and do not call manage_task. If its completion wakes you, reply with '
             'the single word: done, and do nothing else.')]
        for index, text in enumerate(prompts, 1):
            record = self.neon_record() or {}
            mid = str(uuid.uuid4())
            ok, answer = self.host.ask('neon', 'antigravity', operation='send', execution_id=eid,
                                       generation=record.get('generation'), message_uuid=mid, original=text,
                                       submitted=text, only_if_idle=True)
            self.mutations.append({'what': f'neon send {index}', 'ok': ok,
                                   **({} if ok else {'error': answer.get('error'), 'code': answer.get('code')})})
            turn = {'turn': index, 'sent_at_s': round(time.monotonic() - self.t0, 1), 'accepted': ok}
            n['turns'].append(turn)
            if not ok:
                n['error'] = f'turn {index} refused'
                return
            if index < 3:
                settled = self.wait_for(lambda: self.neon_settled(mid, idle_blocker), 240)
                turn['settled_at_s'] = round(time.monotonic() - self.t0, 1) if settled else None
                if not settled:
                    n['error'] = f'turn {index} did not settle'
                    return
        stopped = self.wait_for(lambda: any(h['event'] == 'Stop' and h['fully_idle'] is False
                                            for h in self.neon_hooks()), 240)
        n['turns'][-1]['own_turn_ended_at_s'] = round(time.monotonic() - self.t0, 1) if stopped else None
        if self.wait_for(lambda: done.exists(), 180):
            n['background_done_at'] = round(time.monotonic() - self.t0, 1)
        if self.wait_for(lambda: self.neon_idle(idle_blocker), 180):
            n['idle_since'] = round(time.monotonic() - self.t0, 1)
        n['hooks'] = [{k: h[k] for k in ('event', 'fully_idle', 'tool')} | {'at_s': round(h['time'] - self.wall0, 1)}
                      for h in self.neon_hooks()]

    def wait_for(self, predicate, budget):
        deadline = time.monotonic() + budget
        while not self.stop.is_set() and time.monotonic() < deadline:
            try:
                value = predicate()
            except (OSError, sqlite3.Error, ValueError, KeyError):
                value = None
            if value:
                return value
            self.stop.wait(0.5)
        return None

    def neon_record(self):
        return typed_get(self.root / 'host.sqlite3', self.neon['execution_id'][4:], 'execution')

    def neon_hooks(self):
        with sqlite3.connect(f"file:{self.root / 'host.sqlite3'}?mode=ro", uri=True, timeout=5) as db:
            arrivals = db.execute("SELECT time, body FROM agy_events WHERE host_uuid=? AND kind='native hook' "
                                  'ORDER BY seq', (self.neon['execution_id'][4:],)).fetchall()
            kept = {}
            for row in db.execute("SELECT * FROM agy_live WHERE host_uuid=? AND kind='hook'",
                                  (self.neon['execution_id'][4:],)):
                hook = typed_row('hook', row)
                kept[hook.get('callback_id') or row[3]] = hook
        rows = []
        for at, body in arrivals:
            detail = json.loads(body)
            payload = (kept.get(detail.get('callback_id')) or {}).get('payload') or {}
            rows.append({'time': at, 'event': detail.get('event'), 'fully_idle': payload.get('fullyIdle'),
                         'tool': (payload.get('toolCall') or {}).get('name')})
        return rows

    def neon_ready(self, idle_blocker):
        record = self.neon_record() or {}
        if record.get('state') in ('setup_failed', 'setup failed'):
            raise ValueError('native setup failed: ' + str(record.get('terminal_error')))
        return record if record and idle_blocker(record) is None else None

    def neon_settled(self, mid, idle_blocker):
        with sqlite3.connect(f"file:{self.root / 'host.sqlite3'}?mode=ro", uri=True, timeout=5) as db:
            row = db.execute("SELECT * FROM agy_sends WHERE host_uuid=? AND message_uuid=?",
                             (self.neon['execution_id'][4:], mid)).fetchone()
        stops = [h for h in self.neon_hooks() if h['event'] == 'Stop']
        return bool(row and typed_row('receipt', row).get('responded') and stops and stops[-1]['fully_idle'] is True
                    and idle_blocker(self.neon_record(), include_tasks=True) is None)

    def neon_idle(self, idle_blocker):
        stops = [h for h in self.neon_hooks() if h['event'] == 'Stop']
        return bool(stops and stops[-1]['fully_idle'] is True
                    and idle_blocker(self.neon_record(), include_tasks=True) is None)

    def sampler(self):
        while not self.stop.is_set():
            self.take_health()
            if self.stop.wait(10.0):
                break

    def take_health(self):
        ok, health = self.host.ask('sampler', 'health')
        if ok:
            self.health.append({'at_s': round(time.monotonic() - self.t0, 1), 'health': health})

    def steps_watch(self):
        """Health's newest 20 slow steps, every second: only their list is kept, for T2's complete set."""
        while not self.stop.is_set():
            ok, health = self.host.ask('steps', 'health')
            if ok:
                self.steps.append({'health': {'slow_steps': {
                    'recent': (health.get('slow_steps') or {}).get('recent') or []}}})
            if self.stop.wait(1.0):
                break

    def versions_watch(self):
        while not self.stop.is_set():
            try:
                self.versions.append((round(time.monotonic() - self.t0, 1), store_version(self.root)))
            except sqlite3.Error:
                pass
            if self.stop.wait(2.0):
                break

    def broad_run(self, env):
        log = self.root.parent / 'broad-run.log'
        with log.open('w') as out:
            proc = subprocess.Popen(BROAD_RUN, cwd=str(REPO), env=env, stdout=out, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
        self.broad = {'argv': BROAD_RUN, 'started_at_s': round(time.monotonic() - self.t0, 1), 'pid': proc.pid}
        return proc

    def end_broad_run(self, proc):
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)  # its own session: the run and the workers it started, nothing else
            try:
                proc.wait(60)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(30)
            self.broad['stopped_at_minute_10'] = True
        else:
            self.broad['stopped_at_minute_10'] = False
        self.broad['returncode'] = proc.returncode
        tail = (self.root.parent / 'broad-run.log').read_text(errors='replace').strip().splitlines()[-3:]
        self.broad['summary'] = tail


# -- the readings and the thresholds -----------------------------------------------------------------------------------

def _stalls(samples, since_s, polls=()):
    """Every slow step the samples (and the 1 s ``steps`` polls) saw during the run, once each, and the recorder's own
    count over the run, from the first and last 10 s sample."""
    seen, out = set(), []
    for s in [*samples, *polls]:
        steps = s['health'].get('slow_steps') or {}
        for entry in steps.get('recent') or []:
            key = (entry.get('at'), entry.get('ms'), entry.get('step'))
            if key in seen or (entry.get('at') or 0) < since_s:
                continue
            seen.add(key)
            out.append(entry)
    first = (samples[0]['health'].get('slow_steps') or {}) if samples else {}
    last = (samples[-1]['health'].get('slow_steps') or {}) if samples else {}
    counted = (last.get('stalls') or 0) - (first.get('stalls') or 0)
    return out, counted


def _latency(rows):
    ms = [r['ms'] for r in rows if r.get('ok')]
    return {'count': len(rows), 'errors': sum(1 for r in rows if not r.get('ok')), 'p50_ms': p99(ms[:0]) if not ms
            else sorted(ms)[len(ms) // 2], 'p99_ms': p99(ms), 'max_ms': max(ms) if ms else None}


def readings(load, wall0, wall_end, mode):
    rec, samples = load.rec, load.health
    first, last = (samples[0]['health'] if samples else {}), (samples[-1]['health'] if samples else {})
    lag = [((s['health'].get('load') or {}).get('loop_lag_ms_max_60s')) for s in samples]
    lag = [v for v in lag if isinstance(v, (int, float))]
    stalls, counted = _stalls(samples, wall0, load.steps)
    seen_at_readings = len(_stalls(samples, wall0)[0])
    span = max(1e-9, (samples[-1]['at_s'] - samples[0]['at_s']) if len(samples) > 1 else 1e-9)
    busy = ((last.get('slow_steps') or {}).get('busy_s') or 0) - ((first.get('slow_steps') or {}).get('busy_s') or 0)
    stored = {}
    for op in STORED_OPERATIONS:
        rows = [r for r in rec.rows if r.get('method') == 'antigravity' and r['op'] == op
                and r['kind'] not in ('unfiltered', 'neon', 'cleanup', 'setup')]
        if rows:
            stored[op] = _latency(rows)
    pages = [r for r in rec.rows if r.get('method') == 'antigravity' and r['op'] in PAGED_OPERATIONS and r.get('ok')
             and r['kind'] != 'unfiltered']
    largest = max(rec.rows, key=lambda r: r.get('bytes') or 0, default=None)
    agy = last.get('antigravity') if isinstance(last.get('antigravity'), dict) else {}
    observer = [((s['health'].get('antigravity') or {}) if isinstance(s['health'].get('antigravity'), dict) else {})
                .get('observer') for s in samples]
    idle_window = None
    if load.neon.get('idle_since') is not None:
        start = load.neon['idle_since']
        window = [(t, v) for t, v in load.versions if start <= t <= start + 120]
        if window and window[-1][0] - window[0][0] >= 115:
            idle_window = {'from_s': window[0][0], 'to_s': window[-1][0], 'version_from': window[0][1],
                           'version_to': window[-1][1], 'churn': window[-1][1] - window[0][1]}
    reader_busy = sum(1 for r in rec.rows if r.get('code') == 'ReaderUnavailable' or 'busy' in str(r.get('error')))
    hist = load.history
    return {
        'run': {'mode': mode, 'started_at': utc(wall0), 'ended_at': utc(wall_end), 'seconds': round(wall_end - wall0),
                'requests': len(rec.rows), 'health_samples': len(samples)},
        'loop_lag_ms_max': max(lag) if lag else None,
        'loop_lag_samples': len(lag),
        'loop_lag_under_500_fraction': round(sum(1 for v in lag if v < 500) / len(lag), 4) if lag else None,
        'slow_steps': {'counted_over_run': counted, 'seen': len(stalls), 'seen_at_10s_readings': seen_at_readings,
                       'step_polls': len(load.steps),
                       'longest': max(stalls, key=lambda e: e.get('ms') or 0, default=None),
                       'over_2000_ms': _capped(sorted((e for e in stalls if (e.get('ms') or 0) >= 2000),
                                                      key=lambda e: -(e.get('ms') or 0))),
                       'attributed_to_stored_neon': _capped(sorted(
                           (e for e in stalls if str(e.get('operation') or '').startswith('antigravity.')
                            and str(e.get('operation')).split('.', 1)[1] in STORED_OPERATIONS),
                           key=lambda e: -(e.get('ms') or 0))),
                       'by_operation': _count(stalls, 'operation'), 'by_caller': _count(stalls, 'caller'),
                       'by_step': _count(stalls, 'step')},
        'busy_fraction': round(busy / span, 4) if samples else None,
        'largest_reply': ({k: largest.get(k) for k in ('kind', 'op', 'bytes', 'ms', 'rows')} if largest else None),
        'pages': {'count': len(pages), 'max_bytes': max((r.get('bytes') or 0 for r in pages), default=None),
                  'over_1_mib': _capped(sorted(({k: r.get(k) for k in ('kind', 'op', 'bytes', 'rows')} for r in pages
                                                if (r.get('bytes') or 0) > MIB), key=lambda r: -r['bytes'])),
                  'over_1_mib_with_more_than_one_row': sum(1 for r in pages if (r.get('bytes') or 0) > MIB
                                                           and (r.get('rows') or 0) > 1),
                  'empty': sum(1 for r in pages if r.get('rows') == 0)},
        'unfiltered_list': load.unfiltered,
        'version_churn_idle_120s': idle_window,
        'version': {'first': load.versions[0][1] if load.versions else None,
                    'last': load.versions[-1][1] if load.versions else None},
        'stored_operations': stored,
        'claude_control': {'execution_id': load.claude.get('execution_id'), 'error': load.claude.get('error'),
                           'state': _latency(rec.by('claude', 'state')), 'health': _latency(rec.by('claude', 'health'))},
        'history_catch_up': {**hist, 'seconds': (round(hist['finished_at'] - hist['started_at'], 1)
                                                 if hist.get('finished_at') is not None else None)},
        'memory_ingest': load.memory,
        'resolve_path': load.resolve_path,
        'reader_busy_refusals': reader_busy,
        'reader': {k: (last.get('reader') or {}).get(k) for k in ('state', 'mode', 'handed_off', 'refused', 'busy',
                                                                   'answered', 'cut', 'dropped', 'held_peak')},
        'reads_on': agy.get('reads_on'),
        'observer': agy.get('observer'),
        'observer_samples': [o for o in observer if o is not None][-3:],
        'backfill': agy.get('backfill'),
        'card_computes_on_read': agy.get('card_computes_on_read'),
        'verbs_by_operation': _delta(first.get('verbs_by_operation'), last.get('verbs_by_operation')),
        'verbs_by_caller': _delta(first.get('verbs_by_caller'), last.get('verbs_by_caller')),
        'neon_seat': load.neon,
        'native_reads': load.native,
        'mutations': load.mutations,
        'broad_test_run': load.broad,
        'probe_errors': [{k: r.get(k) for k in ('kind', 'op', 'code', 'error')} for r in rec.rows
                         if r['op'] == 'crash'][:20],
        'errors_by_code': _count([r for r in rec.rows if not r.get('ok')], 'code'),
    }


def _capped(rows, keep=20):
    """A list a threshold reads, as its full count and its first ``keep`` rows (the verdict stays small)."""
    return {'count': len(rows), 'sample': rows[:keep]}


def _count(rows, key):
    out = {}
    for row in rows:
        out[str(row.get(key))] = out.get(str(row.get(key)), 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def _delta(before, after):
    """Per key of a health map: count, errors, p99 and max over the run (counts as deltas)."""
    if not isinstance(after, dict):
        return None
    before = before if isinstance(before, dict) else {}
    out = {}
    for key, row in after.items():
        prior = before.get(key) or {}
        count = (row.get('count') or 0) - (prior.get('count') or 0)
        if count:
            out[key] = {'count': count, 'errors': (row.get('errors') or 0) - (prior.get('errors') or 0),
                        'p99_ms': row.get('p99_ms'), 'max_ms': row.get('max_ms'),
                        'reply_max_bytes': row.get('reply_max_bytes')}
    return dict(sorted(out.items(), key=lambda kv: -kv[1]['count']))


def thresholds(r):
    def t(key, figure, met):
        return {'threshold': THRESHOLDS[key], 'figure': figure, 'met': met}
    lag_ok = r['loop_lag_under_500_fraction'] is not None and r['loop_lag_under_500_fraction'] >= 0.99
    ul = r['unfiltered_list']
    t6 = {op: v['p99_ms'] for op, v in r['stored_operations'].items()}
    obs = r['observer_samples']
    observer_steps = [e for e in r['slow_steps']['by_step'] if re.search(r'observer|apply_frame', e)]
    idle = r['version_churn_idle_120s']
    claude = r['claude_control']
    return {
        'T1': t('T1', {'stalls_over_2s': r['slow_steps']['over_2000_ms']['count'],
                       'loop_lag_ms_max': r['loop_lag_ms_max'], 'under_500_fraction': r['loop_lag_under_500_fraction']},
                not r['slow_steps']['over_2000_ms']['count'] and lag_ok),
        'T2': t('T2', {'attributed': r['slow_steps']['attributed_to_stored_neon']['count'],
                       'seen_of_counted': [r['slow_steps']['seen'], r['slow_steps']['counted_over_run']]},
                not r['slow_steps']['attributed_to_stored_neon']['count']
                and r['slow_steps']['seen'] >= r['slow_steps']['counted_over_run']),
        'T3': t('T3', {'pages_over_1_mib': r['pages']['over_1_mib']['count'],
                       'of_them_with_more_than_one_row': r['pages']['over_1_mib_with_more_than_one_row'],
                       'largest_page_bytes': r['pages']['max_bytes'],
                       'mutations_refused': [m for m in r['mutations'] if not m['ok']],
                       'card_computes_on_read': r['card_computes_on_read']},
                not r['pages']['over_1_mib_with_more_than_one_row']
                and all(m['ok'] for m in r['mutations']) and r['card_computes_on_read'] == 0),
        'T4': t('T4', [{k: u[k] for k in ('ms', 'code')} for u in ul],
                bool(ul) and all(u['code'] == 'unfiltered_list' and u['ms'] <= 50 for u in ul)),
        'T5': t('T5', idle, idle is not None and idle['churn'] == 0),
        'T6': t('T6', {'p99_ms': t6, 'reader_busy_refusals': r['reader_busy_refusals']},
                bool(t6) and all(v is not None and v <= 250 for v in t6.values()) and r['reader_busy_refusals'] == 0),
        'T7': t('T7', {'state_p99_ms': claude['state']['p99_ms'], 'health_p99_ms': claude['health']['p99_ms']},
                claude['state']['p99_ms'] is not None and claude['state']['p99_ms'] <= 100
                and claude['health']['p99_ms'] is not None and claude['health']['p99_ms'] <= 100),
        'T8': t('T8', r['history_catch_up']['seconds'], r['history_catch_up']['finished_at'] is not None),
        'T9': t('T9', r['busy_fraction'], r['busy_fraction'] is not None and r['busy_fraction'] < 0.20),
        'T10': t('T10', {'observer_steps': observer_steps,
                         'loop_ms_max': [o.get('loop_ms_max') for o in obs if isinstance(o, dict)],
                         'worker': sorted({str(o.get('worker')) for o in obs if isinstance(o, dict)}),
                         'present': bool(obs)},
                 bool(obs) and not observer_steps
                 and all(isinstance(o, dict) and (o.get('loop_ms_max') or 0) <= 20 and o.get('worker') == 'running'
                         for o in obs)),
    }


# -- the run -----------------------------------------------------------------------------------------------------------

def git(*words):
    return subprocess.run(['git', '-C', str(REPO), *words], capture_output=True, text=True, check=True).stdout.strip()


def snapshot_facts(source):
    digest = hashlib.sha256()
    with open(source, 'rb') as f:
        for block in iter(lambda: f.read(1 << 22), b''):
            digest.update(block)
    with sqlite3.connect(f'file:{source}?mode=ro', uri=True) as db:
        executions = db.execute("SELECT count(*) FROM agy_sessions").fetchone()[0]
    return {'path': str(source), 'bytes': Path(source).stat().st_size, 'sha256': digest.hexdigest(),
            'mtime': utc(Path(source).stat().st_mtime), 'executions': executions}


def run(args):
    import test_claude_reader_kit as kit
    for name in [n for n in os.environ if n.startswith(SESSION_NAMES)]:
        os.environ.pop(name)  # the scratch host, its seats and the broad run carry no caller session (L5, [ap:O8J0FP])
    work = Path(args.work).resolve()
    if work.exists():
        raise SystemExit(f'{work} exists: give a new --work folder')
    root, sock = work / 'host', work / 'h.sock'
    work.mkdir(parents=True)
    commit, tree = git('rev-parse', 'HEAD'), git('rev-parse', 'HEAD^{tree}')
    dirty = git('status', '--porcelain', '--untracked-files=no')
    source = snapshot_facts(args.source)
    copied = populate(Path(args.source), root)
    population = sample_population(root)
    os.environ['OC_CLAUDE_HOST_SOCKET'] = str(sock)
    rec = Recorder()
    host = Host(sock, rec)
    started = kit.start_host(root, sock, reader='on', timeout=300)
    host_pid = started['host_pid']
    load = Load(args, host, root, population, rec)
    proc = None
    verdict = None
    try:
        ok, switch = host.ask('setup', 'reader_switch', to='on')
        health0 = started
        advertised = set(((health0.get('antigravity_operations') or [])))
        load.t0, load.wall0 = time.monotonic(), time.time()
        wall0 = load.wall0
        proc = load.broad_run({k: v for k, v in os.environ.items() if k != 'OC_CLAUDE_HOST_SOCKET'})
        threads = [load.worker('sampler', load.sampler), load.worker('steps', load.steps_watch),
                   load.worker('versions', load.versions_watch),
                   load.worker('neon', load.neon_seat), load.worker('claude', load.claude_control),
                   load.worker('keeper', load.keeper), load.worker('history', load.history_catch_up),
                   load.worker('memory', load.memory_ingest), load.worker('inventory', load.inventory),
                   load.worker('resolver', lambda: load.resolver(advertised)),
                   load.worker('unfiltered', lambda: load.unfiltered_list(None if args.assert_ else 300.0))]
        threads += [load.worker(f'waiter-{i}', (lambda e, p: lambda: load.waiter(e, p))(eid, (i * 0.25) % 5))
                    for i, eid in enumerate(population['waiters'])]
        threads += [load.worker(f'app-{i}', (lambda e, p: lambda: load.app_reader(e, p))(eid, i * 0.2))
                    for i, eid in enumerate(population['app'])]
        load.stop.wait(args.seconds)
        load.stop.set()
        load.end_broad_run(proc)
        for thread in threads:
            thread.join(30)
        load.take_health()
        wall_end = time.time()
        r = readings(load, wall0, wall_end, 'after' if args.assert_ else 'before')
        r['setup'] = {'reader_switch': switch if ok else {'refused': switch}, 'host_pid': host_pid,
                      'antigravity_operations': sorted(advertised), 'population': {
                          k: population[k] for k in ('executions', 'with_source_rows')} | copied,
                      'population_rewrite': 'every copied execution record: run_dir into the scratch root; pid, '
                                            'process_witness and channels null (inert, stored only; Conductor Q&A '
                                            '[ap:MRFZ1P]); every other agy_* row copied as it is',
                      'keeper_label': 'oc_engine (systemd oc-engine.service: oc.sh engine run -> oc_engine.py)',
                      'caller_label': LABEL, 'uncommitted_tracked_changes': bool(dirty)}
        t = thresholds(r)
        verdict = {'commit': commit, 'tree': tree, 'source_snapshot': {**source, 'name': args.snapshot_name},
                   'mode': 'after-run (asserted)' if args.assert_ else 'before-run (records; asserts nothing)',
                   'contract': '[ap:NQ6Z23] §7', 'thresholds': t,
                   'readings': r, 'pass': all(v['met'] for v in t.values()) if args.assert_ else None}
    except Exception as error:  # the run broke: its verdict says so, never a silent pass
        verdict = {'commit': commit, 'tree': tree, 'source_snapshot': {**source, 'name': args.snapshot_name},
                   'error': f'{type(error).__name__}: {error}', 'pass': False if args.assert_ else None}
    finally:
        load.stop.set()
        if proc is not None and proc.poll() is None:
            load.end_broad_run(proc)
        cleanup = close_seats(host, load, kit)
        try:
            kit.stop_host(sock, timeout=120, pid=host_pid)
        except AssertionError as error:
            cleanup['host_stop'] = str(error)
        left = [pid for b in cleanup.get('bindings', []) for pid in bound_processes(b)]
        kit._signal(left, signal.SIGTERM)
        cleanup['bound_processes_after_stop'] = left
        if verdict is not None:
            verdict.setdefault('readings', {})['cleanup'] = cleanup
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(verdict, indent=1, sort_keys=False, default=str) + '\n')
    return verdict


def close_seats(host, load, kit):
    """The probe's own two seats, closed through their runtimes' ordinary closes; nothing else."""
    out = {'bindings': []}
    eid = load.neon.get('execution_id')
    if eid:
        try:
            record = load.neon_record() or {}
            if record.get('pid'):
                env = Path(f"/proc/{record['pid']}/environ").read_bytes().split(b'\0')
                binding = dict(i.decode().split('=', 1) for i in env if b'=' in i).get('AGY_CONTEXT_BINDING')
                if binding:
                    out['bindings'].append(binding)
        except OSError:
            pass
        ok, answer = host.ask('cleanup', 'antigravity', operation='close', execution_id=eid, only_if_idle=False,
                              force=True, decider=FORCE_DECIDER, timeout=30.0)
        out['neon_close'] = answer if ok else {'refused': answer.get('error')}
    cid = load.claude.get('execution_id')
    if cid:
        ok, state = host.ask('cleanup', 'state', execution_id=cid)
        ok, answer = host.ask('cleanup', 'close_input', execution_id=cid,
                              generation=(state or {}).get('generation') if ok else None)
        out['claude_close'] = answer if ok else {'refused': answer.get('error')}
        try:
            kit.until(lambda: (host.ask('cleanup', 'state', execution_id=cid)[1] or {}).get('owner') != 'host', 60,
                      every=1.0)
        except AssertionError:
            out['claude_close_wait'] = 'its owner was still the host after 60 s'
    return out


def bound_processes(binding):
    found = []
    for entry in Path('/proc').iterdir():
        if entry.name.isdigit():
            try:
                if f'AGY_CONTEXT_BINDING={binding}'.encode() in (entry / 'environ').read_bytes().split(b'\0'):
                    found.append(int(entry.name))
            except OSError:
                pass
    return found


# @beacon[
#   id=neon_read_load@main,
#   slice_labels=opc-host-callers,
#   kind=ast,
#   comment=P1 section 7's load measurement on a scratch host populated from a copy of the live store (copied executions made inert): ten minutes of waiters, App readers (state plus the verified native conversation projection), keeper, History, memory, inventory, resolves, the unfiltered list, one real Neon and one Claude control seat and a broad test run; writes one JSON verdict of T1 to T10, asserted only with --assert.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--source', required=True, help='a copy of host.sqlite3 (restored snapshot or .backup)')
    parser.add_argument('--snapshot-name', default=None, help='the backup snapshot it was restored from, if any')
    parser.add_argument('--work', required=True, help='a new ext4 folder for the scratch host (removed at the end)')
    parser.add_argument('--output', required=True, help='the verdict JSON file')
    parser.add_argument('--assert', dest='assert_', action='store_true',
                        help='an after-run: the unfiltered list every minute; exit 1 unless every threshold is met')
    parser.add_argument('--seconds', type=int, default=RUN_S, help='the load duration (default 600; §7 is 600)')
    parser.add_argument('--keep', action='store_true', help='keep --work (the scratch state root) for inspection')
    args = parser.parse_args(argv)
    verdict = run(args)
    if 'error' in verdict:
        print(json.dumps({'output': args.output, 'error': verdict['error']}))
        return 2
    print(json.dumps({'output': args.output, 'pass': verdict['pass'],
                      'met': {k: v['met'] for k, v in verdict['thresholds'].items()}}))
    return 0 if not args.assert_ or verdict['pass'] else 1


if __name__ == '__main__':
    sys.exit(main())
