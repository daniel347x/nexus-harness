"""Snapshot protocol and cost checks for the App's single Claude list follower."""
import scratch_settings  # noqa: F401
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import sys
import threading
import time
import uuid
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from claude_live import ClaudeFacade, LiveIndex, _ListRows
from claude_reader import ClaudeReader, ReaderError
from claude_headless import card_writer
from claude_headless.catalog.rules import in_window, program_of
from oc_history_settings import load
from universe import UniverseEvidence


NOW = 1_800_000_000.0


def row(number, *, manager=False, age=60, **fields):
    native = str(uuid.UUID(int=number + 1))
    return {'execution_id': 'cc-' + native, 'native_uuid': native, 'generation': 1,
            'role': 'Manager' if manager else 'worker', 'cwd': '/fixture',
            'state': 'ready' if manager else 'exited', 'owner': 'host' if manager else 'gone',
            'initialized': True, 'exit_code': None if manager else 0,
            'first_launched_at': NOW - age - number, 'last_activity_at': NOW - age,
            'pending_message_uuids': [], 'labels': {'title': f'Fixture row {number}'}, **fields}


class Host:
    METHODS = frozenset(('list', 'session', 'changes', 'health', 'program_activity'))

    def __init__(self, rows):
        self.rows = {r['execution_id']: deepcopy(r) for r in rows}
        self.version, self.store, self.process = 1, 'fixture', 1
        self.row_versions = {r['execution_id']: 1 for r in rows}
        self.changed, self.calls, self.offline = [], [], False

    def _card_row(self, record, version):
        rec = deepcopy(record)
        if rec.get('label'):
            rec['labels'] = {**(rec.get('labels') or {}), 'title': rec['label']}
        resident = 1 if rec.get('owner') == 'host' else 0
        c1 = card_writer.claude_card(rec, live=(resident, NOW - 30))
        return {
            'id': rec['execution_id'], 'native_uuid': rec['native_uuid'], 'generation': rec['generation'],
            'role': rec.get('role'), 'labels': deepcopy(rec.get('labels') or {}), 'card1': c1,
            'version': version, 'record_rowid': version, 'session_rowid': version,
            'resident': resident, 'settled_at': NOW - 30, 'writer': {'tick_age_ms': 10, 'stalled': False},
        }

    def put(self, record):
        self.version += 1
        self.rows[record['execution_id']] = deepcopy(record)
        self.row_versions[record['execution_id']] = self.version
        self.changed.append((self.version, deepcopy(record)))

    def call(self, method, **params):
        self.calls.append((method, params))
        if self.offline:
            raise OSError('Fixture host is offline')
        if method == 'health':
            return {'questions': 1, 'process_witness': self.process, 'list_window_days': 7,
                    'implemented': ['program_activity'], 'load': {'rows_behind_sets': 0}}
        if method == 'program_activity':
            return {'programs': [], 'as_of': NOW * 1000}
        if method == 'session':
            rec = self.rows.get(params['id'])
            row_body = (self._card_row(rec, self.row_versions.get(params['id'], self.version))
                        if rec is not None else None)
            return {'store': self.store, 'version': self.version, 'row': row_body,
                    'writer': {'tick_age_ms': 10, 'stalled': False}}
        if method == 'changes':
            wanted = set(params['ids']) if params.get('ids') is not None else None
            changed = [(n, r) for n, r in self.changed
                       if n > params['since'] and (wanted is None or r['execution_id'] in wanted)]
            part = changed[:params.get('limit', 100)]
            out_rows = ([self._card_row(r, n) for n, r in part] if params.get('fields') == 'card'
                        else deepcopy([r for _, r in part]))
            return {'store': self.store, 'version': part[-1][0] if len(part) < len(changed) else self.version,
                    'rows': out_rows, 'has_more': len(part) < len(changed),
                    'writer': {'tick_age_ms': 10, 'stalled': False}}
        if method == 'list':
            rows = list(self.rows.values())
            if params.get('role'):
                rows = [r for r in rows if r['role'] == params['role']]
            elif params.get('execution_ids') is not None or params.get('programs') is not None:
                rows = [r for r in rows if r['execution_id'] in params.get('execution_ids', ()) or
                        program_of(r) in params.get('programs', ())]
            elif params.get('live'):
                rows = [r for r in rows if r['owner'] == 'host']
            elif params.get('window_days'):
                rows = [r for r in rows if in_window(r, NOW - params['window_days'] * 86400)]
            return deepcopy(sorted(rows, key=lambda r: r['execution_id']))
        raise AssertionError(method)


