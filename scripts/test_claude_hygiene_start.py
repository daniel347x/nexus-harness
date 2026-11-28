"""Line E · the start by index on the cost meter (contract rev 1 [ap:HHYXMF] §11 B7's "independent of history").

On line F's fixture stores (``test_claude_cost_passes.build``: N finished records, the journal tables in the live
proportion) with ``observations`` grown too (11,421 rows per 5,480 records, the live store's census of 2026-11-28),
after one start has built every card: a second start walks by index and reads no record, and its walk, the start's
facts and the in-flight retirements ([ap:BQKQDF] 95) cost the same steps and events at both sizes. The whole
``Host(...)`` start still grows until the store slices (the record cache's fill, the store open's scans): line F's
``test_start_costs_the_same_whatever_is_kept`` keeps its ``known=`` for that. Also measured: the one UPDATE a record
write whose card does not change now makes (95 (ii)), beside a whole record write, for R2.13's F.
"""
import asyncio
import json
import math
import sqlite3
import time
import uuid

import pytest

import test_claude_cost_reads as cost
from test_claude_cost_passes import SIZES, build, close, host_on

OBSERVATIONS_PER_RECORD = 11421 / 5480


def grow_observations(root, n):
    """The observations table at the live proportion, every row's retirement long over or never begun."""
    db = sqlite3.connect(root / 'host.sqlite3')
    try:
        rows = []
        for index in range(math.ceil(OBSERVATIONS_PER_RECORD * n)):
            oid = uuid.UUID(int=index + 1).hex
            body = {'schema': 'observation/1', 'observation_id': oid, 'status': 'raced_completion',
                    'owner': {'backend': 'claude', 'session': 'cc-' + oid, 'generation': 1},
                    'detachable': True, 'detail': 'x' * 200}
            if index % 7 == 0:
                body['retirement'] = {'phase': 'owner_exited', 'operation_id': 'op'}
            rows.append(('', oid, json.dumps(body)))
        db.executemany('INSERT INTO observations VALUES (?,?,?)', rows)
        db.commit()
    finally:
        db.close()


@pytest.fixture(scope='module')
def started(tmp_path_factory):
    """Each size's store after its first start (every card built), then opened again: the start under test."""
    hosts = {}
    for n in SIZES:
        root = tmp_path_factory.mktemp(f'hygiene-start-{n}') / 'state'
        build(root, n)
        grow_observations(root, n)
        first = host_on(root)
        first.catalog.run_pending(budget=60)
        close(first)
        hosts[n] = host_on(root)
    yield hosts
    for host in hosts.values():
        close(host)


def test_a_second_start_walks_by_index_and_reads_no_record(started):
    for n, host in started.items():
        startup = host.load_health()['startup']
        assert (startup['walk'], startup['reconstructed'], startup['finished_skipped']) == ('index', 0, 0), (n, startup)
        assert host.catalog.serving() and host.catalog.unverified() == []


@pytest.mark.parametrize('name,run', [
    ('the start walk (unsettled_at_start, walk_at_start)', lambda host: host.walk_at_start(host.unsettled_at_start())),
    ('the in-flight retirements (recover_frozen_retirements)',
     lambda host: host.observations.recover_frozen_retirements()),
])
def test_the_start_by_index_costs_the_same_whatever_is_kept(started, name, run, record_property):
    measured = {}
    for n, host in started.items():
        _, work = cost.Meter([host.store.db]).measure(lambda: run(host), walls=3)
        measured[n] = (0, work)
    record_property('cost', json.dumps({n: work for n, (_, work) in measured.items()}))
    problems = cost.check(cost.Case(name, ask=None, rows=None, a=0, b=50_000), measured)
    assert not problems, f'{name}: ' + '; '.join(problems)


def test_a_card_that_does_not_change_follows_its_records_rowid_at_one_small_update(started, record_property):
    """95 (ii): the record's INSERT OR REPLACE takes a new rowid; a card with nothing new follows it with one
    primary-key UPDATE (no version), so a card behind its record means another writer only. Its cost beside a whole
    record write (encode, write, card stage, commit), for R2.13's F."""
    host = started[max(started)]
    sid = str(uuid.uuid4())
    record = {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1, 'role': 'worker', 'state': 'ready',
              'owner': 'host', 'first_launched_at': 1, 'last_activity_at': 2, 'pending_message_uuids': []}
    host.store.put('sessions', sid, record)  # live: §2's coalescing and the no-change skip are for live records (97(1))
    assert host.store.db.execute('SELECT phase FROM cards WHERE sid=?', (sid,)).fetchone()[0] == 'live'
    version = host.catalog.version

    def write():
        with host.store.batch():
            host.store.put('sessions', sid, record)
    write()
    rowid = host.store.db.execute('SELECT rowid FROM sessions WHERE sid=?', (sid,)).fetchone()[0]
    assert host.store.db.execute('SELECT record_rowid FROM cards WHERE sid=?', (sid,)).fetchone()[0] == rowid
    assert host.catalog.version == version  # nothing a reader sees changed: no version
    _, whole = cost.Meter([host.store.db]).measure(write, walls=0)
    db = host.store.db
    db.execute('BEGIN')
    try:
        _, update = cost.Meter([db]).measure(lambda: db.execute(
            'UPDATE cards SET record_rowid=? WHERE sid=? AND record_rowid IS NOT ?', (rowid + 1, sid, rowid + 1)), walls=0)
        started_at, repeats = time.perf_counter(), 2000
        for step in range(repeats):
            db.execute('UPDATE cards SET record_rowid=? WHERE sid=? AND record_rowid IS NOT ?',
                       (rowid + 2 + step, sid, rowid + 2 + step))
        update['wall_us_each'] = round((time.perf_counter() - started_at) / repeats * 1e6, 2)
    finally:
        db.rollback()
    started_at, repeats = time.perf_counter(), 200
    for _ in range(repeats):
        write()
    whole['wall_us_each'] = round((time.perf_counter() - started_at) / repeats * 1e6, 2)
    record_property('cost', json.dumps({'update': update, 'record_write': whole}))
    print('card rowid UPDATE', update, 'whole record write', whole)
    assert update['sql_steps'] <= 200 and update['sql_steps'] < whole['sql_steps']


def test_a_finished_record_written_again_moves_its_version_into_changes(tmp_path):
    """[ap:BQKQDF] 97(1): a finished record rewritten with equal card bytes still writes its card, so ``version`` moves
    and ``changes`` names it (the App's mirror keeps finished rows exact); a live record's equal rewrite stays skipped."""
    from test_claude_forget import ended
    from test_claude_rows_backfill import close as close_host, host_at
    host = host_at(tmp_path)
    try:
        record = ended(host)
        live = ended(host, owner='host', state='ready')
        before = host.catalog.version
        host.store.put('sessions', record['native_uuid'], record)  # equal card bytes
        assert host.catalog.version == before + 1
        answer = asyncio.run(host.dispatch({'method': 'changes', 'params': {'since': before}}))
        assert [row['id'] for row in answer['rows']] == [record['execution_id']]  # a card body's id
        host.store.put('sessions', live['native_uuid'], live)  # a live record's equal rewrite: skipped, as before
        assert host.catalog.version == before + 1
    finally:
        close_host(host)
