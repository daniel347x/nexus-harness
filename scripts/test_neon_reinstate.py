import history_trim as t
"""P4 rev 2.8 §6.1 N1.3 (the events cleanup [ap:AK9X3T]): the host's side of a Neon restore, in pages.

Store fixtures only: no live host, no ``agy`` process, no real Antigravity store (``Path.home()`` points at a temporary
home holding a fixture native store, and its tree is checked unchanged). An execution with rows of every kind is
exported through P1's ``export_original`` pages, forgotten (N1.2), and put back through ``Host.reinstate``'s pages and
commit; History's own restore caller drives the same verb. Covers the live answer, the pending refusal, the page
bounds, a half restore nobody can read as a live conversation, and a restore that stops halfway, by a new restore or a
host start, removed by the forget's deleter so the restore can start again.
"""
import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from claude_headless import agy_reads
from claude_headless.agy_lifecycle import FORGOTTEN_BLOCKER, agy_attach_blockers, agy_fork_blockers
from claude_headless.errors import EVENT_NOT_RETAINED, EXECUTION_NOT_FOUND, LIMIT_TOO_LARGE, error_code, error_extra
from claude_headless.store import Store
from test_neon_forget import CONV, EID, UID, closed_record, history_forgotten, host_for, native_store, tree

OTHER_UID = '55555555-5555-4555-8555-555555555555'
NATIVE_STEPS = 5
EVENTS = 7
TABLES = ('agy_records', 'agy_events', 'agy_versions', 'agy_cards', 'agy_backfill', 'agy_event_order', 'agy_meta')


@pytest.fixture(autouse=True)
def fixture_home(tmp_path, monkeypatch):
    """Every ``~`` here is a temporary home: nothing can reach Dan's ``~/.gemini``."""
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    return home


def seed(store, record):
    """One closed execution with several rows of every kind (five native steps), seven events and its card."""
    uid, generation = record['host_uuid'], record['generation']
    store.agy_put('execution', uid, record)
    for kind in ('receipt', 'control', 'hook', 'hook_sha', 'call', 'result', 'batch', 'source'):
        for key in ('a', 'b'):
            body = ({'kind': kind, 'state': 'delivered', 'result_id': key, 'required': False} if kind == 'result'
                    else {'kind': kind, 'key': key, 'text': 'é ✓'})
            store.agy_put(kind, uid, body, key)
    for step in range(NATIVE_STEPS):
        store.agy_put('native', uid, {'kind': 'native', 'generation': generation, 'native_session_id': record[
            'native_session_id'], 'status': 'DONE', 'created_at': f'2026-12-07T10:00:0{step}Z', 'normalized': {
                'step_index': step, 'cursor': str(step + 1), 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
                'content_texts': [f'step {step}']}}, f'step-{step}')
    for n in range(EVENTS):
        store.agy_event(uid, generation, f'event {n}', {'n': n, 'list': [n, None, 'x']}, at=100 + n)
    body = agy_reads.card_body(agy_reads.StoredRecords(store.db), store.agy_get('execution', uid))
    with store.batch():
        store._agy_publish(uid, body)


def original(store, eid=EID):
    """What History's original holds: ``export_original``'s pages to the end, under one cut."""
    record, rows, cuts = None, {'records': [], 'events': []}, set()
    for part in ('records', 'events'):
        after = None
        while True:
            page = agy_reads.export_original_page(store.db, eid, part, after, limit=5)
            record = record or page.get('record')
            rows[part] += page['rows']
            cuts.add(json.dumps(page['cut'], sort_keys=True))
            if not page['has_more']:
                break
            after = page['next_after']
    assert len(cuts) == 1
    records = [row for row in rows['records'] if not (row['kind'] == 'execution' and row['record_key'] == '')]
    return record, records, rows['events']


def chunks(rows, size):
    return [rows[i:i + size] for i in range(0, len(rows), size)] or [[]]


def snapshot(store):
    return {table: sorted(map(tuple, store.db.execute(f'SELECT * FROM {table}'))) for table in TABLES}


def restored_rows(store, uid=UID):
    records = [(r[0], r[1], json.loads(r[2])) for r in store.db.execute(
        "SELECT kind, record_key, body FROM agy_records WHERE host_uuid=? AND NOT (kind='execution' AND "
        "record_key='') ORDER BY kind, record_key", (uid,))]
    events = [tuple(r) for r in store.db.execute(
        'SELECT seq, generation, time, kind, body FROM agy_events WHERE host_uuid=? ORDER BY seq', (uid,))]
    return records, events


