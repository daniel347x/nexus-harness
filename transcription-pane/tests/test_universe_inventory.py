"""Bounded source reads, independent evidence, old services and uncapped catch-up."""
import scratch_settings
import copy
from dataclasses import replace
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.parse import parse_qs, urlsplit
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from universe import UniverseEvidence
from oc_history_settings import load
from oc_pins import SessionPins
from claude_headless.host import list_view, program_activity
from claude_reader import ClaudeReader, ReaderError
from claude_live import HOST_INVENTORY_PAGE, ClaudeFacade, PaneHostClient
from unittest.mock import patch
from opencode_programs import OpenCodePrograms

NOW = 1_800_000_000.0
DAY = 86400


def record(n, days=200, core=None, *, role='worker', live=False, **extra):
    native = str(uuid.UUID(int=n))
    row = {'native_uuid': native, 'execution_id': 'cc-' + native, 'generation': 1, 'cwd': '/fixture',
           'role': role, 'state': 'ready' if live else 'exited', 'owner': 'host' if live else 'gone',
           'last_activity_at': NOW - days * DAY, 'first_launched_at': NOW - days * DAY, **extra}
    if core:
        row['program'] = '[ap:' + core + ']'
    return row


class FakeHost:
    def __init__(self, records, *, old=False, advertised=True):
        self.records, self.old, self.advertised = records, old, advertised
        self.calls = []

    def call(self, method, **params):
        self.calls.append((method, dict(params)))
        if method == 'health':
            return {'implemented': ['list', 'state'] + (['program_activity'] if self.advertised else []),
                    'list_window_days': 14}
        if method == 'program_activity':
            if self.old:
                raise ValueError('unknown method')
            return program_activity([(r['native_uuid'], r, '{}') for r in self.records], params, now=NOW)
        if method == 'list':
            if self.old:
                params = {k: v for k, v in params.items() if k not in ('programs', 'live')}
            return copy.deepcopy(list_view(self.records, params, now=NOW))
        if method == 'state':
            return copy.deepcopy(next(r for r in self.records if r['execution_id'] == params['execution_id']))
        raise AssertionError('unexpected host read: ' + method)


def session(n, days=200, core=None, parent=None, *, idle_days=None):
    row = {'id': 'ses_' + str(n).zfill(12), 'title': 'session ' + str(n), 'agent': 'worker',
           'time': {'created': (NOW - days * DAY) * 1000, 'updated': (NOW - days * DAY) * 1000,
                    'idle': (NOW - (days if idle_days is None else idle_days) * DAY) * 1000}}
    if core:
        row['metadata'] = {'kind': 'worker', 'program': '[ap:' + core + ']'}
    if parent:
        row['parentID'] = parent
    return row


class FakeOpenCode:
    def __init__(self, sessions, busy=()):
        self.sessions, self.busy, self.calls = sessions, set(busy), []

    def __call__(self, path, timeout):
        self.calls.append(path)
        if path == '/api/session/active':
            return {'data': {sid: {'type': 'busy'} for sid in self.busy}}
        query = parse_qs(urlsplit(path).query)
        start = int(query.get('cursor', ['0'])[0])
        ordered = sorted(self.sessions, key=lambda s: s['time']['updated'], reverse=True)
        page = ordered[start:start + 500]
        next_at = start + len(page)
        return {'data': copy.deepcopy(page), 'cursor': {'next': str(next_at) if next_at < len(ordered) else None}}


