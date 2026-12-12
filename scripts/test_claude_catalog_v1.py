"""Line A (contract rev 1 [ap:HHYXMF] §2, §8): v1 ``list``, ``state`` and ``program_activity`` from the cards equal
the old answers row for row, byte for byte, on random stores and random parameters.

Each store holds random records written straight into SQLite before the host opens it (tombstones, records with no
timestamp at all, undecodable rows, every ownership shape), so the host's first build makes the cards; then live
sessions (their live fields: settled age, collection check, attention) and later record writes go through the host.
The old answer is the host's own old path (``list_view`` over the record cache, ``Host.state``, ``program_activity``),
taken on the same store at the same frozen instant. No test reads ``cards``.
"""
import asyncio
import json
import os
import random
import sqlite3
import types
import uuid

import pytest

from claude_headless import catalog
from claude_headless.host import Host
from claude_headless.store import Store

NOW = 1_800_000_000.0
MONO = 5_000.0
PROGRAMS = ('AAAAAA', 'BBBBBB', 'CCCCCC')


class Clock:
    def __init__(self, value):
        self.value = value

    def __call__(self):
        return self.value


async def auth():
    return {'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty', 'subscriptionType': 'max'}


def builder(run_dir, **kwargs):
    raise AssertionError('no session is launched in these tests')


def record(rng, n):
    sid = str(uuid.UUID(int=rng.getrandbits(128), version=4))
    age = rng.choice([None, 600, 3 * 3600, 5 * 86400 + 1800, 20 * 86400 + 1800, 400 * 86400])
    live = rng.random() < 0.2
    value = {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': rng.choice([1, 2, 7]),
             'role': rng.choice(['worker', 'worker', 'conductor', 'helper', 'Manager', None, 7]),
             'state': 'ready' if live else rng.choice(['exited', 'exited', 'launch_failed', 'ownership_unknown',
                                                      'launching', 'collected', None]),
             'owner': 'host' if live else rng.choice(['gone', 'gone', 'unknown', 'draining', None]),
             'exit_code': None if live else rng.choice([0, 0, 1, None]),
             'labels': {'title': f'session {n % 17}', 'launched_by': rng.choice(['cc-a', 'cc-b', None]),
                        **({'program_core': rng.choice(PROGRAMS)} if rng.random() < 0.2 else {})},
             'program': rng.choice([f'[ap:{rng.choice(PROGRAMS)}]', ' [ap:AAAAAA] ', 'AAAAAA', None, 7]),
             'socket': rng.choice(['[ap:SOCK01]', 'x [ap:SOCK02] y', '[ap:SOCK03]', 'plain', None, 5]),
             'parent': rng.choice(['cc-parent', None]), 'cwd': '/w', 'launch': {'argv': ['claude'] * 3},
             'tools': ['Bash'], 'actual_model': 'claude-opus-5-5', 'context_windows': {'claude-opus-5-5': 1000000}}
    if age is not None:
        value['last_activity_at'] = NOW - age
        if rng.random() < 0.5:
            value['first_launched_at'] = NOW - age - 60
    if rng.random() < 0.1:
        value['pending_message_uuids'] = ['m']
    if rng.random() < 0.05:
        value['pending_recovery'] = 'r1'
    if rng.random() < 0.05:
        value['infrastructure_error'] = 'OSError'
    if not live and rng.random() < 0.5:
        at = rng.choice([NOW - 3600, NOW - 30 * 86400])
        value['archived'] = rng.choice([{'at': int(at * 1000), 'key': 'claude:cc-' + sid, 'by': 'forget'},
                                        {'key': 'claude:cc-' + sid, 'by': 'forget'}])
    return value


