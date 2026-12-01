"""The seal queue and its route: a fake seal child, isolated Library stores, never the live pane or Workflowy."""
import scratch_settings  # noqa: F401  (a scratch Library before any project import)
from dataclasses import replace
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
import oc_seal_ledger
import seal_queue
from oc_history_settings import load
from oc_pins import SessionPins
from program_cards import ProgramCards
from seal_queue import SealQueue, SealScan, RETRY_AFTER, NOTES_EVERY
from universe import UniverseEvidence


def reply(core, ok=True, cls=None, placement='root', message=None):
    return {'schema': 1, 'action': 'seal', 'core': core, 'ok': ok, 'result': 'sealed' if ok else 'refused',
            'placement': placement if ok else None, 'refusal': None if ok else {'class': cls, 'message': message},
            'message': message or ('Sealed' if ok else cls), 'writes': ['capture_dock' if placement == 'dock' else
                                                                         'capture', 'index'] if ok else []}


class FakeChild:
    """Answers per core: a reply dict, 'deadline', or raw text."""

    def __init__(self, answers=None):
        self.answers, self.calls = answers or {}, []

    def __call__(self, argv, deadline):
        self.calls.append(argv)
        core = argv[3]
        answer = self.answers.get(core, reply(core))
        if callable(answer):
            answer = answer(argv)
        if answer == 'deadline':
            return 'deadline', '', 'killed'
        if isinstance(answer, str):
            return 1, answer, ''
        return (0 if answer['ok'] else 1), 'transcript on stderr\n' + json.dumps(answer) + '\n', ''


class FakeStop:
    """A stop event whose waits record their timeout and answer from a script (never really waits)."""

    def __init__(self, answers):
        self.answers, self.waits, self.stopped = list(answers), [], False

    def wait(self, timeout=None):
        self.waits.append(timeout)
        self.stopped = bool(self.answers.pop(0)) if self.answers else True
        return self.stopped

    def is_set(self):
        return self.stopped


