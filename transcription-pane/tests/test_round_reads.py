"""round-reads: the sharded read/unread store under U4's discipline, with a scratch Library and WSL lock home only."""
import scratch_settings  # Must precede every project import.
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import round_reads
from oc_history_settings import load
from round_reads import MAX_KEYS, ReadFailure, RoundReads, shard_name

SESSION = 'claude:cc-11111111-2222-4333-8444-555555555555'
OTHER = 'opencode:ses_abcdefgh'
SUBAGENT = SESSION + '/agent-a1b2c3'


def key(message, session=SESSION):
    return f'item:{session}@{message}'


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class RoundReadsStore(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir='/tmp/opencode')
        self.addCleanup(folder.cleanup)
        tmp = self.tmp = Path(folder.name)
        config = tmp / 'history.json'
        config.write_text(json.dumps({name: str(tmp / value) for name, value in (
            ('library_dir', 'library'), ('lock_dir', 'locks'),
            ('archive_path', 'archive.sqlite3'), ('export_dir', 'exports'))}))
        patch = mock.patch.dict(os.environ, {'OC_SESSION_HISTORY_CONFIG': str(config)})
        patch.start()
        self.addCleanup(patch.stop)
        self.settings = load()
        self.clock = Clock()
        self.store = RoundReads(clock=self.clock)

    def unreadable(self, path):
        """Make `path` fail to read (an I/O error, not bad JSON), restoring it afterwards."""
        path.chmod(0)
        self.addCleanup(path.chmod, 0o600)
        if os.access(path, os.R_OK):  # root reads anything: model the I/O error instead
            real = round_reads.mark_files.read_document

            def failing(target):
                if Path(target) == path:
                    return 'unreadable', None, PermissionError(13, 'Permission denied', str(path))
                return real(target)
            patch = mock.patch.object(round_reads.mark_files, 'read_document', failing)
            patch.start()
            self.addCleanup(patch.stop)

    def test_paths_shard_naming_and_locks_come_from_the_loader(self):
        store = self.store
        assert store.folder == Path(self.settings.mark_path('round_reads'))
        assert store.folder == Path(self.settings.app_marks_dir) / 'round-reads'
        assert store.lock_dir == Path(self.settings.lock_dir) / 'round-reads'
        digest = hashlib.sha256(SESSION.encode()).hexdigest()
        assert store.path(SESSION) == store.folder / (digest + '.json') == store.folder / shard_name(SESSION)
        assert store.lock_path(SESSION) == store.lock_dir / (digest + '.lock')
        assert store.path(SUBAGENT) != store.path(SESSION)  # A subagent's rounds have their own shard.
        store.write(SESSION, {key('msg_a'): True})
        store.write(SUBAGENT, {key('msg_b', SUBAGENT): False})
        locks = sorted(p.name for p in Path(self.settings.lock_dir).rglob('*') if p.is_file())
        assert locks == sorted([digest + '.lock', shard_name(SUBAGENT)[:-5] + '.lock', 'since.lock'])
        assert not list(Path(self.settings.library_dir).rglob('*.lock'))
        assert sorted(p.name for p in store.folder.iterdir()) == sorted([digest + '.json', shard_name(SUBAGENT), 'since.json'])

    def test_absent_reads_empty_and_writes_only_since(self):
        reply = self.store.read(SESSION)
        assert reply == {'schemaVersion': 1, 'kind': 'round-reads', 'session': SESSION, 'since': 1000.0,
                         'revision': reply['revision'], 'reads': {}}
        assert not self.store.path(SESSION).exists()  # A read never creates a shard.
        assert json.loads(self.store.since_path.read_text()) == {'schemaVersion': 1, 'since': 1000.0}

    def test_write_true_false_and_null_with_server_time(self):
        store = self.store
        reply = store.write(SESSION, {key('msg_a'): True, key('msg_b'): False})
        assert reply['reads'] == {key('msg_a'): {'read': True, 'at': 1000.0}, key('msg_b'): {'read': False, 'at': 1000.0}}
        assert reply == {**store.read(SESSION), 'reads': reply['reads']}
        on_disk = json.loads(store.path(SESSION).read_text())
        assert on_disk == {'schemaVersion': 1, 'session': SESSION, 'reads': reply['reads']}
        self.clock.now = 2000.0
        reply = store.write(SESSION, {key('msg_a'): False, key('msg_b'): None})
        assert reply['reads'] == {key('msg_a'): {'read': False, 'at': 2000.0}}  # `read: false` is kept; null removes.
        assert RoundReads().read(SESSION)['reads'] == reply['reads']  # What a restarted server would read.

    def test_an_unchanged_write_publishes_nothing(self):
        store = self.store
        store.write(SESSION, {key('msg_a'): True})
        before = store.path(SESSION).read_bytes(), store.path(SESSION).stat().st_mtime_ns
        self.clock.now = 5000.0
        assert store.write(SESSION, {key('msg_a'): True, key('msg_never'): None})['reads'][key('msg_a')]['at'] == 1000.0
        assert (store.path(SESSION).read_bytes(), store.path(SESSION).stat().st_mtime_ns) == before
        store.write(OTHER, {key('msg_x', OTHER): None})
        assert not store.path(OTHER).exists()  # Undo of nothing writes nothing.

    def test_a_mutation_reads_fresh_and_keeps_another_writer(self):
        first, second = RoundReads(clock=self.clock), RoundReads(clock=self.clock)
        first.write(SESSION, {key('msg_a'): True})
        second.write(SESSION, {key('msg_b'): True})
        assert set(first.write(SESSION, {key('msg_c'): False})['reads']) == {key('msg_a'), key('msg_b'), key('msg_c')}

    def test_unreadable_fails_reads_and_writes_with_the_bytes_unchanged(self):
        store = self.store
        store.write(SESSION, {key('msg_a'): True})
        path = store.path(SESSION)
        before = path.read_bytes()
        self.unreadable(path)
        with self.assertRaises(ReadFailure):
            store.read(SESSION)
        with self.assertRaises(OSError):
            store.write(SESSION, {key('msg_b'): True})
        path.chmod(0o600)
        assert path.read_bytes() == before
        assert not list(store.folder.glob('*.unreadable-*'))

    def test_unparseable_fails_a_read_and_is_copied_aside_by_the_next_write(self):
        store = self.store
        path = store.path(SESSION)
        path.parent.mkdir(parents=True)
        path.write_text('{broken')
        with self.assertRaises(ReadFailure):
            store.read(SESSION)
        assert not list(store.folder.glob('*.unreadable-*'))  # A read never copies aside.
        reply = store.write(SESSION, {key('msg_a'): True})
        assert reply['reads'] == {key('msg_a'): {'read': True, 'at': 1000.0}}
        assert [p.read_text() for p in store.folder.glob(path.name + '.unreadable-*')] == ['{broken']
        assert store.read(SESSION)['reads'] == reply['reads']

    def test_an_unparseable_shard_is_replaced_even_by_a_write_that_changes_nothing(self):
        store = self.store
        path = store.path(SESSION)
        path.parent.mkdir(parents=True)
        path.write_text('[]')
        assert store.write(SESSION, {key('msg_a'): None})['reads'] == {}
        assert json.loads(path.read_text()) == {'schemaVersion': 1, 'session': SESSION, 'reads': {}}
        assert len(list(store.folder.glob('*.unreadable-*'))) == 1

    def test_a_document_that_is_not_this_conversations_is_unparseable(self):
        store = self.store
        path = store.path(SESSION)
        path.parent.mkdir(parents=True)
        for document in ([], 'text', {'schemaVersion': 1, 'reads': {}},
                         {'schemaVersion': 1, 'session': OTHER, 'reads': {key('msg_a', OTHER): {'read': True, 'at': 1}}}):
            path.write_text(json.dumps(document))
            with self.subTest(document=document), self.assertRaises(ReadFailure):
                store.read(SESSION)
        store.write(SESSION, {key('msg_a'): True})
        assert [json.loads(p.read_text())['session'] for p in store.folder.glob('*.unreadable-*')] == [OTHER]

    def test_u03_failed_preservation_keeps_shard_and_since_bytes(self):
        store = self.store
        store.write(SESSION, {key('msg_a'): True})
        read_bytes = Path.read_bytes
        for path, operation in ((store.path(SESSION), lambda: store.write(SESSION, {key('msg_b'): True})),
                                (store.since_path, store.since)):
            original = path.read_bytes()
            for failure in (PermissionError, FileNotFoundError):
                path.write_bytes(b'{recoverable words\xff')
                def denied(target):
                    if target == path:
                        raise failure('copy source unavailable')
                    return read_bytes(target)
                with self.subTest(path=path.name, failure=failure), mock.patch.object(Path, 'read_bytes', denied):
                    with self.assertRaises(failure):
                        operation()
                assert path.read_bytes() == b'{recoverable words\xff'
                assert not list(store.folder.glob(path.name + '.unreadable-*'))
            path.write_bytes(original)

    def test_invalid_entries_are_dropped_on_read(self):
        store = self.store
        path = store.path(SESSION)
        path.parent.mkdir(parents=True)
        good = {key('msg_ok'): {'read': True, 'at': 5}, key('msg_float'): {'read': False, 'at': 5.5, 'extra': 1}}
        path.write_text(json.dumps({'schemaVersion': 1, 'session': SESSION, 'reads': {
            **good, key('msg_x', OTHER): {'read': True, 'at': 1}, 'item:nope': {'read': True, 'at': 1},
            key('msg_int'): {'read': 1, 'at': 1}, key('msg_bool_at'): {'read': True, 'at': True},
            key('msg_no_at'): {'read': True}, key('msg_list'): [True, 1]}}))
        assert store.read(SESSION)['reads'] == {key('msg_ok'): {'read': True, 'at': 5},
                                                key('msg_float'): {'read': False, 'at': 5.5}}
        path.write_text(json.dumps({'schemaVersion': 1, 'session': SESSION, 'reads': []}))
        assert store.read(SESSION)['reads'] == {}

    def test_other_files_beside_a_shard_are_never_read_as_one(self):
        store = self.store
        store.write(SESSION, {key('msg_a'): True})
        name = store.path(SESSION).name
        for stray in (name[:-5] + '.sync-conflict-20261101-120000-ABCDEFG.json', '.' + name + '-x.tmp',
                      name + '.unreadable-20261101T120000Z'):
            (store.folder / stray).write_text(json.dumps({'schemaVersion': 1, 'session': SESSION,
                                                          'reads': {key('msg_stray'): {'read': True, 'at': 1}}}))
        assert set(store.read(SESSION)['reads']) == {key('msg_a')}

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
        assert not store.path(SESSION).exists()

    def test_a_2000_key_batch_is_one_mutation(self):
        store = self.store
        batch = {key(f'msg_{n:04d}'): True for n in range(MAX_KEYS)}
        reply = store.write(SESSION, batch)
        assert len(reply['reads']) == MAX_KEYS and all(entry == {'read': True, 'at': 1000.0} for entry in reply['reads'].values())
        self.clock.now = 3000.0
        undo = store.write(SESSION, {k: None for k in batch})  # Mark all read's Undo: the previous values, null where none.
        assert undo['reads'] == {}

    def test_since_is_written_once_when_absent(self):
        assert self.store.since() == 1000.0
        self.clock.now = 9999.0
        assert self.store.since() == 1000.0
        assert RoundReads(clock=self.clock).since() == 1000.0  # Another server, the same baseline.
        assert self.store.read(SESSION)['since'] == 1000.0

    def test_an_unreadable_since_reads_as_none_and_writes_nothing(self):
        store = self.store
        store.since_path.parent.mkdir(parents=True)
        store.since_path.write_text(json.dumps({'schemaVersion': 1, 'since': 42}))
        before = store.since_path.read_bytes()
        fresh = RoundReads(clock=self.clock)
        self.unreadable(fresh.since_path)
        assert fresh.since() is None
        assert fresh.read(SESSION)['since'] is None
        store.since_path.chmod(0o600)
        assert store.since_path.read_bytes() == before
        assert sorted(p.name for p in store.folder.iterdir()) == ['since.json']

    def test_an_unparseable_since_is_copied_aside_and_written_now(self):
        store = self.store
        store.since_path.parent.mkdir(parents=True)
        for bad in ('{broken', '[]', '{"schemaVersion": 1, "since": "yesterday"}', '{"since": true}'):
            store.since_path.write_text(bad)
            self.clock.now += 1
            fresh = RoundReads(clock=self.clock)
            assert fresh.since() == self.clock.now
            assert json.loads(store.since_path.read_text()) == {'schemaVersion': 1, 'since': self.clock.now}
            copies = list(store.folder.glob('since.json.unreadable-*'))
            assert [p.read_text() for p in copies] == [bad]
            copies[0].unlink()  # The copy's name has one-second precision.

    def test_the_revision_follows_the_shard_and_since(self):
        store = self.store
        absent = store.revision(SESSION)
        assert absent == '0.0'
        first = store.read(SESSION)['revision']
        assert first.startswith('0.') and first != absent  # since.json now exists
        assert store.read(SESSION, first) == {'schemaVersion': 1, 'kind': 'round-reads', 'session': SESSION,
                                              'revision': first, 'unchanged': True}
        written = store.write(SESSION, {key('msg_a'): True})['revision']
        assert written != first and written == store.revision(SESSION)
        assert 'unchanged' not in store.read(SESSION, first)
        assert store.read(SESSION, written)['unchanged'] is True
        store.write(SESSION, {key('msg_a'): False})
        assert store.revision(SESSION) != written
        shard, since = store.revision(SESSION).split('.')
        st = store.path(SESSION).stat()
        assert shard == f'{st.st_mtime_ns}-{st.st_size}'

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
