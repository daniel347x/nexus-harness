"""P0 #3 (2026-12-10): Room.listing_revision and the App followers that gate on it instead of PRAGMA data_version.

The premise each test proves: an ``engine_heartbeat`` write (and any other write no listing can show) bumps
``PRAGMA data_version`` but never moves ``Room.listing_revision``; a real ``meta_programs`` / ``meta_sessions`` write
moves only its own witness while a ``meta_legs`` / ``meta_tenures`` write moves BOTH (their line/leg and
tenure/conductor projections ride session rows); and the App's followers (the cards builder, its pause cache, the
OpenCode inventory and activity refresh, the Claude list refill) do zero full drains and zero ``Room.programs`` /
``Room.sessions`` calls after their first read until such a write lands. The OpenCode inventory's running-program
read has its own witness, a stale keeper heartbeat is disclosed instead of a fresh 'current', the envelope cache is
keyed by store identity and never commits a failed read, and a read-only Manager App request thread never calls
``Room.session`` per item."""
from pathlib import Path
import sqlite3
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
from fixtures.w1_fixtures import make_card1  # noqa: E402
from oc_pins import SessionPins  # noqa: E402
from program_cards import ProgramCards  # noqa: E402
from universe import UniverseEvidence  # noqa: E402

T0 = 1_800_000_000.0
SEALS = {'sealed': {}, 'reopened': [], 'queue': None, 'scan_as_of': None}


def _session_id(n: int) -> str:
    return f'cc-00000000-0000-4000-8000-{n:012d}'


def _opencode_id(n: int) -> str:
    return f'ses_{n:024d}'


def _seed_at(directory: Path, *, heartbeat_at=None, feeds=()):
    """A private engine store with one program, one member session and one leg (all real index writes).

    ``feeds`` seeds those backend cursors as freshly read (coverage 'ok'); ``heartbeat_at`` plants the keeper's one
    heartbeat row, so a test can tell a live keeper from a stale or never-run one."""
    path = directory / 'engine' / 'engine.sqlite3'
    writer = Store.open(path)
    index.ensure(writer)
    # W5-A's App snapshot reads the program listing's stars and Keeps through Room.marks: a private store here must
    # be migrated, or every drain fails closed (mark_migration_pending) before it ever reads the listing counters.
    from engine.mark import MarkStore, schema as mark_schema
    mark_schema.ensure(writer)
    MarkStore(writer, clock=lambda: T0).mark_migrated_for_test(ts=T0)
    with writer.write('meta') as tx:
        index.put_program(tx, {'handle': '[ap:PROG01]', 'core': 'PROG01', 'root_id': 'root-1', 'name': 'Program One',
                               'kind': 'quick', 'status': 'running', 'records': {'pause': None}, 'version': 0,
                               'updated_at': T0})
        index.put_sessions(tx, [{'id': _session_id(1), 'backend': 'claude', 'program': '[ap:PROG01]',
                                 'created': T0, 'state': 'open', 'phase': 'done'}])
        index.put_leg(tx, {'socket': '[ap:LEG001]', 'program': '[ap:PROG01]', 'line': 'build', 'leg': 1,
                           'title': 'Build', 'status': 'dispatched', 'dispatched_at': T0})
        for backend in feeds:
            index.set_cursor(tx, backend, '0', now=T0)
    if heartbeat_at is not None:
        with writer.write('engine') as tx:
            tx.execute("INSERT OR REPLACE INTO engine_heartbeat(id, pass, started_at, ended_at, pid, steps, errors) "
                       "VALUES (1, 1, ?, ?, 1, '[]', '{}')", (heartbeat_at, heartbeat_at))
    return path, writer


def _seed(tmp_path: Path, **kwargs):
    return _seed_at(tmp_path, **kwargs)


def _engine_rig(tmp_path, monkeypatch, **seed):
    settings = replace(oc_history_settings.load(),
                       library_dir=str(tmp_path / 'library'), lock_dir=str(tmp_path / 'locks'),
                       archive_path=str(tmp_path / 'archive.sqlite3'))
    monkeypatch.setattr(oc_history_settings, 'load', lambda *a, **kw: settings)
    path, writer = _seed(tmp_path, **seed)
    return SimpleNamespace(path=path, writer=writer, settings=settings, tmp_path=tmp_path)


