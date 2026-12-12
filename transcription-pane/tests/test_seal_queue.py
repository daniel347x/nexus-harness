"""The seal queue and its route: a fake seal child, isolated Library stores, never the live pane or Workflowy.

The route fixture runs a real App Room Hub over the private migrated engine store the queue and the
seal records write, so a POST's committed rows are verified through the Hub's refreshed publication."""
import scratch_settings  # noqa: F401  (a scratch Library before any project import)
import contextlib
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
import seal_queue
from app_room_hub import AppRoomHub, set_hub
from engine.meta import index as meta_index
from engine.prog import ProgRecords, ensure as ensure_prog
from engine.store import Store
from oc_history_settings import load
from oc_pins import SessionPins
from program_cards import ProgramCards
from seal_queue import SealQueue, SealScan, RETRY_AFTER, NOTES_EVERY
from universe import UniverseEvidence
from _mark_store_fixture import scenario


def reply(core, ok=True, cls=None, placement='root', message=None):
    return {'schema': 1, 'action': 'seal', 'core': core, 'ok': ok, 'result': 'sealed' if ok else 'refused',
            'placement': placement if ok else None, 'refusal': None if ok else {'class': cls, 'message': message},
            'message': message or ('Sealed' if ok else cls), 'writes': ['capture_dock' if placement == 'dock' else
                                                                         'capture', 'index'] if ok else []}


def pause_reply(core, result='paused', *, ok=True, cls=None, message=None, action='pause'):
    """One `oc.sh pause --json` reply: the seal envelope, its pause action and its own `pause` member."""
    return {'schema': 1, 'action': action, 'core': core, 'ok': ok, 'result': result,
            'refusal': None if ok else {'class': cls, 'message': message},
            'message': message or result, 'writes': ['edit_note'] if ok else [], 'pause': None}