def build(tmp_path, seed, n=80, enrich=None):
    """A store of random records (two undecodable) and the host opened on it, its first build run; ``enrich(records,
    rng)`` adds what another test needs before they are written."""
    rng = random.Random(seed)
    root = tmp_path / 'state'
    Store(root).db.close()
    db = sqlite3.connect(root / 'host.sqlite3')
    records = [record(rng, i) for i in range(n)]
    if enrich is not None:
        enrich(records, rng)
    for value in records:
        db.execute('INSERT INTO sessions(sid,record) VALUES (?,?)', (value['native_uuid'], json.dumps(value)))
    db.execute('INSERT INTO sessions(sid,record) VALUES (?,?)', (str(uuid.UUID(int=rng.getrandbits(128))), b'\xff\xfe'))
    db.execute('INSERT INTO sessions(sid,record) VALUES (?,?)', (str(uuid.UUID(int=rng.getrandbits(128))), '[1, 2]'))
    db.commit()
    db.close()
    host = Host(root, tmp_path / 'h.sock', launch_builder=builder, auth_check=auth, clock=Clock(NOW),
                monotonic=Clock(MONO))
    assert not host.catalog.serving()  # a pre-filled store: no answer from cards before the first build
    assert host.catalog.run_pending() and host.catalog.serving()
    return host, rng, records


def residents(host, rng, records, count=8):
    """Live sessions held by the core, with their live fields, each written through the host once."""
    held = rng.sample([r for r in records if not r.get('archived')], count)
    for value in held:
        session = types.SimpleNamespace(sid=value['native_uuid'], record=host.store.get('sessions', value['native_uuid']),
                                        generation=value['generation'], collection_in_progress=rng.random() < 0.3,
                                        settled_since=rng.choice([None, MONO - 30, MONO - 0.5, MONO]))
        host.sessions[session.sid] = session
        host.store.put('sessions', session.sid, session.record)
    for value in rng.sample(records, 5):
        host.supervisor.session_failure(value['native_uuid'], rng.choice(['silence', 'collection']), OSError())
    return held


def ask(host, method, params, *, old=False):
    if old:
        ready, host.catalog.ready = host.catalog.ready, False
    try:
        return asyncio.run(host.dispatch({'method': method, 'params': params}))
    finally:
        if old:
            host.catalog.ready = ready


def walk(host, params, *, old):
    """Every page of one paged selection, as the client walks it."""
    pages, cursor = [], None
    while True:
        page = ask(host, 'list', {**params, 'paged': True, 'cursor': cursor}, old=old)
        pages.append(page)
        if not page['has_more']:
            return pages
        cursor = page['cursor']


def random_params(rng, records):
    ids = [r['execution_id'] for r in rng.sample(records, 3)] + ['cc-nope', 7]
    choices = {'all': [True, False, 'yes'], 'window_days': [1, 7, 30, -1, 'x', 1e9],
               'execution_ids': [ids, [], 'cc-1'], 'programs': [['AAAAAA'], ['[ap:BBBBBB]', 'nope', 3], [], 'AAAAAA'],
               'live': [True, 'yes'], 'role': ['Manager', 'worker', '', 7], 'socket': ['[ap:SOCK01]', 'SOCK02', 'plain', ''],
               'summary': [True, 'yes'], 'limit': [1, 3, 100, 0, 'x'], 'since': [5], 'mode': ['fast']}
    return {key: rng.choice(values) for key, values in choices.items() if rng.random() < 0.3}