def events_high(store):
    row = store.db.execute("SELECT seq FROM sqlite_sequence WHERE name='agy_events'").fetchone()
    return row[0] if row else 0


async def forgotten_store(tmp_path):
    """A store whose execution was exported, then forgotten to completion (N1.2)."""
    store = Store(tmp_path / 'state')
    native = native_store(tmp_path)
    seed(store, closed_record(store))
    store.agy_event(OTHER_UID, 1, 'another execution', {}, at=50)
    exported = original(store)
    host = host_for(store, native)
    assert (await host.forget({'execution_ids': [EID]}))['accepted'] == [EID]
    await host.forget_task
    assert 'pending' not in store.agy_get('execution', UID)['forgotten']
    assert restored_rows(store) == ([], [])
    return store, native, host, exported


def send_pages(host, records, events, records_size=4, events_size=3):
    answers = []
    for page in chunks(records, records_size) if records else []:
        answers.append(host.reinstate({'execution_id': EID, 'part': 'records', 'rows': page}))
    for page in chunks(events, events_size) if events else []:
        answers.append(host.reinstate({'execution_id': EID, 'part': 'events', 'rows': page}))
    return answers


def assert_unreadable_as_live(store):
    """A half restore is never readable as a live conversation: every range read answers the typed refusal, the card
    and History read the tombstone, no resume, load or fork may start, and no derived row is owed."""
    for operation in ('events', 'inputs', 'turn_reply'):
        with pytest.raises(ValueError) as caught:
            agy_reads.answer(store.db, operation, execution_id=EID)
        assert error_code(caught.value) == EVENT_NOT_RETAINED
        assert error_extra(caught.value)['reason'] == 'conversation_forgotten'
    tomb = store.agy_get('execution', UID)
    assert agy_attach_blockers(tomb, None, {}) == [FORGOTTEN_BLOCKER] and agy_fork_blockers(tomb) == [FORGOTTEN_BLOCKER]
    assert history_forgotten(store) == 'complete'
    assert UID not in agy_reads.marked(store.db, 10) and UID not in agy_reads.unordered(store.db, 10)
    assert store.db.execute('SELECT COUNT(*) FROM agy_event_order WHERE host_uuid=?', (UID,)).fetchone()[0] == 0


def rebuild_derived(store):
    """P1's publisher and backfill, by hand: the card from the restored records, then the kept order."""
    with store.batch():
        store._agy_publish(UID, agy_reads.card_body(agy_reads.StoredRecords(store.db), store.agy_get('execution', UID)))
    state = store.agy_order_rebuild(UID, plan=agy_reads.order_plan(store.db, UID))
    for _ in range(10):
        if state == 'flipped':
            break
        state = store.agy_order_rebuild(UID)
    assert state == 'flipped'


