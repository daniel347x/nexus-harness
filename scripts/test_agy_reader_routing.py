"""Part 1 R4 ([ap:NQ6Z23] §6 R4): the Reader answers stored Neon reads, replies are bounded, and ``resolve``.

This first piece: ``card`` and ``resolve`` (§5.3), answered by ``agy_reads.answer`` on any read connection, the core's
or a Reader worker's. ``resolve`` reads the ``agy_versions`` primary-key range of its prefix, at most two rows, in at
most 5 ms at 10,000 executions. The routing, the bounds and the held ``changes`` follow in this file with R4's routing.
"""
import json
import os
import statistics
import time
import uuid

import pytest

from claude_headless import agy_reads
from claude_headless.errors import error_code
from claude_headless.store import Store
from test_agy_read_purity import execution


@pytest.fixture
def store(tmp_path):
    opened = Store(tmp_path / 'routing store')
    try:
        yield opened
    finally:
        opened.db.close()


def _put(store, **values):
    record = execution(**values)
    record.setdefault('run_dir', str(store.root / 'native' / record['host_uuid']))
    store.agy_put('execution', record['host_uuid'], record)
    return record


def _code(call):
    with pytest.raises(ValueError) as raised:
        call()
    return error_code(raised.value)


# --------------------------------------------------------------------------------------------------- resolve

def test_resolve_exact_ambiguous_and_not_found(store):
    one = _put(store, host_uuid='0a1b2c3d-1111-4111-8111-111111111111',
               execution_id='agy-0a1b2c3d-1111-4111-8111-111111111111')
    _put(store, host_uuid='0a1b2c3e-2222-4222-8222-222222222222',
         execution_id='agy-0a1b2c3e-2222-4222-8222-222222222222')
    _put(store, host_uuid='0a1b2c3e-3333-4333-8333-333333333333',
         execution_id='agy-0a1b2c3e-3333-4333-8333-333333333333')
    answer = lambda prefix: agy_reads.answer(store.db, 'resolve', prefix=prefix)
    assert answer('0a1b2c3d') == {'execution_id': one['execution_id']}
    assert answer('0a1b2c3d-1111') == answer('0a1b2c3d1111') == {'execution_id': one['execution_id']}
    assert answer(one['host_uuid']) == {'execution_id': one['execution_id']}  # the whole UUID, dashed
    assert answer('0a1b2c3e2222') == {'execution_id': 'agy-0a1b2c3e-2222-4222-8222-222222222222'}
    assert _code(lambda: answer('0a1b2c3e')) == agy_reads.PREFIX_AMBIGUOUS
    assert _code(lambda: answer('0a1b2c3f')) == agy_reads.PREFIX_NOT_FOUND
    assert _code(lambda: answer('ffffffff')) == agy_reads.PREFIX_NOT_FOUND
    for bad in ('0a1b2c3', '0A1B2C3D', 'agy-0a1b2c3d', 'zzzzzzzz', 12345678, None, '0' * 33):
        with pytest.raises(ValueError) as raised:
            answer(bad)
        assert error_code(raised.value) is None  # malformed, not a resolution


def test_resolve_range_edges(store):
    """The range's upper bound carries (``…0f`` → ``…10``) and an all-``f`` prefix has none."""
    for sid in ('abcdef0f-0000-4000-8000-000000000000', 'abcdef10-0000-4000-8000-000000000000',
                'ffffffff-ffff-4fff-8fff-ffffffffffff'):
        store.db.execute('INSERT INTO agy_versions(host_uuid, version, updated_at) VALUES (?,?,?)', (sid, 1, 1.0))
    store.db.commit()
    assert agy_reads.resolve(store.db, 'abcdef0f') == {'execution_id': 'agy-abcdef0f-0000-4000-8000-000000000000'}
    assert agy_reads.resolve(store.db, 'abcdef0f0') == {'execution_id': 'agy-abcdef0f-0000-4000-8000-000000000000'}
    assert agy_reads.resolve(store.db, 'abcdef10') == {'execution_id': 'agy-abcdef10-0000-4000-8000-000000000000'}
    assert agy_reads.resolve(store.db, 'ffffffff') == {'execution_id': 'agy-ffffffff-ffff-4fff-8fff-ffffffffffff'}
    assert agy_reads.resolve(store.db, 'ffffffffffff') == {
        'execution_id': 'agy-ffffffff-ffff-4fff-8fff-ffffffffffff'}


def test_resolve_at_ten_thousand_executions_reads_a_range(store):
    """An 8-hex prefix at 10,000 synthetic executions in at most 5 ms, by the primary-key range (no scan)."""
    sids = sorted(str(uuid.uuid4()) for _ in range(10_000))
    store.db.executemany('INSERT INTO agy_versions(host_uuid, version, updated_at) VALUES (?,?,?)',
                         ((sid, n + 1, 1.0 + n) for n, sid in enumerate(sids)))
    store.db.commit()
    plan = ' '.join(str(row[-1]) for row in store.db.execute(
        'EXPLAIN QUERY PLAN SELECT host_uuid FROM agy_versions WHERE host_uuid>=? AND host_uuid<? '
        'ORDER BY host_uuid LIMIT 2', ('abcdef01', 'abcdef02')))
    assert plan.startswith('SEARCH') and 'SCAN' not in plan, plan
    unique = [sid for n, sid in enumerate(sids) if (n == 0 or sids[n - 1][:8] != sid[:8])
              and (n + 1 == len(sids) or sids[n + 1][:8] != sid[:8])][:200]
    timings = []
    for sid in unique:
        started = time.perf_counter()
        answer = agy_reads.answer(store.db, 'resolve', prefix=sid[:8])
        timings.append((time.perf_counter() - started) * 1000)
        assert answer == {'execution_id': 'agy-' + sid}
    timings.sort()
    median, p99 = statistics.median(timings), timings[int(0.99 * (len(timings) - 1))]
    print(f'resolve at 10,000 executions: median {median:.3f} ms, p99 {p99:.3f} ms, max {timings[-1]:.3f} ms')
    assert median <= 5.0 and p99 <= 5.0, timings[-10:]


