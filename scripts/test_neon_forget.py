"""P4 rev 2.8 §6.1 N1.2 (the events cleanup [ap:AK9X3T]): the host's forget of an agy- execution.

Store fixtures only: no live host, no ``agy`` process, no real Antigravity store (``Path.home()`` points at a temporary
home holding a fixture native store). Covers the one-transaction tombstone, the deleter (the execution's rows and its
run folder) and its retry after a crash mid-removal, a native conversation left whole (its ``.db``, ``-wal``, ``-shm``,
``brain/‹id›/`` and the shared summaries index: N1.4, not cleared) or already missing (no failure), the typed answer
to a reader of a removed row, the backfill and rollback filters, the start's resume, the late hook, and the typed
``forgotten`` refusal of a resume, load or fork before any write or ``agy`` spawn.
"""
import asyncio
from collections import deque
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from claude_headless import agy_reads, antigravity
from claude_headless.agy_lifecycle import FORGOTTEN_BLOCKER, agy_attach_blockers, agy_fork_blockers
from claude_headless.antigravity import Runtime
from claude_headless.errors import EVENT_NOT_RETAINED, FORGOTTEN, error_code, error_extra, failure_envelope
from claude_headless.host import Host
from claude_headless.store import NEON_FORGET_TABLES, Store, private_dir

UID = '22222222-2222-4222-8222-222222222222'
EID = 'agy-' + UID
CONV = '33333333-3333-4333-8333-333333333333'
OTHER = '44444444-4444-4444-8444-444444444444'
CHILD = '77777777-7777-4777-8777-777777777777'
BINDING = 'fixture-binding'


@pytest.fixture(autouse=True)
def fixture_home(tmp_path, monkeypatch):
    """Every ``~`` in these tests is a temporary home: a forget that reached for ``~/.gemini`` would meet the fixture
    native store (and fail the tree checks), never Dan's."""
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    return home


def tree(root):
    """Every path under ``root`` with its bytes (``None`` for a folder)."""
    return {path.relative_to(root).as_posix(): (None if path.is_dir() else path.read_bytes())
            for path in sorted(root.rglob('*'))}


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
    """Create active controls, then close the generation and retain only Sends, source and delivery evidence."""
    uid = record['host_uuid']
    generation = record['generation']
    store.agy_put('execution', uid, {**record, 'owner': 'owned', 'state': 'ready'})
    for kind in ('receipt', 'control', 'hook', 'hook_sha', 'call', 'result', 'batch', 'source'):
        body = {'kind': kind, 'generation': generation}
        if kind == 'receipt':
            body.update(message_uuid='fixture', accepted_at=1)
        elif kind == 'result':
            body.update(state='delivered', result_id='fixture', required=False)
        elif kind == 'source':
            body.update(native_session_id=record['native_session_id'], offset=0, prefix_ok=True,
                        reconciled=True, pending=False)
        store.agy_put(kind, uid, body, generation if kind == 'source' else 'fixture')
    store.agy_index_entries(uid, [{
        'generation': generation, 'native_session_id': record['native_session_id'],
        'offset': 0, 'end': 1, 'status': 'DONE',
        'normalized': {'step_index': 0, 'cursor': f'{generation}:0:1:fixture',
                       'type': 'USER_INPUT', 'source': 'USER_EXPLICIT'}}])
    store.agy_put('execution', uid, record)
    store.agy_event(uid, record['generation'], 'process_exit', {'exit_code': 0}, at=1)
    body = agy_reads.card_body(agy_reads.StoredRecords(store.db), store.agy_get('execution', uid))
    with store.batch():
        store._agy_publish(uid, body)


def native_store(tmp_path):
    """Antigravity's store where the host would find it, ``~/.gemini/antigravity-cli`` (the fixture home)."""
    native = Path.home() / '.gemini' / 'antigravity-cli'
    assert native.is_relative_to(tmp_path)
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
    host.neon_reinstates = {}  # N1.3: no Neon restore in progress in this process
    host.launch_lock = asyncio.Lock()
    host.antigravity = SimpleNamespace(sessions={}, cards_woken=set(), card_retry={})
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
            native_before = tree(native)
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
            for operation, params in (('inputs', {}), ('turn_reply', {})):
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
            assert [r[0] for r in store.db.execute('SELECT host_uuid FROM agy_sessions')] == [UID]
            assert all(store.db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] == 0
                       for table in NEON_FORGET_TABLES)
            assert store.db.execute('SELECT COUNT(*) FROM agy_events').fetchone()[0] == 0
            final = store.agy_get('execution', UID)['forgotten']
            assert 'pending' not in final
            assert final['native'] == {'conversation': CONV}
            final_version, _ = agy_reads.version_of(store.db, UID)
            assert final_version > version and agy_reads.stored_card(store.db, UID)[0] == final_version
            assert history_forgotten(store) == 'complete'
            # Our delete is the run folder only. Nothing under ~/.gemini is touched (N1.4 is not cleared): the
            # forgotten conversation's .db, -wal, -shm and brain/<id>/, another conversation and the shared summaries
            # index all stay byte for byte.
            assert not (store.root / 'antigravity' / UID).exists()
            assert tree(native) == native_before
            assert (native / 'brain' / CONV / 'transcript.md').read_text() == 'brain'
            state = agy_reads.answer(store.db, 'state', execution_id=EID)
            assert state['forgotten']['decider']['kind'] == 'history'
        finally:
            store.db.close()
    asyncio.run(scenario())


