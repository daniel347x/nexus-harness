"""P0 #3 (2026-12-10): Room.listing_revision and the App followers that gate on it instead of PRAGMA data_version.

The premise each test proves: an ``engine_heartbeat`` write (and any other write no listing can show) bumps
``PRAGMA data_version`` but never moves ``Room.listing_revision``; a real ``meta_programs`` / ``meta_sessions`` /
``meta_legs`` / ``meta_tenures`` write moves only its own witness and one refresh coalesces it; and the App's
followers (the cards builder, its pause cache, the OpenCode inventory and activity refresh, the Claude list refill)
do zero full drains and zero ``Room.programs`` / ``Room.sessions`` calls after their first read until such a write
lands. A read-only Manager App request thread never calls ``Room.session`` per item.
"""
from pathlib import Path
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'transcription-pane'),
                str(ROOT / 'transcription-pane' / 'tests')]

import scratch_settings  # noqa: E402,F401 — isolate the Library before pane imports
from dataclasses import replace  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest.mock import patch  # noqa: E402

import pytest  # noqa: E402

import claude_live  # noqa: E402
import oc_history_settings  # noqa: E402
import opencode_programs  # noqa: E402
import pane_program_cards  # noqa: E402
import pane_room  # noqa: E402
from engine.meta import Meta, index  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.store import Store  # noqa: E402
from oc_pins import SessionPins  # noqa: E402
from program_cards import ProgramCards  # noqa: E402
from universe import UniverseEvidence  # noqa: E402

T0 = 1_800_000_000.0
SEALS = {'sealed': {}, 'reopened': [], 'queue': None, 'scan_as_of': None}


def _session_id(n: int) -> str:
    return f'cc-00000000-0000-4000-8000-{n:012d}'


def _seed(tmp_path: Path):
    """A private engine store with one program, one member session and one leg (all real index writes)."""
    path = tmp_path / 'engine' / 'engine.sqlite3'
    writer = Store.open(path)
    index.ensure(writer)
    with writer.write('meta') as tx:
        index.put_program(tx, {'handle': '[ap:PROG01]', 'core': 'PROG01', 'root_id': 'root-1', 'name': 'Program One',
                               'kind': 'quick', 'status': 'running', 'records': {'pause': None}, 'version': 0,
                               'updated_at': T0})
        index.put_sessions(tx, [{'id': _session_id(1), 'backend': 'claude', 'program': '[ap:PROG01]',
                                 'created': T0, 'state': 'open', 'phase': 'done'}])
        index.put_leg(tx, {'socket': '[ap:LEG001]', 'program': '[ap:PROG01]', 'line': 'build', 'leg': 1,
                           'title': 'Build', 'status': 'dispatched', 'dispatched_at': T0})
    return path, writer


@pytest.fixture
def engine(tmp_path, monkeypatch):
    settings = replace(oc_history_settings.load(),
                       library_dir=str(tmp_path / 'library'), lock_dir=str(tmp_path / 'locks'),
                       archive_path=str(tmp_path / 'archive.sqlite3'))
    monkeypatch.setattr(oc_history_settings, 'load', lambda *a, **kw: settings)
    path, writer = _seed(tmp_path)
    yield SimpleNamespace(path=path, writer=writer, settings=settings, tmp_path=tmp_path)
    writer.close()


def _heartbeat(writer, n: int):
    with writer.write('engine') as tx:
        tx.execute("INSERT OR REPLACE INTO engine_heartbeat(id, pass, started_at, ended_at, pid, steps, errors) "
                   "VALUES (1, ?, ?, ?, 1, '[]', '{}')", (n + 2, T0 + n, T0 + n + 0.5))


def _revision(room):
    answer = room.listing_revision()
    assert answer['ok'] is True and isinstance(answer['data'], dict)
    return answer['data']


# ---------------------------------------------------------------------------------- Room.listing_revision

def test_an_absent_index_is_reported_present_false():
    store = Store.memory()
    try:
        data = index.listing_revision(store)
        assert data['present'] is False and data['combined'] == (0, 0)
    finally:
        store.close()
    assert pane_room.listing_revision(None) is None


def test_heartbeat_writes_move_data_version_but_never_the_listing_revision(engine):
    room = Room.open()
    try:
        before = _revision(room)
        dv = room.store.read('PRAGMA data_version')[0][0]
        for n in range(10):
            _heartbeat(engine.writer, n)
        assert room.store.read('PRAGMA data_version')[0][0] > dv, 'premise: a heartbeat ticks PRAGMA data_version'
        assert _revision(room) == before
    finally:
        room.store.close()