class Queue(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir='/tmp/opencode'))
        self.now = [1000.0]
        self.child = FakeChild()
        self.q = self.make()
        library = load().library_dir   # never the real Manager Library
        assert 'ManagerLibrary' not in library and 'ManagerLibrary' not in str(self.q.path)

    def make(self):
        return SealQueue(self.root / 'seal-queue.json', self.root / 'seal-queue.lock', runner=self.child,
                         clock=lambda: self.now[0], gap=0)

    def drain(self, limit=50):
        done = []
        for _ in range(limit):
            entry = self.q.run_one()
            if entry is None:
                return done
            done.append(entry)
        raise AssertionError('queue never drained')

    def states(self):
        return [(e['core'], e['action'], e['state']) for e in self.q.status()['entries']]

    def test_seal_all_over_live_and_archived_rows_together(self):
        self.child.answers = {'ARCH01': reply('ARCH01', placement='dock'), 'ARCH02': reply('ARCH02', placement='dock')}
        queued = self.q.submit([{'core': c, 'outcome': 'auto'} for c in ('LIVE01', 'ARCH01', 'LIVE02', 'ARCH02')],
                               via='app:desktop', batch=True)
        assert len({e['batch'] for e in queued}) == 1 and queued[0]['batch']
        done = self.drain()
        assert [e['state'] for e in done] == ['done'] * 4
        assert [e['reply']['placement'] for e in done] == ['root', 'dock', 'root', 'dock']
        assert [argv[3] for argv in self.child.calls] == ['LIVE01', 'ARCH01', 'LIVE02', 'ARCH02']   # press order
        for argv in self.child.calls:
            assert argv[1].endswith('scripts/oc.sh') and argv[2] == 'seal'
            assert argv[4:] == ['--via', 'app:desktop', '--json', '--outcome', 'auto', '--no-archive']

    def test_restart_with_a_part_run_queue(self):
        self.q.submit([{'core': c} for c in ('FIRST1', 'SECND2', 'THIRD3')], via='app:phone')
        assert self.q._next()['core'] == 'FIRST1'          # the pane stops while FIRST1's child runs
        self.q = self.make()                                # a pane restart: a new queue over the same file
        self.q.recover()
        assert self.states() == [('FIRST1', 'seal', 'queued'), ('SECND2', 'seal', 'queued'),
                                 ('THIRD3', 'seal', 'queued')]
        first = self.q.status()['entries'][0]
        assert first['not_before'] == self.now[0] + RETRY_AFTER and 'look first' in first['message']
        done = self.drain()
        assert [e['core'] for e in done] == ['SECND2', 'THIRD3']   # the rest goes on; the interrupted one waits
        self.now[0] += RETRY_AFTER
        assert [e['core'] for e in self.drain()] == ['FIRST1'] and self.states()[0][2] == 'done'

    def test_account_pauses_everything_until_resume_and_nothing_is_resent(self):
        self.child.answers = {'ACCT01': reply('ACCT01', False, 'account', message='WFB(3) blocked')}
        self.q.submit([{'core': c} for c in ('ACCT01', 'NEXT01')], via='app:phone', batch=True)
        assert [e['state'] for e in self.drain()] == ['refused']
        assert self.q.status()['paused']['class'] == 'account' and self.states()[1][2] == 'queued'
        assert self.q.run_one() is None and len(self.child.calls) == 1
        self.q.resume()
        assert [e['core'] for e in self.drain()] == ['NEXT01'] and len(self.child.calls) == 2

    def test_two_deadlines_in_a_row_pause_and_an_uncertain_entry_looks_again_later(self):
        self.child.answers = {'SLOW01': 'deadline', 'SLOW02': 'deadline'}
        self.q.submit([{'core': c} for c in ('SLOW01', 'SLOW02', 'FINE01')], via='app:phone')
        first = self.q.run_one()
        assert first['state'] == 'queued' and first['not_before'] == self.now[0] + RETRY_AFTER
        assert self.q.status()['paused'] is None
        assert self.q.run_one()['core'] == 'SLOW02'
        assert self.q.status()['paused']['class'] == 'deadline' and self.q.run_one() is None
        self.q.resume()
        assert [e['core'] for e in self.drain()] == ['FINE01']
        self.child.answers = {}
        self.now[0] += RETRY_AFTER
        assert [e['core'] for e in self.drain()] == ['SLOW01', 'SLOW02']

    def test_transient_refuses_with_no_retry_and_no_pause_and_two_dock_refusals_pause(self):
        self.child.answers = {'TRAN01': reply('TRAN01', False, 'transient', message="Workflowy didn't answer"),
                              'DOCK01': reply('DOCK01', False, 'dock'), 'DOCK02': reply('DOCK02', False, 'dock')}
        self.q.submit([{'core': c} for c in ('TRAN01', 'DOCK01', 'DOCK02', 'LAST01')], via='app:phone')
        done = self.drain()
        assert [(e['core'], e['state']) for e in done] == [('TRAN01', 'refused'), ('DOCK01', 'refused'),
                                                           ('DOCK02', 'refused')]
        assert done[0]['message'] == "Workflowy didn't answer"
        assert self.q.status()['paused']['class'] == 'dock' and self.states()[-1][2] == 'queued'

    def test_locked_goes_to_the_back_and_a_missing_reply_is_uncertain(self):
        calls = {'n': 0}

        def locked(argv):
            calls['n'] += 1
            return reply('LOCK01', False, 'locked') if calls['n'] == 1 else reply('LOCK01')
        self.child.answers = {'LOCK01': locked, 'GARB01': 'Traceback: no JSON'}
        self.q.submit([{'core': c} for c in ('LOCK01', 'OTHR01', 'GARB01')], via='app:phone')
        first = self.drain()
        assert [e['core'] for e in first] == ['LOCK01', 'OTHR01', 'GARB01']
        assert [e['core'] for e in self.q.status()['entries']][-1] == 'LOCK01'
        assert next(e for e in first if e['core'] == 'GARB01')['state'] == 'queued'
        self.now[0] += RETRY_AFTER
        self.drain()
        assert dict((c, s) for c, _a, s in self.states())['LOCK01'] == 'done'

    def test_unseal_cancels_a_queued_seal_and_queues_behind_a_running_one(self):
        self.q.submit([{'core': 'QUED01'}, {'core': 'RUNG01', 'clear_star': True}], via='app:phone')
        assert self.q.unseal(['QUED01'], via='app:phone')[0]['cancelled']
        running = self.q._next()
        assert running['core'] == 'RUNG01'
        behind = self.q.unseal(['RUNG01'], via='app:phone')[0]
        assert behind['action'] == 'reopen' and behind['message'] == 'Already sealing. Will unseal right after.'
        assert self.q.argv(behind)[-1] == '--reopen'
        assert '--clear-star' in self.q.argv(running)

    def test_cancel_removes_only_not_started_entries_of_a_batch(self):
        queued = self.q.submit([{'core': c} for c in ('BAT001', 'BAT002', 'BAT003')], via='app:phone', batch=True)
        self.q._next()
        assert self.q.cancel(batch=queued[0]['batch']) == [queued[1]['id'], queued[2]['id']]
        assert [s for _c, _a, s in self.states()] == ['running', 'cancelled', 'cancelled']

    def test_bad_requests_are_refused(self):
        for items, via in (([{'core': 'bad'}], 'app:phone'), ([{'core': 'ABC123', 'outcome': 'maybe'}], 'app:phone'),
                           ([{'core': 'ABC123'}], 'manager')):
            with self.assertRaises(Exception):
                self.q.submit(items, via=via)
        assert self.q.status()['entries'] == []

    def test_release_and_revoke_share_submit_persistence_worker_and_reply_contract(self):
        for via in ('app:desktop', 'app:phone'):
            queued = self.q.submit([{'core': 'REL001'}, {'core': 'REL002', 'clear_star': True}],
                                   via=via, batch=True, action='release')
            assert queued[0]['batch'] and queued[0]['batch'] == queued[1]['batch']
            self.q = self.make()  # the existing queue file survives a pane restart, without a release store
            done = self.drain()
            assert [e['action'] for e in done] == ['release', 'release']
            assert all(e['state'] == 'done' and not e['clear_star'] and e['outcome'] is None for e in done)
            for argv in self.child.calls[-2:]:
                assert argv[2] == 'release'
                assert argv[4:] == ['--via', via, '--json', '--by', 'Dan', '--reason',
                                   'pressed Release in the Manager App']
                assert '--outcome' not in argv and '--no-archive' not in argv and '--clear-star' not in argv
            undo = self.q.submit([{'core': 'REL001'}], via=via, action='release_revoke')[0]
            assert self.q.argv(undo)[-1] == '--revoke'
            assert self.q.run_one()['state'] == 'done'

    def test_release_refusals_and_cancel_use_the_existing_queue(self):
        self.child.answers = {'REL001': {'ok': False, 'refusal': {'class': 'unavailable'},
                                         'message': 'The daemon has no node.freeze.release yet'},
                              'REL002': {'ok': False, 'refusal': {'class': 'account'},
                                         'message': 'Account writes are blocked'}}
        queued = self.q.submit([{'core': c} for c in ('REL001', 'REL002', 'REL003')],
                               via='app:phone', batch=True, action='release')
        assert self.q.run_one()['state'] == 'refused' and not self.q.status()['paused']
        assert self.q.run_one()['state'] == 'refused' and self.q.status()['paused']['class'] == 'account'
        assert self.q.cancel(batch=queued[0]['batch']) == [queued[2]['id']]
        assert len(self.child.calls) == 2 and self.q.run_one() is None

    def test_invalid_release_batch_writes_nothing(self):
        for items in ([{'core': 'REL001'}, {'core': 'bad'}], ['REL001']):
            with self.assertRaises(seal_queue.QueueError):
                self.q.submit(items, via='app:phone', action='release')
        with self.assertRaises(seal_queue.QueueError):
            self.q.submit([{'core': 'REL001'}], via='app:phone', action='other')
        assert self.q.status()['entries'] == []