@pytest.mark.parametrize('seed', range(6))
def test_list_state_and_program_activity_equal_the_old_answers(tmp_path, seed):
    host, rng, records = build(tmp_path, seed)
    try:
        held = residents(host, rng, records)
        settled = [s for s in held if host.sessions[s['native_uuid']].settled_since is not None]
        assert settled  # some live rows carry a settled age, which must come back exactly
        matrix = [{}, {'all': True}, {'summary': True}, {'live': True}, {'role': 'Manager'},
                  {'role': 'worker', 'all': True}, {'programs': ['AAAAAA', 'BBBBBB']}, {'socket': '[ap:SOCK02]'},
                  {'execution_ids': [r['execution_id'] for r in records[:5]]}, {'window_days': 1}]
        matrix += [random_params(rng, records) for _ in range(40)]
        for params in matrix:
            assert json.dumps(ask(host, 'list', params)) == json.dumps(ask(host, 'list', params, old=True)), params
            new, old = walk(host, params, old=False), walk(host, params, old=True)
            assert json.dumps(new) == json.dumps(old), params  # every page, its cursor and has_more included
        for value in rng.sample(records, 20) + held:
            params = {'execution_id': value['execution_id']}
            assert json.dumps(ask(host, 'state', params)) == json.dumps(ask(host, 'state', params, old=True))
        for bad, error in (({'execution_id': 'cc-' + str(uuid.uuid4())}, 'unknown exact execution ID'),
                           ({'execution_id': 'cc-NOT-A-UUID'}, 'badly formed'), ({}, None),
                           ({'execution_id': held[0]['execution_id'], 'x': 1}, None)):
            for old in (False, True):
                with pytest.raises((ValueError, TypeError)) as raised:
                    ask(host, 'state', bad, old=old)
                assert error is None or error in str(raised.value)
        for since in (None, 0, int((NOW - 4 * 3600) * 1000), int((NOW - 30 * 86400) * 1000), 'soon', 10 ** 15):
            params = {} if since is None else {'since': since}
            assert ask(host, 'program_activity', params) == ask(host, 'program_activity', params, old=True)
    finally:
        host.store.db.close()
        os.close(host.host_lock)


def test_writes_releases_attention_and_settlement_keep_cards_current(tmp_path):
    host, rng, records = build(tmp_path, 99, n=40)
    try:
        held = residents(host, rng, records, count=4)
        session = host.sessions[held[0]['native_uuid']]
        session.settled_since, session.work_revision, session.host = MONO - 12, 0, host
        host.store.put('sessions', session.sid, session.record)  # settled: its age rides on the card
        from claude_headless.host import NativeSession
        NativeSession.reset_settlement(session)  # cleared with no record write: its one touch
        host.supervisor.session_passed(records[0]['native_uuid'], 'silence')
        host.supervisor.session_failure(held[1]['native_uuid'], 'silence', OSError())
        host.supervisor.session_failure(held[1]['native_uuid'], 'silence', OSError())  # a repeat: count, last_at
        del host.sessions[held[2]['native_uuid']]
        host.catalog.touch(held[2]['native_uuid'])
        changed = dict(records[3], state='exited', owner='gone', last_input_at=NOW - 5)
        with host.store.batch():
            host.store.put('sessions', changed['native_uuid'], changed)
        for params in ({}, {'all': True}, {'live': True, 'summary': True}):
            assert json.dumps(ask(host, 'list', params)) == json.dumps(ask(host, 'list', params, old=True))
        for value in held:
            params = {'execution_id': value['execution_id']}
            assert json.dumps(ask(host, 'state', params)) == json.dumps(ask(host, 'state', params, old=True))
    finally:
        host.store.db.close()
        os.close(host.host_lock)


def test_a_restarted_host_never_answers_its_predecessors_live_fields(tmp_path):
    """Residency, settled clocks, collection checks and attention are one core's memory: the next core's attach clears
    the cards that carried them (listed, never scanned), and what it adopts it restages."""
    host, rng, records = build(tmp_path, 31, n=40)
    held = residents(host, rng, records)
    assert any(json.dumps(ask(host, 'state', {'execution_id': value['execution_id']})).count('settled_age_seconds')
               for value in held)
    host.store.db.close()
    os.close(host.host_lock)
    again = Host(tmp_path / 'state', tmp_path / 'h2.sock', launch_builder=builder, auth_check=auth, clock=Clock(NOW),
                 monotonic=Clock(MONO + 50))
    try:
        assert again.catalog.run_pending() and again.catalog.serving()
        for params in ({'all': True}, {'live': True, 'summary': True}):
            assert json.dumps(ask(again, 'list', params)) == json.dumps(ask(again, 'list', params, old=True))
        for value in held:
            params = {'execution_id': value['execution_id']}
            assert json.dumps(ask(again, 'state', params)) == json.dumps(ask(again, 'state', params, old=True))
    finally:
        again.store.db.close()
        os.close(again.host_lock)