def test_real_meta_writes_move_only_their_own_listing_witness(engine):
    room = Room.open()
    writer = engine.writer
    try:
        rev = _revision(room)
        with writer.write('meta') as tx:
            index.put_leg(tx, {'socket': '[ap:LEG002]', 'program': '[ap:PROG01]', 'status': 'dispatched'})
        moved = _revision(room)
        assert moved['programs_rev'] != rev['programs_rev'] and moved['sessions_rev'] == rev['sessions_rev']
        rev = moved
        with writer.write('meta') as tx:
            index.put_tenures(tx, '[ap:PROG01]', [{'number': 1, 'session': _session_id(1), 'state': 'open'}])
        moved = _revision(room)
        assert moved['programs_rev'] != rev['programs_rev'] and moved['sessions_rev'] == rev['sessions_rev']
        rev = moved
        with writer.write('meta') as tx:
            index.put_program(tx, {'handle': '[ap:PROG02]', 'core': 'PROG02', 'name': 'Program Two',
                                   'kind': 'quick', 'status': 'running', 'version': 0, 'updated_at': T0})
        moved = _revision(room)
        assert moved['programs_rev'] != rev['programs_rev'] and moved['sessions_rev'] == rev['sessions_rev']
        rev = moved
        with writer.write('meta') as tx:
            index.put_sessions(tx, [{'id': _session_id(2), 'backend': 'claude', 'created': T0, 'state': 'open'}])
        moved = _revision(room)
        assert moved['sessions_rev'] != rev['sessions_rev'] and moved['programs_rev'] == rev['programs_rev']
    finally:
        room.store.close()


# ---------------------------------------------------------------------------------- the cards builder

def _cards_rig(settings):
    cards = ProgramCards(settings.mark_path('cards'), settings.mark_lock('cards'))
    pins = SessionPins(settings.mark_path('stars'), settings.mark_lock('stars'), clock=lambda: T0)
    return cards, pins, UniverseEvidence(settings=settings, pins=pins)


def _builder(engine, counter, name):
    """A production-default SnapshotBuilder (real Room.programs reader) whose drain calls are counted."""
    cards, pins, evidence = _cards_rig(engine.settings)
    original = getattr(Room, name)

    def counted(room, *args, **kwargs):
        counter[name] = counter.get(name, 0) + 1
        return original(room, *args, **kwargs)

    setattr(Room, name, counted)
    builder = pane_program_cards.SnapshotBuilder(
        cards, pins, evidence, interval=3600,
        pauses=lambda cores: {}, seals=lambda: SEALS).start()
    return builder, (lambda: setattr(Room, name, original))


def test_snapshot_builder_idle_laps_after_heartbeats_read_no_room_programs(engine):
    counter = {}
    builder, restore = _builder(engine, counter, 'programs')
    try:
        builder.refresh(wait=True)
        assert counter['programs'] == 1, 'the first lap reads the listing once'
        revision = builder.read()['revision']
        for n in range(10):
            _heartbeat(engine.writer, n)
        started = time.process_time()
        for _ in range(10):
            builder.refresh(wait=True)
        cpu_ms = (time.process_time() - started) * 1000
        assert counter['programs'] == 1, 'an idle lap after heartbeats must not rebuild the Room listing'
        assert builder.read()['revision'] == revision
        assert builder.read(rev=revision) == {'schemaVersion': 1, 'revision': revision, 'unchanged': True}
        assert cpu_ms < 500.0, f'10 idle laps should stay near zero CPU, got {cpu_ms:.1f} ms'
    finally:
        restore()
        builder.close()


def test_snapshot_builder_coalesces_real_writes_into_one_rebuild(engine):
    counter = {}
    builder, restore = _builder(engine, counter, 'programs')
    try:
        builder.refresh(wait=True)
        revision = builder.read()['revision']
        assert counter['programs'] == 1
        with engine.writer.write('meta') as tx:          # five writes, one transaction, one coalesced lap
            for n in range(5):
                index.put_program(tx, {'handle': f'[ap:W{n:05d}]', 'core': f'W{n:05d}', 'name': f'Work {n}',
                                       'kind': 'quick', 'status': 'running', 'version': 0, 'updated_at': T0})
        builder.refresh(wait=True)
        assert counter['programs'] == 2
        after = builder.read()['revision']
        assert after != revision, 'a real program write must rebuild the listing'
        builder.refresh(wait=True)
        assert counter['programs'] == 2 and builder.read()['revision'] == after
    finally:
        restore()
        builder.close()