@pytest.fixture
def setup(tmp_path):
    def create(rows=None):
        host = Host(rows or [row(1, manager=True), row(2)])
        clock = [NOW]
        settings = replace(load(), library_dir=str(tmp_path / 'library'), lock_dir=str(tmp_path / 'locks'))
        universe = UniverseEvidence(settings=settings, ledger=lambda: {})
        facade = ClaudeFacade(ClaudeReader([]), host, universe_state=universe, clock=lambda: clock[0])
        store = facade.claude_list
        store.autostart = False
        store.follow()
        assert store.snapshot is not None
        return facade, host, clock
    return create


def full(facade, **params):
    rows, cursor = [], None
    while True:
        answer = facade.sessions(storeRef=facade.store_ref, cursor=cursor, **params)
        rows.extend(answer['sessions'])
        if not answer['hasMore']:
            return rows, answer
        cursor = answer['nextCursor']


def test_persistent_rows_do_not_mutate_old_snapshots():
    original = _ListRows()
    current = original
    for n in range(1000):
        current = current.put(str(n), {'n': n})
    before = current
    current = current.put('500', {'n': 'changed'}).put('700', None)
    assert original.get('500') is None
    assert before.get('500') == {'n': 500}
    assert current.get('500') == {'n': 'changed'}
    assert before.get('700') == {'n': 700}
    assert current.get('700') is None
    assert len(list(current.items())) == 999


def test_lists_and_deltas_never_read_host_build_rows_or_take_history_lock(setup):
    facade, host, clock = setup()
    _, first = full(facade)
    calls = len(host.calls)
    with patch.object(facade, '_list_row', side_effect=AssertionError('Request built a row')):
        with facade.history_lock:
            result = []
            thread = threading.Thread(target=lambda: result.append(facade.sessions(
                storeRef=facade.store_ref, role='Manager', since=first['version'])))
            started = time.perf_counter()
            thread.start()
            thread.join(0.2)
            assert not thread.is_alive()
            assert time.perf_counter() - started < 0.2
        assert result[0]['delta'] is True
        assert len(host.calls) == calls
        assert full(facade)[0]
    assert len(host.calls) == calls


def test_delta_coalesces_changes_and_membership_removal_once(setup):
    facade, host, clock = setup()
    rows, first = full(facade)
    target = next(r for r in rows if r['role'] == 'worker')
    record = host.rows[target['executionId']]
    for title in ('First change', 'Second change'):
        record['labels']['title'] = title
        host.put(record)
        facade.claude_list.follow()
    delta = facade.sessions(storeRef=facade.store_ref, since=first['version'])
    assert delta['delta'] is True
    assert [(r['executionId'], r['title']) for r in delta['sessions']] == [(target['executionId'], 'Second change')]
    assert delta['removed'] == []
    record['last_activity_at'] = NOW - 100 * 86400
    record['first_launched_at'] = NOW - 101 * 86400
    host.put(record)
    facade.claude_list.follow()
    delta = facade.sessions(storeRef=facade.store_ref, since=first['version'])
    assert delta['sessions'] == []
    assert delta['removed'] == [target['executionId']]


def test_token_errors_foreign_expiration_and_oversized_deltas(setup):
    facade, host, clock = setup([row(n) for n in range(505)])
    _, first = full(facade)
    with pytest.raises(ReaderError) as error:
        facade.sessions(storeRef=facade.store_ref, since='not a token')
    assert error.value.code == 400
    assert facade.sessions(storeRef=facade.store_ref, since='foreign.0')['delta'] is False
    for record in list(host.rows.values()):
        record['labels']['title'] = 'Changed title'
        host.put(record)
    facade.claude_list.follow()
    assert facade.sessions(storeRef=facade.store_ref, since=first['version'])['delta'] is False
    clock[0] += 601
    facade.claude_list.request_view('week')
    facade.claude_list.follow()
    assert facade.sessions(storeRef=facade.store_ref, since=first['version'])['delta'] is False


