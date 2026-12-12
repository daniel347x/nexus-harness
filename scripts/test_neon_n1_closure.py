"""Phase 4c replaces delayed body-row retirement with immediate generation-local control wipes.

Pending batches and call bindings now leave with the exited generation. Exact
Sends, source witnesses, result pointers and native files retain their own owners.
"""
import asyncio
import hashlib

import pytest

from adapters import agy_transcript
from claude_headless.antigravity import Runtime
from claude_headless.errors import EVENT_NOT_RETAINED
from claude_headless.store import Store

UID = '0a1a1a1a-1a1a-4a1a-8a1a-1a1a1a1a1a1a'
EID = 'agy-' + UID
BINDING = 'fixture-binding'
LIVE = ('control', 'hook', 'hook_sha', 'batch', 'call')


def seed(store):
    record = {'execution_id': EID, 'host_uuid': UID, 'generation': 1,
              'owner': 'owned', 'state': 'ready',
              'context_binding_hash': hashlib.sha256(BINDING.encode()).hexdigest()}
    store.agy_put('execution', UID, record)
    for kind in LIVE:
        store.agy_put(kind, UID, {'generation': 1, 'state': 'prepared', 'status': 'pending'}, '1:fixture')
    store.agy_put('receipt', UID, {'generation': 1, 'original': 'Exact Send'}, 'send')
    store.agy_put('source', UID, {'generation': 1, 'offset': 0}, 1)
    store.agy_put('result', UID, {'generation': 1, 'result_id': 'result', 'state': 'incomplete'}, 'result')
    return record


def test_exit_wipes_pending_batches_and_call_bindings_but_keeps_surviving_controls(tmp_path):
    store = Store(tmp_path / 'state')
    try:
        record = seed(store)
        assert store.db.execute('SELECT COUNT(*) FROM agy_live').fetchone()[0] == len(LIVE)
        store.agy_put('execution', UID, {**record, 'owner': 'gone', 'state': 'closed'})
        assert store.db.execute('SELECT COUNT(*) FROM agy_live').fetchone()[0] == 0
        assert store.agy_get('receipt', UID, 'send')['submitted'] == 'Exact Send'
        assert store.agy_get('source', UID, 1)['offset'] == 0
        assert store.agy_get('result', UID, 'result')['state'] == 'incomplete'
        before = store.commit_seq, store.agy_records_version(UID)
        for kind in LIVE:
            store.agy_put(kind, UID, {'generation': 1}, 'late')
        assert store.db.execute('SELECT COUNT(*) FROM agy_live').fetchone()[0] == 0
        assert (store.commit_seq, store.agy_records_version(UID)) == before
    finally:
        store.db.close()


def test_next_generation_retains_only_its_own_open_bindings(tmp_path):
    store = Store(tmp_path / 'state')
    try:
        record = seed(store)
        store.agy_put('execution', UID, {**record, 'generation': 2})
        store.agy_put('call', UID, {'generation': 2}, 'active')
        assert [tuple(row) for row in store.db.execute(
            'SELECT generation,kind,record_key FROM agy_live')] == [(2, 'call', 'active')]
    finally:
        store.db.close()


def test_exit_record_and_live_wipe_rollback_together(tmp_path):
    store = Store(tmp_path / 'state')
    try:
        record = seed(store)
        before = store.agy_records_version(UID)
        with pytest.raises(OSError, match='roll back'):
            with store.batch(defer_sync=True):
                store.agy_put('execution', UID, {**record, 'owner': 'gone', 'state': 'closed'})
                assert store.db.execute('SELECT COUNT(*) FROM agy_live').fetchone()[0] == 0
                raise OSError('roll back the exit transaction')
        assert store.agy_get('execution', UID)['owner'] == 'owned'
        assert store.db.execute('SELECT COUNT(*) FROM agy_live').fetchone()[0] == len(LIVE)
        assert store.agy_records_version(UID) == before
    finally:
        store.db.close()


def test_existing_retired_generation_acknowledgement_still_has_its_typed_answer(tmp_path):
    store = Store(tmp_path / 'state')
    try:
        record = seed(store)
        store.agy_put('execution', UID, {**record, 'owner': 'gone', 'state': 'closed',
                                        'retired': {'generations': [1], 'kinds': list(LIVE)}})
        runtime = Runtime.__new__(Runtime)
        runtime.store, runtime.sessions = store, {}
        before = store.commit_seq, store.agy_records_version(UID)
        answer = asyncio.run(runtime.dispatch('_hook_emitted', execution_id=EID, generation=1, binding=BINDING,
                                              callback_id='1:fixture', instance_id='late', response_sha256='unused'))
        assert answer['emitted'] is False and answer['code'] == EVENT_NOT_RETAINED
        assert (store.commit_seq, store.agy_records_version(UID)) == before
    finally:
        store.db.close()


def test_native_tool_evidence_remains_file_readable_after_the_live_wipe(tmp_path):
    from test_neon_tool_steps import build_tool_rig
    rig = build_tool_rig(tmp_path)
    try:
        record = {**rig.record, 'transcript_path': rig.source['transcriptPath']}
        before = agy_transcript.read_session(rig.eid, record=record, include_tool_bodies=True)['rows']
        rig.store.agy_put('execution', rig.sid, {**record, 'owner': 'gone', 'state': 'closed'})
        assert rig.store.db.execute('SELECT COUNT(*) FROM agy_live').fetchone()[0] == 0
        after = agy_transcript.read_session(rig.eid, record=record, include_tool_bodies=True)['rows']
        assert after == before
        assert next(row for row in after if row['step_index'] == 2)['_tool_bodies'][0]['output'] == rig.original.decode()
    finally:
        rig.store.db.close()
