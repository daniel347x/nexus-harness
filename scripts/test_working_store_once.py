"""P4 rev 2.7 §12 N2 (the events cleanup [ap:AK9X3T]): the three once-only and never-forgotten host slices.

Store fixtures only, never a live host database: piece 1 (the stored duplicate ``observation_inventoried`` events below
the 01:13Z restart's floor, the newest row of each observation kept), its persisted cursor and side table, and the
typed answer to a by-sequence read of a removed row; piece 2 (``observations`` follow their owner session, through the
partial expression index, in the forget and in the one pass for sessions already forgotten); piece 3 (a finished
``observer_recoveries`` row goes 30 days after its last write); and the three run through ``Host.maintain_once_slices``.
"""
import asyncio
from collections import deque
import json
from types import SimpleNamespace

import pytest

from claude_headless import store as store_module
from claude_headless.errors import EVENT_NOT_RETAINED, error_code
from claude_headless.host import Host
from claude_headless.store import INVENTORY_DUPLICATES_SEEN, Store

A = '11111111-1111-4111-8111-111111111111'
B = '22222222-2222-4222-8222-222222222222'
DAY = 86400.0


def inventory(store, sid, observation, status='running'):
    store.event(sid, 1, 'observation_inventoried', {'observation_id': observation, 'status': status})
    return store.db.execute('SELECT MAX(seq) FROM events').fetchone()[0]


def seed_duplicates(store):
    """Below the floor: obs-1 three times (A), obs-2 twice (B), one unreadable row; other kinds between them; then the
    floor, and rows above it that always stay."""
    seqs = {'obs-1': [], 'obs-2': [], 'other': []}
    for round_ in range(3):
        seqs['obs-1'].append(inventory(store, A, 'obs-1'))
        store.event(A, 1, 'stdin_intent', {'n': round_})
        seqs['other'].append(store.db.execute('SELECT MAX(seq) FROM events').fetchone()[0])
        if round_ < 2:
            seqs['obs-2'].append(inventory(store, B, 'obs-2'))
    store.event(B, 1, 'observation_inventoried', {'status': 'no id'})
    seqs['unreadable'] = store.db.execute('SELECT MAX(seq) FROM events').fetchone()[0]
    store.event(A, 1, 'generation_adopted', {})
    floor = store.db.execute('SELECT MAX(seq) FROM events').fetchone()[0]  # the restart's first event
    seqs['above'] = [inventory(store, A, 'obs-1', 'stopped'), inventory(store, B, 'obs-2', 'stopped')]
    return floor, seqs


def kinds_by_seq(store):
    return {row[0]: row[1] for row in store.db.execute('SELECT seq, kind FROM events')}


def test_duplicates_walk_keeps_newest_resumes_and_answers_event_not_retained(tmp_path):
    store = Store(tmp_path / 'state')
    try:
        floor, seqs = seed_duplicates(store)
        skipped = []
        # A small range proves the cursor: each call reads at most 3 rows, walking down from the floor.
        first = store.drop_inventory_duplicates(floor, limit=3, skip=lambda sid: skipped.append(sid) and False)
        assert first['status'] == 'running' and first['examined'] == 3
        state = store.inventory_duplicates_state()
        assert state['floor'] == floor and state['cursor'] < floor and not state['done']
        assert store.db.execute("SELECT name FROM sqlite_master WHERE name=?", (INVENTORY_DUPLICATES_SEEN,)).fetchone()
        # A restart resumes from the persisted cursor and side table.
        store.db.close()
        store = Store(tmp_path / 'state')
        with pytest.raises(ValueError, match='another floor'):
            store.drop_inventory_duplicates(floor + 1, limit=3)
        while store.drop_inventory_duplicates(floor, limit=3)['status'] != 'done':
            pass
        left = kinds_by_seq(store)
        assert seqs['obs-1'][-1] in left and not any(seq in left for seq in seqs['obs-1'][:-1])
        assert seqs['obs-2'][-1] in left and seqs['obs-2'][0] not in left
        assert seqs['unreadable'] in left and all(seq in left for seq in seqs['other'] + seqs['above'])
        state = store.inventory_duplicates_state()
        assert state['done'] and state['removed'] == 3 and state['kept'] == 2
        assert store.db.execute("SELECT name FROM sqlite_master WHERE name=?", (INVENTORY_DUPLICATES_SEEN,)).fetchone() is None
        assert store.drop_inventory_duplicates(floor)['status'] == 'done'  # finished: nothing more, ever
        # Coverage: each touched session's revision and retired kinds; the global frontier; the typed answer.
        ws = store._working_store_row(A)
        assert ws['revision'] >= 1 and 'observation_inventoried' in ws['retired_kinds']
        assert ws['retired_through'] >= seqs['obs-1'][1] and ws['complete']['raw_events'] is False
        assert store._global_working_store()['compacted_through'] >= seqs['obs-1'][1]
        with pytest.raises(ValueError) as caught:
            store.raw(store.cursor(seqs['obs-1'][0]))
        assert error_code(caught.value) == EVENT_NOT_RETAINED
        page = store.replay(sid=A)
        assert page['retention']['complete']['raw_events'] is False
    finally:
        store.db.close()


