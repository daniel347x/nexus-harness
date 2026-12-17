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

    def test_whitespace_clears_and_clearing_nothing_leaves_no_note(self):
        store = SessionNotes()
        assert store.set_note(KEY, ' \n\t ') is None
        assert store.all() == {}  # a whitespace-only note is no visible note
        store.set_note(KEY, 'text')
        store.set_note(KEY, '\r\n  ')
        assert store.all() == {}

    def test_an_unchanged_save_is_idempotent(self):
        store = SessionNotes(clock=lambda: 1)
        first = store.set_note(KEY, 'same text')
        store.clock = lambda: 9
        assert store.set_note(KEY, 'same text') == first  # pinned_at and noted both stay
        assert store.note_versions(KEY)['current'] == 'same text'


if __name__ == '__main__':
    unittest.main()
