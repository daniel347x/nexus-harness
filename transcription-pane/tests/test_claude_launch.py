"""New Manager (claude_launch.py): one U2-P5 start act and the display records around it.

Every double is test-named and injected: the runner is a plain function, the name store is a
dict-backed double, and nothing opens the engine store, the host or a live file.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import unittest.mock
import uuid

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'scripts'))
sys.path.insert(0, str(REPO / 'transcription-pane'))

import claude_launch  # noqa: E402
from claude_reader import ReaderError  # noqa: E402

CLAUDE = 'claude-opus-4-5'


class Names:
    """The SessionNames double: remembers one set call per session."""

    def __init__(self):
        self.saved = {}

    def set(self, native_uuid, name, *, manager_session=None):
        self.saved[native_uuid] = (name, manager_session)
        return name


class Runner:
    """U2-P5's manager-start double: records the exact request and answers its own record."""

    def __init__(self, answer=None):
        self.calls = []
        self.answer = answer

    def __call__(self, **request):
        self.calls.append(request)
        if self.answer is not None:
            return self.answer
        return {'status': 'launch_requested', 'sent': False, 'session': 'cc-' + request['native_uuid'],
                'seat': 'role:primary', 'seat_number': 9, 'seat_input': 'first', 'warnings': ['w'],
                'record': {'native_uuid': request['native_uuid'], 'generation': 1, 'state': 'ready'}}


def launch(runner, **overrides):
    args = {'native_uuid': str(uuid.uuid4()), 'name': 'Manager-Session-9', 'model': CLAUDE,
            'effort': 'high', 'names': Names(), 'manager_session': '9', 'start': runner}
    args.update(overrides)
    return claude_launch.launch_new_manager(**args)


class NewManagerTests(unittest.TestCase):
    def test_one_u2_p5_start_with_the_browser_uuid_and_the_typed_number(self):
        runner, names = Runner(), Names()
        reply = launch(runner, names=names)
        self.assertEqual(len(runner.calls), 1)
        request = runner.calls[0]
        self.assertEqual(request['model'], CLAUDE)
        self.assertEqual(request['effort'], 'high')
        self.assertEqual(request['manager_session'], '9')
        self.assertEqual(request['name'], 'Manager-Session-9')
        self.assertIsNone(request['first_input'])
        self.assertNotIn('number', request)
        self.assertEqual(names.saved['cc-' + request['native_uuid']], ('Manager-Session-9', '9'))
        self.assertEqual(reply['executionId'], 'cc-' + request['native_uuid'])
        self.assertEqual(reply['seat'], 'role:primary')
        self.assertEqual(reply['seatNumber'], 9)
        self.assertEqual(reply['generation'], 1)
        self.assertFalse(reply['sent'])
        self.assertEqual(reply['managerSession'], '9')
        self.assertEqual(reply['warnings'], ['w'])

    def test_the_browser_uuid_is_the_only_replay_key(self):
        native = str(uuid.uuid4())
        runner = Runner()
        first = launch(runner, native_uuid=native)
        second = launch(runner, native_uuid=native)
        self.assertEqual(first['executionId'], second['executionId'])
        self.assertEqual([call['native_uuid'] for call in runner.calls], [native, native])

    def test_the_default_start_requires_attested_app_and_dan_door(self):
        from engine.store import Store

        with tempfile.TemporaryDirectory() as folder:
            store_dir = Path(folder) / 'engine'
            Store.open(store_dir / 'engine.sqlite3', create=True).close()
            with unittest.mock.patch.dict(os.environ, {'OC_ENGINE_DIR': str(store_dir)}):
                with self.assertRaises(ReaderError) as caught:
                    launch(None, start=None, first_input='opener')
        self.assertEqual(caught.exception.code, 403)
        self.assertIn(caught.exception.status, ('not_attested', 'dan_door_required'))

    def test_schema_refusals_before_any_launch(self):
        runner = Runner()
        cases = [
            ({'native_uuid': 'not-a-uuid'}, 400),
            ({'native_uuid': str(uuid.uuid4()).upper()}, 400),
            ({'name': '  '}, 400),
            ({'name': 'x' * 81}, 400),
            ({'manager_session': 'nope'}, 400),
            ({'effort': 'ultra'}, 400),
            ({'backend': 'opencode'}, 400),
        ]
        for overrides, code in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(ReaderError) as caught:
                    launch(runner, **overrides)
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(runner.calls, [])

    def test_a_different_session_answer_is_refused(self):
        other = str(uuid.uuid4())
        runner = Runner({'status': 'launch_requested', 'session': 'cc-' + other,
                         'record': {'native_uuid': other, 'generation': 1, 'state': 'ready'}})
        with self.assertRaises(ReaderError) as caught:
            launch(runner)
        self.assertEqual((caught.exception.code, caught.exception.status), (502, 'reply-mismatch'))

    def test_a_refusing_launcher_is_reported_as_refused(self):
        def refuse(**request):
            raise RuntimeError('primary_already_seated')
        with self.assertRaises(ReaderError) as caught:
            launch(refuse)
        self.assertEqual((caught.exception.code, caught.exception.status), (409, 'refused'))
        self.assertIn('primary_already_seated', str(caught.exception))


