"""Line A (contract rev 1 [ap:HHYXMF] §1): yesterday's host starts on a store this branch wrote, and the new host
repairs what the old one wrote.

The store is written by this branch's host: records through its hooks (cards, ``catalog_meta``), resident sessions
with live fields, and one activity-only write left deferred by coalescing (its card older than its record). Then
yesterday's host code (``main`` as this branch left it, ``CLAUDE_YESTERDAY_REF``, default ``05566d78``: extracted with
``git archive`` and run in its own process) opens that store, serves, and answers ``health``, ``list`` (the array and
a page) and ``state`` over its socket. It writes as yesterday's host does, with no cards: one record changed, one
new, one tombstoned. This branch's host then opens the store, answers from the old path until it has repaired every
card the old writer left missing or stale (by ``record_rowid``, §1), and then answers from the cards exactly what the
old path answers.
"""
import json
import os
import subprocess
import sys
import tarfile
import uuid
from pathlib import Path

import pytest

import test_claude_catalog_v1 as base

YESTERDAY = os.environ.get('CLAUDE_YESTERDAY_REF', '05566d78')
REPO = Path(__file__).resolve().parents[1]

OLD_HOST = r'''
import asyncio, json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from claude_headless.host import Host
from claude_headless.client import Client
import claude_headless.host as module
assert module.__file__.startswith(sys.argv[1]), module.__file__

async def auth():
    return {'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty', 'subscriptionType': 'max'}

def builder(run_dir, **kwargs):
    raise AssertionError('no session is launched')

async def main():
    root, sock, writes = Path(sys.argv[2]), Path(sys.argv[3]), json.loads(sys.argv[4])
    host = Host(root, sock, launch_builder=builder, auth_check=auth)
    task = asyncio.create_task(host.serve())
    while not host.socket_path.exists():
        await asyncio.sleep(0.02)
    client = Client(host.socket_path)
    health = await client.acall('health')
    listed = await client.acall('list', all=True)
    page = await client.acall('list', all=True, paged=True)
    state = await client.acall('state', execution_id=listed[0]['execution_id'])
    for record in writes:   # yesterday's writes: no hooks, so no cards
        host.store.put('sessions', record['native_uuid'], record)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    host.store.db.close()
    os.close(host.host_lock)
    print(json.dumps({'health': sorted(health), 'listed': len(listed), 'page': len(page['records']),
                      'state': state['execution_id'], 'catalog': 'catalog' in health}))

asyncio.run(main())
'''


def differences(new, old):
    """Which rows differ between two list answers: ids only in one, and for a shared id the keys that differ."""
    mine, theirs = ({row['execution_id']: row for row in rows} for rows in (new, old))
    shared = [(eid, sorted(k for k in set(mine[eid]) | set(theirs[eid]) if mine[eid].get(k) != theirs[eid].get(k)))
              for eid in mine.keys() & theirs.keys() if mine[eid] != theirs[eid]]
    return {'only_new': sorted(mine.keys() - theirs.keys()), 'only_old': sorted(theirs.keys() - mine.keys()),
            'order_equal': [r['execution_id'] for r in new] == [r['execution_id'] for r in old], 'keys': shared}


@pytest.fixture(scope='module')
def yesterday(tmp_path_factory):
    """Yesterday's scripts/, extracted from git (never the working tree)."""
    target = tmp_path_factory.mktemp('yesterday')
    archive = target / 'scripts.tar'
    with open(archive, 'wb') as handle:
        done = subprocess.run(['git', '-C', str(REPO), 'archive', YESTERDAY, 'scripts'], stdout=handle,
                              stderr=subprocess.PIPE, timeout=120)
    if done.returncode != 0:
        pytest.skip(f'git archive {YESTERDAY} failed: {done.stderr.decode(errors="replace")[:200]}')
    with tarfile.open(archive) as tar:
        tar.extractall(target, filter='data')
    assert not (target / 'scripts' / 'claude_headless' / 'catalog').exists()  # yesterday had no Catalog
    return target / 'scripts'


def test_yesterdays_host_starts_on_this_branchs_store_and_the_new_host_repairs_its_writes(tmp_path, yesterday):
    host, rng, records = base.build(tmp_path, 21, n=60)
    base.residents(host, rng, records, count=4)  # live fields on cards
    # H2.1-wire: P2 §3.5 explicitly maps last_activity_at into card1.turn.boundary_at. This is no longer a
    # recency-only card change; the boundary fact is written, without changing the coalescing algorithm.
    value = dict(records[0], state='ready', owner='host', exit_code=None, archived=None)
    host.store.put('sessions', value['native_uuid'], value)
    host.monotonic.value += 0.2
    before_activity = host.catalog.version
    host.store.put('sessions', value['native_uuid'], dict(value, last_activity_at=base.NOW + 5))
    assert host.catalog.version == before_activity + 1
    card = base.ask(host, 'session', {'id': value['execution_id']})['row']['card1']
    assert card['format'] == 'card/1' and card['turn']['boundary_at']['at'] == base.NOW + 5
    version = base.ask(host, 'session', {'id': value['execution_id']})['version']
    host.store.db.close()
    os.close(host.host_lock)

    fresh = str(uuid.uuid4())
    writes = [dict(records[1], state='exited', owner='gone', close_reason='yesterday'),
              dict(records[2], native_uuid=fresh, execution_id='cc-' + fresh),
              dict(records[3], archived={'at': int(base.NOW * 1000), 'key': 'claude:x', 'by': 'yesterday'})]
    done = subprocess.run([sys.executable, '-I', '-c', OLD_HOST, str(yesterday), str(tmp_path / 'state'),
                           str(tmp_path / 'old.sock'), json.dumps(writes)], capture_output=True, text=True,
                          timeout=300, cwd=tmp_path)
    assert done.returncode == 0, done.stderr[-3000:]
    old = json.loads(done.stdout.strip().splitlines()[-1])
    assert old['listed'] == 60 and old['page'] >= 1 and not old['catalog']  # it started and answered, as yesterday

    again = base.Host(tmp_path / 'state', tmp_path / 'new.sock', launch_builder=base.builder, auth_check=base.auth,
                      clock=base.Clock(base.NOW), monotonic=base.Clock(base.MONO + 10))
    try:
        assert not again.catalog.serving()  # another writer touched records: repaired before cards answer
        assert again.catalog.run_pending() and again.catalog.serving()
        for params in ({}, {'all': True}, {'summary': True, 'all': True}, {'live': True}):
            new, old_rows = base.ask(again, 'list', params), base.ask(again, 'list', params, old=True)
            assert json.dumps(new) == json.dumps(old_rows), (params, differences(new, old_rows))
            assert json.dumps(base.walk(again, params, old=False)) == json.dumps(base.walk(again, params, old=True))
        for record in writes + [value]:
            params = {'execution_id': record['execution_id']}
            assert json.dumps(base.ask(again, 'state', params)) == json.dumps(base.ask(again, 'state', params,
                                                                                         old=True))
        changed = base.ask(again, 'changes', {'since': version, 'limit': 500})
        repaired = {row['id'] for row in changed['rows']}
        assert {record['execution_id'] for record in writes} | {value['execution_id']} <= repaired
        assert base.ask(again, 'session', {'id': 'cc-' + fresh})['row']['id'] == 'cc-' + fresh  # a card for it
        tomb = base.ask(again, 'session', {'id': records[3]['execution_id']})['row']
        assert tomb['archived'] == {'at': int(base.NOW * 1000), 'key': 'claude:x', 'by': 'yesterday'}
    finally:
        again.store.db.close()
        os.close(again.host_lock)