def test_cursor_pins_snapshot_without_eight_walk_eviction_and_expires_from_last_use(setup):
    facade, host, clock = setup([row(n) for n in range(450)])
    starts = [facade.sessions(storeRef=facade.store_ref) for _ in range(12)]
    first = starts[0]
    assert len(first['sessions']) == 200
    token = first['nextCursor']
    changed = host.rows[first['sessions'][-1]['executionId']]
    changed['labels']['title'] = 'New version'
    host.put(changed)
    facade.claude_list.follow()
    facade.claude_list._state('not-answering')
    clock[0] += 119
    page = facade.sessions(storeRef=facade.store_ref, cursor=token)
    assert page['host']['state'] == 'not-answering'
    clock[0] += 119
    assert facade.sessions(storeRef=facade.store_ref, cursor=token)['sessions'] == page['sessions']
    clock[0] += 121
    with pytest.raises(ReaderError) as error:
        facade.sessions(storeRef=facade.store_ref, cursor=token)
    assert error.value.code == 409


def test_warm_restart_diffs_without_changing_instance_and_host_failure_keeps_rows(setup):
    facade, host, clock = setup()
    before, first = full(facade)
    host.offline = True
    facade.claude_list.follow()
    answer = facade.sessions(storeRef=facade.store_ref, since=first['version'])
    assert answer['host']['state'] == 'not-answering'
    assert answer['host']['rowsAsOf'] == NOW
    assert full(facade)[0] == before
    host.offline = False
    host.process += 1
    clock[0] += 11
    facade.claude_list.follow()
    answer = facade.sessions(storeRef=facade.store_ref, since=first['version'])
    assert answer['version'].split('.')[0] == first['version'].split('.')[0]
    assert answer['delta'] is True
    assert answer['removed'] == []
    assert answer['sessions'] == []
    host.store = 'different store'
    facade.claude_list.follow()
    assert facade.sessions(storeRef=facade.store_ref, since=first['version'])['delta'] is False


def test_elapsed_fields_do_not_change_rows_or_versions(setup):
    facade, host, clock = setup([row(1, settled_age_seconds=5)])
    _, first = full(facade)
    record = next(iter(host.rows.values()))
    record['settled_age_seconds'] = 50
    host.put(record)
    clock[0] += 1
    facade.claude_list.follow()
    answer = facade.sessions(storeRef=facade.store_ref, since=first['version'])
    assert answer['version'] == first['version']
    assert answer['sessions'] == []


def test_app_memory_activity_and_evicted_epoch_mark_rows_dirty(setup):
    facade, host, clock = setup()
    rows, first = full(facade)
    execution = rows[0]['executionId']
    idx = facade._index_live(execution)
    idx.status = 'complete'
    idx.activity[1] = {'state': 'thinking', 'thinkingTokens': 12}
    facade.claude_list.follow()
    answer = facade.sessions(storeRef=facade.store_ref, since=first['version'])
    changed = next(r for r in answer['sessions'] if r['executionId'] == execution)
    assert changed['fileEpoch'] == idx.epoch
    assert changed['liveState']['activity']['thinkingTokens'] == 12
    version = answer['version']
    with patch('claude_live.INDEX_FILES', 1):
        facade._index_live('cc-' + str(uuid.UUID(int=999)))
    facade.claude_list.follow()
    answer = facade.sessions(storeRef=facade.store_ref, since=version)
    changed = next(r for r in answer['sessions'] if r['executionId'] == execution)
    assert changed['fileEpoch'] is None
    assert changed['liveState']['activity']['thinkingTokens'] is None


def test_blocked_row_build_is_stalled_and_requests_stay_instant_for_30_seconds(setup):
    facade, host, clock = setup()
    _, first = full(facade)
    entered, release = threading.Event(), threading.Event()
    build = facade._list_row

    def blocked(*args, **kwargs):
        entered.set()
        release.wait(35)
        return build(*args, **kwargs)

    changed = next(iter(host.rows.values()))
    changed['labels']['title'] = 'A blocked build'
    host.put(changed)
    with patch.object(facade, '_list_row', side_effect=blocked):
        thread = threading.Thread(target=facade.claude_list.follow)
        thread.start()
        assert entered.wait(2)
        clock[0] += 11
        try:
            for _ in range(10):
                started = time.perf_counter()
                answer = facade.sessions(storeRef=facade.store_ref, since=first['version'])
                assert time.perf_counter() - started < 0.1
                assert answer['host']['state'] == 'stalled'
                time.sleep(3)
        finally:
            release.set()
            thread.join(2)