def test_a_rolled_back_batch_leaves_the_cards_as_they_were(tmp_path):
    host, rng, records = build(tmp_path, 7, n=20)
    try:
        before = ask(host, 'list', {'all': True})
        with pytest.raises(RuntimeError):
            with host.store.batch():
                host.store.put('sessions', records[0]['native_uuid'], dict(records[0], state='ready', owner='host'))
                raise RuntimeError('rolled back')
        assert ask(host, 'list', {'all': True}) == before == ask(host, 'list', {'all': True}, old=True)
        host.store.put('sessions', records[0]['native_uuid'], dict(records[0], state='ready', owner='host'))
        from test_claude_catalog_old_host import differences
        current, comparison = ask(host, 'list', {'all': True}), ask(host, 'list', {'all': True}, old=True)
        assert json.dumps(current) == json.dumps(comparison), differences(current, comparison)
    finally:
        host.store.db.close()
        os.close(host.host_lock)


def test_derived_work_never_fails_a_record_write_and_is_repaired(tmp_path, monkeypatch):
    host, rng, records = build(tmp_path, 3, n=20)
    try:
        from claude_headless.catalog import cards
        real = cards.derive
        monkeypatch.setattr(cards, 'derive', lambda *args: (_ for _ in ()).throw(RuntimeError('derivation bug')))
        changed = dict(records[1], state='exited', owner='gone', last_input_at=NOW - 1)
        host.store.put('sessions', changed['native_uuid'], changed)  # the record write still commits
        assert host.store.get('sessions', changed['native_uuid']) == changed
        assert not host.catalog.serving()  # a stale card: the old path answers until it is repaired
        assert host.catalog.health()['catalog_state']['stale'] == 1
        monkeypatch.setattr(cards, 'derive', real)
        assert host.catalog.run_pending() and host.catalog.serving()
        assert json.dumps(ask(host, 'list', {'all': True})) == json.dumps(ask(host, 'list', {'all': True}, old=True))
    finally:
        host.store.db.close()
        os.close(host.host_lock)


def test_a_record_write_gains_no_commit(tmp_path):
    host, rng, records = build(tmp_path, 5, n=10)
    try:
        statements = []
        host.store.db.set_trace_callback(statements.append)
        host.store.put('sessions', records[0]['native_uuid'], dict(records[0], last_input_at=NOW - 2))
        with host.store.batch():
            for value in records[1:4]:
                host.store.put('sessions', value['native_uuid'], dict(value, state='exited', owner='gone'))
        host.store.db.set_trace_callback(None)
        assert sum(text.strip().upper() == 'COMMIT' for text in statements) == 2  # one per write, as before
    finally:
        host.store.db.close()
        os.close(host.host_lock)


def test_coalescing_defers_activity_only_stages_without_a_timer(tmp_path):
    """H2.1-wire: activity now changes card1's boundary fact, not just recency; no coalescing timer was added."""
    host, rng, records = build(tmp_path, 11, n=10)
    try:
        # A live record: coalescing is for live records only ([ap:BQKQDF] 97(1); a finished one is always written).
        value, mono = dict(records[0], state='ready', owner='host', exit_code=None, archived=None), host.monotonic
        host.store.put('sessions', value['native_uuid'], value)
        version = catalog.session(host.store.db, id=value['execution_id'])['version']
        for step in (0.4, 0.4, 0.3):  # P2 §3.5 maps last_activity_at into card1.turn.boundary_at.
            mono.value += step
            value = dict(value, last_activity_at=value.get('last_activity_at', NOW) + 1)
            host.store.put('sessions', value['native_uuid'], value)
            card = catalog.session(host.store.db, id=value['execution_id'])
            assert card['version'] == version + 1, step
            assert card['row']['card1']['turn']['boundary_at']['at'] == value['last_activity_at']
            version = card['version']
        version = card['version']
        mono.value += 0.1
        host.store.put('sessions', value['native_uuid'], dict(value, last_activity_at=NOW + 50, close_reason='manual'))
        assert catalog.session(host.store.db, id=value['execution_id'])['version'] > version  # another change: at once
    finally:
        host.store.db.close()
        os.close(host.host_lock)
