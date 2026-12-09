"""Targeted tests for the P3 App CPU follow-up: program-cards-builder version marks + pane-tokens burst fixes."""
import scratch_settings  # noqa: F401 — isolate Library before pane imports
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))

import mark_files  # noqa: E402
import oc_history_settings  # noqa: E402
import oc_seal_ledger  # noqa: E402
import oc_view_find  # noqa: E402
import oc_view_usage  # noqa: E402
import pane_program_cards  # noqa: E402
import pane_tokens  # noqa: E402
import program_cards  # noqa: E402
from oc_pins import SessionPins  # noqa: E402
from program_cards import ProgramCards  # noqa: E402
from seal_queue import SealQueue, SealScan  # noqa: E402
from universe import UniverseEvidence  # noqa: E402
from usage_db_store import connect, update_session_bounds  # noqa: E402


# ------------------------------------------------------------------------------------------------ program-cards-builder

def _write_card(cards: ProgramCards, core: str, title: str, *, state: str = 'running', at: float | None = None):
    now = time.time() - 1200 if at is None else at
    card = {
        'schemaVersion': 1, 'core': core, 'root': f'[ap:{core}]',
        'card': '11111111-2222-4333-8444-555555555555', 'title': title, 'kind': 'quick',
        'purpose': {'text': f'Purpose of {core}', 'at': now, 'by': 'fixture', 'rev': 1},
        'progress': {'text': 'working', 'at': now, 'by': 'Conductor -001'},
        'reports': None,
        'result': {'text': 'status', 'at': now, 'by': 'fixture', 'state': state},
        'owed': {'items': []},
        'state_seen': None, 'resumed_at': None, 'workflowy_modified': now,
        'written_at': now, 'source': 'write',
    }
    mark_files.publish(cards.folder / f'{core}.json', (json.dumps(card, indent=1) + '\n').encode('utf-8'))
    return card


def _init_engine_store(db_path: Path):
    from engine.meta import index as meta_index
    from engine.store import Store
    store = Store.open(db_path)
    meta_index.ensure(store)
    return store


def _put_meta_program(store, core: str, *, paused: bool = False, version: int = 1, now: float = 1_800_000_000.0):
    from engine.meta import index as meta_index
    handle = f'[ap:{core}]'
    pause = ({'paused_at': '2026-12-06T23:00:00Z', 'by': 'Dan', 'via': 'cli', 'why': 'hold',
              'ref': handle, 'unpaused_at': None, 'unpaused_by': None, 'unpaused_via': None}
             if paused else None)
    records = {'pause': pause, 'card': {'state': 'running', 'at': now - 60}}
    row = {
        'handle': handle, 'core': core, 'root_id': f'root-{core}', 'name': f'Program {core}',
        'kind': 'quick', 'promoted': None, 'status': 'running', 'registry': None,
        'conductor': None, 'conductor_n': None, 'launched_by': None,
        'read_at': now, 'version': version, 'updated_at': now, 'records': records,
    }
    with store.write('meta') as tx:
        meta_index.put_program(tx, row)