def test_full_pages_close_at_encoded_row_bytes(setup):
    facade, host, clock = setup([row(n) for n in range(10)])
    store = facade.claude_list
    with patch('claude_live.LIST_PAGE_BYTES', 5000):
        page = facade.sessions(storeRef=facade.store_ref)
        assert 0 < len(page['sessions']) < 10
        assert len(json.dumps(page['sessions'], ensure_ascii=False, separators=(',', ':')).encode()) <= 5000


def test_steady_delta_cost_is_independent_of_week_size(setup):
    samples = []
    for size in (3400, 34000):
        facade, host, clock = setup([row(n) for n in range(size)])
        _, first = full(facade)
        for record in list(host.rows.values())[:4]:
            record['labels']['title'] = 'A measured changed row'
            host.put(record)
        facade.claude_list.follow()
        # Time enough snapshot-only four-row deltas to measure the route's algorithm,
        # not the once-only fill or full-list sort.
        durations = []
        for _ in range(5):
            started = time.perf_counter()
            for _ in range(1000):
                answer = facade.sessions(storeRef=facade.store_ref, since=first['version'])
                assert answer['delta'] is True and len(answer['sessions']) == 4
            durations.append(time.perf_counter() - started)
        samples.append(min(durations))
    print('Four-row delta seconds per 1000 reads at week sizes 3400 and 34000:', samples)
    assert samples[1] <= samples[0] * 1.2, samples


def test_manager_answers_within_200_ms_during_a_ten_second_history_holder(setup):
    facade, host, clock = setup()
    _, first = full(facade)
    acquired, release = threading.Event(), threading.Event()

    def hold():
        with facade.history_lock:
            acquired.set()
            release.wait(10)

    thread = threading.Thread(target=hold)
    thread.start()
    assert acquired.wait(1)
    try:
        for _ in range(10):
            started = time.perf_counter()
            answer = facade.sessions(storeRef=facade.store_ref, role='Manager')
            assert time.perf_counter() - started < 0.2
            assert answer['sessions']
            time.sleep(1)
    finally:
        release.set()
        thread.join(1)


def test_wake_waits_for_one_follow_and_one_row_reads_are_indexed(setup):
    hidden = row(900, age=200 * 86400)
    facade, host, clock = setup([row(1, manager=True), hidden])
    _, first = full(facade)
    host.put({**host.rows[row(1, manager=True)['execution_id']], 'label': 'After a sleeping follower'})
    store = facade.claude_list
    store.autostart = True
    try:
        answer = facade.sessions(storeRef=facade.store_ref, since=first['version'])
        assert any(r['title'] == 'After a sleeping follower' for r in answer['sessions'])
        before = len(host.calls)
        answer = facade.sessions(executionId=hidden['execution_id'], view='all')
        assert [r['executionId'] for r in answer['sessions']] == [hidden['execution_id']]
        assert not answer['hasMore'] and answer['version']
        indexed = [p for m, p in host.calls[before:] if m == 'session']
        assert len(indexed) == 1 and indexed[0]['id'] == hidden['execution_id'] and indexed[0]['fields'] == 'card'
        assert 'all' not in store.asked
        missing = str(uuid.UUID(int=99999))
        assert facade.sessions(uuid=missing)['sessions'] == []
    finally:
        store.close()
        store.thread.join(2)


def test_failed_row_build_keeps_last_good_and_does_not_block_other_rows(setup):
    facade, host, clock = setup()
    rows, first = full(facade)
    failing = rows[0]['executionId']
    for record in host.rows.values():
        record['labels']['title'] = 'An updated row'
        host.put(record)
    build = facade._list_row

    def fail_one(record, *args):
        if record['execution_id'] == failing:
            raise ValueError('Fixture row build failure')
        return build(record, *args)

    with patch.object(facade, '_list_row', side_effect=fail_one):
        facade.claude_list.follow()
    answer = facade.sessions(storeRef=facade.store_ref, since=first['version'])
    assert len(answer['sessions']) == 1 and answer['sessions'][0]['executionId'] != failing
    current, _ = full(facade)
    assert next(r for r in current if r['executionId'] == failing)['title'] != 'An updated row'
    facade.claude_list.follow()
    current, _ = full(facade)
    assert all(r['title'] == 'An updated row' for r in current)