def scripted(answers):
    """A queue runner answering per core from (reply, exit code) -- one or a list of attempts; returns its calls.

    Unlike FakeChild it keeps the script's own exit code (3 a refusal, 4 cannot tell, 5 written but unconfirmed),
    which is exactly what a pause or an unpause can answer.
    """
    remaining = {core: list(value) if isinstance(value, list) else [value] for core, value in answers.items()}
    calls = []

    def run(argv, deadline):
        calls.append(argv)
        answer, code = remaining[argv[3]].pop(0)
        return code, 'transcript on stderr\n' + json.dumps(answer) + '\n', ''
    return run, calls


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
        self.store = self.make_store()
        self.q = self.make()
        library = load().library_dir   # never the real Manager Library
        assert 'ManagerLibrary' not in library and 'ManagerLibrary' not in str(self.store.path)

    @staticmethod
    def make_store():
        store = Store.open()
        ensure_prog(store)
        ProgRecords(store).mark_migrated()
        return store

    def make(self):
        return SealQueue(store=self.store, runner=self.child, clock=lambda: self.now[0], gap=0)

    def tearDown(self):
        self.q.stop()
        self.store.close()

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

    def test_u03_pause_and_unpause_are_single_press_entries_with_their_own_argv(self):
        queued = self.q.submit([{'core': 'PAUS01'}], via='app:desktop', action='pause')
        assert [(e['action'], e['core'], e['outcome'], e['clear_star'], e['batch'], e['state']) for e in queued] == [
            ('pause', 'PAUS01', None, False, None, 'queued')]
        assert self.q.argv(queued[0]) == ['bash', str(seal_queue.OC_SH), 'pause', 'PAUS01', '--by', 'Dan',
                                          '--via', 'app:desktop', '--json']
        undo = self.q.submit([{'core': 'UNPA01'}], via='app:phone', action='unpause')
        assert undo[0]['action'] == 'unpause' and undo[0]['outcome'] is None and undo[0]['clear_star'] is False
        assert undo[0]['batch'] is None and undo[0]['state'] == 'queued'
        assert self.q.argv(undo[0]) == ['bash', str(seal_queue.OC_SH), 'pause', 'UNPA01', '--by', 'Dan',
                                        '--via', 'app:phone', '--json', '--undo']

    def test_u03_pause_refuses_a_bulk_press_and_names_both_actions(self):
        for action in ('pause', 'unpause'):
            with self.assertRaises(seal_queue.QueueError):
                self.q.submit([{'core': 'PAUS01'}, {'core': 'PAUS02'}], via='app:phone', action=action)
            with self.assertRaises(seal_queue.QueueError):
                self.q.submit([{'core': 'PAUS01'}], via='app:phone', batch=True, action=action)
        with self.assertRaises(seal_queue.QueueError) as caught:
            self.q.submit([{'core': 'PAUS01'}], via='app:phone', action='other')
        assert 'pause' in str(caught.exception) and 'unpause' in str(caught.exception)
        assert self.q.status()['entries'] == []

    def test_u03_pause_exit_three_keeps_its_message_and_never_pauses_the_queue(self):
        busy = pause_reply('BUSY01', result='refused', ok=False, cls='running',
                           message='Working now: Conductor -001. Pause it once its work stops. Nothing written.')
        self.q.runner, calls = scripted({'BUSY01': (busy, 3)})
        self.q.submit([{'core': 'BUSY01'}], via='app:desktop', action='pause')
        row = self.q.run_one()
        assert row['state'] == 'refused' and row['message'] == busy['message'] and row['reply'] == busy
        assert self.q.status()['paused'] is None
        assert calls == [['bash', str(seal_queue.OC_SH), 'pause', 'BUSY01', '--by', 'Dan', '--via', 'app:desktop',
                          '--json']]
        assert self.q.run_one() is None

    def test_u03_pause_exit_five_looks_first_and_retries_the_same_argv(self):
        uncertain = pause_reply('UNCE01', result='uncertain', ok=False, cls='uncertain',
                                message='Wrote the block, but its read-back did not confirm it.')
        paused = pause_reply('UNCE01', message='Paused since Dec 5, 2026, by Dan (via app:desktop).')
        self.q.runner, calls = scripted({'UNCE01': [(uncertain, 5), (paused, 0)]})
        self.q.submit([{'core': 'UNCE01'}], via='app:desktop', action='pause')
        first = self.q.run_one()
        assert first['state'] == 'queued' and first['not_before'] == self.now[0] + RETRY_AFTER
        assert first['message'] == "Couldn't confirm the write. Will look first and retry."
        assert self.q.status()['paused'] is None and self.q.run_one() is None
        self.now[0] += RETRY_AFTER
        second = self.q.run_one()
        assert second['state'] == 'done' and second['message'] == paused['message']
        assert calls[0] == calls[1]          # the script looks before it writes: one argv, sent again

    def test_u03_pause_account_refusal_pauses_the_queue_until_resume(self):
        blocked = pause_reply('ACCT01', result='refused', ok=False, cls='account', message='WFB(3) blocked')
        self.q.runner, calls = scripted({'ACCT01': (blocked, 4),
                                         'NEXT01': (pause_reply('NEXT01', result='unpaused', action='unpause'), 0)})
        self.q.submit([{'core': 'ACCT01'}], via='app:phone', action='pause')
        self.q.submit([{'core': 'NEXT01'}], via='app:phone', action='unpause')
        assert self.q.run_one()['state'] == 'refused'
        assert self.q.status()['paused']['class'] == 'account' and self.states()[1][2] == 'queued'
        assert self.q.run_one() is None and len(calls) == 1
        self.q.resume()
        assert self.q.run_one()['core'] == 'NEXT01' and len(calls) == 2

    def test_u03_pause_locked_goes_to_the_back_then_runs_and_a_noop_is_done(self):
        locked = pause_reply('LOCK01', result='refused', ok=False, cls='locked',
                             message='Another seal holds this program.')
        noop = pause_reply('NOPA01', result='not_paused', action='unpause', message='Not paused. Nothing written.')
        done = pause_reply('LOCK01', message='Paused since Dec 5, 2026, by Dan (via app:desktop).')
        self.q.runner, calls = scripted({'LOCK01': [(locked, 4), (done, 0)], 'NOPA01': (noop, 0)})
        self.q.submit([{'core': 'LOCK01'}], via='app:desktop', action='pause')
        self.q.submit([{'core': 'NOPA01'}], via='app:phone', action='unpause')
        first = self.drain()
        assert [e['core'] for e in first] == ['LOCK01', 'NOPA01']
        back = self.q.status()['entries'][-1]
        assert back['core'] == 'LOCK01' and back['state'] == 'queued' and 'try again' in back['message']
        assert next(e for e in first if e['core'] == 'NOPA01')['state'] == 'done'
        assert next(e for e in first if e['core'] == 'NOPA01')['message'] == noop['message']
        assert calls[-1][-1] == '--undo'
        self.now[0] += seal_queue.LOCKED_AFTER
        assert [e['core'] for e in self.drain()] == ['LOCK01']
        assert next(e for e in self.q.status()['entries'] if e['core'] == 'LOCK01')['message'] == done['message']

    def test_wo2_dismiss_deletes_finished_entries_from_sqlite(self):
        submitted = self.q.submit([{'core': 'FIN001'}, {'core': 'RUN001'}, {'core': 'QUE001'}], via='app:phone')
        fin, run, que = [entry['id'] for entry in submitted]
        assert self.q.cancel({fin}) == [fin]
        running = self.q._next()
        assert running['id'] == run
        assert self.q.dismiss({fin, run, que}) is True
        entries = self.q.status()['entries']
        assert [entry['id'] for entry in entries] == [run, que]
        assert not self.store.read("SELECT id FROM prog_records WHERE kind = 'seal_request' AND program = ?",
                                   ('[ap:FIN001]',))
        assert self.store.read("SELECT COUNT(*) FROM prog_records WHERE kind = 'seal_request'")[0][0] == 2
        events = self.store.read("SELECT program FROM engine_events WHERE kind = 'prog.seal_request_changed' "
                                 "AND program = ?", ('[ap:FIN001]',))
        assert events, 'dismiss did not announce the deleted finished row'

    def test_wo6_start_before_migration_recovers_imported_running_entry(self):
        store = Store.memory()
        ensure_prog(store)
        root = Path(tempfile.mkdtemp(dir='/tmp/opencode'))
        config = root / 'history.json'
        config.write_text(json.dumps({'library_dir': str(root / 'library'), 'lock_dir': str(root / 'locks'),
                                      'archive_path': str(root / 'archive.sqlite3'),
                                      'export_dir': str(root / 'exports')}), encoding='utf-8')
        with mock.patch.dict(os.environ, {'OC_SESSION_HISTORY_CONFIG': str(config)}):
            settings = load()
        queue_path = Path(settings.app_marks_dir) / 'seal-queue.json'
        queue_path.parent.mkdir(parents=True, exist_ok=True)
        queue_path.write_text(json.dumps({'schemaVersion': 1, 'entries': [{
            'id': 'run000000001', 'core': 'RUN001', 'action': 'seal', 'via': 'app:phone', 'outcome': 'auto',
            'clear_star': False, 'batch': None, 'state': 'running', 'queued_at': self.now[0] - 10,
            'not_before': 0, 'attempts': 1, 'started_at': self.now[0] - 5, 'ended_at': None,
            'reply': None, 'message': 'Interrupted by a pane restart.'}], 'paused': None, 'deadlines': 0,
            'docks': 0}), encoding='utf-8')
        from engine.prog import migrate
        child = FakeChild()
        q = SealQueue(store=store, runner=child, clock=lambda: self.now[0], gap=0)
        try:
            q.start()
            assert q._recovered is False
            migrate.apply_migration(store, settings)
            assert q.run_one() is None
            entries = q.status()['entries']
            assert len(entries) == 1 and entries[0]['core'] == 'RUN001'
            assert entries[0]['state'] == 'queued'
            assert entries[0]['not_before'] == self.now[0] + RETRY_AFTER
            assert child.calls == []
            assert q._recovered is True
        finally:
            q.stop()
            if q._thread is not None:
                q._thread.join(5)
            store.close()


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
        with mock.patch('oc_history_settings.load',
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


class ChildLifecycle(unittest.TestCase):
    """The subprocess lifecycle: parent death, the deadline, and every abandoned read end the owned group."""

    @staticmethod
    def _alive(pid):
        try:
            stat = Path(f'/proc/{pid}/stat').read_text()
        except (FileNotFoundError, ProcessLookupError):
            return False
        return stat.split()[2] not in ('Z', 'X')

    def _wait_dead(self, pid, seconds=10):
        limit = time.monotonic() + seconds
        while self._alive(pid) and time.monotonic() < limit:
            time.sleep(0.02)
        return not self._alive(pid)

    def _wait_started(self, pidfile, proc=None):
        limit = time.monotonic() + 15
        while time.monotonic() < limit and not pidfile.exists():
            if proc is not None and proc.poll() is not None:
                self.fail(f'the pane-side helper died early: {proc.stderr.read().decode()[-500:]}')
            time.sleep(0.02)
        self.assertTrue(pidfile.exists(), 'the child never started')
        return int(pidfile.read_text().strip())

    @staticmethod
    def _kill(pid):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)

    @unittest.skipUnless(sys.platform == 'linux' and Path('/proc').is_dir(),
                         'the parent-death tie is the Linux PR_SET_PDEATHSIG contract')
    def test_child_dies_with_the_pane_that_started_it(self):
        """Kill the process running _child; its sleeping child must be gone, not orphaned."""
        with tempfile.TemporaryDirectory(dir='/tmp/opencode') as root:
            pidfile = Path(root) / 'child.pid'
            pane = Path(seal_queue.__file__).resolve().parent
            scripts = pane.parent / 'scripts'
            sleep = f'echo $$ > {shlex.quote(str(pidfile))}; exec sleep 60'
            helper = ('import sys\n'
                      f'sys.path[:0] = [{str(pane)!r}, {str(scripts)!r}]\n'
                      'import seal_queue\n'
                      f'seal_queue._child(["bash", "-c", {sleep!r}], 120)\n')
            pane_proc = subprocess.Popen([sys.executable, '-c', helper],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            pid = None
            try:
                pid = self._wait_started(pidfile, pane_proc)
                pane_proc.kill()
                pane_proc.wait(timeout=10)
                self.assertTrue(self._wait_dead(pid), 'the seal-scan child outlived the pane that started it')
            finally:
                if pid is not None:
                    self._kill(pid)
                if pane_proc.poll() is None:
                    pane_proc.kill()
                    pane_proc.wait(timeout=10)

    @unittest.skipUnless(sys.platform == 'linux' and Path('/proc').is_dir(),
                         'the parent-death tie is the Linux PR_SET_PDEATHSIG contract')
    def test_deadline_kills_and_reaps_the_whole_owned_group(self):
        """A deadline stops both the owned leader and a descendant that inherits its pipes."""
        with tempfile.TemporaryDirectory(dir='/tmp/opencode') as root:
            pidfile = Path(root) / 'child.pid'
            script = f'sleep 60 & child=$!; echo $$ $child > {shlex.quote(str(pidfile))}; wait'
            argv = ['bash', '-c', script]
            started = time.monotonic()
            code, out, err = seal_queue._child(argv, 0.5)
            self.assertEqual(code, 'deadline')
            self.assertLess(time.monotonic() - started, 30)
            pids = [int(value) for value in pidfile.read_text().split()]
            self.assertEqual(len(pids), 2)
            try:
                for pid in pids:
                    self.assertTrue(self._wait_dead(pid), 'the deadline left an owned process running')
            finally:
                for pid in pids:
                    if self._alive(pid):
                        self._kill(pid)

    @unittest.skipUnless(sys.platform == 'linux' and Path('/proc').is_dir(),
                         'the parent-death tie is the Linux PR_SET_PDEATHSIG contract')
    def test_an_abandoned_read_kills_and_reaps_only_its_own_group(self):
        """A read exception through _child preserves the exception and reaps its actual spawned child."""
        with tempfile.TemporaryDirectory(dir='/tmp/opencode') as root:
            pidfile = Path(root) / 'child.pid'
            original_popen = subprocess.Popen
            spawned = []

            def start(*args, **kwargs):
                self.assertNotIn('preexec_fn', kwargs)
                child = original_popen(*args, **kwargs)
                spawned.append(child)
                communicate = child.communicate

                def interrupted(*args, **kwargs):
                    self._wait_started(pidfile, child)
                    child.communicate = communicate
                    raise OSError('Fixture read was abandoned')

                child.communicate = interrupted
                return child

            try:
                with mock.patch.object(seal_queue.subprocess, 'Popen', start):
                    with self.assertRaisesRegex(OSError, 'Fixture read was abandoned'):
                        seal_queue._child(
                            ['bash', '-c', f'echo $$ > {shlex.quote(str(pidfile))}; exec sleep 60'], 30)
                self.assertEqual(len(spawned), 1)
                self.assertIsNotNone(spawned[0].returncode)
                self.assertTrue(self._wait_dead(spawned[0].pid), 'the abandoned read left its child running')
            finally:
                for child in spawned:
                    if child.poll() is None:
                        child.kill()
                        child.wait(timeout=10)

    @unittest.skipUnless(sys.platform == 'linux', 'the parent-death tie uses Linux prctl')
    def test_parent_death_before_bootstrap_never_executes_the_command(self):
        """An already-changed parent is detected after prctl, before the real command can start."""
        with tempfile.TemporaryDirectory(dir='/tmp/opencode') as root:
            marker = Path(root) / 'must-not-run'
            command = ['bash', '-c', f'touch {shlex.quote(str(marker))}']
            result = subprocess.run(
                [seal_queue._PYTHON, '-c', seal_queue._DIE_WITH_PARENT, '0', *command],
                capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 70)
            self.assertFalse(marker.exists())


class Route(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.monkey = pytest.MonkeyPatch()
        self.addCleanup(self.monkey.undo)
        self.engine_path, settings = scenario(Path(self.temp.name), self.monkey)
        self.pins = SessionPins(settings.mark_path('stars'), settings.mark_lock('stars'), clock=lambda: 1234.5)
        self.cards = ProgramCards(settings.mark_path('cards'), settings.mark_lock('cards'))
        self.ledger = {}
        self.child = FakeChild()
        # The queue's injected store is the same private engine file the real Hub reads, so a POST's committed
        # rows are what the refreshed Hub publication answers.
        self.store = Store.open()
        ensure_prog(self.store)
        ProgRecords(self.store).mark_migrated()
        meta_index.ensure(self.store)
        self.queue = SealQueue(store=self.store, runner=self.child, gap=0)
        self.room = {}
        self.hub = AppRoomHub(self.engine_path, cards=self.cards, interval=3600)
        set_hub(self.hub)
        self.assertTrue(self.hub._lap().status == 'ready', self.hub.snapshot().reasons)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.session_pins = self.pins
        self.httpd.program_cards = self.cards
        self.httpd.session_universe = UniverseEvidence(settings=settings, pins=self.pins, ledger=lambda: self.ledger)
        self.httpd.seal_queue = self.queue
        self.httpd.seal_scan = SealScan(runner=lambda argv, deadline: (0, json.dumps(
            {'as_of': 77, 'programs': [{'core': 'ARCH01', 'archived': True}]}), ''))
        self.httpd.program_card_snapshot = server.pane_program_cards.SnapshotBuilder(
            self.cards, self.pins, self.httpd.session_universe, interval=3600, programs=lambda: self.room,
            seals=lambda: server.pane_program_cards.seal_block(self.httpd)).start()
        self.httpd.program_card_snapshot.refresh(wait=True)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        assert 'ManagerLibrary' not in load().library_dir

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.httpd.program_card_snapshot.close()
        self.hub.stop()
        self.store.close()
        self.temp.cleanup()

    def request(self, route, method='GET', data=None, headers=None):
        if route.split('?', 1)[0] == '/api/program-cards':
            # Direct worker runs and seal-record writes commit outside the route: publish them, then rebuild.
            self.assertTrue(self.hub._lap().status == 'ready', self.hub.snapshot().reasons)
            self.httpd.program_card_snapshot.refresh(wait=True)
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
        # The answer is the refreshed Hub publication over rows this POST actually committed.
        assert [(e['core'], e['state']) for e in ProgRecords(self.store).seal_queue_status(self.store)['entries']] == [
            ('LIVE01', 'queued'), ('ARCH01', 'queued')]
        assert self.queue.run_one()['state'] == 'done' and self.child.calls[0][3] == 'LIVE01'
        assert [e['state'] for e in ProgRecords(self.store).seal_queue_status(self.store)['entries']] == ['done', 'queued']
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
        # The Hub's seals_latest is ProgRecords' own record, the one production seal store; no JSONL ledger.
        records = ProgRecords(self.store)
        records.record_seal_entry('[ap:STOP01]', sealed_at_ms=5, seal_ap='[ap:SEAL01]', by='oc_seal',
                                  via='app:phone', outcome='stopped')
        records.record_seal_entry('[ap:REOP01]', sealed_at_ms=5, seal_ap='[ap:SEAL02]', by='oc_seal')
        records.record_seal_entry('[ap:REOP01]', sealed_at_ms=5, seal_ap='[ap:SEAL02]', by='oc_seal',
                                  state='reopened')
        # The evidence ledger the injected program answer reads is the same real record the Hub publishes.
        self.ledger.update(ProgRecords.seals_latest(self.store))
        # Program Core's lifecycle is the one source of a card row's sealed state (W1-F2); name it here.
        self.room['STOP01'] = {'lifecycle': {'sealed': 'stopped'}}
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
            assert [(e['core'], e['action'], e['state'])
                    for e in ProgRecords(self.store).seal_queue_status(self.store)['entries'][-2:]] == [
                ('REL001', action, 'queued'), ('REL002', action, 'queued')]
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

    def test_u03_seal_route_queues_a_pause_and_an_unpause_and_refuses_a_bulk_pause(self):
        base = {'schemaVersion': 1, 'action': 'pause', 'via': 'app:desktop', 'items': [{'core': 'PAUS01'}]}
        status, answer = self.request('/api/program-seal', 'POST', base)
        assert status == 200 and [(e['core'], e['action']) for e in answer['queued']] == [('PAUS01', 'pause')]
        assert answer['queue']['entries'][-1]['state'] == 'queued'
        status, answer = self.request('/api/program-seal', 'POST', {
            'schemaVersion': 1, 'action': 'unpause', 'via': 'app:phone', 'items': [{'core': 'UNPA01'}]})
        assert status == 200 and [(e['core'], e['action']) for e in answer['queued']] == [('UNPA01', 'unpause')]
        for change in ({'batch': True}, {'items': [{'core': 'PAUS02'}, {'core': 'PAUS03'}]}):
            status, _ = self.request('/api/program-seal', 'POST', {**base, **change})
            assert status == 400
        assert [e['core'] for e in self.queue.status()['entries']] == ['PAUS01', 'UNPA01']
        # The press runs the pause script with its own argv, never the seal's.
        assert self.queue.run_one()['state'] == 'done'
        assert self.child.calls[0] == ['bash', str(seal_queue.OC_SH), 'pause', 'PAUS01', '--by', 'Dan',
                                       '--via', 'app:desktop', '--json']


if __name__ == '__main__':
    unittest.main()