@pytest.fixture
def engine(tmp_path, monkeypatch):
    rig = _engine_rig(tmp_path, monkeypatch)
    yield rig
    rig.writer.close()


@pytest.fixture
def live_engine(tmp_path, monkeypatch):
    """The same store with a fresh keeper heartbeat and one freshly read OpenCode feed: a 'current' baseline."""
    rig = _engine_rig(tmp_path, monkeypatch, heartbeat_at=T0, feeds=('opencode',))
    yield rig
    rig.writer.close()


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
    """A write moves the listings whose answer it changes: a program write the program listing, a session write the
    session listing, and a leg/tenure write BOTH — its line/leg and tenure/conductor projections ride session rows."""
    room = Room.open()
    writer = engine.writer
    try:
        rev = _revision(room)
        with writer.write('meta') as tx:
            index.put_leg(tx, {'socket': '[ap:LEG002]', 'program': '[ap:PROG01]', 'status': 'dispatched'})
        moved = _revision(room)
        assert moved['programs_rev'] != rev['programs_rev'] and moved['sessions_rev'] != rev['sessions_rev'], \
            'a leg projects onto its session rows too, so it advances both listings'
        rev = moved
        with writer.write('meta') as tx:
            index.put_tenures(tx, '[ap:PROG01]', [{'number': 1, 'session': _session_id(1), 'state': 'open'}])
        moved = _revision(room)
        assert moved['programs_rev'] != rev['programs_rev'] and moved['sessions_rev'] != rev['sessions_rev'], \
            'a tenure binds its session row too, so it advances both listings'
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


def _counting(originals, counts):
    """A patch target that counts each call then delegates to its original."""
    def make(name):
        def call(obj, *args, **kwargs):
            counts[name] += 1
            return originals[name](obj, *args, **kwargs)
        return call
    return make


def test_opencode_inventory_reuses_its_room_drain_until_the_session_revision_moves(live_engine):
    clock = [T0]
    notes = SimpleNamespace(counts={'sessions': 0, 'programs': 0, 'room_programs': 0},
                            originals={'sessions': pane_room.drain_sessions,
                                       'programs': pane_room.drain_programs,
                                       'room_programs': Room.programs})
    programs = opencode_programs.OpenCodePrograms(request=_OpenCode(), clock=lambda: clock[0],
                                                  spawn=lambda work: work())
    make = _counting(notes.originals, notes.counts)
    with patch.object(pane_room, 'drain_sessions', make('sessions')), \
            patch.object(pane_room, 'drain_programs', make('programs')), \
            patch.object(Room, 'programs', make('room_programs')):
        first = programs.programs()
        assert first['status'] == 'complete'
        drained = dict(notes.counts)
        assert drained['sessions'] >= 1 and drained['programs'] >= 1 and drained['room_programs'] >= 1
        for n in range(6):
            _heartbeat(live_engine.writer, n)
            clock[0] += 20.0
            assert programs.programs()['status'] == 'complete'
        assert notes.counts == drained, \
            'an idle lap must read neither the session inventory nor the running-program listing again'
        with live_engine.writer.write('meta') as tx:
            index.put_sessions(tx, [{'id': _session_id(9), 'backend': 'opencode', 'created': T0,
                                     'state': 'open'}])
        clock[0] += 20.0
        programs.programs()
        assert notes.counts['sessions'] > drained['sessions'], 'a real session write must refresh the drain'
        assert notes.counts['programs'] > drained['programs'], \
            'the running-program witness carries both counters, so a session write moves it too'