class Scan(unittest.TestCase):
    def test_scan_keeps_the_last_answer_and_checks_seal_notes_hourly(self):
        now, calls = [5000.0], []
        answers = [
            (0, json.dumps({'as_of': 5000, 'programs': [{'core': 'ARCH01', 'status': 'Finished', 'archived': True}],
                            'seal_notes': [{'core': 'SEAL01', 'state': 'lost'}]}) + '\n', ''),
            (1, 'Traceback', 'boom'),
            ('deadline', '', ''),
            (0, json.dumps({'as_of': 9000, 'programs': [], 'seal_notes': []}), '')]

        def runner(argv, deadline):
            calls.append(argv)
            return answers.pop(0)
        scan = SealScan(runner=runner, clock=lambda: now[0])
        first = scan.run_once()
        assert calls[0][:2] == ['nice', '-n'] and calls[0][-3:] == ['--unsealed', '--json', '--seal-notes']
        assert first['programs'][0]['archived'] is True and first['seal_notes'][0]['state'] == 'lost'
        assert scan.run_once()['error'] and scan.status()['programs'][0]['core'] == 'ARCH01'   # kept, says why
        assert '--seal-notes' not in calls[1]
        assert 'deadline' in scan.run_once()['error']
        now[0] += NOTES_EVERY
        last = scan.run_once()
        assert '--seal-notes' in calls[3] and last['programs'] == [] and last['error'] is None

    def test_scan_waits_a_minute_before_the_first_sweep(self):
        calls = []
        scan = SealScan(runner=lambda argv, deadline: calls.append(argv) or (0, '{}', ''), clock=lambda: 5000.0)
        stop = FakeStop([True])
        scan._stop = stop
        scan._loop()
        assert stop.waits == [60.0] and calls == []

    def test_scan_default_interval_is_independent_thirty_minutes(self):
        now, calls = [5000.0], []

        def runner(argv, deadline):
            calls.append(argv)
            return 0, json.dumps({'as_of': 5000, 'programs': []}), ''
        scan = SealScan(runner=runner, clock=lambda: now[0])
        stop = FakeStop([False, True])
        scan._stop = stop
        with mock.patch.object(seal_queue.oc_history_settings, 'load',
                               side_effect=AssertionError('the shared idle setting was read')):
            scan._loop()
        assert seal_queue.SCAN_EVERY == 1800.0
        assert stop.waits == [60.0, seal_queue.SCAN_EVERY] and len(calls) == 1

    def test_scan_every_override_is_taken_exactly(self):
        for every in (90.0, 0.0):
            scan = SealScan(runner=lambda argv, deadline: (0, json.dumps({'as_of': 1, 'programs': []}), ''),
                            clock=lambda: 5000.0, every=every)
            stop = FakeStop([False, True])
            scan._stop = stop
            scan._loop()
            assert stop.waits == [60.0, every]

    def test_scan_publishes_the_answer_then_one_summary(self):
        now = [5000.0]
        rows = [{'core': 'ARCH01', 'status': 'Finished', 'archived': True, 'finish': False, 'accepts': True,
                 'reopened': True, 'error': None},
                {'core': 'BAD001', 'status': 'Root unreadable', 'archived': None, 'finish': False, 'accepts': False,
                 'reopened': False, 'error': 'unreadable'}]

        def runner(argv, deadline):
            now[0] += 2.5
            return 0, json.dumps({'as_of': 9000, 'programs': rows,
                                  'seal_notes': [{'core': 'SEAL01', 'state': 'lost'}]}), ''
        scan = SealScan(runner=runner, clock=lambda: now[0])
        seen = []

        def summary(*args, **kwargs):
            seen.append((args, kwargs, scan.status()))
        with mock.patch.object(seal_queue, 'print', summary, create=True):
            answer = scan.run_once()
        assert len(seen) == 1 and seen[0][1] == {'flush': True}
        assert 'seal scan: 2 programs, 1 error, notes ran, 2.5 s, as of 9000' in seen[0][0][0]
        published = seen[0][2]
        assert published['programs'] == rows and published['seal_notes'] == [{'core': 'SEAL01', 'state': 'lost'}]
        assert published['as_of'] == 9000 and published['error'] is None and published['running'] is False
        assert answer == published

    def test_scan_failure_summary_says_the_old_answer_was_retained(self):
        now, answers = [5000.0], [(0, json.dumps({'as_of': 7000, 'programs': [{'core': 'KEPT01',
                                                                               'status': 'Finished'}]}), ''),
                                  (1, 'Traceback: no JSON', 'boom')]

        def runner(argv, deadline):
            return answers.pop(0)
        scan = SealScan(runner=runner, clock=lambda: now[0])
        scan.run_once()
        seen = []

        def summary(*args, **kwargs):
            seen.append((args, kwargs, scan.status()))
        with mock.patch.object(seal_queue, 'print', summary, create=True):
            answer = scan.run_once()
        assert len(seen) == 1
        assert 'old answer retained (as of 7000)' in seen[0][0][0]
        assert answer['programs'] == [{'core': 'KEPT01', 'status': 'Finished'}] and answer['error']
        assert answer['as_of'] == 7000

    def test_scan_summary_does_not_call_missing_notes_not_due(self):
        scan = SealScan(runner=lambda argv, deadline: (0, json.dumps({'as_of': 9000, 'programs': []}), ''),
                        clock=lambda: 5000.0)
        with mock.patch.object(seal_queue, 'print', create=True) as summary:
            answer = scan.run_once()
        assert summary.call_count == 1 and 'notes unconfirmed' in summary.call_args.args[0]
        assert answer['notes_as_of'] is None and answer['seal_notes'] == []


