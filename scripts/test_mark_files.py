"""MF1–MF7: the shared discipline, entirely on scratch files and WSL locks."""
import os
from pathlib import Path
import re
import stat
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest

import mark_files


def test_mf1_absent_and_valid_json(tmp_path):
    path = tmp_path / 'marks.json'
    assert mark_files.read_document(path) == ('absent', None, None)
    for text, value in [('null', None), ('[]', []), ('{"a":1}', {'a': 1})]:
        path.write_text(text)
        assert mark_files.read_document(path) == ('ok', value, None)


def test_mf2_unreadable(tmp_path, monkeypatch):
    error = PermissionError('read denied')
    monkeypatch.setattr(Path, 'read_text', lambda *args, **kwargs: (_ for _ in ()).throw(error))
    assert mark_files.read_document(tmp_path / 'marks.json') == ('unreadable', None, error)


@pytest.mark.parametrize('data', [b'{', b'', b'\xff'])
def test_mf3_unparseable(tmp_path, data):
    path = tmp_path / 'marks.json'
    path.write_bytes(data)
    state, value, error = mark_files.read_document(path)
    assert state == 'unparseable' and value is None and error


def test_mf4_publish_same_folder_replace_and_readback(tmp_path, monkeypatch):
    path = tmp_path / 'library' / 'marks.json'
    replace = os.replace
    seen = []

    def record(source, destination):
        source = Path(source)
        assert source.parent == path.parent
        assert source.name.startswith('.') and source.name.endswith('.tmp')
        assert source.read_bytes() == b'{"a":1}\n'
        seen.append(source)
        return replace(source, destination)

    monkeypatch.setattr(os, 'replace', record)
    mark_files.publish(path, b'{"a":1}\n')
    assert seen and path.read_bytes() == b'{"a":1}\n'
    assert not list(path.parent.glob('.*.tmp'))
    read_bytes = Path.read_bytes
    monkeypatch.setattr(Path, 'read_bytes', lambda self: b'wrong' if self == path else read_bytes(self))
    with pytest.raises(OSError, match='read-back'):
        mark_files.publish(path, b'{"a":1}\n')
    assert not list(path.parent.glob('.*.tmp'))


def test_mf5_publish_propagates_fchmod_error(tmp_path, monkeypatch):
    monkeypatch.setattr(os, 'fchmod', lambda *args: (_ for _ in ()).throw(PermissionError('fchmod denied')))
    path = tmp_path / 'library' / 'marks.json'
    with pytest.raises(PermissionError, match='fchmod denied'):
        mark_files.publish(path, b'{}')
    assert not path.exists()
    assert not list(path.parent.glob('.*.tmp'))


def test_mf6_preserve_bytes_name_and_io_failure(tmp_path, monkeypatch):
    path = tmp_path / 'marks.json'
    path.write_bytes(b'{broken\xff')
    saved = mark_files.preserve_unreadable(path)
    assert re.fullmatch(r'marks\.json\.unreadable-\d{8}T\d{6}Z-[\w-]+', saved.name)
    assert saved.parent == path.parent
    assert saved.read_bytes() == path.read_bytes() == b'{broken\xff'
    monkeypatch.setattr(Path, 'read_bytes', lambda *args: (_ for _ in ()).throw(PermissionError('denied')))
    with pytest.raises(PermissionError, match='denied'):
        mark_files.preserve_unreadable(path)


def test_u03_preserve_same_second_and_concurrent_copies(tmp_path, monkeypatch):
    class FrozenDateTime:
        @staticmethod
        def now(tz):
            return datetime(2026, 11, 7, 12, 0, 0, tzinfo=timezone.utc)

    monkeypatch.setattr(mark_files, 'datetime', FrozenDateTime)
    path = tmp_path / 'marks.json'
    path.write_bytes(b'first damaged words\xff')
    first = mark_files.preserve_unreadable(path)
    path.write_bytes(b'second damaged words\xfe')
    second = mark_files.preserve_unreadable(path)
    with ThreadPoolExecutor(max_workers=8) as pool:
        copies = list(pool.map(lambda _: mark_files.preserve_unreadable(path), range(16)))
    assert len(set([first, second, *copies])) == 18
    assert first.read_bytes() == b'first damaged words\xff'
    assert all(p.read_bytes() == path.read_bytes() == b'second damaged words\xfe' for p in [second, *copies])
    assert all('20261107T120000Z' in p.name for p in [first, second, *copies])