class RecordTests(unittest.TestCase):
    def test_next_manager_session_reads_room_seat_number_and_typed_stamps(self):
        def held(number):
            return lambda: {'ok': True, 'data': {
                'seat': 'role:primary', 'status': 'held',
                'holder': 'cc-11111111-1111-4111-8111-111111111111',
                'seat_number': number}}
        self.assertEqual(claude_launch.next_manager_session(room=held(9)), 10)
        self.assertEqual(claude_launch.next_manager_session(('12', '7-a'), room=held(None)), 13)
        self.assertEqual(claude_launch.next_manager_session(room=held(None)), 1)

        def unreadable():
            return {'ok': False, 'code': 'unknown_coverage', 'message': 'no row'}
        with self.assertRaises(ReaderError) as caught:
            claude_launch.next_manager_session(room=unreadable)
        self.assertEqual(caught.exception.code, 503)

    def test_session_names_require_an_exact_recorded_id_and_never_guess_an_engine(self):
        names = claude_launch.SessionNames
        native = '11111111-1111-4111-8111-111111111111'
        self.assertEqual(names._to_subject('cc-' + native), 'session:cc-' + native)
        self.assertEqual(names._to_subject('agy-' + native), 'session:agy-' + native)
        self.assertEqual(names._to_subject('ses_abcdefgh'), 'session:ses_abcdefgh')
        self.assertEqual(names._to_subject('session:cc-' + native), 'session:cc-' + native)
        for bare in (native, native.upper(), 'not-an-id', ''):
            with self.subTest(bare=bare), self.assertRaises(ValueError):
                names._to_subject(bare)

    def test_names_and_apply_names_are_display_only(self):
        self.assertEqual(claude_launch.valid_name('  Manager-Session-9 '), 'Manager-Session-9')
        self.assertIsNone(claude_launch.valid_name('bad\x00name'))
        self.assertEqual(claude_launch.valid_manager_session('0363-a'), '363-a')
        self.assertIsNone(claude_launch.valid_manager_session(True))

        rows = [{'uuid': 'u1'}, {'uuid': 'u2', 'parentUuid': 'p'}, {'uuid': 'u1', 'role': 'subagent'}]
        out = claude_launch.apply_names([dict(row) for row in rows], {'u1': 'chosen'})
        self.assertEqual(out[0]['sessionLabel'], 'chosen')
        self.assertNotIn('sessionLabel', out[1])
        self.assertNotIn('sessionLabel', out[2])

    def test_first_messages_keep_their_templates_and_strict_writes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'first-messages.json'
            lock = Path(folder) / 'first-messages.lock'
            messages = claude_launch.FirstMessages(path=path, lock_path=lock)
            self.assertEqual(messages.get()['manager'], claude_launch.DEFAULT_FIRST_MESSAGES['manager'])
            messages.set({'manager': 'dan wrote this'})
            self.assertEqual(json.loads(path.read_text())['messages'], {'manager': 'dan wrote this'})
            self.assertEqual(messages.get()['manager'], 'dan wrote this')
            messages.set({'manager': claude_launch.DEFAULT_FIRST_MESSAGES['manager']})
            self.assertEqual(messages.get()['manager'], claude_launch.DEFAULT_FIRST_MESSAGES['manager'])
            self.assertEqual(messages.get()['custom'], {'manager': False, 'subSession': False})


if __name__ == '__main__':
    unittest.main()