def test_duplicates_walk_leaves_a_session_under_forget_alone(tmp_path):
    store = Store(tmp_path / 'state')
    try:
        floor, seqs = seed_duplicates(store)
        while store.drop_inventory_duplicates(floor, limit=250, skip=lambda sid: sid == B)['status'] != 'done':
            pass
        left = kinds_by_seq(store)
        assert all(seq in left for seq in seqs['obs-2'])  # B's rows are its forget's
        assert seqs['obs-1'][0] not in left
    finally:
        store.db.close()


def observation(store, observation_id, owner, generation=1):
    store.put('observations', '', {'observation_id': observation_id, 'status': 'stopped',
                                   'owner': {'backend': 'claude', 'session': owner, 'generation': generation}},
              observation_id)


def owners(store):
    return sorted(row[0] for row in store.db.execute(
        f"SELECT {store_module.OBSERVATION_OWNER} FROM observations WHERE sid=''") if row[0] is not None)


def test_observations_follow_their_session_by_owner_index(tmp_path):
    async def scenario():
        store = Store(tmp_path / 'state')
        try:
            assert store.observations_indexed
            plan = ' '.join(str(tuple(row)) for row in store.db.execute(
                "EXPLAIN QUERY PLAN DELETE FROM observations WHERE rowid IN (SELECT rowid FROM observations "
                f"WHERE sid='' AND {store_module.OBSERVATION_OWNER}=? LIMIT 64)", ('cc-' + A,)))
            assert 'observations_by_owner' in plan
            for n in range(5):
                observation(store, f'a-{n}', 'cc-' + A)
            observation(store, 'b-0', 'cc-' + B)
            store.put('sessions', A, {'native_uuid': A, 'execution_id': 'cc-' + A, 'generation': 1,
                                      'state': 'exited', 'owner': 'gone'})
            # Another writer's unreadable body stays insertable under the index, and is never anyone's to delete.
            store.db.execute("INSERT INTO observations VALUES ('', 'broken', 'not json')")
            store.db.commit()
            host = Host.__new__(Host)
            host.store, host.root = store, store.root
            host.supervisor = SimpleNamespace(clock=lambda: 1_796_571_000)
            host.changed, host.projector = asyncio.Event(), None
            host.forget_task, host.forget_job, host.forget_current = None, None, None
            host.forget_queue, host.forget_admitting = deque(), 0
            assert (await host.forget({'execution_ids': ['cc-' + A]}))['accepted'] == ['cc-' + A]
            await host.forget_task
            assert host.forget_status == 'complete'
            assert owners(store) == ['cc-' + B]  # A's rows went with A; B's stay
            assert store.db.execute("SELECT body FROM observations WHERE rid='broken'").fetchone()[0] == 'not json'
        finally:
            store.db.close()
    asyncio.run(scenario())


def maintenance_host(store, *, clock):
    host = Host.__new__(Host)
    host.store, host.root = store, store.root
    host.supervisor = SimpleNamespace(clock=lambda: clock[0])
    host.changed, host.projector, host.syncer, host.stopping = asyncio.Event(), None, None, False
    host.forget_queue, host.forget_current = deque(), None
    host.monotonic = lambda: 0.0
    host._n2_duplicates_done, host._n2_observations = False, None
    host._n2_recovery_after, host._n2_recovery_next = None, 0.0
    host.n2_counts = {'duplicates_removed': 0, 'observations_removed': 0, 'recoveries_removed': 0}
    return host


def recovery(store, rid, updated_at, **body):
    row = {'operation_id': rid, 'updated_at': updated_at, 'publication_enabled': True,
           'publication': {'status': 'confirmed'}, 'conductor_notices': {}, **body}
    store.put('observer_recoveries', '', row, rid)