def test_paged_reinstate_puts_the_original_back_and_the_derived_rows_are_rebuilt(tmp_path):
    async def scenario():
        store, native, host, (record, records, events) = await forgotten_store(tmp_path)
        try:
            native_before = tree(native)
            store.agy_event(OTHER_UID, 1, 'a later write elsewhere', {}, at=60)
            high = events_high(store)
            answers = send_pages(host, records, events)
            # Pages, never one packet: each answers this restore's running totals.
            assert answers[0] == {'reinstated': False, 'reinstating': True, 'from': 'tombstone', 'part': 'records',
                                  'rows': 4, 'restored': {'records': 4, 'events': 0}}
            assert answers[-1]['restored'] == {'records': len(records), 'events': EVENTS}
            assert len(answers) == len(chunks(records, 4)) + len(chunks(events, 3))
            # The first page marked the tombstone and republished its card; the mark is all that changed on it.
            tomb = store.agy_get('execution', UID)
            assert tomb['forgotten']['reinstating'] == {'at': 1_796_571_000.0}
            assert 'pending' not in tomb['forgotten'] and tomb['forgotten']['native'] == {'conversation': CONV}
            version, _ = agy_reads.version_of(store.db, UID)
            card_version, card = agy_reads.stored_card(store.db, UID)
            assert card_version == version and card['forgotten']['reinstating'] == {'at': 1_796_571_000.0}
            assert_unreadable_as_live(store)
            # The rows are the original's; events at new numbers past every seq ever used, in their seq order.
            got_records, got_events = restored_rows(store)
            assert got_records == [(r['kind'], r['record_key'], r['body']) for r in records]
            assert got_events[0][0] > high and [e[0] for e in got_events] == sorted(e[0] for e in got_events)
            assert [(g, t, k, json.loads(b)) for _, g, t, k, b in got_events] == [
                (e['generation'], e['time'], e['kind'], e['body']) for e in events]

            commit = host.reinstate({'execution_id': EID, 'commit': {'record': record}})
            assert commit == {'reinstated': True, 'from': 'tombstone', 'run_dir': record['run_dir'],
                              'native_session_id': CONV}
            assert store.agy_get('execution', UID) == record and 'forgotten' not in record
            assert tuple(store.db.execute('SELECT card, ordered, forgotten FROM agy_backfill WHERE host_uuid=?',
                                          (UID,)).fetchone()) == (0, 0, 0)
            assert UID in agy_reads.marked(store.db, 10) and UID in agy_reads.unordered(store.db, 10)
            assert history_forgotten(store) is None  # the tombstone card is stale now: no longer forgotten
            assert host.neon_reinstates == {}
            # Nothing derived came from the original: P1's publisher and backfill rebuild the card and the order.
            rebuild_derived(store)
            assert store.db.execute('SELECT COUNT(*) FROM agy_event_order WHERE host_uuid=?',
                                    (UID,)).fetchone()[0] == NATIVE_STEPS
            page = agy_reads.answer(store.db, 'events', execution_id=EID)
            assert page['total'] == NATIVE_STEPS
            assert [row['text'] for row in page['rows']] == [f'step {n}' for n in range(NATIVE_STEPS)]
            assert agy_reads.closed_with_proof(store.db, UID)
            # The restored execution exports as it was exported (its events renumbered, nothing else).
            again = original(store)
            assert again[0] == record and again[1] == records
            assert [{k: v for k, v in e.items() if k != 'seq'} for e in again[2]] == [
                {k: v for k, v in e.items() if k != 'seq'} for e in events]
            # A commit sent again (its reply lost) meets a live execution: told so, nothing written.
            before = snapshot(store)
            assert host.reinstate({'execution_id': EID, 'commit': {'record': record}}) == {
                'reinstated': False, 'from': 'live', 'run_dir': record['run_dir'], 'native_session_id': CONV}
            assert snapshot(store) == before
            assert tree(native) == native_before  # nothing under ~/.gemini is deleted or written
        finally:
            store.db.close()
    asyncio.run(scenario())


def test_live_execution_is_left_alone_and_refusals_write_nothing(tmp_path):
    async def scenario():
        store = Store(tmp_path / 'state')
        try:
            native = native_store(tmp_path)
            native_before = tree(native)
            seed(store, closed_record(store))
            record, records, events = original(store)
            host = host_for(store, native)
            before = snapshot(store)
            # Not forgotten: answered from 'live', pages and commit alike, and nothing is written.
            live = {'reinstated': False, 'from': 'live', 'run_dir': record['run_dir'], 'native_session_id': CONV}
            assert host.reinstate({'execution_id': EID, 'part': 'records', 'rows': records[:3]}) == live
            assert host.reinstate({'execution_id': EID, 'commit': {'record': record}}) == live
            assert snapshot(store) == before
            # An execution the host does not hold.
            with pytest.raises(ValueError) as caught:
                host.reinstate({'execution_id': 'agy-66666666-6666-4666-8666-666666666666', 'part': 'records',
                                'rows': []})
            assert error_code(caught.value) == EXECUTION_NOT_FOUND
            # A forget still pending is refused.
            host.queue_forget = lambda sid: 'job'
            assert (await host.forget({'execution_ids': [EID]}))['accepted'] == [EID]
            pending = snapshot(store)
            for params in ({'execution_id': EID, 'part': 'records', 'rows': records[:3]},
                           {'execution_id': EID, 'commit': {'record': record}}):
                with pytest.raises(ValueError, match='still removing'):
                    host.reinstate(params)
            assert snapshot(store) == pending
            assert tree(native) == native_before
        finally:
            store.db.close()
    asyncio.run(scenario())