@pytest.fixture
def cards_rig(tmp_path, monkeypatch):
    settings = replace(oc_history_settings.load(),
                       library_dir=str(tmp_path / 'library'),
                       lock_dir=str(tmp_path / 'locks'))
    monkeypatch.setattr(oc_history_settings, 'load', lambda *a, **kw: settings)
    cards = ProgramCards(settings.mark_path('cards'), settings.mark_lock('cards'))
    pins = SessionPins(settings.mark_path('stars'), settings.mark_lock('stars'), clock=lambda: 1234.5)
    evidence = UniverseEvidence(settings=settings, pins=pins)
    queue = SealQueue(tmp_path / 'library' / 'app-marks' / 'seal-queue.json',
                      tmp_path / 'locks' / 'seal-queue.json.lock')
    scan = SealScan(runner=lambda *a: (0, '', ''), delay=3600)
    db_path = tmp_path / 'engine.sqlite3'
    engine_store = _init_engine_store(db_path)
    _put_meta_program(engine_store, 'PROG01', paused=False)
    _put_meta_program(engine_store, 'PROG02', paused=False)
    _write_card(cards, 'PROG01', 'First title')
    _write_card(cards, 'PROG02', 'Second title')
    pins.set('program:PROG01')
    pins.set('program:PROG02')
    evidence.publish('claude', [{'program': 'PROG01', 'live': True, 'last_at': int(time.time() * 1000)}])

    owner = SimpleNamespace(seal_queue=queue, seal_scan=scan, pause_reader=program_cards.pauses, meta_db_path=db_path)
    room_programs = {}
    # Reset module caches so this isolated fixture starts clean.
    pane_program_cards._engine_pause_cache._close_conn()
    pane_program_cards._engine_pause_cache._data_mark = None
    pane_program_cards._engine_pause_cache._pause_witness = None
    with pane_program_cards._seal_cache_lock:
        pane_program_cards._seal_cache['mark'] = pane_program_cards._UNMARKED

    builder = pane_program_cards.SnapshotBuilder(
        cards, pins, evidence, interval=3600,
        programs=lambda: room_programs,
        pauses=lambda cores: pane_program_cards.pauses(owner, cards, pins, evidence),
        seals=lambda: pane_program_cards.seal_block(owner),
    ).start()
    builder.refresh(wait=True)
    yield SimpleNamespace(builder=builder, cards=cards, pins=pins, evidence=evidence,
                          queue=queue, scan=scan, owner=owner, engine_store=engine_store,
                          db_path=db_path, settings=settings, room_programs=room_programs)
    builder.close()
    engine_store.close()
    pane_program_cards._engine_pause_cache._close_conn()


def test_builder_unchanged_lap_skips_full_reads_and_keeps_cpu_near_zero(cards_rig):
    rig = cards_rig
    first_rev = rig.builder.read()['revision']

    with patch.object(rig.cards, 'all', side_effect=AssertionError('idle lap called cards.all()')), \
            patch.object(rig.pins, 'all', side_effect=AssertionError('idle lap called pins.all()')), \
            patch.object(rig.evidence, 'snapshot', side_effect=AssertionError('idle lap called evidence.snapshot()')), \
            patch.object(rig.evidence, 'ledger', side_effect=AssertionError('idle lap called evidence.ledger()')), \
            patch.object(oc_seal_ledger, 'latest', side_effect=AssertionError('idle lap called seal ledger latest()')), \
            patch.object(pane_program_cards, 'snapshot', side_effect=AssertionError('idle lap called snapshot()')):
        t_cpu0 = time.process_time()
        for _ in range(10):
            rig.builder.refresh(wait=True)
        cpu_ms = (time.process_time() - t_cpu0) * 1000

    assert rig.builder.read()['revision'] == first_rev
    assert rig.builder.read(rev=first_rev) == {'schemaVersion': 1, 'revision': first_rev, 'unchanged': True}
    assert cpu_ms < 50.0, f'10 idle laps should keep CPU near zero, got {cpu_ms:.2f} ms'