def test_an_app_membership_failure_is_not_reported_as_a_host_failure(setup):
    facade, host, clock = setup()
    _, first = full(facade)
    clock[0] += 11
    facade.claude_list.request_view('week')
    with patch.object(facade.claude_list, '_membership', side_effect=OSError('Fixture pins file failed')):
        facade.claude_list.follow()
    answer = facade.sessions(storeRef=facade.store_ref, since=first['version'])
    assert answer['host']['state'] == 'stalled'
    assert answer['host']['rowsAsOf'] == NOW


def test_all_view_sweep_releases_rows_orders_cursors_and_pinned_refs(setup):
    hidden = row(900, age=200 * 86400)
    facade, host, clock = setup([row(n) for n in range(250)] + [hidden])
    store = facade.claude_list
    store.request_view('all')
    store.follow()
    rows, last = full(facade, view='all')
    outside = next(r for r in rows if r['executionId'] == hidden['execution_id'])
    assert outside['sessionRef'] in store.pinned_refs
    assert store.cursors and store.orders
    clock[0] += 661
    store.request_view('week')
    store.follow()
    assert hidden['execution_id'] not in store.rows
    assert store.snapshot.rows.get(hidden['execution_id']) is None
    assert store.snapshot.records.get(hidden['execution_id']) is None
    assert hidden['execution_id'] not in store.encoded
    assert not store.cursors
    assert all(key[0] == store.snapshot.version for key in store.orders)
    assert outside['sessionRef'] not in store.pinned_refs


def test_manager_fill_publishes_before_the_week_and_refills_serve_the_old_snapshot(setup):
    existing, host, clock = setup()
    entered, release = threading.Event(), threading.Event()
    real = host.call

    def blocked(method, **params):
        if method == 'list' and 'window_days' in params:
            entered.set()
            release.wait(5)
        return real(method, **params)

    host.call = blocked
    facade = ClaudeFacade(ClaudeReader([]), host, universe_state=existing.universe, clock=lambda: clock[0])
    try:
        started = time.perf_counter()
        manager = facade.sessions(role='Manager')
        assert time.perf_counter() - started < 0.2
        assert manager['sessions'] and manager['host']['state'] == 'filling'
        assert entered.wait(1)
        release.set()
        week = facade.sessions(storeRef=facade.store_ref)
        assert week['sessions']
        _, first = full(facade)
        before = full(facade)[0]
        entered.clear()
        release.clear()
        host.process += 1
        clock[0] += 11
        thread = threading.Thread(target=facade.claude_list.follow)
        thread.start()
        assert entered.wait(2)
        started = time.perf_counter()
        answer = facade.sessions(storeRef=facade.store_ref, since=first['version'])
        assert time.perf_counter() - started < 0.1
        assert answer['delta'] is True and answer['host']['state'] == 'filling'
        assert full(facade)[0] == before
        release.set()
        thread.join(2)
        answer = facade.sessions(storeRef=facade.store_ref, since=first['version'])
        assert answer['delta'] is True and answer['removed'] == []
        assert answer['version'].split('.')[0] == first['version'].split('.')[0]
    finally:
        release.set()
        facade.claude_list.close()
        facade.claude_list.thread.join(2)


def test_opencode_activity_inside_one_window_does_not_recompute_week_membership(setup):
    facade, host, clock = setup()
    import universe
    facade.universe.publish('opencode', [{'key': 'opencode:ses_fixture', 'last_at': (NOW - 60) * 1000}])
    facade.claude_list.follow()
    with patch.object(universe, 'universe', wraps=universe.universe) as project:
        facade.universe.publish('opencode', [{'key': 'opencode:ses_fixture', 'last_at': (NOW - 30) * 1000}])
        facade.claude_list.follow()
        project.assert_not_called()