def test_opencode_running_program_read_recovers_after_a_failed_drain_and_merges_members(live_engine):
    clock = [T0]
    state = {'fail': False, 'drains': 0, 'members': []}
    real_drain, real_members = pane_room.drain_programs, pane_room.drain_program_sessions

    def drain(room, *args, **kwargs):
        state['drains'] += 1
        if state['fail']:
            return [], {'ok': False, 'items': None, 'has_more': False, 'next_cursor': None,
                        'error': {'code': 'read-failure', 'message': 'Room programs drain failed'}}
        return real_drain(room, *args, **kwargs)

    def members(room, handle, *args, **kwargs):
        state['members'].append(handle)
        return real_members(room, handle, *args, **kwargs)

    programs = opencode_programs.OpenCodePrograms(request=_OpenCode(), clock=lambda: clock[0],
                                                  spawn=lambda work: work())
    with patch.object(pane_room, 'drain_programs', drain), \
            patch.object(pane_room, 'drain_program_sessions', members):
        first = programs.programs()
        assert first['status'] == 'complete' and first['observation']['status'] == 'current'
        assert programs._running_cores == frozenset({'PROG01'})
        assert state['drains'] == 1
        # A program write moves the witnessed counters; the failed drain names its failure and keeps the prior cores.
        with live_engine.writer.write('meta') as tx:
            index.put_program(tx, {'handle': '[ap:PROG01]', 'core': 'PROG01', 'root_id': 'root-1',
                                   'name': 'Program One', 'kind': 'quick', 'status': 'running',
                                   'records': {'pause': None}, 'version': 1, 'updated_at': T0})
        state['fail'] = True
        clock[0] += 20.0
        failed = programs.programs()
        assert state['drains'] == 2, 'a moved witness must read the running programs again'
        assert programs._running_cores == frozenset({'PROG01'}), 'a failed drain keeps the prior cores'
        assert failed['observation']['status'] != 'current'
        assert any('drain failed' in reason for reason in failed['observation']['reasons']), failed['observation']
        # The next clean lap reads again (the failed lap retired its witness) and merges the running program's members.
        state['fail'] = False
        state['members'].clear()
        clock[0] += 20.0
        recovered = programs.programs()
        assert state['drains'] == 3
        assert programs._running_cores == frozenset({'PROG01'})
        assert '[ap:PROG01]' in state['members'], 'recovery must merge the running program members again'
        assert recovered['observation']['status'] == 'current', recovered['observation']


def test_opencode_snapshot_discloses_a_stale_keeper_without_a_drain_or_a_fresh_asof(live_engine):
    clock = [T0]
    notes = SimpleNamespace(counts={'sessions': 0, 'programs': 0, 'room_programs': 0},
                            originals={'sessions': pane_room.drain_sessions,
                                       'programs': pane_room.drain_programs,
                                       'room_programs': Room.programs})
    programs = opencode_programs.OpenCodePrograms(request=_OpenCode(), clock=lambda: clock[0],
                                                  spawn=lambda work: work())
    make = _counting(notes.originals, notes.counts)
    with patch.object(pane_room, 'drain_sessions', make('sessions')), \
            patch.object(pane_room, 'drain_programs', make('programs')), \
            patch.object(Room, 'programs', make('room_programs')):
        first = programs.programs()
        observation = first['observation']
        assert observation['status'] == 'current' and observation['coverage']['opencode'] == 'ok'
        healthy_as_of = observation['asOf']
        drained = dict(notes.counts)
        clock[0] = T0 + 600.0          # zero DB writes: only the clock advances past STALE_AFTER
        stale = programs.programs()
        observation = stale['observation']
        assert notes.counts == drained, 'a stale keeper lap must not drain sessions or read Room.programs again'
    assert stale['status'] == 'complete'
    assert observation['status'] == 'stale' and observation['coverage']['opencode'] == 'stale'
    assert observation['reasons'] and all(isinstance(r, str) and r.strip() for r in observation['reasons'])
    assert any('keeper' in reason for reason in observation['reasons']), observation['reasons']
    assert observation['asOf'] == healthy_as_of, 'the stale lap preserves the last healthy observation timestamp'
    assert {row['id'] for row in stale['sessions']} == {row['id'] for row in first['sessions']}


