"""New Manager's display records (claude_launch.py): the next number, names and first messages.

The launch route itself, and the name it writes, are tested over a real Handler and MarkStore in
test_w5a_app_marks_routes.py. Nothing here opens the engine store, the host or a live file.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'scripts'))
sys.path.insert(0, str(REPO / 'transcription-pane'))

import claude_launch  # noqa: E402
from claude_reader import ReaderError  # noqa: E402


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