def test_builder_rebuilds_immediately_on_any_tracked_input_change(cards_rig):
    rig = cards_rig
    rev = rig.builder.read()['revision']

    # 1. Card change
    _write_card(rig.cards, 'PROG01', 'Updated title')
    rig.builder.refresh(wait=True)
    ans = rig.builder.read(core='PROG01')
    assert ans['revision'] != rev
    assert ans['program']['title'] == 'Updated title'
    rev = ans['revision']

    # 2. Star / pin change (cards.all should be skipped!)
    with patch.object(rig.cards, 'all', side_effect=AssertionError('pin-only change reread cards.all()')):
        rig.pins.mark('program:PROG01', 'keep')
        rig.builder.refresh(wait=True)
    ans = rig.builder.read(core='PROG01')
    assert ans['revision'] != rev
    assert ans['program']['mark'] == 'keep'
    rev = ans['revision']

    # 3. Room.programs change (cards.all and pins.all should both be skipped!)
    with patch.object(rig.cards, 'all', side_effect=AssertionError('programs-only change reread cards.all()')), \
            patch.object(rig.pins, 'all', side_effect=AssertionError('programs-only change reread pins.all()')):
        rig.room_programs['PROG01'] = {'turn_live': False, 'quiet_since': None, 'pause': None, 'lifecycle': None}
        rig.builder.refresh(wait=True)
    ans = rig.builder.read(core='PROG01')
    assert ans['revision'] != rev
    assert ans['program']['live'] is False
    rev = ans['revision']

    # 4. Room.programs' canonical pause (Conductor -041: the pause key belongs to F2-B; stubbed here)
    rig.room_programs['PROG02'] = {'turn_live': True, 'quiet_since': None,
                                   'pause': {'in_force': True, 'since': 1_799_000_000.0, 'by': 'Dan',
                                             'via': 'cli', 'why': 'hold', 'underlying': 'running'},
                                   'lifecycle': None}
    rig.builder.refresh(wait=True)
    ans = rig.builder.read(core='PROG02')
    assert ans['revision'] != rev
    assert 'PROG02' in ans['pauses']
    assert ans['program']['group'] == 'paused'
    rev = ans['revision']

    # 5. Unrelated write in engine.sqlite3 bumps PRAGMA data_version but skips meta.program() / snapshot()
    from engine.meta import Meta, index as meta_index
    with rig.engine_store.write('meta') as tx:
        meta_index.put_sessions(tx, [{'id': 'cc-unrelated', 'backend': 'claude', 'program': '[ap:PROG01]',
                                      'created': 1_800_000_000.0, 'busy': 0}])
    with patch.object(Meta, 'program', side_effect=AssertionError('unrelated engine write called Meta.program()')), \
            patch.object(rig.cards, 'all', side_effect=AssertionError('unrelated engine write reread cards.all()')):
        rig.builder.refresh(wait=True)
    assert rig.builder.read()['revision'] == rev

    # 6. Seal ledger change (the browser's seals block) and Room.programs' canonical lifecycle together
    oc_seal_ledger.append('PROG02', int(time.time() * 1000), '[ap:SEAL01]', 'oc_seal', outcome='completed')
    rig.room_programs['PROG02'] = {'turn_live': True, 'quiet_since': None, 'pause': None,
                                   'lifecycle': {'sealed': 'completed'}}
    rig.builder.refresh(wait=True)
    ans = rig.builder.read(core='PROG02')
    assert ans['revision'] != rev
    assert ans['program']['sealed'] is True
    assert 'PROG02' in ans['seals']['sealed']


def test_builder_rebuilds_when_quiet_grace_deadline_crosses(cards_rig):
    rig = cards_rig
    now = time.time()
    # Quiet since just 0.05s before crossing QUIET_GRACE -> still running on lap 1, crosses on lap 2.
    almost_past = now - program_cards.QUIET_GRACE + 0.08
    rig.room_programs['PROG01'] = {'turn_live': False, 'quiet_since': almost_past,
                                   'pause': None, 'lifecycle': None}
    rig.builder.refresh(wait=True)
    before = rig.builder.read(core='PROG01')
    assert before['program']['group'] == 'running'
    time.sleep(0.12)
    with patch.object(rig.cards, 'all', side_effect=AssertionError('quiet crossing should reuse cached cards')), \
            patch.object(rig.pins, 'all', side_effect=AssertionError('quiet crossing should reuse cached pins')):
        rig.builder.refresh(wait=True)
    after = rig.builder.read(core='PROG01')
    assert after['revision'] != before['revision']
    assert after['program']['group'] == 'needs_you'


# ------------------------------------------------------------------------------------------------ pane-tokens