def test_room_envelopes_never_commits_a_failed_batched_read_and_the_overlay_fails_closed(live_engine):
    programs = opencode_programs.OpenCodePrograms(request=_OpenCode(), clock=lambda: T0, spawn=lambda work: work())
    known, target, stranger = _opencode_id(70), _opencode_id(71), _opencode_id(72)
    card = make_card1(known, program='[ap:PROG01]', phase='running', lifetime_class='job', role='worker',
                      updated_at=T0)
    with live_engine.writer.write('meta') as tx:
        index.put_sessions(tx, [{'id': known, 'backend': 'opencode', 'program': '[ap:PROG01]',
                                 'created': T0, 'recency': T0, 'state': 'open', 'facts': {'card1': card}}])
    first = programs._room_envelopes([known])
    assert first.get(known, {}).get('state') == 'open', first
    revision = programs._room_rev
    assert revision is not None and programs._room_env_store is not None
    with live_engine.writer.write('meta') as tx:          # a real session write moves the witness
        index.put_sessions(tx, [{'id': target, 'backend': 'opencode', 'program': '[ap:PROG01]',
                                 'created': T0, 'recency': T0, 'state': 'open'}])
    with patch.object(Room, 'sessions_by_id', side_effect=sqlite3.OperationalError('engine store went away')):
        failed = programs._room_envelopes([known, target])
    assert failed == {}, 'a moved witness serves nothing from the old cache'
    assert programs._room_rev == revision, 'a failed batched read never commits the moved revision'
    assert known in programs._room_cache, 'the prior witness and its cache stand instead of a partial commit'
    result = {'status': 'complete', 'active': [known, target],
              'sessions': [{'id': known}, {'id': target}]}
    out = programs._overlay_activity_unknown(result)
    assert out['active'] == [known], 'an unverified candidate is suppressed fail-closed'
    assert out['sessions'] == [{'id': known}]
    bare = {'status': 'complete', 'active': [known, stranger],
            'sessions': [{'id': known}, {'id': stranger}]}
    out = programs._overlay_activity_unknown(bare)
    assert out['active'] == [known] and out['sessions'] == [{'id': known}], \
        'a candidate the cache never proved is suppressed, never passed through as native busy'


def test_room_envelopes_keys_its_cache_by_store_identity_at_the_same_revision(engine, tmp_path, monkeypatch):
    programs = opencode_programs.OpenCodePrograms(request=_OpenCode(), clock=lambda: T0, spawn=lambda work: work())
    known = _session_id(1)
    first = programs._room_envelopes([known])
    assert known in first
    original_store, revision = programs._room_env_store, programs._room_rev
    assert original_store is not None and revision is not None
    second_path, second_writer = _seed_at(tmp_path / 'second')
    try:
        monkeypatch.setenv('OC_ENGINE_DIR', str(second_path.parent))   # a real replacement store, same counters
        replacement = Room.open()
        try:
            assert _revision(replacement)['sessions_rev'] == revision, 'premise: the replacement has the same counter'
        finally:
            replacement.store.close()
        reads = {'count': 0}
        original = Room.sessions_by_id

        def counted(room, *args, **kwargs):
            reads['count'] += 1
            return original(room, *args, **kwargs)

        with patch.object(Room, 'sessions_by_id', counted):
            after = programs._room_envelopes([known])
            assert reads['count'] == 1, 'a replaced store at the same revision must invalidate the envelope cache'
            assert known in after and programs._room_env_store != original_store
            programs._room_envelopes([known])
            assert reads['count'] == 1, 'the same witness reuses the cache without a read'
    finally:
        second_writer.close()


def test_conductor_tenure_write_alone_reprojects_the_opencode_row(live_engine):
    clock = [T0]
    sid = _opencode_id(72)
    card = make_card1(sid, program='[ap:PROG01]', phase='running', lifetime_class='job', role='worker',
                      updated_at=T0)
    with live_engine.writer.write('meta') as tx:
        index.put_sessions(tx, [{'id': sid, 'backend': 'opencode', 'program': '[ap:PROG01]',
                                 'created': T0, 'recency': T0, 'state': 'open', 'facts': {'card1': card}}])
    programs = opencode_programs.OpenCodePrograms(request=_OpenCode(), clock=lambda: clock[0],
                                                  spawn=lambda work: work())
    first = programs.programs()
    rows = {row['id']: row for row in first['sessions']}
    assert rows[sid]['kind'] == 'seat' and 'conductorN' not in rows[sid], rows[sid]
    with live_engine.writer.write('meta') as tx:      # a tenure alone: no put_sessions write
        index.put_tenures(tx, '[ap:PROG01]', [{'number': 72, 'session': sid, 'state': 'running',
                                               'since': None, 'until': None}])
    clock[0] += 20.0
    second = programs.programs()
    rows = {row['id']: row for row in second['sessions']}
    assert rows[sid]['kind'] == 'conductor', 'the tenure alone must reproject kind on the next refresh'
    assert rows[sid]['conductorN'] == 72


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