def test_one_packet_and_malformed_pages_are_refused_before_any_write(tmp_path):
    async def scenario():
        store, native, host, (record, records, events) = await forgotten_store(tmp_path)
        try:
            before = snapshot(store)
            event = dict(events[0])
            big = 'x' * (600 * 1024)
            refusals = [
                # one packet (the Claude form, or everything at once) is never Neon's
                ({'execution_id': EID, 'record': record, 'transcript_path': None}, None),
                ({'execution_id': EID, 'part': 'records', 'rows': records, 'commit': {'record': record}}, None),
                ({'execution_id': EID, 'part': 'cards', 'rows': []}, None),
                ({'execution_id': EID, 'commit': record}, None),
                ({'execution_id': 'agy-not-a-uuid', 'part': 'records', 'rows': []}, None),
                # at most 200 rows and 1 MiB a page
                ({'execution_id': EID, 'part': 'events', 'rows': [
                    {**event, 'seq': n + 1} for n in range(201)]}, LIMIT_TOO_LARGE),
                ({'execution_id': EID, 'part': 'events', 'rows': [
                    {**event, 'seq': 1, 'body': big}, {**event, 'seq': 2, 'body': big}]}, LIMIT_TOO_LARGE),
                # P1 §5.3's shapes, the execution row only in the commit, the original's order
                ({'execution_id': EID, 'part': 'records', 'rows': [{**records[0], 'extra': 1}]}, None),
                ({'execution_id': EID, 'part': 'records', 'rows': [
                    {'kind': 'execution', 'record_key': '', 'body': record}]}, None),
                ({'execution_id': EID, 'part': 'records', 'rows': [{**records[0], 'kind': 'agy_cards'}]}, None),
                ({'execution_id': EID, 'part': 'records', 'rows': [records[1], records[0]]}, None),
                ({'execution_id': EID, 'part': 'events', 'rows': [events[1], events[0]]}, None),
                ({'execution_id': EID, 'part': 'events', 'rows': [{**event, 'seq': '1'}]}, None),
                # a commit whose record is another execution's, and a commit with no restore in progress
                ({'execution_id': EID, 'commit': {'record': {**record, 'host_uuid': OTHER_UID}}}, None),
                ({'execution_id': EID, 'commit': {'record': record}}, None),
            ]
            for params, code in refusals:
                with pytest.raises(ValueError) as caught:
                    host.reinstate(params)
                assert error_code(caught.value) == code, params
                assert snapshot(store) == before
            assert host.neon_reinstates == {} and not host.forget_queue
            # A single row larger than 1 MiB is a page by itself, whole.
            answer = host.reinstate({'execution_id': EID, 'part': 'events', 'rows': [
                {**event, 'body': 'y' * ((1 << 20) + 10)}]})
            assert answer['restored'] == {'records': 0, 'events': 1}
            assert 'reinstating' in store.agy_get('execution', UID)['forgotten']
        finally:
            store.db.close()
    asyncio.run(scenario())


def test_a_restore_that_stops_halfway_is_removed_and_starts_again(tmp_path):
    """A new restore that meets the mark (its first page again, or records after events) hands the half restore to
    the forget's deleter and is refused; the deleter removes its rows in batches and clears the mark, the tombstone
    card is republished, and the restore then starts again from its first page and commits whole."""
    async def scenario():
        store, native, host, (record, records, events) = await forgotten_store(tmp_path)
        try:
            native_before = tree(native)
            tomb_before = store.agy_get('execution', UID)
            first = chunks(records, 4)
            # Its first page sent again mid-records; then a records page after events.
            for sent_events, start_again in ((0, {'execution_id': EID, 'part': 'records', 'rows': first[0]}),
                                             (3, {'execution_id': EID, 'part': 'records', 'rows': first[-1]})):
                send_pages(host, records[:8], events[:sent_events])
                assert restored_rows(store) != ([], [])
                with pytest.raises(ValueError, match='restore again from the first page'):
                    host.reinstate(start_again)
                assert host.neon_reinstates == {}
                # Meanwhile every page and the commit are refused, and nothing is written.
                with pytest.raises(ValueError, match='stopped before its commit'):
                    host.reinstate({'execution_id': EID, 'commit': {'record': record}})
                await host.forget_task
                assert host.forget_failed == []
                assert restored_rows(store) == ([], [])
                tomb = store.agy_get('execution', UID)
                assert tomb == tomb_before and 'reinstating' not in tomb['forgotten']
                version, _ = agy_reads.version_of(store.db, UID)
                card_version, card = agy_reads.stored_card(store.db, UID)
                assert card_version == version and 'reinstating' not in card['forgotten']
                assert history_forgotten(store) == 'complete'
                assert store.agy_reinstating() == []
            send_pages(host, records, events)
            assert host.reinstate({'execution_id': EID, 'commit': {'record': record}})['reinstated'] is True
            rebuild_derived(store)
            again = original(store)
            assert again[0] == record and again[1] == records and len(again[2]) == EVENTS
            assert tree(native) == native_before
        finally:
            store.db.close()
    asyncio.run(scenario())