def test_cursors_of_different_views_pin_all_their_row_refs_during_lru_pressure(setup):
    with patch('claude_live.HANDLE_LIMIT', 5):
        facade, host, clock = setup([row(n, manager=n < 201) for n in range(402)])
        manager = facade.sessions(storeRef=facade.store_ref, role='Manager')
        week = facade.sessions(storeRef=facade.store_ref)
        assert manager['nextCursor'] and week['nextCursor']
        old_snapshot = facade.claude_list.snapshot
        removed_refs = []
        for record in host.rows.values():
            if record['role'] != 'Manager':
                removed_refs.append(old_snapshot.rows.get(record['execution_id'])['sessionRef'])
                record.update(first_launched_at=NOW - 201 * 86400, last_activity_at=NOW - 200 * 86400)
                host.put(record)
        clock[0] += 61
        facade.claude_list.request_view('week')
        facade.claude_list.follow()
        assert all(facade._has_live(ref) for ref in removed_refs)
        tail = facade.sessions(storeRef=facade.store_ref, cursor=week['nextCursor'])
        assert any(r['role'] != 'Manager' for r in tail['sessions'])


def test_a_new_model_window_rebuilds_rows_using_the_known_window_fallback(setup):
    reader = row(1, last_completed_model_call={'generation': 1, 'model': 'fixture-model',
                 'usage': {'input_tokens': 100, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0},
                 'measured_at': NOW}, context_windows={})
    source = row(2)
    facade, host, clock = setup([reader, source])
    rows, first = full(facade)
    assert next(r for r in rows if r['executionId'] == reader['execution_id'])['lastContext']['window'] is None
    source['context_windows'] = {'fixture-model': 1_000_000}
    host.put(source)
    facade.claude_list.follow()
    delta = facade.sessions(storeRef=facade.store_ref, since=first['version'])
    updated = next(r for r in delta['sessions'] if r['executionId'] == reader['execution_id'])
    assert updated['lastContext']['window'] == 1_000_000


def test_a_request_restarts_a_dead_follower(setup):
    facade, host, clock = setup()
    _, first = full(facade)
    old = threading.Thread(target=lambda: None)
    old.start()
    old.join()
    store = facade.claude_list
    store.thread, store.autostart, store.sleeping = old, True, True
    changed = next(iter(host.rows.values()))
    changed['label'] = 'After the follower restarted'
    host.put(changed)
    try:
        delta = facade.sessions(storeRef=facade.store_ref, since=first['version'])
        assert store.thread is not old and store.thread.is_alive()
        assert any(r['title'] == 'After the follower restarted' for r in delta['sessions'])
    finally:
        store.close()
        store.thread.join(2)


def test_a_new_managers_row_read_is_answered_inside_a_slow_lap(setup):
    """2026-12-06 19:51 EST: under a CPU-starved App one follower lap took minutes, and a new Manager's row read,
    queued on the follower, waited for its lap, so every 12 s read failed. Since P3 W2.6 the asking request reads the
    row itself (the lookup lane): with one lap held in Meta's minute placement the read is answered while the lap is
    still held, and the follower's next lap takes the row into its snapshot."""
    facade, host, clock = setup()
    store = facade.claude_list
    full(facade)
    manager = row(3, manager=True)
    host.rows[manager['execution_id']] = deepcopy(manager)  # launched after this lap drained the changes
    in_places, release_places = threading.Event(), threading.Event()

    def slow_places(ids):
        in_places.set()
        release_places.wait(20)
        return {}

    facade.places = slow_places
    clock[0] += 60  # a new minute: the lap places every held row through Meta first
    lap = threading.Thread(target=store.follow)
    answers = []
    asker = threading.Thread(target=lambda: answers.append(facade.sessions(executionId=manager['execution_id'])),
                             daemon=True)
    lap.start()
    try:
        assert in_places.wait(5)
        store.thread, store.autostart, store.sleeping = lap, True, False  # this lap is the follower
        asker.start()
        asker.join(5)
        assert answers, 'the row read waited for the lap'
        assert [r['executionId'] for r in answers[0]['sessions']] == [manager['execution_id']]
        assert lap.is_alive()  # answered while the slow lap is still held
    finally:
        store.autostart = False
        release_places.set()
        lap.join(5)
        asker.join(15)
    assert not lap.is_alive()
    store.follow()  # the next lap drains the lookup row into its build
    assert store.snapshot.rows.get(manager['execution_id']) is not None