class Route(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        settings = replace(load(), library_dir=str(Path(self.temp.name) / 'library'),
                           lock_dir=str(Path(self.temp.name) / 'locks'))
        self.pins = SessionPins(settings.mark_path('stars'), settings.mark_lock('stars'), clock=lambda: 1234.5)
        self.cards = ProgramCards(settings.mark_path('cards'), settings.mark_lock('cards'))
        self.ledger = {}
        self.child = FakeChild()
        self.queue = SealQueue(Path(self.temp.name) / 'q.json', Path(self.temp.name) / 'q.lock', runner=self.child,
                               gap=0)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.session_pins = self.pins
        self.httpd.program_cards = self.cards
        self.httpd.session_universe = UniverseEvidence(settings=settings, pins=self.pins, ledger=lambda: self.ledger)
        self.httpd.seal_queue = self.queue
        self.httpd.seal_scan = SealScan(runner=lambda argv, deadline: (0, json.dumps(
            {'as_of': 77, 'programs': [{'core': 'ARCH01', 'archived': True}]}), ''))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        assert 'ManagerLibrary' not in load().library_dir

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.temp.cleanup()

    def request(self, route, method='GET', data=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=5)
        body = None if data is None else json.dumps(data)
        conn.request(method, route, body, {'Content-Type': 'application/json', **(headers or {})})
        response = conn.getresponse()
        return response.status, json.loads(response.read() or b'{}')

    def test_seal_unseal_and_the_ten_second_answer(self):
        status, answer = self.request('/api/program-seal', 'POST', {
            'schemaVersion': 1, 'action': 'seal', 'via': 'app:phone', 'batch': True,
            'items': [{'core': 'LIVE01', 'outcome': 'auto'}, {'core': 'ARCH01', 'outcome': 'stopped'}]})
        assert status == 200 and [e['core'] for e in answer['queued']] == ['LIVE01', 'ARCH01']
        assert [e['state'] for e in answer['queue']['entries']] == ['queued', 'queued']
        assert self.queue.run_one()['state'] == 'done' and self.child.calls[0][3] == 'LIVE01'
        status, cards = self.request('/api/program-cards')
        assert status == 200 and [e['state'] for e in cards['seals']['queue']['entries']] == ['done', 'queued']
        assert 'LIVE01' not in cards['seals']['sealed']   # the fake child writes no index line
        assert cards['seals']['scan_as_of'] is None and 'scan' not in cards['seals']   # the 10 s answer stays small
        self.httpd.seal_scan.run_once()
        status, full = self.request('/api/program-seal')
        assert status == 200 and full['scan']['programs'][0]['archived'] is True and full['scan_as_of'] == 77
        status, answer = self.request('/api/program-seal', 'POST',
                                      {'schemaVersion': 1, 'action': 'unseal', 'via': 'app:phone', 'cores': ['ARCH01']})
        assert status == 200 and answer['unseal'][0]['cancelled']
        status, answer = self.request('/api/program-seal', 'POST', {'schemaVersion': 1, 'action': 'resume'})
        assert status == 200 and answer['queue']['paused'] is None
        status, answer = self.request('/api/program-seal', 'POST', {'schemaVersion': 1, 'action': 'launch'})
        assert status == 400
        status, answer = self.request('/api/program-seal', 'POST', {'schemaVersion': 1, 'action': 'seal',
                                                                    'via': 'manager', 'items': [{'core': 'LIVE02'}]})
        assert status == 400
        status, _ = self.request('/api/program-seal', 'POST', {'schemaVersion': 1, 'action': 'resume'},
                                 {'Origin': 'https://evil.example'})
        assert status == 403

    def test_cards_answer_names_sealed_and_reopened_and_projects_the_outcome(self):
        oc_seal_ledger.append('STOP01', 5, '[ap:SEAL01]', 'oc_seal', via='app:phone', outcome='stopped')
        oc_seal_ledger.append('REOP01', 5, '[ap:SEAL02]', 'oc_seal')
        oc_seal_ledger.append('REOP01', 5, '[ap:SEAL02]', 'oc_seal', state='reopened')
        self.ledger.update(oc_seal_ledger.read())
        self.pins.set('program:STOP01')
        status, cards = self.request('/api/program-cards')
        assert status == 200
        assert cards['seals']['sealed']['STOP01'] == {'sealed_at': 5, 'seal': '[ap:SEAL01]', 'via': 'app:phone',
                                                     'outcome': 'stopped'}
        assert cards['seals']['reopened'] == ['REOP01'] and 'REOP01' not in cards['seals']['sealed']
        program = next(p for g in cards['groups'] for p in g['programs'] if p['core'] == 'STOP01')
        assert (program['group'], program['reason'], program['sealed'], program['seal_outcome'],
                program['sealed_at']) == ('forgettable', 'sealed · stopped', True, 'stopped', 5)

    def test_release_and_revoke_use_the_same_route_and_ten_second_queue_answer(self):
        for action in ('release', 'release_revoke'):
            status, answer = self.request('/api/program-seal', 'POST', {
                'schemaVersion': 1, 'action': action, 'via': 'app:phone', 'batch': True,
                'items': [{'core': 'REL001'}, {'core': 'REL002'}]})
            assert status == 200 and [e['action'] for e in answer['queued']] == [action, action]
            assert answer['queued'][0]['batch'] == answer['queued'][1]['batch']
            assert self.queue.run_one()['state'] == 'done'
            status, cards = self.request('/api/program-cards')
            assert status == 200 and cards['seals']['queue']['entries'][-2]['action'] == action
            assert cards['seals']['queue']['entries'][-2]['state'] == 'done'
            assert 'released' not in cards['seals']  # no second state store or added read channel
            self.queue.run_one()

    def test_release_keeps_the_existing_json_origin_and_schema_guards(self):
        base = {'schemaVersion': 1, 'action': 'release', 'via': 'app:desktop', 'items': [{'core': 'REL001'}]}
        for changes in ({'via': 'manager'}, {'items': []}, {'items': ['REL001']}, {'items': [{'core': 'bad'}]}):
            status, _ = self.request('/api/program-seal', 'POST', {**base, **changes})
            assert status == 400
        status, _ = self.request('/api/program-seal', 'POST', base, {'Origin': 'https://evil.example'})
        assert status == 403 and not self.queue.status()['entries']


if __name__ == '__main__':
    unittest.main()
