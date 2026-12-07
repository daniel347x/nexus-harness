"""P4 rev 2.7 §6.1 N1.2 (the events cleanup [ap:AK9X3T]): the host's forget of an agy- execution.

Store fixtures only: no live host, no ``agy`` process, no real Antigravity store (a temporary native root). Covers the
one-transaction tombstone, the deleter by recorded id (the run folder, ``conversations/‹id›.db`` with its ``-wal`` and
``-shm``, ``brain/‹id›/``) and its retry after a crash mid-unlink, the untouched shared summaries index, the typed answer
to a reader of a removed row, the backfill and rollback filters, the start's resume and the late hook.
"""
import asyncio
from collections import deque
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from claude_headless import agy_reads
from claude_headless.antigravity import Runtime
from claude_headless.errors import EVENT_NOT_RETAINED, error_code, error_extra
from claude_headless.host import Host
from claude_headless.store import Store, private_dir

UID = '22222222-2222-4222-8222-222222222222'
EID = 'agy-' + UID
CONV = '33333333-3333-4333-8333-333333333333'
OTHER = '44444444-4444-4444-8444-444444444444'
BINDING = 'fixture-binding'


def closed_record(store, *, uid=UID, conv=CONV, generation=2, alive=False):
    run = private_dir(store.root / 'antigravity' / uid / f'generation-{generation}')
    (run / 'capture.jsonl').write_text('{"fixture": true}\n')
    witness = {'pid': 1, 'start_ticks': '1', 'boot_id': 'b'}
    return {'execution_id': 'agy-' + uid, 'host_uuid': uid, 'generation': generation, 'native_session_id': conv,
            'state': 'closed', 'owner': 'owned' if alive else 'gone', 'own_turn': 'idle', 'run_dir': str(run),
            'process_witness': witness,
            'context_binding_hash': hashlib.sha256(BINDING.encode()).hexdigest(),
            'owner_evidence': {'process_witness': witness, 'generation': generation, 'run_dir': str(run),
                               'process_checked': True, 'process_absent': not alive, 'lock_held': False}}


def seed(store, record):
    """One execution with a row of every kind, an event, a kept order and its published card."""
    uid = record['host_uuid']
    store.agy_put('execution', uid, record)
    for kind in ('receipt', 'control', 'hook', 'hook_sha', 'call', 'result', 'batch', 'source', 'native'):
        body = ({'kind': kind, 'generation': record['generation'], 'native_session_id': record['native_session_id'],
                 'normalized': {'step_index': 0, 'cursor': '1', 'type': 'USER_INPUT'}} if kind == 'native'
                else {'kind': kind, 'state': 'delivered', 'result_id': 'fixture', 'required': False} if kind == 'result'
                else {'kind': kind})
        store.agy_put(kind, uid, body, 'fixture')
    store.agy_event(uid, record['generation'], 'process_exit', {'exit_code': 0}, at=1)
    body = agy_reads.card_body(agy_reads.StoredRecords(store.db), store.agy_get('execution', uid))
    with store.batch():
        store._agy_publish(uid, body)


def native_store(tmp_path):
    native = tmp_path / 'gemini'
    (native / 'conversations').mkdir(parents=True)
    (native / 'brain' / CONV).mkdir(parents=True)
    for suffix in ('.db', '.db-wal', '.db-shm'):
        (native / 'conversations' / (CONV + suffix)).write_bytes(b'conversation')
    (native / 'brain' / CONV / 'transcript.md').write_text('brain')
    (native / 'conversation_summaries.db').write_bytes(b'the shared summaries index')
    (native / 'conversations' / (OTHER + '.db')).write_bytes(b'another conversation')
    (native / 'brain' / OTHER).mkdir()
    return native


def host_for(store, native):
    host = Host.__new__(Host)
    host.store, host.root = store, store.root
    host.supervisor = SimpleNamespace(clock=lambda: 1_796_571_000.0)
    host.changed = asyncio.Event()
    host.projector = None
    host.forget_task, host.forget_job, host.forget_current = None, None, None
    host.forget_queue, host.forget_admitting = deque(), 0
    host.launch_lock = asyncio.Lock()
    host.antigravity = SimpleNamespace(sessions={}, cards_woken=set(), card_retry={})
    host.agy_native_root = native
    return host


def history_forgotten(store):
    """History's own reading of the card (oc_history._neon_forgotten): 'pending', 'complete' or None."""
    import oc_history
    return oc_history._neon_forgotten(agy_reads.answer(store.db, 'card', execution_id=EID))


