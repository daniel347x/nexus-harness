"""MF1–MF7: the shared discipline, entirely on scratch files and WSL locks."""
import os
from pathlib import Path
import re
import stat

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


def test_mf5_publish_tolerates_fchmod(tmp_path, monkeypatch):
    monkeypatch.setattr(os, 'fchmod', lambda *args: (_ for _ in ()).throw(OSError('DrvFs modes')))
    path = tmp_path / 'library' / 'marks.json'
    mark_files.publish(path, b'{}')
    assert path.read_bytes() == b'{}'


def test_mf6_preserve_bytes_name_and_nonblocking_failure(tmp_path, monkeypatch, capsys):
    path = tmp_path / 'marks.json'
    path.write_bytes(b'{broken\xff')
    saved = mark_files.preserve_unreadable(path)
    assert re.fullmatch(r'marks\.json\.unreadable-\d{8}T\d{6}Z', saved.name)
    assert saved.parent == path.parent
    assert saved.read_bytes() == path.read_bytes() == b'{broken\xff'
    monkeypatch.setattr(Path, 'read_bytes', lambda *args: (_ for _ in ()).throw(PermissionError('denied')))
    assert mark_files.preserve_unreadable(path) is None
    assert 'Could not preserve' in capsys.readouterr().err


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