@pytest.mark.parametrize('fault', ['source', 'allocate', 'write', 'fsync', 'replace', 'readback', 'readback_io'])
def test_u03_preservation_fault_never_changes_source(tmp_path, monkeypatch, fault):
    path = tmp_path / 'marks.json'
    damaged = b'{recoverable words\xff'
    path.write_bytes(damaged)
    read_bytes, fdopen = Path.read_bytes, mark_files.os.fdopen

    def denied(*args, **kwargs):
        raise OSError('injected ' + fault)

    if fault == 'source':
        monkeypatch.setattr(Path, 'read_bytes', lambda self: denied() if self == path else read_bytes(self))
    elif fault == 'allocate':
        monkeypatch.setattr(mark_files.tempfile, 'mkstemp', denied)
    elif fault == 'write':
        class BrokenStream:
            def __init__(self, fd, mode):
                self.stream = fdopen(fd, mode)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.stream.close()
            def fileno(self):
                return self.stream.fileno()
            def write(self, data):
                self.stream.write(data[:3])
                denied()
        monkeypatch.setattr(mark_files.os, 'fdopen', BrokenStream)
    elif fault in ('fsync', 'replace'):
        monkeypatch.setattr(mark_files.os, fault, denied)
    else:
        monkeypatch.setattr(Path, 'read_bytes', lambda self: read_bytes(self) if self == path else
                            (denied() if fault == 'readback_io' else b'wrong copy'))
    with pytest.raises(OSError):
        mark_files.preserve_unreadable(path)
    assert read_bytes(path) == damaged
    assert sorted(p.name for p in tmp_path.iterdir()) == ['marks.json']


def test_u03_preservation_uses_verified_publication_and_propagates_fchmod(tmp_path, monkeypatch):
    path = tmp_path / 'marks.json'
    path.write_bytes(b'[]\n')
    events, fsync, replace = [], os.fsync, os.replace
    def synced(fd):
        events.append('fsync')
        return fsync(fd)
    def replaced(source, destination):
        assert Path(source).parent == path.parent == Path(destination).parent
        assert Path(source).read_bytes() == b'[]\n'
        events.append('replace')
        return replace(source, destination)
    monkeypatch.setattr(os, 'fsync', synced)
    monkeypatch.setattr(os, 'replace', replaced)
    saved = mark_files.preserve_unreadable(path)
    assert events == ['fsync', 'replace']
    assert saved.read_bytes() == path.read_bytes() == b'[]\n'

    monkeypatch.setattr(os, 'fchmod', lambda *args: (_ for _ in ()).throw(OSError('fchmod failed')))
    with pytest.raises(OSError, match='fchmod failed'):
        mark_files.preserve_unreadable(path)
    assert path.read_bytes() == b'[]\n'
    assert not list(tmp_path.glob('.*.tmp'))


def test_mf7_lock_home_and_modes(tmp_path, monkeypatch):
    data = tmp_path / 'library' / 'marks.json'
    lock = tmp_path / 'wsl' / 'marks.json.lock'
    calls = []
    flock = mark_files.fcntl.flock

    def record(fd, operation):
        calls.append(operation)
        return flock(fd, operation)

    monkeypatch.setattr(mark_files.fcntl, 'flock', record)
    with mark_files.locked(lock):
        assert stat.S_IMODE(lock.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(lock.stat().st_mode) == 0o600
        assert not data.parent.exists()
    assert calls == [mark_files.fcntl.LOCK_EX]