class Inventory(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.now = [NOW]
        settings = replace(load(), library_dir=str(Path(self.scratch.name) / 'library'),
                           lock_dir=str(Path(self.scratch.name) / 'locks'))
        self.seals = {}
        self.evidence = UniverseEvidence(settings=settings, ledger=lambda: self.seals)

    def facade(self, host, *, spawn=lambda work: work()):
        return ClaudeFacade(ClaudeReader([{'id': 'fixture', 'root': self.scratch.name}]), host,
                            universe_state=self.evidence, clock=lambda: self.now[0], spawn=spawn)

    def all_rows(self, facade, view='week', **args):
        rows, cursor = [], None
        while True:
            page = facade.sessions(cursor=cursor, storeRef=facade.store_ref, view=view, **args)
            rows.extend(page['sessions'])
            cursor = page['nextCursor']
            if not cursor:
                return rows

    def test_window_and_selectors_are_separate_whole_cross_backend_units(self):
        old = record(1, core='ABC123', role='conductor')
        host = FakeHost([old, record(2, days=1, core='SEALED'), record(3, days=200)])
        self.seals['SEALED'] = {}
        self.evidence.publish('opencode', [{'key': 'opencode:ses_worker', 'program': 'ABC123', 'last_at': NOW * 1000}])
        facade = self.facade(host)
        self.assertEqual({r['executionId'] for r in self.all_rows(facade)},
                         {old['execution_id'], host.records[1]['execution_id']})
        lists = [p for m, p in host.calls if m == 'list']
        self.assertEqual(lists[0], {'summary': True, 'window_days': 7, 'paged': True, 'cursor': None})
        self.assertTrue(any('ABC123' in p.get('programs', []) for p in lists))
        self.assertTrue(all(not p.get('all') and not ('window_days' in p and ('programs' in p or 'execution_ids' in p)) for p in lists))

    def test_c_uses_one_slow_scan_at_settings_cadence_not_each_inventory(self):
        host = FakeHost([record(1, days=89, core='ABC123'), record(2, days=91, core='OLD001')])
        facade = self.facade(host)
        self.assertEqual(len(self.all_rows(facade)), 1)
        self.all_rows(facade)
        self.assertEqual(sum(m == 'program_activity' for m, _ in host.calls), 1)
        self.now[0] += self.evidence.settings.universe_idle_scan_minutes * 60
        self.all_rows(facade)
        self.assertEqual(sum(m == 'program_activity' for m, _ in host.calls), 2)

    def test_pinned_session_subagent_and_program_discover_old_members(self):
        host = FakeHost([record(1, core='ABC123'), record(2, core='ABC123'), record(3)])
        facade = self.facade(host)
        for key in ('session:claude:' + host.records[0]['execution_id'],
                    'session:claude:' + host.records[0]['execution_id'] + '/agent-a1', 'program:ABC123'):
            self.evidence.pins.set(key, True)
            self.assertEqual(len(self.all_rows(facade)), 2)
            self.evidence.pins.set(key, False)
        self.assertTrue(any(p.get('execution_ids') for m, p in host.calls if m == 'list'))

    def test_visual_pins_discover_old_done_programs_and_sessions_without_starring(self):
        host = FakeHost([record(1, core='OLD001'), record(2, core='OLD001'), record(3)])
        facade = self.facade(host)
        self.assertEqual(self.all_rows(facade), [])
        for key, count in (('program:OLD001', 2), ('session:claude:' + host.records[2]['execution_id'], 1)):
            with self.subTest(key=key):
                self.evidence.showcase.set(key)
                self.assertEqual(len(self.all_rows(facade)), count)
                self.evidence.showcase.set(key, False)
                self.assertEqual(self.all_rows(facade), [])
        self.assertEqual(self.evidence.pins.all(), {})
        self.assertFalse(self.evidence.pins.path.exists())
        self.assertTrue(any('OLD001' in p.get('programs', []) for m, p in host.calls if m == 'list'))
        self.assertTrue(any(p.get('execution_ids') == [host.records[2]['execution_id']] for m, p in host.calls if m == 'list'))

    def test_visual_pin_keeps_an_old_opencode_root_in_week_without_starring(self):
        old = session(1, days=200)
        reader = OpenCodePrograms(request=FakeOpenCode([old]), clock=lambda: self.now[0], spawn=lambda work: work(), universe_state=self.evidence)
        self.assertEqual(reader.programs(view='week')['sessions'], [])
        self.evidence.showcase.set('session:opencode:' + old['id'])
        self.assertEqual([r['id'] for r in reader.programs(view='week')['sessions']], [old['id']])
        self.assertEqual(self.evidence.pins.all(), {})
        self.evidence.showcase.set('session:opencode:' + old['id'], False)
        self.assertEqual(reader.programs(view='week')['sessions'], [])

    def test_ended_busy_uses_seat_busy_and_a_live_flip_appears_next_poll_and_inventory(self):
        host = FakeHost([record(1, core='ABC123'), record(2, core='ABC123'),
                         record(3, pending_recovery={'pending': True})])
        facade = self.facade(host)
        self.assertEqual({r['executionId'] for r in self.all_rows(facade)}, {host.records[2]['execution_id']})
        host.records[0].update(state='ready', owner='host')
        live = self.all_rows(facade, live=True)
        self.assertIn(host.records[0]['execution_id'], {r['executionId'] for r in live})
        self.assertEqual(len(self.all_rows(facade)), 3)

    def test_manager_picker_and_live_poll_ignore_view_and_all_keeps_every_id(self):
        host = FakeHost([record(1, role='Manager'), record(2, days=20, role='Manager'), record(3)])
        facade = self.facade(host)
        self.assertEqual(self.all_rows(facade), [])
        self.assertEqual(len(self.all_rows(facade, role='Manager', view='all')), 0)  # host's existing 14-day picker scope
        self.assertEqual(len(self.all_rows(facade, view='all')), 3)
        self.assertEqual(host.call('state', execution_id=host.records[0]['execution_id'])['execution_id'], host.records[0]['execution_id'])
        self.assertEqual(len(host.call('list', all=True)), 3)
        self.assertEqual(len(host.call('list', execution_ids=[host.records[0]['execution_id']])), 1)

    def test_everything_live_consumes_pages_before_list_shape_and_name_handling(self):
        host = FakeHost([record(n) for n in range(1, 8)])
        real_call = host.call
        def paged(method, **params):
            if method == 'list':
                self.assertTrue(params.get('paged'), 'Everything live requested an unbounded array')
                params['limit'] = 2
            return real_call(method, **params)
        host.call = paged
        facade = self.facade(host)
        named = []
        facade.names = object()
        facade._attach_names = lambda records: named.append(len(records))
        rows = self.all_rows(facade, view='all')
        self.assertEqual({r['executionId'] for r in rows}, {r['execution_id'] for r in host.records})
        self.assertEqual(named, [7], 'list-shaped validation/names happen once, after all host pages')
        self.assertEqual(sum(method == 'list' for method, _ in host.calls), 4)

    def test_everything_live_old_host_uses_one_original_array_without_cached_detection(self):
        host = FakeHost([record(n) for n in range(1, 5)])
        real_call, old = host.call, [True]
        def compatible(method, **params):
            if method == 'list' and old[0]:
                params = {k: v for k, v in params.items() if k not in ('paged', 'cursor', 'limit')}
            elif method == 'list':
                params['limit'] = 1
            return real_call(method, **params)
        host.call = compatible
        facade = self.facade(host)
        self.assertEqual(len(self.all_rows(facade, view='all')), 4)
        self.assertEqual(sum(method == 'list' for method, _ in host.calls), 1)
        old[0] = False
        self.assertEqual(len(self.all_rows(facade, view='all')), 4)
        self.assertEqual(sum(method == 'list' for method, _ in host.calls), 5)

    def test_every_host_page_owns_a_fresh_existing_reader_budget(self):
        host = FakeHost([record(n) for n in range(1, 6)])
        facade = self.facade(host)
        deadlines = []
        def call(client, method, *, deadline=None, **params):
            deadlines.append(deadline)
            return client.call(method, **{**params, 'limit': 2})
        facade._client_call = call
        with patch('claude_live.time.monotonic', side_effect=[100, 115, 130]):
            self.assertEqual(len(facade._inventory_call('list', all_records=True, summary=True)), 5)
        self.assertEqual(deadlines, [112, 127, 142])

    def test_slice_pages_keep_exact_selection_and_old_array_is_one_call(self):
        selections = ({}, {'window_days': 7}, {'window_days': 30}, {'live': True},
                      {'programs': ['ABC123']}, {'execution_ids': ['cc-late']})
        for selection in selections:
            for old in (False, True):
                with self.subTest(selection=selection, old=old):
                    facade = self.facade(FakeHost([]))
                    calls, deadlines = [], []
                    def call(client, method, *, deadline=None, **params):
                        calls.append((method, params))
                        deadlines.append(deadline)
                        if old:
                            return [{'execution_id': 'cc-late'}]
                        if params.get('cursor'):
                            return {'records': [{'execution_id': 'cc-late'}], 'cursor': None, 'has_more': False}
                        return {'records': [{'execution_id': 'cc-first'}], 'cursor': 'next', 'has_more': True}
                    facade._client_call = call
                    with patch('claude_live.time.monotonic', side_effect=[100, 115]):
                        rows = facade._inventory_call('list', summary=True, **selection)
                    self.assertEqual(rows[-1]['execution_id'], 'cc-late')
                    self.assertEqual(len(calls), 1 if old else 2)
                    self.assertEqual(deadlines, [112] if old else [112, 127])
                    for method, params in calls:
                        self.assertEqual(method, 'list')
                        self.assertEqual({k: v for k, v in params.items()
                                          if k not in ('paged', 'cursor', 'limit')},
                                         {'summary': True, **selection})

    def test_manager_list_asks_the_host_for_managers_and_still_filters_an_older_host(self):
        records = [record(n, days=1, role='Manager' if n % 2 else 'worker') for n in range(1, 7)]
        for ignores_role in (False, True):
            with self.subTest(ignores_role=ignores_role):
                host = FakeHost(records)
                if ignores_role:
                    answer = host.call
                    host.call = lambda method, **params: answer(method, **{k: v for k, v in params.items() if k != 'role'})
                rows = self.all_rows(self.facade(host), role='Manager')
                self.assertEqual({row['executionId'] for row in rows},
                                 {r['execution_id'] for r in records if r['role'] == 'Manager'})
                lists = [params for method, params in host.calls if method == 'list']
                if not ignores_role:
                    self.assertTrue(lists and all(params.get('role') == 'Manager' for params in lists))

    def test_identical_broad_walks_share_one_host_walk_and_each_caller_owns_its_rows(self):
        host = FakeHost([record(n, days=1, role='Manager') for n in range(1, 4)])
        facade = self.facade(host)
        entered, release, calls = threading.Event(), threading.Event(), []
        def call(client, method, *, deadline=None, **params):
            calls.append(params)
            entered.set()
            release.wait(5)
            return client.call(method, **params)
        facade._client_call = call
        answers = []
        def read():
            answers.append(facade._inventory_call('list', summary=True, role='Manager'))
        first = threading.Thread(target=read)
        first.start()
        self.assertTrue(entered.wait(5))
        joiners = [threading.Thread(target=read) for _ in range(3)]
        for thread in joiners:
            thread.start()
        threading.Event().wait(0.2)  # The joiners reach the flight's wait.
        release.set()
        for thread in [first, *joiners]:
            thread.join(5)
        self.assertEqual(len(calls), 1)  # One host walk for four identical requests.
        self.assertEqual(len(answers), 4)
        self.assertTrue(all(answer == answers[0] for answer in answers))
        self.assertEqual(len({id(row) for answer in answers for row in answer}), 4 * len(answers[0]))
        self.assertEqual(facade.inventory_flights, {})  # A fast walk is never reused after it lands.
        facade._inventory_call('list', summary=True, role='Manager')
        self.assertEqual(len(calls), 2)

    def test_a_slow_walk_answers_identical_requests_briefly_and_exact_selectors_never_share(self):
        host = FakeHost([record(n, days=1) for n in range(1, 4)])
        facade = self.facade(host)
        lists = lambda: sum(method == 'list' for method, _ in host.calls)
        # Walk 0 -> 2 s (slow: kept), a request at 3 s reuses it, one at 10 s walks again.
        with patch('claude_live._flight_clock', side_effect=[0.0, 2.0, 3.0, 10.0, 10.1]):
            first = facade._inventory_call('list', summary=True, window_days=14)
            first[0]['createdAt'] = 'mutated by its caller'
            again = facade._inventory_call('list', summary=True, window_days=14)
            self.assertEqual(lists(), 1)
            self.assertNotIn('createdAt', again[0])
            facade._inventory_call('list', summary=True, window_days=14)
            self.assertEqual(lists(), 2)
        for _ in range(2):
            facade._inventory_call('list', summary=True, execution_ids=[record(1)['execution_id']])
        self.assertEqual(lists(), 4)

    def test_joiners_of_a_failed_walk_get_a_reader_error_and_the_failure_is_never_reused(self):
        facade = self.facade(FakeHost([]))
        entered, release, outcomes = threading.Event(), threading.Event(), []
        def call(client, method, *, deadline=None, **params):
            entered.set()
            release.wait(5)
            raise OSError('host gone')
        facade._client_call = call
        def read():
            try:
                facade._inventory_call('list', summary=True, role='Manager')
            except ReaderError as error:
                outcomes.append((error.code, error.status))
        threads = [threading.Thread(target=read) for _ in range(2)]
        threads[0].start()
        self.assertTrue(entered.wait(5))
        threads[1].start()
        threading.Event().wait(0.2)
        release.set()
        for thread in threads:
            thread.join(5)
        self.assertEqual(outcomes, [(502, 'read-failure')] * 2)
        self.assertEqual(facade.inventory_flights, {})

    def test_idle_fallback_exhausts_window_pages_with_fresh_deadlines(self):
        facade = self.facade(FakeHost([]))
        calls = []
        def call(client, method, *, deadline=None, **params):
            calls.append((method, deadline, params))
            return {'records': [record(2 if params.get('cursor') else 1, days=80, core='ABC123')],
                    'cursor': None if params.get('cursor') else 'next',
                    'has_more': not bool(params.get('cursor'))}
        facade._client_call = call
        with patch('claude_live.time.monotonic', side_effect=[90, 100, 115]):
            facade._scan_idle(False)
        self.assertEqual(len(facade.idle_records), 2)
        self.assertEqual([deadline for _, deadline, _ in calls], [112, 127])
        for method, _, params in calls:
            self.assertEqual(method, 'list')
            self.assertEqual(params['window_days'], 90)
            self.assertNotIn('all', params)

    def test_cursors_bind_view_but_manager_and_live_cursors_do_not(self):
        host = FakeHost([record(n, days=1) for n in range(1, HOST_INVENTORY_PAGE + 6)])  # more than a page
        facade = self.facade(host)
        first = facade.sessions(storeRef=facade.store_ref, view='week')
        with self.assertRaises(ReaderError) as caught:
            facade.sessions(cursor=first['nextCursor'], storeRef=facade.store_ref, view='month')
        self.assertEqual(caught.exception.code, 400)
        self.assertEqual(first['listWindowDays'], 7)
        self.assertEqual(facade.sessions(storeRef=facade.store_ref, view='month')['listWindowDays'], 30)
        self.assertIsNone(facade.sessions(storeRef=facade.store_ref, view='all')['listWindowDays'])

    def test_old_host_fallback_and_advertised_unknown_method_keep_the_slow_answer(self):
        for advertised in (False, True):
            with self.subTest(advertised=advertised):
                host = FakeHost([record(1, days=80, core='ABC123'), record(2, days=20, core='ABC123')],
                                old=True, advertised=advertised)
                facade = self.facade(host)
                self.assertEqual(len(self.all_rows(facade)), 2)
                self.assertTrue(any(p.get('window_days') == 90 for m, p in host.calls if m == 'list'))
                self.assertFalse(any(p.get('all') or 'programs' in p for m, p in host.calls if m == 'list'))

    def test_cold_old_host_does_not_show_an_empty_list_until_a_background_job_runs(self):
        work = []
        facade = self.facade(FakeHost([record(1, days=80, core='ABC123')], old=True, advertised=False), spawn=work.append)
        self.assertEqual(len(self.all_rows(facade)), 1)
        self.assertEqual(work, [], 'own initial evidence is ready before the first list; later scans are background')

    def test_cold_other_backend_never_blocks_and_inventory_source_read_does_not_hold_send_lock(self):
        host = FakeHost([record(1, days=1)])
        facade = self.facade(host, spawn=lambda work: None)
        entered, release = threading.Event(), threading.Event()
        original = host.call
        def slow(method, **params):
            if method == 'list':
                entered.set()
                release.wait(3)
            return original(method, **params)
        host.call = slow
        thread = threading.Thread(target=lambda: self.all_rows(facade))
        thread.start()
        try:
            self.assertTrue(entered.wait(1))
            self.assertTrue(facade.lock.acquire(timeout=.1), 'Send/target lock waited behind the inventory source read')
            facade.lock.release()
        finally:
            release.set()
            thread.join(4)
        self.assertFalse(thread.is_alive())

    def test_inventory_preserves_injected_subclasses_and_replaced_read_clients(self):
        class Client(PaneHostClient):
            def __init__(self, host):
                self.host = host
            def call(self, method, **params):
                return self.host.call(method, **params)
        first, second = FakeHost([record(1, days=1)]), FakeHost([record(2, days=1)])
        facade = self.facade(Client(first))
        self.assertEqual(self.all_rows(facade)[0]['executionId'], first.records[0]['execution_id'])
        facade.client = Client(second)
        self.assertEqual(self.all_rows(facade)[0]['executionId'], second.records[0]['execution_id'])
        self.assertTrue(any(m == 'list' for m, _ in first.calls))
        self.assertTrue(any(m == 'list' for m, _ in second.calls))

    def test_opencode_cold_first_page_then_uncapped_full_background_and_one_call_steady_refresh(self):
        fake = FakeOpenCode([session(n, days=n / 100) for n in range(6501)])
        work = []
        reader = OpenCodePrograms(request=fake, clock=lambda: self.now[0], spawn=work.append, universe_state=self.evidence)
        first = reader.programs(view='all')
        self.assertEqual(len(first['sessions']), 500)
        self.assertTrue(first['refreshing'])
        self.assertEqual(len(work), 1)
        work.pop()()
        self.assertEqual(len(reader.programs(view='all')['sessions']), 6501)
        self.now[0] += 9
        fake.calls.clear()
        reader.programs(view='all')
        work.pop()()
        self.assertEqual(sum(path.startswith('/api/session?') for path in fake.calls), 1)

    def test_opencode_incremental_merge_whole_units_idle_clock_and_deletion_catchup(self):
        old = session(1, core='ABC123')
        recent = session(2, days=1, core='ABC123')
        idle = session(3, days=100, core='IDLE01', idle_days=89)
        fake = FakeOpenCode([old, recent, idle, session(4, days=200)] +
                            [session(n, days=200 + n) for n in range(10, 610)])
        reader = OpenCodePrograms(request=fake, clock=lambda: self.now[0], spawn=lambda work: work(), universe_state=self.evidence)
        self.assertEqual({r['id'] for r in reader.programs(view='week')['sessions']}, {old['id'], recent['id'], idle['id']})
        fake.sessions.remove(old)
        self.now[0] += 9
        reader.programs(view='week')
        self.assertIn(old['id'], {r['id'] for r in reader.programs(view='week')['sessions']})
        self.now[0] += self.evidence.settings.universe_idle_scan_minutes * 60
        reader.programs(view='week')
        self.assertNotIn(old['id'], {r['id'] for r in reader.programs(view='all')['sessions']})
        self.evidence.pins.set('session:opencode:' + fake.sessions[-1]['id'])
        self.assertIn(fake.sessions[-1]['id'], {r['id'] for r in reader.programs(view='week')['sessions']})

    def test_opencode_optional_time_metadata_never_refuses_a_session(self):
        rows = [{**session(n), 'time': stamp} for n, stamp in enumerate((None, 'unknown', []))]
        def request(path, timeout):
            return {'data': {}} if path == '/api/session/active' else {'data': rows, 'cursor': {}}
        reader = OpenCodePrograms(request=request, clock=lambda: self.now[0], spawn=lambda work: work(), universe_state=self.evidence)
        self.assertEqual(len(reader.programs(view='all')['sessions']), 3)
        self.now[0] += 9
        reader.programs(view='all')
        self.assertEqual(len(reader.programs(view='all')['sessions']), 3)

    def test_cold_opencode_first_page_already_supplies_idle_program_evidence(self):
        work = []
        reader = OpenCodePrograms(request=FakeOpenCode([session(n, days=80, core='ABC123') for n in range(600)]),
                                  clock=lambda: self.now[0], spawn=work.append, universe_state=self.evidence)
        self.assertEqual(len(reader.programs(view='week')['sessions']), 500)
        self.assertIsNone(reader.last_full_scan, 'a partial first page is not a completed census')
        work.pop()()
        self.assertEqual(len(reader.programs(view='week')['sessions']), 600)


if __name__ == '__main__':
    unittest.main()