def _build_realistic_ledger(path: Path, *, num_calls: int = 12_000, num_programs: int = 30):
    t0 = 1_800_000_000.0
    db = connect(path)
    for i in range(num_programs):
        handle = f'[ap:PRG{i:03d}]'
        db.execute('INSERT INTO programs(id, name, kind) VALUES (?,?,?)', (handle, f'Program {i}', 'program'))
        for role, suffix in (('Conductor', 'c'), ('implementer', 'i'), ('helper', 'h')):
            sid = f'cc-{i:03d}-{suffix}'
            db.execute(
                'INSERT INTO sessions(id, backend, program_root, seat_role, title, model) VALUES (?,?,?,?,?,?)',
                (sid, 'claude', handle, role, f'{handle}-001 · {role}', 'claude-opus-5-5'),
            )
    # Spread calls across 14 days so 24h windows and 14 distinct finished windows all have realistic traffic.
    span = 14 * 86400.0
    providers = ('anthropic', 'openai', 'opencode-go')
    models = ('claude-opus-5-5', 'gpt-6.2-sol', 'deepseek-v4.1-flash')
    rows = []
    for n in range(num_calls):
        p_idx = n % num_programs
        suffix = ('c', 'i', 'h')[n % 3]
        sid = f'cc-{p_idx:03d}-{suffix}'
        at = t0 + (n / num_calls) * span
        prov = providers[n % 3]
        model = models[n % 3]
        rows.append((f'call-{n}', sid, at, prov, model, 'high', 'personal',
                     100, 10_000, 500, 200, 50, 10_600, 1, 1, 0.05, None, at - 5, at + 1))
    db.executemany(
        'INSERT INTO calls(id, session_id, timestamp, provider, model, thinking_level, billing_account, '
        'input_uncached, cache_read, cache_write, output, reasoning, context_tokens, tool_count, usage_known, '
        'api_proxy_usd, glm_credits, model_start, model_end) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        rows,
    )
    update_session_bounds(db)
    asof = t0 + span + 60.0
    db.execute('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (1, ?, ?, ?, ?)',
               (asof - 30, asof, t0, asof))
    db.commit()
    db.close()
    return path, t0, asof


def test_pane_tokens_data_version_hit_and_invalidation(tmp_path, monkeypatch):
    monkeypatch.setattr(oc_view_usage, 'point_rates', lambda conn, end, fams: {})
    path, _t0, asof = _build_realistic_ledger(tmp_path / 'usage.sqlite', num_calls=2000, num_programs=10)
    tokens = pane_tokens.PaneTokens(path=path)
    probe = {'schemaVersion': 1, 'last': 3600, 'bucket': 'auto', 'mode': 'window',
             'programs': 'all', 'groupBy': ['family'], 'measure': 'tokens', 'top': 1}
    code, first = tokens.answer(probe)
    assert code == 200 and first['cacheHit'] is False and tokens.reads == 1

    # Unchanged DB: PRAGMA data_version fast path skips _frontier and _retention_key completely.
    with patch.object(pane_tokens, '_frontier', side_effect=AssertionError('hit ran _frontier')), \
            patch.object(pane_tokens, '_retention_key', side_effect=AssertionError('hit ran _retention_key')):
        t0 = time.perf_counter()
        code, hit = tokens.answer(probe)
        hit_ms = (time.perf_counter() - t0) * 1000
    assert code == 200 and hit['cacheHit'] is True and hit['asOf'] == asof and tokens.reads == 1
    assert hit_ms < 50.0, f'cache hit should be sub-millisecond, got {hit_ms:.2f} ms'
    assert tokens._conn is not None and not tokens._conn.in_transaction

    # New build in DB invalidates PRAGMA data_version immediately.
    new_asof = asof + 900.0
    with closing(sqlite3.connect(path)) as db:
        db.execute("INSERT INTO calls(id, session_id, timestamp, provider, model, input_uncached, output, usage_known) "
                   "VALUES ('fresh', 'cc-000-c', ?, 'anthropic', 'claude-opus-5-5', 500, 100, 1)", (new_asof - 10,))
        db.execute('INSERT INTO builds(id, started_at, completed_at, since, until) VALUES (2, ?, ?, ?, ?)',
                   (new_asof - 5, new_asof, asof, new_asof))
        db.commit()
    code, second = tokens.answer(probe)
    assert code == 200 and second['cacheHit'] is False and second['asOf'] == new_asof and tokens.reads == 2