def test_forget_tombstone_deleter_summaries_untouched_and_typed_answer(tmp_path):
    async def scenario():
        store = Store(tmp_path / 'state')
        try:
            native = native_store(tmp_path)
            index_before = (native / 'conversation_summaries.db').read_bytes()
            seed(store, closed_record(store))
            assert store.db.execute('SELECT COUNT(*) FROM agy_event_order WHERE host_uuid=?', (UID,)).fetchone()[0]
            assert agy_reads.closed_with_proof(store.db, UID)
            version_before = agy_reads.version_of(store.db, UID)[0]
            host = host_for(store, native)

            admitted = await host.forget({'execution_ids': [EID], 'decider': {'kind': 'history', 'ref': 'trim plan'}})
            assert admitted['accepted'] == [EID] and admitted['skipped'] == []
            # The one admission transaction: tombstone, card at a new version, no kept order, backfill marked.
            tomb = store.agy_get('execution', UID)
            assert tomb['forgotten'] == {'at': 1_796_571_000.0, 'pending': True,
                                         'decider': {'kind': 'history', 'ref': 'trim plan', 'attested': False}}
            version, _ = agy_reads.version_of(store.db, UID)
            card_version, card = agy_reads.stored_card(store.db, UID)
            assert version > version_before and card_version == version
            assert card['forgotten']['pending'] is True and card['forget_pending'] is True
            assert card['card1']['forgotten']['decider']['kind'] == 'history'
            assert store.db.execute('SELECT COUNT(*) FROM agy_event_order WHERE host_uuid=?', (UID,)).fetchone()[0] == 0
            row = store.db.execute('SELECT card, ordered, forgotten, building_epoch FROM agy_backfill '
                                   'WHERE host_uuid=?', (UID,)).fetchone()
            assert tuple(row) == (1, 1, 1, None)
            assert history_forgotten(store) == 'pending'
            # A reader of a removed row gets the typed answer, never an empty page or a crash.
            for operation, params in (('events', {}), ('inputs', {}), ('turn_reply', {})):
                with pytest.raises(ValueError) as caught:
                    agy_reads.answer(store.db, operation, execution_id=EID, **params)
                assert error_code(caught.value) == EVENT_NOT_RETAINED
                assert error_extra(caught.value)['reason'] == 'conversation_forgotten'
                assert error_extra(caught.value)['forget_pending'] is True
            # The backfill never picks a tombstone, and a second forget is a skip.
            assert agy_reads.marked(store.db, 10) == [] and agy_reads.unordered(store.db, 10) == []
            again = await host.forget({'execution_ids': [EID]})
            assert again['skipped'] == [{'id': EID, 'reason': 'already-forgotten'}]

            await host.forget_task
            assert host.forget_status == 'complete' and host.forget_failed == []
            # Only the tombstone row remains; every event is gone; the versions row and the card stay.
            assert [tuple(r) for r in store.db.execute('SELECT kind, record_key FROM agy_records')] == [('execution', '')]
            assert store.db.execute('SELECT COUNT(*) FROM agy_events').fetchone()[0] == 0
            final = store.agy_get('execution', UID)['forgotten']
            assert 'pending' not in final
            assert final['native'] == {'conversation': CONV}
            final_version, _ = agy_reads.version_of(store.db, UID)
            assert final_version > version and agy_reads.stored_card(store.db, UID)[0] == final_version
            assert history_forgotten(store) == 'complete'
            # Our delete, by the recorded id only.
            for name in (CONV + '.db', CONV + '.db-wal', CONV + '.db-shm'):
                assert not (native / 'conversations' / name).exists()
            assert not (native / 'brain' / CONV).exists()
            assert not (store.root / 'antigravity' / UID).exists()
            # Nothing the record does not name: another conversation and the shared summaries index are untouched.
            assert (native / 'conversations' / (OTHER + '.db')).read_bytes() == b'another conversation'
            assert (native / 'brain' / OTHER).is_dir()
            assert (native / 'conversation_summaries.db').read_bytes() == index_before
            state = agy_reads.answer(store.db, 'state', execution_id=EID)
            assert state['forgotten']['decider']['kind'] == 'history'
        finally:
            store.db.close()
    asyncio.run(scenario())