def test_three_slices_through_maintenance_one_pass_and_thirty_days(tmp_path, monkeypatch):
    async def scenario():
        store = Store(tmp_path / 'state')
        try:
            floor, seqs = seed_duplicates(store)
            monkeypatch.setitem(store_module.INVENTORY_DUPLICATES_FLOOR, store.identity, floor)
            import claude_headless.host as host_module
            assert host_module.INVENTORY_DUPLICATES_FLOOR is store_module.INVENTORY_DUPLICATES_FLOOR
            # Piece 2's one pass: A was forgotten before N2 (its tombstone finished), B is live, C's forget is pending.
            C = '33333333-3333-4333-8333-333333333333'
            store.put('sessions', A, {'native_uuid': A, 'execution_id': 'cc-' + A, 'state': 'exited', 'owner': 'gone',
                                      'archived': {'at': 1, 'key': 'claude:cc-' + A, 'by': 'forget'}})
            store.put('sessions', B, {'native_uuid': B, 'execution_id': 'cc-' + B, 'state': 'running', 'owner': 'host'})
            store.put('sessions', C, {'native_uuid': C, 'execution_id': 'cc-' + C, 'state': 'exited', 'owner': 'gone',
                                      'archived': {'at': 1}, 'forget_pending': True})
            for n in range(450):
                observation(store, f'a-{n:03}', 'cc-' + A)
            observation(store, 'b-0', 'cc-' + B)
            observation(store, 'c-0', 'cc-' + C)
            observation(store, 'x-0', 'ses_opencode')
            # Piece 3: finished and old (goes), finished and recent (stays), open and old (stays: a notice is due).
            now = 1_796_600_000.0
            recovery(store, 'old-finished', now - 31 * DAY)
            recovery(store, 'recent-finished', now - 29 * DAY)
            recovery(store, 'old-open-notice', now - 40 * DAY,
                     conductor_notices={'[ap:PROG]': {'status': 'due', 'next_attempt_at': 0}})
            recovery(store, 'old-publication-pending', now - 40 * DAY, publication={'status': 'pending'})
            recovery(store, 'old-transition-ready', now - 40 * DAY,
                     transition={'service': {'state': 'ready'}, 'host_stop_intended': True})
            recovery(store, 'old-transition-open', now - 40 * DAY,
                     transition={'service': {'state': 'starting'}, 'host_stop_intended': True})
            clock = [now]
            host = maintenance_host(store, clock=clock)
            summary = {'duplicates_removed': 0, 'observations_removed': 0, 'recoveries_removed': 0}
            for _ in range(20):
                await host.maintain_once_slices(1.0, summary)
            assert host._n2_duplicates_done and store.inventory_duplicates_state()['done']
            left_events = kinds_by_seq(store)
            assert seqs['obs-2'][0] not in left_events and seqs['obs-2'][1] in left_events  # B: newest kept
            assert all(seq in left_events for seq in seqs['obs-1'])  # A's tombstone: its forget's rows, skipped
            assert owners(store) == ['cc-' + B, 'cc-' + C, 'ses_opencode']
            assert json.loads(store.db.execute(
                "SELECT value FROM meta WHERE key='observations_owner_pass'").fetchone()[0])['done'] is True
            left = sorted(row[0] for row in store.db.execute("SELECT rid FROM observer_recoveries WHERE sid=''"))
            assert left == ['old-open-notice', 'old-publication-pending', 'old-transition-open', 'recent-finished']
            assert summary['recoveries_removed'] == 2 and summary['observations_removed'] == 450
            # The pass is hourly: a day later the recent row is past 30 days and goes on the next pass.
            clock[0] = now + 2 * DAY
            host._n2_recovery_next = 0.0
            for _ in range(10):
                await host.maintain_once_slices(1.0, summary)
            assert 'recent-finished' not in [row[0] for row in store.db.execute('SELECT rid FROM observer_recoveries')]
            health = host.n2_health()
            assert health['duplicates']['done'] is True and health['duplicates']['floor'] == floor
        finally:
            store.db.close()
    asyncio.run(scenario())


def test_no_floor_no_walk(tmp_path):
    async def scenario():
        store = Store(tmp_path / 'state')
        try:
            floor, seqs = seed_duplicates(store)
            host = maintenance_host(store, clock=[0.0])
            await host.maintain_once_slices(1.0, {'duplicates_removed': 0, 'observations_removed': 0,
                                                  'recoveries_removed': 0})
            assert store.inventory_duplicates_state() is None
            assert all(seq in kinds_by_seq(store) for seq in seqs['obs-1'])
        finally:
            store.db.close()
    asyncio.run(scenario())
