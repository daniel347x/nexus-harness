"""U2 of [ap:E7O4O0] rev 1, section 8.1: today's reads, not the proposed card.

Reuse the existing process-free observation fixture. No host, native executable,
socket, model turn or new fixture framework is started here.
"""
import copy
from collections import Counter

import pytest

from test_agy_runtime import observation_owner  # noqa: F401


def settle(owner):
    """Finish the existing fixture's exact receipt before measuring unchanged reads."""
    record, store = owner.record, owner.runtime.store
    record.update(own_turn='idle', active_response=None, fully_idle=True,
                  wake_pending=False, final_response={'stopReason': 'end_turn'},
                  tasks={'coverage': 'complete', 'items': []})
    receipt = store.agy_get('receipt', record['host_uuid'], owner.mid)
    receipt['responded'] = True
    store.agy_put('receipt', record['host_uuid'], receipt, owner.mid)
    owner.session.save()
    state = owner.runtime.state(record['execution_id'])
    assert state['phase'] == 'done' and state['delivery']['complete']
    assert state['pending_message_uuids'] == []


def count_store_writes(store, monkeypatch):
    """A counting Store spy keeps real transactions, versions and durability seams."""
    writes, syncs, statements = [], [], []
    original = store.agy_put

    def put(kind, sid, body, key=''):
        writes.append((kind, str(key)))
        return original(kind, sid, body, key)

    monkeypatch.setattr(store, 'agy_put', put)
    monkeypatch.setattr(store, 'sync_hook', lambda deferred: syncs.append(deferred))
    store.db.set_trace_callback(statements.append)
    return writes, syncs, statements


@pytest.mark.parametrize('read', ['card', 'changes', 'select', 'inputs', 'events', 'turn_reply'])
def test_u2_stored_neon_reads_write_and_commit_nothing(observation_owner, monkeypatch, read):
    owner = observation_owner
    settle(owner)
    runtime, store, record = owner.runtime, owner.runtime.store, owner.record
    eid = record['execution_id']
    entry, = store.agy_select('execution_id', eid)
    calls = {
        'card': lambda: runtime.card(**entry),
        'changes': runtime.changes,
        'select': lambda: runtime.select('execution_id', eid),
        'inputs': lambda: runtime.inputs(eid),
        'events': lambda: runtime.events(eid),
        'turn_reply': lambda: runtime.turn_reply(eid, owner.mid),
    }
    before = (store.agy_version(), store.commit_seq, store.db.total_changes,
              list(store.db.iterdump()), copy.deepcopy(record))
    writes, syncs, statements = count_store_writes(store, monkeypatch)
    try:
        answer = calls[read]()
    finally:
        store.db.set_trace_callback(None)
    # Each read reaches populated evidence, not merely a missing-id early return.
    if read == 'card':
        assert answer['phase'] == 'done'
    elif read in ('changes', 'select', 'events'):
        assert answer['rows']
    elif read == 'inputs':
        assert answer['inputs'][0]['id'] == owner.mid and answer['inputs'][0]['completed']
    else:
        assert answer['completed'] and answer['text'] == 'fixture answer'
    assert writes == syncs == []
    assert not any(sql.lstrip().upper().startswith(
        ('INSERT ', 'UPDATE ', 'DELETE ', 'REPLACE ', 'COMMIT', 'BEGIN'))
        for sql in statements)
    assert (store.agy_version(), store.commit_seq, store.db.total_changes,
            list(store.db.iterdump()), record) == before


def test_u2_settled_state_rewrites_without_native_progress(observation_owner, monkeypatch):
    """Sections 2.4 and 7.2 propose removing these writes; today they are not zero. Since part 1 R1 (N6) the six puts
    of an unchanged settled state commit once: only the source record's observed_at stamp changes. R2 removes it."""
    owner = observation_owner
    settle(owner)
    runtime, store = owner.runtime, owner.runtime.store
    transcript_bytes = owner.path.read_bytes()
    native_rows = store.agy_records('native', owner.record['host_uuid'])
    writes, syncs, statements = count_store_writes(store, monkeypatch)
    try:
        for _ in range(2):
            writes.clear()
            syncs.clear()
            statements.clear()
            version, commits = store.agy_version(), store.commit_seq
            state = runtime.state(owner.record['execution_id'])
            observed = {
                'writes': dict(Counter(kind for kind, key in writes)),
                'commits': store.commit_seq - commits,
                'sql_commits': sum(sql == 'COMMIT' for sql in statements),
                'syncs': syncs[:],
                'version_delta': store.agy_version() - version,
            }
            assert observed == {
                'writes': {'source': 1, 'execution': 2, 'result': 2, 'batch': 1},
                'commits': 1, 'sql_commits': 1, 'syncs': [False], 'version_delta': 1,
            }, observed
            assert state['phase'] == 'done' and state['delivery']['complete']
            assert owner.path.read_bytes() == transcript_bytes
            assert store.agy_records('native', owner.record['host_uuid']) == native_rows
    finally:
        store.db.set_trace_callback(None)