def test_a_host_start_meets_the_mark_and_removes_the_half_restore(tmp_path):
    """A host start between pages: the restore in progress lived in the old process. A page or a commit that meets the
    mark is refused; the start's resume hands it to the forget's deleter; a commit after that has no restore to commit,
    so a restore cut short by a restart is never lifted half-restored."""
    async def scenario():
        store, native, host, (record, records, events) = await forgotten_store(tmp_path)
        try:
            native_before = tree(native)
            send_pages(host, records, events[:3])
            store.db.close()
            store = Store(tmp_path / 'state')
            assert store.agy_reinstating() == [UID]
            restarted = host_for(store, native)
            restarted.cards_where = lambda condition: []
            restarted.resume_forgets()
            assert list(restarted.forget_queue) == [EID]
            with pytest.raises(ValueError, match='stopped before its commit'):
                restarted.reinstate({'execution_id': EID, 'part': 'events', 'rows': events[3:]})
            with pytest.raises(ValueError, match='stopped before its commit'):
                restarted.reinstate({'execution_id': EID, 'commit': {'record': record}})
            assert list(restarted.forget_queue) == [EID]  # one deleter for it, never two
            await restarted.forget_task
            assert restarted.forget_failed == [] and restarted.forget_status == 'complete'
            assert restored_rows(store) == ([], []) and store.agy_reinstating() == []
            with pytest.raises(ValueError, match='no restore is in progress'):
                restarted.reinstate({'execution_id': EID, 'commit': {'record': record}})
            assert 'forgotten' in store.agy_get('execution', UID)
            assert tree(native) == native_before
        finally:
            store.db.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('empty_original', [False, True])
def test_history_restore_caller_drives_the_paged_verb(tmp_path, empty_original):
    """History's own caller (``t.NeonTrim._restore_antigravity``, on main) against the real host verb: it puts the run
    folder back, sends the original's rows in pages and the commit, and reads the lifted card. The fixture original
    holds no native file, so nothing under ``~/.gemini`` is written; resumability is not measured here."""
    import oc_history

    async def scenario():
        store = Store(tmp_path / 'state')
        try:
            native = native_store(tmp_path)
            native_before = tree(native)
            record = closed_record(store)
            if empty_original:
                store.agy_put('execution', UID, record)
                with store.batch():
                    store._agy_publish(UID, agy_reads.card_body(agy_reads.StoredRecords(store.db), record))
            else:
                seed(store, record)
            run_file = Path(record['run_dir']) / 'capture.jsonl'
            member = 'run/' + run_file.relative_to(store.root / 'antigravity').as_posix()
            data = run_file.read_bytes()
            exported, records, events = original(store)
            host = host_for(store, native)
            assert (await host.forget({'execution_ids': [EID]}))['accepted'] == [EID]
            await host.forget_task
            assert not run_file.exists()

            class Door:
                calls = []
                reinstates = []

                def call(self, method, wait=False, **params):
                    self.calls.append(method)
                    if method == 'health':
                        return {'implemented': ['forget', 'forget_neon', 'reinstate'], 'state_root': str(store.root),
                                'antigravity_operations': ['card', 'state']}
                    if method == 'antigravity':
                        return agy_reads.answer(store.db, **params)
                    assert method == 'reinstate'
                    self.reinstates.append(params)
                    return host.reinstate(params)

            item = {}
            the_original = {'manifest': {'id': EID, 'witnesses': []}, 'members': {member: data},
                            'mtimes': {member: time.time()}, 'record': exported,
                            'records': [{'kind': 'execution', 'record_key': '', 'body': exported}, *records],
                            'events': events, 'run_folder': True, 'native_files': []}
            t.NeonTrim._restore_antigravity(the_original, SimpleNamespace(antigravity_root=native), Door(), item)
            assert item['outcome'] == 'restored', item
            assert item['host'] == {'reinstated': True, 'from': 'tombstone', 'run_dir': record['run_dir'],
                                    'native_session_id': CONV}
            if empty_original:
                assert records == events == []
                assert Door.reinstates == [
                    {'execution_id': EID, 'part': 'records', 'rows': []},
                    {'execution_id': EID, 'commit': {'record': exported}},
                ]
            else:
                assert Door.calls.count('reinstate') == 3  # one records page, one events page, the commit
            assert host.neon_reinstates == {}
            assert restored_rows(store)[0] == [(r['kind'], r['record_key'], r['body']) for r in records]
            assert run_file.read_bytes() == data
            assert store.agy_get('execution', UID) == exported
            assert tree(native) == native_before
        finally:
            store.db.close()
    asyncio.run(scenario())
