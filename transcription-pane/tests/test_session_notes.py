"""Session notes on the migrated engine store: the independent store and its shape, and a note outliving its star.

Every test seeds a private, migrated ``engine.sqlite3`` through ``_mark_store_fixture``; a note is one
``mark_notes(subject_kind='session')`` row and its versions are ``mark_history``. There is no Library note
file, no ``app-marks/recovery/`` folder, and no star row behind a note.
"""
import sys
import tempfile
from pathlib import Path
import unittest

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mark_store_fixture import scenario, sql_rows  # noqa: E402  (also sets the pane and scripts paths)

from bookmarks import Bookmarks  # noqa: E402
from oc_pins import SessionPins  # noqa: E402
from session_notes import NOTE_LIMIT, SessionNotes  # noqa: E402
from showcase import Showcase  # noqa: E402

KEY = 'session:opencode:ses_abcdefgh'
CLAUDE = 'session:claude:cc-11111111-2222-4333-8444-555555555555'


class SessionNotesStore(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir='/tmp/opencode')
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        patch = pytest.MonkeyPatch()
        self.addCleanup(patch.undo)
        self.path, self.settings = scenario(self.tmp, patch)

    def notes(self, native):
        return sql_rows(self.path, "SELECT * FROM mark_notes WHERE subject_kind='session' AND subject_id=?", (native,))

    def test_a_fresh_read_keeps_the_whole_text(self):
        """The store keeps the exact text: line breaks, blanks and indentation survive a fresh read."""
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
        assert store.all() == {}  # nothing was stored for any refused key
        subagent = CLAUDE + '/agent-a1b2c3'
        for key in (KEY, CLAUDE, subagent):
            store.set_note(key, 'text')
        assert set(store.all()) == {KEY, CLAUDE, subagent}

    def test_retention_stays_empty_and_clearing_leaves_no_note(self):
        store = SessionNotes(clock=lambda: 1)
        store.set_note(KEY, 'text')
        store.set_note(KEY, '')
        assert store.all() == {}  # no entry is retained for the page
        assert [row for row in self.notes('ses_abcdefgh') if row['text']] == []
        store.clock = lambda: 2
        # The cleared row keeps the first creation time; only its text and noted time moved.
        assert store.set_note(KEY, 'again') == {'pinned_at': 1, 'note': 'again', 'noted': 2}

    def test_whitespace_clears_and_clearing_nothing_leaves_no_note(self):
        store = SessionNotes()
        assert store.set_note(KEY, ' \n\t ') is None
        assert store.all() == {}  # a whitespace-only note is no visible note
        store.set_note(KEY, 'text')
        store.set_note(KEY, '\r\n  ')
        assert store.all() == {}

    def test_an_edit_keeps_the_first_time_and_normalises_line_breaks(self):
        store = SessionNotes(clock=lambda: 1)
        store.set_note(KEY, 'one')
        store.clock = lambda: 2
        # noted: when the text last changed (an unchanged save above keeps it: idempotence).
        assert store.set_note(KEY, '  two\r\nthree\rfour\n') == {'pinned_at': 1, 'note': 'two\nthree\nfour', 'noted': 2}
        # Versions are the stored (normalised) texts: the pre-normalisation submission is not a version now.
        assert {'one', 'two\nthree\nfour'} <= {v['text'] for v in store.note_versions(KEY)['versions']}

    def test_an_unchanged_save_is_idempotent(self):
        store = SessionNotes(clock=lambda: 1)
        first = store.set_note(KEY, 'same text')
        store.clock = lambda: 9
        assert store.set_note(KEY, 'same text') == first  # pinned_at and noted both stay
        assert store.note_versions(KEY)['current'] == 'same text'

    def test_the_limit_and_the_type(self):
        store = SessionNotes()
        store.set_note(KEY, 'x' * NOTE_LIMIT)
        for bad in ('x' * (NOTE_LIMIT + 1), None, 3, ['text']):
            with self.assertRaises(ValueError):
                store.set_note(KEY, bad)
        assert store.all()[KEY]['note'] == 'x' * NOTE_LIMIT

    def test_a_mutation_reads_fresh_and_keeps_another_writer(self):
        first, second = SessionNotes(), SessionNotes()
        first.set_note(KEY, 'one')
        second.set_note(CLAUDE, 'two')  # A note set elsewhere after this instance's read survives.
        first.set_note(KEY, 'three')
        assert {key: entry['note'] for key, entry in SessionNotes().all().items()} == {KEY: 'three', CLAUDE: 'two'}

    def test_a_note_outlives_unstar_and_re_star_because_it_is_not_a_star_row(self):
        stars, notes = SessionPins(clock=lambda: 7), SessionNotes(clock=lambda: 1)
        stars.set(KEY)
        notes.set_note(KEY, 'why I starred this')
        assert not sql_rows(self.path, "SELECT * FROM mark_marks WHERE subject='session:' AND kind='star'")
        assert notes.all()[KEY]['note'] == 'why I starred this'
        stars.set(KEY, False)
        assert stars.get(KEY) is None  # A session unstar clears outright.
        assert notes.all()[KEY]['note'] == 'why I starred this'  # The note was never in the star row.
        stars.set(KEY)
        assert stars.get(KEY) == {'pinned_at': 7}
        assert notes.all()[KEY] == {'pinned_at': 1, 'note': 'why I starred this', 'noted': 1}

    def test_a_note_needs_no_star_and_gives_no_star(self):
        stars, notes = SessionPins(), SessionNotes()
        notes.set_note(KEY, 'noted, never starred')
        assert stars.all() == {}
        assert stars.standing()['pins'] == {}  # The trim gate's reading of the star store sees no star.

    def test_every_other_mark_store_is_untouched(self):
        stars, showcase, bookmarks, notes = SessionPins(), Showcase(), Bookmarks(), SessionNotes()
        stars.set(KEY)
        showcase.set(KEY)
        bookmarks.set('program:BOOK01')
        before = (stars.all(), showcase.all(), bookmarks.all())
        notes.set_note(KEY, 'text')
        notes.set_note(KEY, '')
        assert (stars.all(), showcase.all(), bookmarks.all()) == before


if __name__ == '__main__':
    unittest.main()
