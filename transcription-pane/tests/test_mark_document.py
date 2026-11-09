"""The marks layer's single-document store (mark_document.MarkDocument) under U4's discipline, and the entity-key grammar,
with a scratch Library and WSL lock home only."""
import scratch_settings  # Must precede every project import.
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import mark_document
import marks
from mark_document import MarkDocument, ReadFailure
from oc_history_settings import load

KEY = 'view:node:ap:ROOT01'


def stamped(key, value, old, now):
    """A check that keeps {n} and stamps the server's time, refusing anything else."""
    if not isinstance(value, dict) or set(value) != {'n'} or type(value['n']) is not int:
        raise ValueError('a value is {n}')
    return {'n': value['n'], 'at': now}


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class MarkDocumentStore(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir='/tmp/opencode')
        self.addCleanup(folder.cleanup)
        tmp = Path(folder.name)
        config = tmp / 'history.json'
        config.write_text(json.dumps({name: str(tmp / value) for name, value in (
            ('library_dir', 'library'), ('lock_dir', 'locks'),
            ('archive_path', 'archive.sqlite3'), ('export_dir', 'exports'))}))
        patch = mock.patch.dict(os.environ, {'OC_SESSION_HISTORY_CONFIG': str(config)})
        patch.start()
        self.addCleanup(patch.stop)
        self.settings = load()
        self.clock = Clock()
        self.store = MarkDocument('view-saved', 'view_saved', clock=self.clock,
                                  valid=lambda key, value: isinstance(value, dict) and type(value.get('n')) is int)

    def unreadable(self):
        real = mark_document.mark_files.read_document

        def failing(target):
            if Path(target) == self.store.path:
                return 'unreadable', None, PermissionError(13, 'Permission denied', str(target))
            return real(target)
        patch = mock.patch.object(mark_document.mark_files, 'read_document', failing)
        patch.start()
        self.addCleanup(patch.stop)

    def test_paths_and_locks_come_from_the_loader(self):
        assert self.store.path == Path(self.settings.app_marks_dir) / 'view-saved.json'
        assert self.store.lock_path == Path(self.settings.lock_dir) / 'view-saved.json.lock'
        self.store.write({KEY: {'n': 1}}, stamped)
        assert [p.name for p in Path(self.settings.lock_dir).rglob('*') if p.is_file()] == ['view-saved.json.lock']
        assert not list(Path(self.settings.library_dir).rglob('*.lock'))
        assert json.loads(self.store.path.read_text()) == {'schemaVersion': 1, 'kind': 'view-saved',
                                                           'entries': {KEY: {'n': 1, 'at': 1000.0}}}

    def test_absent_reads_empty_and_writes_nothing(self):
        assert self.store.read() == {'schemaVersion': 1, 'kind': 'view-saved', 'revision': '0', 'entries': {}}
        assert self.store.read('0') == {'schemaVersion': 1, 'kind': 'view-saved', 'revision': '0', 'unchanged': True}
        assert not self.store.path.exists() and not Path(self.settings.library_dir).exists()

    def test_write_replaces_whole_values_null_removes_and_rev_answers_unchanged(self):
        first = self.store.write({KEY: {'n': 1}, 'view:pick:dock:abc': {'n': 2}}, stamped)
        assert first['entries'] == {KEY: {'n': 1, 'at': 1000.0}, 'view:pick:dock:abc': {'n': 2, 'at': 1000.0}}
        assert self.store.read() == first
        assert self.store.read(first['revision'])['unchanged'] is True
        self.clock.now = 2000.0
        second = self.store.write({KEY: {'n': 3}, 'view:pick:dock:abc': None}, stamped)
        assert second['entries'] == {KEY: {'n': 3, 'at': 2000.0}}
        assert second['revision'] != first['revision']
        assert self.store.read(first['revision']) == second
        assert MarkDocument('view-saved', 'view_saved').read()['entries'] == second['entries']  # A restarted server.

    def test_publish_only_a_change(self):
        keep = lambda key, value, old, now: old if old and old['n'] == value['n'] else {'n': value['n'], 'at': now}
        written = self.store.write({KEY: {'n': 1}}, keep)
        before = self.store.path.stat().st_mtime_ns
        self.clock.now = 5000.0
        again = self.store.write({KEY: {'n': 1}, 'view:node:ap:GONE01': None}, keep)
        assert again == written and self.store.path.stat().st_mtime_ns == before

    def test_a_refused_value_writes_nothing(self):
        self.store.write({KEY: {'n': 1}}, stamped)
        before = self.store.path.read_bytes()
        with self.assertRaises(ValueError):
            self.store.write({'view:node:ap:OTHER1': {'n': 2}, KEY: {'n': 'x'}}, stamped)
        assert self.store.path.read_bytes() == before

    def test_direct_document_write_cannot_bypass_saved_note_adapter(self):
        kind = marks.ViewSavedKind(self.store)
        first = self.store.write({KEY: {'entries': [{'handle': '[ap:ROOT01]', 'how': 'node'}],
                                      'cursor': 0, 'note': 'opened words', 'device': 'phone'}}, kind.check)
        cached = first['entries'][KEY]
        self.clock.now = 2000.0
        later = self.store.write({KEY: {**cached, 'entries': cached['entries'] + [{'handle': '[ap:LATER1]'}],
                                       'cursor': 1, 'note': 'later words', 'device': 'desktop', 'whole': True}}, kind.check)
        self.clock.now = 3000.0
        saved = self.store.write({KEY: {**cached, 'note': 'captured note'}}, kind.check)
        assert saved['entries'][KEY] == {**later['entries'][KEY], 'note': 'captured note', 'noted': 3000.0}
        assert {'opened words', 'later words', 'captured note'} <= {v['text'] for v in kind.note_versions(KEY)['versions']}

    def test_entries_the_kind_refuses_are_dropped_on_read(self):
        self.store.path.parent.mkdir(parents=True)
        self.store.path.write_text(json.dumps({'schemaVersion': 1, 'kind': 'view-saved',
                                               'entries': {KEY: {'n': 1}, 'view:node:ap:BAD001': {'n': 'x'}}}))
        assert self.store.read()['entries'] == {KEY: {'n': 1}}

    def test_unparseable_or_another_kinds_document_fails_a_read_and_is_copied_aside_by_the_next_write(self):
        self.store.path.parent.mkdir(parents=True)
        for text in ('{broken', '[]', json.dumps({'schemaVersion': 1, 'kind': 'round-reads', 'entries': {}}),
                     json.dumps({'schemaVersion': 1, 'kind': 'view-saved', 'entries': []})):
            self.store.path.write_text(text)
            with self.assertRaises(ReadFailure):
                self.store.read()
            assert self.store.path.read_text() == text  # A GET never copies aside or rewrites.
            for aside in self.store.path.parent.glob('view-saved.json.unreadable-*'):
                aside.unlink()
            reply = self.store.write({KEY: {'n': 1}}, stamped)
            assert reply['entries'] == {KEY: {'n': 1, 'at': 1000.0}}  # Copied aside, then empty.
            assert [p.read_text() for p in self.store.path.parent.glob('view-saved.json.unreadable-*')] == [text]

    def test_unreadable_fails_both_ways_with_the_bytes_unchanged(self):
        self.store.write({KEY: {'n': 1}}, stamped)
        before = self.store.path.read_bytes()
        self.unreadable()
        with self.assertRaises(ReadFailure):
            self.store.read()
        with self.assertRaises(OSError):
            self.store.write({KEY: {'n': 2}}, stamped)
        assert self.store.path.read_bytes() == before
        assert not list(self.store.path.parent.glob('*.unreadable-*'))

    def test_u03_failed_preservation_never_replaces_damaged_bytes(self):
        path = self.store.path
        path.parent.mkdir(parents=True)
        read_bytes = Path.read_bytes
        for damaged in (b'{broken words\xff', b'["wrong root words"]'):
            for failure in (PermissionError, FileNotFoundError):
                path.write_bytes(damaged)
                def denied(target):
                    if target == path:
                        raise failure('copy source unavailable')
                    return read_bytes(target)
                with self.subTest(damaged=damaged, failure=failure), mock.patch.object(Path, 'read_bytes', denied):
                    with self.assertRaises(failure):
                        self.store.write({KEY: {'n': 2}}, stamped)
                assert path.read_bytes() == damaged
                assert not list(path.parent.glob(path.name + '.unreadable-*'))

    def test_u03_publication_fault_reports_failure_and_keeps_verified_original_evidence(self):
        path = self.store.path
        path.parent.mkdir(parents=True)
        damaged = b'{recoverable saved note words\xff'
        publish, read_bytes = mark_document.mark_files.publish, Path.read_bytes
        for fault in ('fsync', 'replace', 'readback'):
            path.write_bytes(damaged)
            def denied(*args):
                raise OSError('injected canonical ' + fault)
            def failing(target, body):
                if target != path:
                    return publish(target, body)
                if fault == 'readback':
                    with mock.patch.object(Path, 'read_bytes', lambda p: b'wrong' if p == path else read_bytes(p)):
                        return publish(target, body)
                with mock.patch.object(mark_document.mark_files.os, fault, denied):
                    return publish(target, body)
            with self.subTest(fault=fault), mock.patch.object(mark_document.mark_files, 'publish', failing):
                with self.assertRaises(OSError):
                    self.store.write({KEY: {'n': 2}}, stamped)
            copies = list(path.parent.glob(path.name + '.unreadable-*'))
            assert all(p.read_bytes() == damaged for p in copies) and copies
            if fault != 'readback':
                assert path.read_bytes() == damaged  # Before replace, the canonical original remains too.
            assert not list(path.parent.glob('.*.tmp'))


class EntityGrammar(unittest.TestCase):
    def test_the_forms(self):
        session = 'claude:cc-11111111-2222-4333-8444-555555555555'
        for key, form in (('program:K8FSEV', 'program'), ('session:' + session, 'session'),
                          ('session:opencode:ses_abcdefgh', 'session'), (f'item:{session}@msg_1', 'item'),
                          (f'item:{session}@msg_1/toolu_1', 'item'), ('view:node:ap:ROOT01', 'view'),
                          ('view:dock:hex:3f3754e2', 'view'), ('view:pick:group:1x9z', 'view')):
            assert marks.entity(key) == form, key
        for key in ('program:k8fsev', 'session:claude:cc-nope', 'item:nope@msg', 'item:x@msg', 'view:node:ROOT01',
                    'view:pick:spec:abc', 'view:', 'node:ap:ROOT01', 'view:node:ap:ROOT01 ', 'x' * 600, None, 3):
            with self.assertRaises(ValueError):
                marks.entity(key)


if __name__ == '__main__':
    unittest.main()