def test_pane_tokens_frontier_point_rates_and_fast_names_avoid_redundant_scans(tmp_path, monkeypatch):
    path, t0, asof = _build_realistic_ledger(tmp_path / 'usage.sqlite', num_calls=4000, num_programs=15)

    # 1. _frontier matches full usage_totals max(last_call) identically.
    with closing(pane_tokens.open_ledger(path)) as conn:
        fast_frontier = pane_tokens._frontier(conn)
        full_max = conn.execute('SELECT max(last_call) FROM usage_totals').fetchone()[0]
        assert fast_frontier[3] == full_max

    # 2. point_rates is cached per window end `t` across distinct family subsets.
    rate_calls = []
    def spy_rates(conn, end, families):
        rate_calls.append((end, frozenset(families)))
        return {f: {'basis': 'api_proxy_usd', 'points_per_unit': 1.0} for f in families}
    spy_rates.__module__ = 'oc_view_usage'
    spy_rates.__qualname__ = 'point_rates'
    monkeypatch.setattr(oc_view_usage, 'point_rates', spy_rates)

    # 3. _fast_program_names never calls oc_view_find.program_index (which calls meta.overview()).
    monkeypatch.setattr(oc_view_find, 'cached_roots', lambda: {'PRG000': {'title': 'Root Title 0'}})
    monkeypatch.setattr(oc_view_find, 'read_history', lambda: ({}, None))
    tokens = pane_tokens.PaneTokens(path=path)
    with patch.object(oc_view_find, 'program_index', side_effect=AssertionError('program_index/meta.overview called!')):
        code1, a1 = tokens.answer({'schemaVersion': 1, 'last': 3600, 'groupBy': ['family']})
        code2, a2 = tokens.answer({'schemaVersion': 1, 'last': 86400, 'groupBy': ['program']})
    assert code1 == 200 and code2 == 200
    assert len(rate_calls) == 1, f'expected 1 point_rates call at asOf, got {len(rate_calls)}'
    by_key = {row['key']: row['label'] for row in a2['rows']}
    assert by_key['[ap:PRG000]'] == 'Root Title 0'
    assert by_key['[ap:PRG001]'] == 'Program 1'


def test_pane_tokens_gauges_burst_and_targeted_life_benchmark(tmp_path, monkeypatch):
    """Realistic 12k-call fixture: 14 sequential finished gauges + probe hit stay well under burst budget."""
    monkeypatch.setattr(oc_view_usage, 'point_rates', lambda conn, end, fams: {})
    monkeypatch.setattr(oc_view_find, 'cached_roots', lambda: {})
    monkeypatch.setattr(oc_view_find, 'read_history', lambda: ({}, None))
    path, t0, asof = _build_realistic_ledger(tmp_path / 'usage.sqlite', num_calls=12_000, num_programs=30)

    # Verify targeted Directory.life matches full Directory.life identically.
    with closing(pane_tokens.open_ledger(path)) as conn:
        lib = pane_tokens._Lib()
        d_full = pane_tokens.Directory(conn, lib, asof)
        d_part = pane_tokens.Directory(conn, lib, asof)
        full_life = d_full.life(conn)
        subset = {'[ap:PRG000]', '[ap:PRG001]', '[ap:PRG002]'}
        part_life = d_part.life(conn, subset)
        for key in subset:
            assert part_life[key] == full_life[key]

    tokens = pane_tokens.PaneTokens(path=path)
    # Cold running gauges + 14 distinct historical finished-gauge windows (the live burst pattern).
    started = time.perf_counter()
    code, run_g = tokens.answer({'schemaVersion': 1, 'last': 86400, 'bucket': 3600, 'gauges': True})
    assert code == 200 and run_g['gauges']['total']['trips'] > 0
    for i in range(14):
        end = asof - (i + 1) * 21600
        code, fin_g = tokens.answer({'schemaVersion': 1, 'from': end - 86400, 'to': end, 'bucket': 3600, 'gauges': True})
        assert code == 200 and fin_g['gauges']['total']['trips'] > 0
    burst_ms = (time.perf_counter() - started) * 1000
    assert burst_ms < 2500.0, f'15 gauges on 12k calls should complete quickly, got {burst_ms:.1f} ms'
    print(f'15-gauge burst on 12k calls: {burst_ms:.1f} ms (avg {burst_ms / 15:.1f} ms/call)')

# ------------------------------------------------------------------------------------------------ projected turn truth

def test_program_liveness_is_room_programs_turn_never_an_evidence_row():
    assert pane_program_cards.evidence_cores((( {'program': 'P1'}, {'program': 'P1'}), ())) == {'P1'}
    # The old evidence-only liveness index is gone: a row's live bool cannot become a program verdict.
    assert not hasattr(pane_program_cards, '_index_evidence')


def test_builder_never_counts_process_kept_as_working(cards_rig):
    rig = cards_rig
    rig.room_programs['PROG01'] = {'turn_live': False, 'quiet_since': None, 'pause': None, 'lifecycle': None,
                                   'process_kept': True}
    rig.builder.refresh(wait=True)
    assert rig.builder.read(core='PROG01')['program']['live'] is False