# ------------------------------------------------------------------------------------------------------ card

def test_card_answers_the_stored_body_with_its_versions(store):
    record = _put(store)
    sid, eid = record['host_uuid'], record['execution_id']
    version, updated_at = agy_reads.version_of(store.db, sid)
    pending = agy_reads.answer(store.db, 'card', execution_id=eid)
    assert pending == {'card': None, 'card_pending': True, 'version': version, 'card_version': None,
                       'updated_at': updated_at, 'store': store.identity}
    body = {'execution_id': eid, 'phase': 'idle', 'card1': {'fixture': True}}
    store.db.execute('INSERT INTO agy_cards(host_uuid, version, body) VALUES (?,?,?)',
                     (sid, version, agy_reads.json.dumps(body)))
    store.db.commit()
    current = agy_reads.answer(store.db, 'card', execution_id=eid)
    assert current == {'card': body, 'version': version, 'card_version': version, 'updated_at': updated_at,
                       'store': store.identity}
    store.db.execute('UPDATE agy_versions SET version=version+5 WHERE host_uuid=?', (sid,))
    store.db.commit()
    stale = agy_reads.answer(store.db, 'card', execution_id=eid)
    assert stale['card'] == body and stale['card_version'] == version and stale['version'] == version + 5
    assert 'card_pending' not in stale  # stale: the caller compares the two versions (session_card.from_neon_body)
    assert agy_reads.answer(store.db, 'card', execution_id='agy-' + str(uuid.uuid4())) is None
    with pytest.raises(ValueError):
        agy_reads.answer(store.db, 'card', execution_id='agy-not-a-uuid')


# ------------------------------------------------------------------------- §5.9: the Claude card row's currency

FIVE = {'version', 'record_rowid', 'session_rowid', 'resident', 'settled_at'}


def test_claude_card_rows_carry_their_currency_flat(tmp_path, monkeypatch):
    """§5.9 (rev 13): every Claude card row the Catalog answers as a card (``changes``, ``live`` and ``inventory``
    pages, and ``session``'s stored card) is the stored body with five keys added flat; ``session_rowid`` comes from
    the paging query's join, never a record read per row; an old client reads the row as the body it always was."""
    import test_claude_catalog_v1 as base
    from claude_headless.catalog import v1
    host, _, _ = base.build(tmp_path, 7, n=60)
    try:
        db = host.store.db

        def rowid(sid):
            return db.execute('SELECT rowid FROM sessions WHERE sid=?', (sid,)).fetchone()[0]

        def body(sid):
            return json.loads(db.execute('SELECT card FROM cards WHERE sid=?', (sid,)).fetchone()[0])

        reads, real = [], v1.stored_record
        monkeypatch.setattr(v1, 'stored_record', lambda conn, sid, **kw: reads.append(sid) or real(conn, sid, **kw))
        pages = {'changes': base.ask(host, 'changes', {'since': 0, 'fields': 'card', 'limit': 500})['rows'],
                 'live': base.ask(host, 'live', {'fields': 'card'})['rows'],
                 'inventory': base.ask(host, 'inventory', {'by': 'role', 'value': 'worker'})['rows']}
        assert reads == []  # the card pages read no record per row
        for name, rows in pages.items():
            assert rows, name
            for row in rows:
                sid = row['id'][3:]
                assert FIVE <= set(row) and 'card' not in row, name
                assert row['session_rowid'] == rowid(sid) == row['record_rowid']  # current: the card is its record's
                assert {key: value for key, value in row.items() if key not in FIVE} == body(sid)  # the old reading
                assert not FIVE & set(body(sid))  # added at answer time: the stored body does not change
        sid = pages['changes'][0]['id'][3:]
        session = base.ask(host, 'session', {'id': 'cc-' + sid})['row']
        assert FIVE <= set(session) and session['session_rowid'] == rowid(sid) == session['record_rowid']
        # The record rewritten after its card (a new rowid the card has not seen): behind its record.
        db.execute('UPDATE sessions SET rowid=(SELECT MAX(rowid) + 1 FROM sessions) WHERE sid=?', (sid,))
        db.commit()
        moved = rowid(sid)
        for row in (base.ask(host, 'session', {'id': 'cc-' + sid})['row'],
                    next(r for r in base.ask(host, 'changes', {'since': 0, 'limit': 500})['rows']
                         if r['id'] == 'cc-' + sid)):
            assert row['session_rowid'] == moved != row['record_rowid']
    finally:
        host.store.db.close()
        os.close(host.host_lock)