def test_snapshot_builder_serves_concurrent_readers_without_a_room_read(engine):
    counter = {}
    builder, restore = _builder(engine, counter, 'programs')
    try:
        builder.refresh(wait=True)
        revision = builder.read()['revision']
        answers, errors = [], []

        def read():
            try:
                answers.append(builder.read())
            except Exception as error:  # noqa: BLE001 — the assertion below reports it
                errors.append(error)

        stop = threading.Event()

        def beat():
            n = 0
            while not stop.is_set():
                _heartbeat(engine.writer, n)
                n += 1
                time.sleep(0.01)

        beater = threading.Thread(target=beat, daemon=True)
        beater.start()
        started = time.monotonic()
        threads = [threading.Thread(target=read) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        elapsed = time.monotonic() - started
        stop.set()
        beater.join(5)
        assert not errors
        assert len(answers) == 8 and {answer['revision'] for answer in answers} == {revision}
        assert counter['programs'] == 1, 'a request-thread read never rebuilds'
        assert elapsed < 5.0, f'8 concurrent reads of a published snapshot took {elapsed:.2f} s'
    finally:
        restore()
        builder.close()


def test_pause_cache_ignores_heartbeats_and_follows_program_writes(engine):
    def put_pause(paused, version):
        pause = ({'paused_at': '2027-06-01T00:00:00Z', 'by': 'Dan', 'via': 'cli', 'why': 'hold',
                  'ref': '[ap:PROG01]', 'unpaused_at': None, 'unpaused_by': None, 'unpaused_via': None}
                 if paused else None)
        with engine.writer.write('meta') as tx:
            index.put_program(tx, {'handle': '[ap:PROG01]', 'core': 'PROG01', 'root_id': 'root-1',
                                   'name': 'Program One', 'kind': 'quick', 'status': 'running', 'version': version,
                                   'records': {'pause': pause, 'card': {'state': 'running', 'at': T0}},
                                   'updated_at': T0})

    put_pause(True, 5)          # a pause whose start is later than the seeded leg's work (so work never ends it)
    cache = pane_program_cards._EnginePauseCache()
    calls = {'program': 0}
    original = Meta.program

    def counted(meta, *args, **kwargs):
        calls['program'] += 1
        return original(meta, *args, **kwargs)

    try:
        with patch.object(Meta, 'program', counted):
            token, paused = cache.all_paused(engine.path, SEALS['scan_as_of'])
            assert dict(paused), 'a paused program is found through Room.program'
            assert calls['program'] >= 1
            calls['program'] = 0
            for n in range(10):
                _heartbeat(engine.writer, n)
            same_token, same = cache.all_paused(engine.path, SEALS['scan_as_of'])
            assert same_token == token and same is paused
            assert calls['program'] == 0, 'a heartbeat must not re-read a program for its pause'
            put_pause(False, 6)
            moved_token, gone = cache.all_paused(engine.path, SEALS['scan_as_of'])
            assert moved_token > token and dict(gone) == {}
    finally:
        cache._close_conn()


# ---------------------------------------------------------------------------------- the OpenCode inventory

class _OpenCode:
    """The native OpenCode HTTP surface the inventory reads while nothing is running."""

    def __init__(self):
        self.calls = []

    def __call__(self, path, timeout, raw=False):
        self.calls.append(path)
        if path.startswith('/api/session/active'):
            return {}
        if path.startswith('/api/session?'):
            return {'data': []}
        raise opencode_programs.Unavailable(f'unexpected {path}')


def test_opencode_inventory_reuses_its_room_drain_until_the_session_revision_moves(engine):
    clock = [T0]
    counter = {'drains': 0}
    original = pane_room.drain_sessions

    def counted(room, *args, **kwargs):
        counter['drains'] += 1
        return original(room, *args, **kwargs)

    programs = opencode_programs.OpenCodePrograms(request=_OpenCode(), clock=lambda: clock[0],
                                                  spawn=lambda work: work())
    try:
        with patch.object(pane_room, 'drain_sessions', counted):
            first = programs.programs()
            assert first['status'] == 'complete'
            drained = counter['drains']
            assert drained >= 1
            for n in range(6):
                _heartbeat(engine.writer, n)
                clock[0] += 20.0
                answer = programs.programs()
                assert answer['status'] == 'complete'
            assert counter['drains'] == drained, 'idle refreshes must not drain the Room inventory again'
            with engine.writer.write('meta') as tx:
                index.put_sessions(tx, [{'id': _session_id(9), 'backend': 'opencode', 'created': T0,
                                         'state': 'open'}])
            clock[0] += 20.0
            programs.programs()
            assert counter['drains'] > drained, 'a real session write must refresh the drain'
    finally:
        pass


def test_opencode_activity_overlay_answers_from_the_revision_cache_without_a_room_read(engine):
    clock = [T0]
    programs = opencode_programs.OpenCodePrograms(request=_OpenCode(), clock=lambda: clock[0],
                                                  spawn=lambda work: work())
    known, unknown = _session_id(1), _session_id(7)
    programs._room_rev = 3
    programs._room_cache = {known: {'id': known, 'state': 'open', 'phase': 'running', 'turn_live': True,
                                    'assessment': {'work': {'turn_live': True}}}}
    programs._room_absent = {unknown}
    result = {'status': 'complete', 'active': [known, unknown],
              'sessions': [{'id': known}, {'id': unknown}]}
    with patch.object(pane_room, 'open_room', side_effect=AssertionError('request thread opened Room')):
        out = programs._overlay_activity_unknown(result)
    assert out['active'] == [known] and out['sessions'] == [{'id': known}]
    for n in range(5):
        _heartbeat(engine.writer, n)
    clock[0] += 1.0
    with patch.object(pane_room, 'open_room', side_effect=AssertionError('request thread opened Room')):
        for _ in range(20):
            assert programs._overlay_activity_unknown(result)['active'] == [known]


# ---------------------------------------------------------------------------------- the Claude list

class _FakeFacade:
    """What ClaudeList needs of its facade for a refill: the clock, settings, host reads and Room projection."""

    def __init__(self, settings):
        self.clock = lambda: T0
        self.room = claude_live.room_sessions
        self.names, self.list_launch_rows = None, None
        self.universe = SimpleNamespace(settings=SimpleNamespace(view_window_days=7, view_wide_window_days=30,
                                                                 universe_idle_scan_minutes=60,
                                                                 idle_unsealed_days=14),
                                        publish=lambda *a, **k: None)
        self.host_reads = []

    def _source_client(self):
        return None

    def _inventory_read(self, client, method, params, names=False):
        self.host_reads.append((method, dict(params)))
        return []

    def _universe_rows(self, records, envelopes=None):
        return [{'key': 'claude:' + r['execution_id'], 'program': None, 'parent_key': None,
                 'manager': False, 'live': None, 'phase': 'unknown', 'turn_live': None, 'settled': None,
                 'process_kept': None, 'lifecycle': None, 'projected': True, 'activity': {'state': 'unknown'}}
                for r in records if isinstance(r, dict) and isinstance(r.get('execution_id'), str)]


def test_claude_list_refill_reuses_the_validated_drain_until_the_session_revision_moves(engine):
    facade = _FakeFacade(engine.settings)
    listing = claude_live.ClaudeList(facade)
    counter = {'drains': 0}
    original = pane_room.drain_sessions

    def counted(room, *args, **kwargs):
        counter['drains'] += 1
        return original(room, *args, **kwargs)

    with patch.object(pane_room, 'drain_sessions', counted), \
            patch.object(claude_live.ClaudeList, '_hold', lambda self, records, touched: touched.update(
                r['execution_id'] for r in records if isinstance(r, dict) and r.get('execution_id'))):
        listing._fill(set(), {'Manager'})
        first = counter['drains']
        assert first == 2, 'a first refill drains both Claude and Antigravity once'
        listing._fill(set(), {'Manager'})
        assert counter['drains'] == first, 'an unchanged revision must not drain 5,500 sessions again'
        with engine.writer.write('meta') as tx:
            index.put_sessions(tx, [{'id': _session_id(4), 'backend': 'claude', 'created': T0, 'state': 'open'}])
        listing._fill(set(), {'Manager'})
        assert counter['drains'] == first + 2, 'a real session write drains once more'


def test_room_sessions_reads_one_batch_never_one_room_session_per_id(engine):
    calls = {'session': 0}
    original = Room.session

    def counted(room, *args, **kwargs):
        calls['session'] += 1
        return original(room, *args, **kwargs)

    with patch.object(Room, 'session', counted):
        held = claude_live.room_sessions([_session_id(1), _session_id(1)])
        assert calls['session'] == 0, 'held ids answer from one batched Room.sessions_by_id read'
        assert _session_id(1) in held
        cold = claude_live.room_sessions([_session_id(3)])
        assert calls['session'] == 1, 'only an id the index lacks takes its own cold Room.session'
        assert cold[_session_id(3)]['state'] == 'unknown'


# ---------------------------------------------------------------------------------- the Manager App's read routes

def test_manager_app_routes_serve_cached_snapshots_without_a_request_thread_room_read(engine, tmp_path, monkeypatch):
    """The five polled read routes answer from their published snapshots; no request calls Room.session/sessions."""
    import http.client
    import json
    import os
    from http.server import ThreadingHTTPServer

    monkeypatch.setenv('CLAUDE_HISTORY_ROOT', str(tmp_path / 'claude-root'))
    os.environ.setdefault('OPENCODE_BASE', 'http://127.0.0.1:1')
    os.environ.setdefault('OPENCODE_PASSWORD', 'inert-p0-3')
    import server
    from claude_live import ClaudeFacade
    from claude_reader import ClaudeReader
    from test_claude_list import Host, NOW, row

    class NoLaunchRows:
        def rows(self, ids):
            return {}

        def attach(self, rows, key):
            return rows

    host = Host([row(0, manager=True), row(1)])
    facade = ClaudeFacade(ClaudeReader([]), host, clock=lambda: NOW)
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    httpd.daemon_threads = True
    httpd.claude_reader, httpd.launch_rows = facade, NoLaunchRows()
    facade.list_launch_rows = httpd.launch_rows
    first = facade.sessions(storeRef=facade.store_ref)
    watched = [item['executionId'] for item in first['sessions'][:2]]
    for sid in watched:
        facade.claude_list.watch_card(sid)
        facade.claude_list.card_for(sid)      # the documented exact-row lookup lane runs once, before the window

    class _Request:
        def __call__(self, path, timeout, raw=False):
            if path.startswith('/api/session/active'):
                return {}
            if path.startswith('/api/session?'):
                return {'data': []}
            raise opencode_programs.Unavailable('no such path in this fixture')

    httpd.opencode_programs = opencode_programs.OpenCodePrograms(request=_Request(), spawn=lambda work: work())

    class _Standing:
        def status(self, **_kwargs):
            return 200, {'schemaVersion': 1, 'ok': True, 'agents': {}}

        def inbox_log(self, since, **_kwargs):
            return 200, {'schemaVersion': 1, 'ok': True, 'events': []}

    httpd.standing_agents = _Standing()
    facade.claude_list._wake('Manager')
    httpd.opencode_programs.programs()          # warm: the first read and its full refresh publish once
    httpd.opencode_programs.activity()

    paths = ['/api/claude/sessions?details=0&native=0&role=Manager',
             f'/api/cards?ids={watched[0]}',
             '/api/opencode/programs',
             '/api/opencode/activity',
             '/api/standing-agents']
    port = httpd.server_address[1]
    counter = {'session': 0, 'sessions': 0, 'programs': 0}
    originals = {name: getattr(Room, name) for name in counter}
    errors, statuses, request_thread_calls = [], [], []

    def counted(name):
        def call(room, *args, **kwargs):
            counter[name] += 1
            if threading.current_thread().name.startswith('Thread-'):
                request_thread_calls.append((threading.current_thread().name, name))
            return originals[name](room, *args, **kwargs)
        return call

    def read(path):
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
        try:
            connection.request('GET', path)
            response = connection.getresponse()
            body = response.read()
            statuses.append(response.status)
            if response.status != 200:
                errors.append((path, response.status, body[:200]))
            else:
                json.loads(body)
        except Exception as error:  # noqa: BLE001 — reported below
            errors.append((path, type(error).__name__, str(error)))
        finally:
            connection.close()

    server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    server_thread.start()
    try:
        for name in counter:
            setattr(Room, name, counted(name))
        began = time.monotonic()
        threads = [threading.Thread(target=read, args=(path,)) for path in paths for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        elapsed = time.monotonic() - began
    finally:
        for name, original in originals.items():
            setattr(Room, name, original)
        httpd.shutdown()
        httpd.server_close()
        server_thread.join(5)
        facade.claude_list.close()
    assert not errors, errors
    assert set(statuses) == {200} and len(statuses) == len(paths) * 3
    assert request_thread_calls == [], (
        f'request threads must read published snapshots, not Room: {request_thread_calls} (all calls: {counter})')
    assert elapsed < 15.0, f'{len(paths) * 3} concurrent reads of warm snapshots took {elapsed:.2f} s'


# ---------------------------------------------------------------------------------- Tokens (pane-tokens)

def test_tokens_steady_polls_skip_fold_and_a_post_never_waits_out_a_long_fold(tmp_path, monkeypatch):
    """A kept answer at the last revision read answers a poll without Fold.run/compute; a slow fold never holds a POST."""
    from contextlib import closing
    import sqlite3

    import oc_view_usage
    import pane_tokens
    from test_app_cpu_hotspots import _build_realistic_ledger

    monkeypatch.setattr(oc_view_usage, 'point_rates', lambda conn, end, fams: {})
    path, _t0, asof = _build_realistic_ledger(tmp_path / 'usage.sqlite', num_calls=2000, num_programs=10)
    probe = {'schemaVersion': 1, 'last': 3600, 'bucket': 'auto', 'mode': 'window', 'programs': 'all',
             'groupBy': ['family'], 'measure': 'tokens', 'top': 1}
    tokens = pane_tokens.PaneTokens(path=path)
    code, first = tokens.answer(probe)
    assert code == 200 and first['cacheHit'] is False and tokens.reads == 1

    # The ledger has not changed since that read: the request thread answers the kept copy; no worker, no fold.
    with patch.object(pane_tokens.Fold, 'run', side_effect=AssertionError('a kept poll ran Fold.run')), \
            patch.object(pane_tokens, 'compute', side_effect=AssertionError('a kept poll ran compute')):
        code, hit = tokens.answer(probe)
    assert code == 200 and hit['cacheHit'] is True and hit['asOf'] == first['asOf'] and tokens.reads == 1

    # An unrelated commit (a build row that does not move the frontier) reaches the worker once and still rests on
    # the kept answer: the authoritative revision, not PRAGMA data_version, decides a fold.
    with closing(sqlite3.connect(path)) as db:
        db.execute('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (2, ?, ?, ?, ?)',
                   (asof - 100, asof - 90, asof - 200, asof))
        db.commit()
    with patch.object(pane_tokens.Fold, 'run', side_effect=AssertionError('an unchanged revision ran Fold.run')), \
            patch.object(pane_tokens, 'compute', side_effect=AssertionError('an unchanged revision ran compute')):
        code, again = tokens.answer(probe)
    assert code == 200 and again['cacheHit'] is True and again['asOf'] == first['asOf'] and tokens.reads == 1

    # A new build moves the authoritative revision: exactly one recompute, at once.
    with closing(sqlite3.connect(path)) as db:
        db.execute('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (3, ?, ?, ?, ?)',
                   (asof + 5, asof + 10, asof, asof + 10))
        db.commit()
    code, rebuilt = tokens.answer(probe)
    assert code == 200 and rebuilt['cacheHit'] is False and rebuilt['asOf'] > first['asOf']
    assert tokens.reads == 2

    # Four concurrent POSTs behind one 1 s fold each: every one answers 503 well before the fold finishes, and the
    # finished read is kept for the next check.
    slow_tokens = pane_tokens.PaneTokens(path=path)
    slow_tokens.deadline = 0.3
    outcomes, elapsed = [], []

    def post(top):
        began = time.monotonic()
        code, payload = slow_tokens.answer({**probe, 'top': top})
        outcomes.append((code, payload.get('status')))
        elapsed.append(time.monotonic() - began)

    real_run = pane_tokens.Fold.run

    def slow_run(self, *args, **kwargs):
        time.sleep(1.0)
        return real_run(self, *args, **kwargs)

    with patch.object(pane_tokens.Fold, 'run', slow_run):
        threads = [threading.Thread(target=post, args=(n + 2,)) for n in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert [code for code, _ in outcomes] == [503] * 4, outcomes
    assert all(status == 'working' for _, status in outcomes), outcomes
    assert max(elapsed) < 1.8, f'a POST waited out the fold: {elapsed}'
    drained = time.monotonic() + 20
    while time.monotonic() < drained:
        with slow_tokens.lock:
            if not slow_tokens.jobs:
                break
        time.sleep(0.05)
    with slow_tokens.lock:
        assert not slow_tokens.jobs, 'the background read never finished'
    code, kept = slow_tokens.answer({**probe, 'top': 2})
    assert code == 200 and kept['cacheHit'] is True and kept['status'] == 'ok'
