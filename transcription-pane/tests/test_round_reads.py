"""round-reads on the migrated engine store: explicit read/unread per conversation and the shared baseline.

A round's state is one ``mark_marks(kind='read')`` row under ``turn:<prefixed sid>@<message>`` and the
baseline is ``mark_meta['round_reads_since']``. Every test seeds a private, migrated ``engine.sqlite3``
through ``_mark_store_fixture``; there is no Library shard, no ``since.json`` and no lock file.
"""
import sys
from pathlib import Path
import unittest

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mark_store_fixture import T0, scenario, sql_rows  # noqa: E402  (also sets the pane and scripts paths)

from round_reads import MAX_KEYS, RoundReads  # noqa: E402

SESSION = 'claude:cc-11111111-2222-4333-8444-555555555555'
OTHER = 'opencode:ses_abcdefgh'
SUBAGENT = SESSION + '/agent-a1b2c3'


def key(message, session=SESSION):
    return f'item:{session}@{message}'


class RoundReadsStore(unittest.TestCase):
    def setUp(self):
        folder = Path('/tmp/opencode')
        folder.mkdir(parents=True, exist_ok=True)
        import tempfile
        self._folder = tempfile.TemporaryDirectory(dir=str(folder))
        self.addCleanup(self._folder.cleanup)
        self.tmp = Path(self._folder.name)
        patch = pytest.MonkeyPatch()
        self.addCleanup(patch.undo)
        self.path, self.settings = scenario(self.tmp, patch)
        self.now = 1000.0
        self.store = RoundReads(clock=lambda: self.now)

    def rows(self, session=SESSION):
        return sql_rows(self.path, "SELECT * FROM mark_marks WHERE kind='read' AND cleared_at IS NULL AND subject LIKE ?",
                        ('turn:' + session.partition(':')[2] + '@%',))

    def test_absent_reads_empty_with_an_unknown_baseline(self):
        reply = self.store.read(SESSION)
        assert reply == {'schemaVersion': 1, 'kind': 'round-reads', 'session': SESSION, 'since': None,
                         'revision': reply['revision'], 'reads': {}}
        assert reply['revision'] == '0.0'  # no shard mark and no baseline have moved yet
        assert self.rows() == []

    def test_write_true_false_and_null_with_server_time(self):
        store = self.store
        reply = store.write(SESSION, {key('msg_a'): True, key('msg_b'): False})
        assert reply['reads'] == {key('msg_a'): {'read': True, 'at': 1000.0}, key('msg_b'): {'read': False, 'at': 1000.0}}
        assert reply == {**store.read(SESSION), 'reads': reply['reads']}
        assert {row['value'] for row in self.rows()} == {'1', '0'}
        self.now = 2000.0
        reply = store.write(SESSION, {key('msg_a'): False, key('msg_b'): None})
        assert reply['reads'] == {key('msg_a'): {'read': False, 'at': 2000.0}}  # `read: false` is kept; null removes.
        assert RoundReads().read(SESSION)['reads'] == reply['reads']  # What a restarted server would read.

    def test_a_repeated_true_keeps_one_row_and_the_latest_server_time(self):
        store = self.store
        store.write(SESSION, {key('msg_a'): True})
        before = store.revision(SESSION)
        self.now = 5000.0
        # A repeated True is one row and takes the new server time; a null for a never-written key writes nothing.
        assert store.write(SESSION, {key('msg_a'): True, key('msg_never'): None})['reads'][key('msg_a')]['at'] == 5000.0
        assert len(self.rows()) == 1 and store.revision(SESSION) != before
        store.write(OTHER, {key('msg_x', OTHER): None})
        assert sql_rows(self.path, "SELECT * FROM mark_marks WHERE kind='read' AND subject LIKE 'turn:ses_abcdefgh@%'") == []

    def test_a_mutation_reads_fresh_and_keeps_another_writer(self):
        first, second = RoundReads(clock=lambda: self.now), RoundReads(clock=lambda: self.now)
        first.write(SESSION, {key('msg_a'): True})
        second.write(SESSION, {key('msg_b'): True})
        assert set(first.write(SESSION, {key('msg_c'): False})['reads']) == {key('msg_a'), key('msg_b'), key('msg_c')}

    def test_a_subagents_rounds_are_its_own_turn_range(self):
        self.store.write(SESSION, {key('msg_a'): True})
        self.store.write(SUBAGENT, {key('msg_b', SUBAGENT): False})
        assert set(self.store.read(SESSION)['reads']) == {key('msg_a')}
        assert set(self.store.read(SUBAGENT)['reads']) == {key('msg_b', SUBAGENT)}

    def test_foreign_keys_bad_values_and_batch_bounds_are_refused(self):
        store = self.store
        for changes in ({}, None, [], {key('msg_a', OTHER): True}, {'item:nope': True}, {key('msg_a'): 1},
                        {key('msg_a'): 'true'}, {key(f'msg_{n}'): True for n in range(MAX_KEYS + 1)}):
            with self.subTest(changes=str(changes)[:60]), self.assertRaises(ValueError):
                store.write(SESSION, changes)
        for session in (None, 'claude:cc-nope', 'session:' + SESSION, key('msg_a')):
            with self.assertRaises(ValueError):
                store.write(session, {key('msg_a'): True})
            with self.assertRaises(ValueError):
                store.read(session)
        assert self.rows() == []

    def test_a_2000_key_batch_is_one_mutation(self):
        store = self.store
        batch = {key(f'msg_{n:04d}'): True for n in range(MAX_KEYS)}
        reply = store.write(SESSION, batch)
        assert len(reply['reads']) == MAX_KEYS and all(entry == {'read': True, 'at': 1000.0} for entry in reply['reads'].values())
        self.now = 3000.0
        undo = store.write(SESSION, {k: None for k in batch})  # Mark all read's Undo: the previous values, null where none.
        assert undo['reads'] == {}

    def test_since_is_the_shared_baseline_and_never_advanced_by_a_read(self):
        sql_rows(self.path, "INSERT INTO mark_meta VALUES ('round_reads_since',?,?)", (str(T0), T0))
        assert self.store.since() == T0
        self.now = 9999.0
        assert self.store.read(SESSION)['since'] == T0
        assert RoundReads(clock=lambda: self.now).since() == T0  # Another server, the same baseline.
        self.store.write(SESSION, {key('msg_a'): True})
        assert self.store.since() == T0 and RoundReads().since() == T0  # A write never moves the baseline.

    def test_an_absent_baseline_reads_as_none_and_is_never_invented(self):
        assert self.store.since() is None
        assert self.store.read(SESSION)['since'] is None
        assert sql_rows(self.path, "SELECT * FROM mark_meta WHERE key='round_reads_since'") == []

    def test_the_revision_moves_with_marks_and_the_baseline(self):
        store = self.store
        absent = store.revision(SESSION)
        assert absent == '0.0'
        assert store.read(SESSION)['revision'] == absent
        first = store.read(SESSION)['revision']
        assert store.read(SESSION, first) == {'schemaVersion': 1, 'kind': 'round-reads', 'session': SESSION,
                                              'revision': first, 'unchanged': True}
        written = store.write(SESSION, {key('msg_a'): True})['revision']
        assert written != first and written == store.revision(SESSION)
        assert 'unchanged' not in store.read(SESSION, first)
        assert store.read(SESSION, written)['unchanged'] is True
        store.write(SESSION, {key('msg_a'): False})
        assert store.revision(SESSION) != written
        assert len(store.revision(SESSION).split('.')) == 2  # shard counter and baseline counter together

    def test_nothing_else_constructs_or_reads_this_store(self):
        """Trimming, Cards, the universe and the sweep never construct it (invariant 4)."""
        root = Path(__file__).resolve().parents[2]
        for name in ('scripts/oc_history.py', 'scripts/oc_trim.py', 'scripts/program_cards.py', 'scripts/oc_pins.py',
                     'transcription-pane/universe.py', 'transcription-pane/history_sweep.py',
                     'transcription-pane/pane_program_cards.py', 'scripts/oc_marks.py'):
            path = root / name
            if path.exists():
                text = path.read_text(encoding='utf-8')
                assert 'round_reads' not in text and 'RoundReads' not in text and 'round-reads' not in text, name


if __name__ == '__main__':
    unittest.main()