def test_retry_after_a_crash_mid_removal_and_missing_native_files_finishes(tmp_path):
    """A forget interrupted part-way through its file step: part of the run folder is already gone. The retry (a start's
    resume) removes the rest and clears pending. Native files already missing (removed by someone else) are not the
    forget's and not a failure; the ones still there stay."""
    async def scenario():
        store = Store(tmp_path / 'state')
        try:
            native = native_store(tmp_path)
            seed(store, closed_record(store))
            host = host_for(store, native)
            host.queue_forget = lambda sid: 'job'
            assert (await host.forget({'execution_ids': [EID]}))['accepted'] == [EID]
            (store.root / 'antigravity' / UID / 'generation-2' / 'capture.jsonl').unlink()  # the crash mid-removal
            (native / 'conversations' / (CONV + '.db')).unlink()
            (native / 'conversations' / (CONV + '.db-wal')).unlink()
            native_before = tree(native)
            restarted = host_for(store, native)
            restarted.cards_where = lambda condition: []
            restarted.resume_forgets()
            await restarted.forget_task
            assert restarted.forget_status == 'complete' and restarted.forget_failed == []
            final = store.agy_get('execution', UID)['forgotten']
            assert 'pending' not in final and final['decider'] == {'kind': 'unknown', 'ref': None, 'attested': False}
            assert final['native'] == {'conversation': CONV}
            assert not (store.root / 'antigravity' / UID).exists()
            assert tree(native) == native_before
            assert (native / 'conversations' / (CONV + '.db-shm')).exists() and (native / 'brain' / CONV).is_dir()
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
            assert store.agy_forgotten_pending() == [] and not (store.root / 'antigravity' / UID).exists()
            assert (native / 'brain' / CONV).is_dir()  # the native conversation is not the forget's (N1.4)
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
            rows = {table: store.db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                    for table in ('agy_sessions', *NEON_FORGET_TABLES)}
            answer = await runtime.hook(execution_id=EID, generation=2, binding=BINDING,
                                        raw=json.dumps({'hookEventName': 'PostToolUse'}), instance_id='late')
            assert answer['forgotten'] is True and answer['callback_id'] is None
            assert {table: store.db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                    for table in ('agy_sessions', *NEON_FORGET_TABLES)} == rows
            assert store.agy_get('execution', UID)['forgotten']['pending'] is True
        finally:
            store.db.close()
    asyncio.run(scenario())


def test_resume_load_and_fork_of_a_forgotten_execution_refused_before_any_write_or_spawn(tmp_path, monkeypatch):
    """[ap:2CF1GK] item 3, locked in P4 rev 2.8 §6.1 N1.2: ``Runtime._attach`` (resume, load) and ``Runtime.fork``
    refuse a forgotten tombstone, pending or complete, with the typed ``forgotten`` answer (P2 §3.3 ``may_send`` rule 1)
    before any write, folder or ``agy`` process. No agy is launched: a ``Native`` constructed here fails the test."""
    def spawned(*args, **kwargs):
        raise AssertionError('an agy frontend was constructed for a forgotten execution')
    monkeypatch.setattr(antigravity, 'Native', spawned)

    async def scenario():
        store = Store(tmp_path / 'state')
        try:
            native = native_store(tmp_path)
            seed(store, closed_record(store))
            host = host_for(store, native)
            host.queue_forget = lambda sid: 'job'  # admitted, deleter not yet run: a pending tombstone
            assert (await host.forget({'execution_ids': [EID]}))['accepted'] == [EID]
            runtime = Runtime.__new__(Runtime)
            runtime.host, runtime.store, runtime.sessions, runtime.setup_tasks = host, store, {}, {}

            def stored():
                tables = ('agy_sessions', *NEON_FORGET_TABLES, 'agy_versions', 'agy_cards', 'agy_backfill')
                rows = {table: [tuple(r) for r in store.db.execute(f'SELECT * FROM {table} ORDER BY 1, 2')]
                        for table in tables}
                folders = tree(store.root / 'antigravity') if (store.root / 'antigravity').exists() else {}
                return rows, folders

            for pending in (True, False):
                tomb = store.agy_get('execution', UID)
                assert bool(tomb['forgotten'].get('pending')) is pending
                # The pure blockers say it too (oc_seat's fork precheck reads agy_fork_blockers): one blocker, alone.
                assert agy_attach_blockers(tomb, None, {}) == [FORGOTTEN_BLOCKER]
                assert agy_fork_blockers(tomb) == agy_fork_blockers(tomb, self_call=True) == [FORGOTTEN_BLOCKER]
                before = stored()
                for verb, params in (('resume', {'execution_id': EID}), ('load', {'execution_id': EID}),
                                     ('fork', {'execution_id': EID, 'host_uuid': CHILD})):
                    with pytest.raises(RuntimeError) as caught:
                        await runtime.dispatch(verb, **params)
                    assert error_code(caught.value) == FORGOTTEN, verb
                    assert error_extra(caught.value) == {'execution_id': EID, 'forget_pending': pending}
                    assert str(caught.value) == f'cannot {verb} {EID}: {FORGOTTEN_BLOCKER}'
                    envelope = failure_envelope(caught.value)
                    assert envelope['code'] == 'forgotten' and envelope['extra']['forget_pending'] is pending
                assert stored() == before  # zero writes: no row, no generation-3 folder, no fork child folder
                assert not (store.root / 'antigravity' / CHILD).exists() and runtime.sessions == {}
                if pending:  # finish the forget, then ask again of the complete tombstone
                    finisher = host_for(store, native)
                    finisher.cards_where = lambda condition: []
                    finisher.resume_forgets()
                    await finisher.forget_task
                    assert finisher.forget_status == 'complete' and store.agy_forgotten_pending() == []
        finally:
            store.db.close()
    asyncio.run(scenario())
