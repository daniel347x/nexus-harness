"""round-reads: the sharded read/unread store under U4's discipline, with a scratch Library and WSL lock home only."""
import scratch_settings  # Must precede every project import.
import hashlib
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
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

    def test_an_unknown_damaged_since_stays_unknown_without_recreation(self):
        store = self.store
        store.since_path.parent.mkdir(parents=True)
        for bad in ('{broken', '[]', '{"schemaVersion": 1, "since": "yesterday"}', '{"since": true}'):
            store.since_path.write_text(bad)
            self.clock.now += 1
            fresh = RoundReads(clock=self.clock)
            assert fresh.since() is None
            assert fresh.read(SESSION)['since'] is None
            assert store.since_path.read_text() == bad
            assert not list(store.folder.glob('since.json.unreadable-*'))  # No replacement needs a copy.

    def test_u03_known_since_survives_damage_absence_and_reload(self):
        store = self.store
        assert store.since() == 1000.0
        self.clock.now = 9999.0
        for damaged in (b'{broken baseline', b'[]', b'{"since":true}', None):
            if damaged is None:
                store.since_path.unlink()
            else:
                store.since_path.write_bytes(damaged)
            assert store.since() == 1000.0
            assert json.loads(store.since_path.read_text())['since'] == 1000.0
            assert RoundReads(clock=self.clock).since() == 1000.0
            if damaged is not None:
                assert damaged in [p.read_bytes() for p in store.folder.glob('since.json.unreadable-*')]

    def test_u03_restart_recovers_earliest_verified_preserved_since(self):
        store = self.store
        assert store.since() == 1000.0
        saved = round_reads.mark_files.preserve_unreadable(store.since_path)
        assert json.loads(saved.read_bytes())['since'] == 1000.0
        for suffix, raw in [('old', b'{"since":42}'), ('new', b'{"since":2000}'),
                            ('broken', b'{'), ('bool', b'{"since":true}'), ('negative', b'{"since":-1}')]:
            (store.folder / ('since.json.unreadable-' + suffix)).write_bytes(raw)
        self.clock.now = 9999.0
        for damaged in (b'{lost baseline', None):
            if damaged is None:
                store.since_path.unlink()
            else:
                store.since_path.write_bytes(damaged)
            fresh = RoundReads(clock=self.clock)
            assert fresh.since() == 42
            assert fresh.read(SESSION)['since'] == 42
            assert json.loads(store.since_path.read_text())['since'] == 42

    def test_u03_lost_since_without_evidence_never_uses_recreation_clock(self):
        store = self.store
        assert store.since() == 1000.0
        store.since_path.unlink()
        fresh = RoundReads(clock=lambda: self.fail('loss must not use the clock'))
        assert fresh.since() is None  # Existing since.lock distinguishes a prior installation, even without shards.
        assert fresh.read(SESSION)['since'] is None
        assert not store.since_path.exists()
        assert store.since() == 1000.0  # The living owner's last-good evidence can still repair it.

    def test_u03_a_later_valid_baseline_cannot_advance_known_evidence(self):
        assert self.store.since() == 1000.0
        later = b'{"schemaVersion":1,"since":9999}\n'
        self.store.since_path.write_bytes(later)
        assert self.store.since() == 1000.0
        assert json.loads(self.store.since_path.read_bytes())['since'] == 1000.0
        assert [p.read_bytes() for p in self.store.folder.glob('since.json.unreadable-*')] == [later]

    def test_u03_existing_marks_without_baseline_are_honest_unknown_on_restart(self):
        store = self.store
        path = store.path(SESSION)
        path.parent.mkdir(parents=True)
        reads = {key('msg_old'): {'read': False, 'at': 5}}
        path.write_text(json.dumps({'session': SESSION, 'reads': reads}))
        fresh = RoundReads(clock=lambda: self.fail('existing marks are not a first installation'))
        reply = fresh.read(SESSION)
        assert reply['since'] is None and reply['reads'] == reads
        assert not fresh.since_path.exists()

    def test_u03_unreadable_since_keeps_known_evidence_without_replacement(self):
        store = self.store
        assert store.since() == 1000.0
        store.since_path.write_bytes(b'{unreadable changed baseline')
        read_document = round_reads.mark_files.read_document
        def denied(path):
            if path == store.since_path:
                return 'unreadable', None, PermissionError('baseline unavailable')
            return read_document(path)
        with mock.patch.object(round_reads.mark_files, 'read_document', denied):
            assert store.since() == 1000.0
            reply = store.write(SESSION, {key('msg_explicit'): False})
            assert reply['since'] == 1000.0 and reply['reads'][key('msg_explicit')]['read'] is False
            assert RoundReads(clock=self.clock).since() is None  # No evidence in this new owner's memory or on disk.
        assert store.since_path.read_bytes() == b'{unreadable changed baseline'
        assert store.since() == 1000.0

    def test_u03_unreadable_since_recovers_preserved_evidence_without_overwrite(self):
        store = self.store
        assert store.since() == 1000.0
        saved = round_reads.mark_files.preserve_unreadable(store.since_path)
        fresh = RoundReads(clock=self.clock)
        read_document = round_reads.mark_files.read_document
        def denied(path):
            if path == fresh.since_path:
                return 'unreadable', None, PermissionError('baseline unavailable')
            return read_document(path)
        before = fresh.since_path.read_bytes()
        with mock.patch.object(round_reads.mark_files, 'read_document', denied):
            assert fresh.since() == 1000.0
        assert fresh.since_path.read_bytes() == before
        saved.unlink()
        fresh.since_path.unlink()
        assert fresh.since() == 1000.0  # Recovered evidence became the existing last-good tuple, not another store.

    def test_u03_failed_since_repair_is_io_failure_not_unknown_success(self):
        store = self.store
        assert store.since() == 1000.0
        store.since_path.write_bytes(b'{known damaged baseline')
        publish = round_reads.mark_files.publish
        def failed(path, body):
            if path == store.since_path:
                raise OSError('baseline publication failed')
            return publish(path, body)
        with mock.patch.object(round_reads.mark_files, 'publish', failed):
            with self.assertRaisesRegex(OSError, 'baseline publication failed'):
                store.write(SESSION, {key('msg_must_not_publish'): True})
        assert store.since_path.read_bytes() == b'{known damaged baseline'
        assert not store.path(SESSION).exists()
        assert [p.read_bytes() for p in store.folder.glob('since.json.unreadable-*')] == [b'{known damaged baseline']
        assert store.since() == 1000.0

    def test_u03_failed_first_baseline_publication_is_not_success(self):
        with mock.patch.object(round_reads.mark_files, 'publish', side_effect=OSError('baseline publication failed')):
            with self.assertRaisesRegex(OSError, 'baseline publication failed'):
                self.store.since()
        assert not self.store.since_path.exists()

    def test_u03_conditional_get_never_hides_a_damaged_shard(self):
        self.store.write(SESSION, {key('msg_a'): True})
        self.store.path(SESSION).write_bytes(b'[]')
        with self.assertRaises(ReadFailure):
            self.store.read(SESSION, self.store.revision(SESSION))

    def test_u03_snapshot_stat_failure_is_not_a_zero_revision_success(self):
        store = self.store
        store.write(SESSION, {key('msg_a'): True})
        path, stat = store.path(SESSION), Path.stat
        def denied(target, *args, **kwargs):
            if target == path:
                raise PermissionError('snapshot stat unavailable')
            return stat(target, *args, **kwargs)
        with mock.patch.object(Path, 'stat', denied):
            with self.assertRaises(PermissionError):
                store.read(SESSION)
            with self.assertRaises(PermissionError):
                store.write(SESSION, {key('msg_b'): True})
        assert set(json.loads(path.read_bytes())['reads']) == {key('msg_a'), key('msg_b')}

    def test_u03_write_reply_uses_one_locked_committed_snapshot(self):
        """Writer B starts inside A's publication; it finishes at A's last flock release, before A returns."""
        store = self.store
        store.since()
        other = RoundReads(clock=lambda: 2000.0)
        path = store.path(SESSION)
        locked, publish = round_reads.mark_files.locked, round_reads.mark_files.publish
        main, depth, started, done, failures, snapshots = threading.get_ident(), [0], [False], threading.Event(), [], []
        def second():
            try:
                with round_reads.mark_files.locked(other.lock_dir / 'since.lock'):
                    round_reads.mark_files.publish(other.since_path, b'{"schemaVersion":1,"since":42}\n')
                other.write(SESSION, {key('msg_b'): False})
            except BaseException as error:
                failures.append(error)
            finally:
                done.set()
        worker = threading.Thread(target=second)
        @contextmanager
        def scheduled(lock):
            if threading.get_ident() != main:
                with locked(lock):
                    yield
                return
            with locked(lock):
                depth[0] += 1
                try:
                    yield
                finally:
                    depth[0] -= 1
            if started[0] and depth[0] == 0:
                assert done.wait(3), 'second writer could not finish after A released its flocks'
        def publishing(target, body):
            publish(target, body)
            if target == path and threading.get_ident() == main:
                snapshots.append((store.revision(SESSION), json.loads(path.read_bytes())))
                if not started[0]:
                    started[0] = True
                    worker.start()
        with mock.patch.object(round_reads.mark_files, 'locked', scheduled), mock.patch.object(round_reads.mark_files, 'publish', publishing):
            reply = store.write(SESSION, {key('msg_a'): True})
        worker.join(3)
        assert done.is_set() and not failures
        revision, document = snapshots[0]
        assert reply['revision'] == revision and reply['reads'] == document['reads']
        assert reply['since'] == 1000.0
        final = store.read(SESSION)
        assert final['revision'] != revision and set(final['reads']) == {key('msg_a'), key('msg_b')}
        assert final['since'] == 42

    def test_u03_get_revision_and_entries_share_the_same_locked_read(self):
        store = self.store
        first = store.write(SESSION, {key('msg_a'): True})
        other = RoundReads(clock=lambda: 2000.0)
        path = store.path(SESSION)
        locked, read_document = round_reads.mark_files.locked, round_reads.mark_files.read_document
        main, depth, started, done, failures = threading.get_ident(), [0], [False], threading.Event(), []
        def second():
            try:
                other.write(SESSION, {key('msg_b'): False})
            except BaseException as error:
                failures.append(error)
            finally:
                done.set()
        worker = threading.Thread(target=second)
        @contextmanager
        def scheduled(lock):
            if threading.get_ident() != main:
                with locked(lock):
                    yield
                return
            with locked(lock):
                depth[0] += 1
                try:
                    yield
                finally:
                    depth[0] -= 1
            if started[0] and depth[0] == 0:
                assert done.wait(3)
        def reading(target):
            if target == path and threading.get_ident() == main and not started[0]:
                started[0] = True
                worker.start()
                if depth[0] == 0:  # Old GET had already taken its revision, with no flock left around the read.
                    assert done.wait(3)
            return read_document(target)
        with mock.patch.object(round_reads.mark_files, 'locked', scheduled), mock.patch.object(round_reads.mark_files, 'read_document', reading):
            reply = store.read(SESSION)
        worker.join(3)
        assert done.is_set() and not failures
        assert reply == first
        final = store.read(SESSION)
        assert final['revision'] != reply['revision'] and key('msg_b') in final['reads']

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
