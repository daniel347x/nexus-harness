"""Catalog repair after an external writer using the current typed session schema.

The frozen pre-Catalog binary's two-column writer is not compatible with the contracted typed schema and is no
longer a supported runtime compatibility oracle. An isolated no-hook SQL writer preserves this test's actual
Catalog obligation: a changed record, a new record and a tombstone must all be repaired before cards answer.
The current host's list, pages, state, changes, identity and tombstone assertions remain intact. No production
schema shim or retired host implementation is restored.
"""
import json
import os
import subprocess
import sys
import uuid

import test_claude_catalog_v1 as base

EXTERNAL_WRITER = r'''
import json, sqlite3, sys
from pathlib import Path
root, writes = Path(sys.argv[1]), json.loads(sys.argv[2])
with sqlite3.connect(root / 'host.sqlite3') as db:
    before = db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0]
    for record in writes:
        db.execute('INSERT OR REPLACE INTO sessions(sid,record) VALUES (?,?)',
                   (record['native_uuid'], json.dumps(record)))
print(json.dumps({'rows_before': before, 'written': len(writes)}))
'''


def differences(new, old):
    """Which rows differ between two list answers: ids only in one, and for a shared id the keys that differ."""
    mine, theirs = ({row['execution_id']: row for row in rows} for rows in (new, old))
    shared = [(eid, sorted(k for k in set(mine[eid]) | set(theirs[eid]) if mine[eid].get(k) != theirs[eid].get(k)))
              for eid in mine.keys() & theirs.keys() if mine[eid] != theirs[eid]]
    return {'only_new': sorted(mine.keys() - theirs.keys()), 'only_old': sorted(theirs.keys() - mine.keys()),
            'order_equal': [r['execution_id'] for r in new] == [r['execution_id'] for r in old], 'keys': shared}


def test_external_typed_schema_writes_are_repaired_without_catalog_hooks(tmp_path):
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
    done = subprocess.run([sys.executable, '-I', '-c', EXTERNAL_WRITER, str(tmp_path / 'state'),
                           json.dumps(writes)], capture_output=True, text=True,
                           timeout=300, cwd=tmp_path)
    assert done.returncode == 0, done.stderr[-3000:]
    old = json.loads(done.stdout.strip().splitlines()[-1])
    assert old['rows_before'] == len(records) + 2 and old['written'] == len(writes)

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
