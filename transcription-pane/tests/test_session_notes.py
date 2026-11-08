"""Session notes: the independent store and shape, and a note outliving its star."""
import scratch_settings
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from bookmarks import Bookmarks
from oc_history_settings import load
from oc_pins import SessionPins
from session_notes import NOTE_LIMIT, SessionNotes
from showcase import Showcase

KEY = 'session:opencode:ses_abcdefgh'
CLAUDE = 'session:claude:cc-11111111-2222-4333-8444-555555555555'


class SessionNotesStore(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        tmp = Path(folder.name)
        config = tmp / 'history.json'
        config.write_text(json.dumps({key: str(tmp / value) for key, value in (
            ('library_dir', 'library'), ('lock_dir', 'locks'),
            ('archive_path', 'archive.sqlite3'), ('export_dir', 'exports'))}))
        patch = mock.patch.dict(os.environ, {'OC_SESSION_HISTORY_CONFIG': str(config)})
        patch.start()
        self.addCleanup(patch.stop)
        self.settings = load()

    def test_file_lock_payload_and_idempotence(self):
        store = SessionNotes(clock=lambda: 12.5)
        assert store.path == Path(self.settings.mark_path('session_notes'))
        assert store.path.parent == Path(self.settings.app_marks_dir)  # A machine move brings app-marks/ whole.
        assert store.lock_path == Path(self.settings.mark_lock('session_notes'))
        assert store.all() == {} and not store.path.exists()
        assert store.set_note(KEY, 'why this matters') == {'pinned_at': 12.5, 'note': 'why this matters', 'noted': 12.5}
        store.clock = lambda: 99
        before = store.path.read_bytes(), store.path.stat().st_mtime_ns
        store.set_note(KEY, 'why this matters')
        assert (store.path.read_bytes(), store.path.stat().st_mtime_ns) == before
        assert json.loads(before[0]) == {'schemaVersion': 1, 'notes': {KEY: {'pinned_at': 12.5, 'note': 'why this matters', 'noted': 12.5}}}
        assert not list(Path(self.settings.library_dir).rglob('*.lock'))


    def test_a_fresh_read_keeps_the_whole_text(self):
        """The store copied literally from Bookmarks (_retain_programs False) keeps only pinned_at on read."""
        text = 'first line\n\n  indented, with a blank above\nlast line 📝'
        store = SessionNotes(clock=lambda: 1)
        store.set_note(KEY, text)
        assert SessionNotes().all() == {KEY: {'pinned_at': 1, 'note': text, 'noted': 1}}
        assert SessionNotes().get(KEY)['note'] == text
        assert store.all()[KEY]['note'] == text


    def test_keys_are_permanent_session_keys_only(self):
        store = SessionNotes()
        for key in (None, '', 'program:ABC123', 'session:', 'ses_abcdefgh', 'session:opencode:nope', 'session:claude:cc-not-a-uuid'):
            with self.assertRaises(ValueError):
                store.set_note(key, 'text')
        assert not store.path.exists()
        subagent = CLAUDE + '/agent-a1b2c3'
        for key in (KEY, CLAUDE, subagent):
            store.set_note(key, 'text')
        assert set(store.all()) == {KEY, CLAUDE, subagent}


    def test_retention_stays_empty_and_clearing_deletes(self):
        store = SessionNotes(clock=lambda: 1)
        store.set_note(KEY, 'text')
        store.set_note(KEY, '')
        assert json.loads(store.path.read_text()) == {'schemaVersion': 1, 'notes': {}}
        assert store._retained == {} and store.all() == {}
        store.clock = lambda: 2
        assert store.set_note(KEY, 'again') == {'pinned_at': 2, 'note': 'again', 'noted': 2}  # A cleared note leaves nothing behind.
        assert set(json.loads(store.path.read_text())) == {'schemaVersion', 'notes'}


    def test_whitespace_clears_and_clearing_nothing_writes_nothing(self):
        store = SessionNotes()
        assert store.set_note(KEY, ' \n\t ') is None
        assert not store.path.exists()
        store.set_note(KEY, 'text')
        store.set_note(KEY, '\r\n  ')
        assert store.all() == {}


    def test_an_edit_keeps_the_first_time_and_normalises_line_breaks(self):
        store = SessionNotes(clock=lambda: 1)
        store.set_note(KEY, 'one')
        store.clock = lambda: 2
        # noted: when the text last changed (an unchanged save above keeps it: idempotence).
        assert store.set_note(KEY, '  two\r\nthree\rfour\n') == {'pinned_at': 1, 'note': 'two\nthree\nfour', 'noted': 2}
        assert {'one', '  two\r\nthree\rfour\n', 'two\nthree\nfour'} <= {v['text'] for v in store.note_versions(KEY)['versions']}


    def test_the_limit_and_the_type(self):
        store = SessionNotes()
        store.set_note(KEY, 'x' * NOTE_LIMIT)
        for bad in ('x' * (NOTE_LIMIT + 1), None, 3, ['text']):
            with self.assertRaises(ValueError):
                store.set_note(KEY, bad)
        assert store.all()[KEY]['note'] == 'x' * NOTE_LIMIT


    def test_a_mutation_re_reads_and_preserves_unreadable_bytes(self):
        first, second = SessionNotes(), SessionNotes()
        first.set_note(KEY, 'one')
        second.set_note(CLAUDE, 'two')  # A note set elsewhere after this instance's read survives.
        first.set_note(KEY, 'three')
        assert {key: entry['note'] for key, entry in SessionNotes().all().items()} == {KEY: 'three', CLAUDE: 'two'}
        first.path.write_text('{broken')
        assert SessionNotes().all() == {}
        first.set_note(KEY, 'after')
        assert [path.read_text() for path in first.path.parent.glob('session-notes.json.unreadable-*')] == ['{broken']


    def test_a_note_outlives_unstar_and_re_star_because_it_is_not_in_the_star_file(self):
        stars, notes = SessionPins(clock=lambda: 7), SessionNotes(clock=lambda: 1)
        stars.set(KEY)
        notes.set_note(KEY, 'why I starred this')
        before = notes.path.read_bytes(), notes.path.stat().st_mtime_ns
        assert 'why I starred this' not in stars.path.read_text()
        stars.set(KEY, False)
        assert stars.get(KEY) is None and KEY not in stars.path.read_text()  # A session unstar deletes outright.
        assert notes.all()[KEY]['note'] == 'why I starred this'
        stars.set(KEY)
        assert stars.get(KEY) == {'pinned_at': 7}
        assert (notes.path.read_bytes(), notes.path.stat().st_mtime_ns) == before


    def test_a_note_needs_no_star_and_gives_no_star(self):
        stars, notes = SessionPins(), SessionNotes()
        notes.set_note(KEY, 'noted, never starred')
        assert stars.all() == {} and not stars.path.exists()
        assert stars.standing()['pins'] == {}  # The trim gate's reading of the star store sees no star.


    def test_every_other_mark_store_is_byte_identical(self):
        stars, showcase, bookmarks, notes = SessionPins(), Showcase(), Bookmarks(), SessionNotes()
        stars.set(KEY)
        showcase.set(KEY)
        bookmarks.set('program:BOOK01')
        before = stars.path.read_bytes(), showcase.path.read_bytes(), bookmarks.path.read_bytes()
        notes.set_note(KEY, 'text')
        notes.set_note(KEY, '')
        assert (stars.path.read_bytes(), showcase.path.read_bytes(), bookmarks.path.read_bytes()) == before


if __name__ == '__main__':
    unittest.main()
