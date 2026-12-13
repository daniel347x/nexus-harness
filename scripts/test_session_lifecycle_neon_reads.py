"""U2 of [ap:E7O4O0] rev 1, section 8.1: today's reads, not the proposed card.

Reuse the existing process-free observation fixture. No host, native executable,
socket, model turn or new fixture framework is started here.
"""
import copy
from collections import Counter
from pathlib import Path

import pytest

from claude_headless import agy_reads
from test_agy_runtime import observation_owner, observe_then_read  # noqa: F401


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
    # The boundary that settles it (reconcile_owned), then the published card: reads below measure stored data only.
    state = observe_then_read(owner.runtime, owner.session)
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


@pytest.mark.parametrize('read', ['state', 'changes', 'select', 'inputs', 'turn_reply'])
def test_u2_stored_neon_reads_write_and_commit_nothing(observation_owner, monkeypatch, read):
    owner = observation_owner
    settle(owner)
    runtime, store, record = owner.runtime, owner.runtime.store, owner.record
    eid = record['execution_id']
    calls = {  # part 1 R2: the card is no longer a read (it is stored); state is now a stored read too
        'state': lambda: agy_reads.answer(store.db, 'state', execution_id=eid),
        'changes': lambda: agy_reads.answer(store.db, 'changes'),
        'select': lambda: agy_reads.answer(store.db, 'select', by='execution_id', value=eid),
        'inputs': lambda: agy_reads.answer(store.db, 'inputs', execution_id=eid),  # part 1 R3: range reads
        'turn_reply': lambda: agy_reads.answer(store.db, 'turn_reply', execution_id=eid, message_uuid=owner.mid),
    }
    before = (store.agy_version(), store.commit_seq, store.db.total_changes,
              list(store.db.iterdump()), copy.deepcopy(record))
    writes, syncs, statements = count_store_writes(store, monkeypatch)
    try:
        answer = calls[read]()
    finally:
        store.db.set_trace_callback(None)
    # Each read reaches populated evidence, not merely a missing-id early return.
    if read == 'state':
        assert answer['phase'] == 'done' and answer['card_version'] == answer['version']
    elif read in ('changes', 'select'):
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
    """Sections 2.4 and 7.2 proposed removing these writes. Part 1 ([ap:NQ6Z23]) R1 made an unchanged put write
    nothing (one commit was left: the source's observed_at stamp); R2 makes state a stored read (N1, N2): a settled
    state now writes nothing, commits nothing, syncs nothing and reads no transcript byte."""
    owner = observation_owner
    settle(owner)
    runtime, store = owner.runtime, owner.runtime.store
    transcript_bytes = owner.path.read_bytes()
    native_rows = store.db.execute('SELECT COUNT(*) FROM agy_event_order WHERE host_uuid=?',
                                   (owner.record['host_uuid'],)).fetchone()[0]
    opened, original_open = [], Path.open
    monkeypatch.setattr(Path, 'open', lambda path, *args, **kwargs: (
        opened.append(path) if path == owner.path else None) or original_open(path, *args, **kwargs))
    writes, syncs, statements = count_store_writes(store, monkeypatch)
    try:
        for _ in range(2):
            writes.clear()
            syncs.clear()
            statements.clear()
            opened.clear()
            version, commits = store.agy_version(), store.commit_seq
            state = agy_reads.answer(store.db, 'state', execution_id=owner.record['execution_id'])
            observed = {
                'writes': dict(Counter(kind for kind, key in writes)),
                'commits': store.commit_seq - commits,
                'sql_commits': sum(sql == 'COMMIT' for sql in statements),
                'syncs': syncs[:],
                'version_delta': store.agy_version() - version,
                'transcript_opens': len(opened),
            }
            assert observed == {
                'writes': {}, 'commits': 0, 'sql_commits': 0, 'syncs': [], 'version_delta': 0, 'transcript_opens': 0,
            }, observed
            assert state['phase'] == 'done' and state['delivery']['complete']
            assert owner.path.read_bytes() == transcript_bytes
            assert store.db.execute('SELECT COUNT(*) FROM agy_event_order WHERE host_uuid=?',
                                    (owner.record['host_uuid'],)).fetchone()[0] == native_rows
    finally:
        store.db.set_trace_callback(None)