def test_retry_after_a_crash_mid_unlink_finishes(tmp_path):
    """A forget interrupted part-way through its file step: some named files are already gone. The retry (a start's
    resume) is not refused for them; it removes the rest and clears pending."""
    async def scenario():
        store = Store(tmp_path / 'state')
        try:
            native = native_store(tmp_path)
            seed(store, closed_record(store))
            host = host_for(store, native)
            host.queue_forget = lambda sid: 'job'
            assert (await host.forget({'execution_ids': [EID]}))['accepted'] == [EID]
            (native / 'conversations' / (CONV + '.db')).unlink()
            (native / 'conversations' / (CONV + '.db-wal')).unlink()
            restarted = host_for(store, native)
            restarted.cards_where = lambda condition: []
            restarted.resume_forgets()
            await restarted.forget_task
            assert restarted.forget_status == 'complete' and restarted.forget_failed == []
            final = store.agy_get('execution', UID)['forgotten']
            assert 'pending' not in final and final['decider'] == {'kind': 'unknown', 'ref': None, 'attested': False}
            assert not (native / 'conversations' / (CONV + '.db-shm')).exists()
            assert not (native / 'brain' / CONV).exists() and not (store.root / 'antigravity' / UID).exists()
            assert (native / 'conversations' / (OTHER + '.db')).exists()
        finally:
            store.db.close()
    asyncio.run(scenario())


def test_refusals_rollback_filter_rebuild_guard_and_start_resume(tmp_path):
    async def scenario():
        store = Store(tmp_path / 'state')
        try:
            native = native_store(tmp_path)
            seed(store, closed_record(store))
            alive_uid = '55555555-5555-4555-8555-555555555555'
            seed(store, closed_record(store, uid=alive_uid, conv=OTHER, alive=True))
            host = host_for(store, native)
            answer = await host.forget({'execution_ids': ['agy-' + alive_uid,
                                                          'agy-66666666-6666-4666-8666-666666666666']})
            assert answer['accepted'] == []
            assert answer['skipped'] == [{'id': 'agy-' + alive_uid, 'reason': 'not-ended'},
                                         {'id': 'agy-66666666-6666-4666-8666-666666666666', 'reason': 'unknown'}]
            with pytest.raises(ValueError):
                await host.forget({'execution_ids': ['agy-not-a-uuid']})
            # Admit, then "crash" before the deleter runs: the tombstone stays pending.
            host.queue_forget = lambda sid: 'job'
            assert (await host.forget({'execution_ids': [EID]}))['accepted'] == [EID]
            assert store.agy_forgotten_pending() == [UID]
            # The rollback's re-marking (an older writer's commits) leaves the forgotten execution alone.
            store.db.execute("UPDATE agy_meta SET value='0' WHERE key='derived_version'")
            store.db.commit()
            store.mark_underived_agy()
            assert tuple(store.db.execute('SELECT card, ordered FROM agy_backfill WHERE host_uuid=?',
                                          (UID,)).fetchone()) == (1, 1)
            assert tuple(store.db.execute('SELECT card, ordered FROM agy_backfill WHERE host_uuid=?',
                                          (alive_uid,)).fetchone()) == (0, 0)
            # A plan computed before the forget never rebuilds its order.
            plan = {'mark': 0, 'rows': [], 'conversations': {}, 'schedule': {'complete': True, 'calls': []}}
            assert store.agy_order_rebuild(UID, plan=plan) == 'idle' and UID not in store.order_builds
            # A start resumes every pending tombstone on the one worker.
            store.db.close()
            store = Store(tmp_path / 'state')
            restarted = host_for(store, native)
            restarted.cards_where = lambda condition: []
            restarted.resume_forgets()
            assert list(restarted.forget_queue) == [EID]
            await restarted.forget_task
            assert restarted.forget_status == 'complete'
            assert store.agy_forgotten_pending() == [] and not (native / 'brain' / CONV).exists()
            assert store.agy_get('execution', alive_uid)['owner'] == 'owned'  # the other execution is untouched
        finally:
            store.db.close()
    asyncio.run(scenario())


def test_late_hook_for_a_forgotten_execution_writes_nothing(tmp_path):
    async def scenario():
        store = Store(tmp_path / 'state')
        try:
            native = native_store(tmp_path)
            seed(store, closed_record(store))
            host = host_for(store, native)
            runtime = Runtime.__new__(Runtime)
            runtime.host, runtime.store, runtime.sessions = host, store, {}
            host.queue_forget = lambda sid: 'job'
            assert (await host.forget({'execution_ids': [EID]}))['accepted'] == [EID]
            rows = store.db.execute('SELECT COUNT(*) FROM agy_records').fetchone()[0]
            answer = await runtime.hook(execution_id=EID, generation=2, binding=BINDING,
                                        raw=json.dumps({'hookEventName': 'PostToolUse'}), instance_id='late')
            assert answer['forgotten'] is True and answer['callback_id'] is None
            assert store.db.execute('SELECT COUNT(*) FROM agy_records').fetchone()[0] == rows
            assert store.agy_get('execution', UID)['forgotten']['pending'] is True
        finally:
            store.db.close()
    asyncio.run(scenario())
