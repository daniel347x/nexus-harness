"""Library stars retain every key and lineage; strict verified writes take WSL locks."""
import fcntl
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import oc_pins
import mark_files
import oc_history_settings
from oc_pins import SessionPins, star_new_program


SCRIPTS = Path(__file__).resolve().parent
_CHILD = '''\
import os, sys, time
sys.path.insert(0, sys.argv[1])
import oc_pins

store = oc_pins.SessionPins(sys.argv[2])
original = oc_pins.SessionPins._write

def waiting_write(self, pins):
    open(sys.argv[3], 'w').close()
    deadline = time.time() + 30
    while not os.path.exists(sys.argv[4]):
        if time.time() > deadline:
            raise SystemExit(3)
        time.sleep(0.01)
    original(self, pins)

oc_pins.SessionPins._write = waiting_write
store.set(sys.argv[5])
'''


SESSION = 'session:claude:cc-01234567-89ab-cdef-0123-456789abcdef'


def test_settings_path_and_set_unset(tmp_path, monkeypatch):
    path = tmp_path / 'library' / 'app-marks' / 'session-pins.json'
    config = tmp_path / 'settings.json'
    config.write_text(json.dumps({'library_dir': str(tmp_path / 'library'), 'lock_dir': str(tmp_path / 'locks')}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    pins = SessionPins(clock=lambda: 123.456)
    assert pins.path == path and pins.all() == {}
    assert pins.set(SESSION) is True
    assert pins.get(SESSION) == {'pinned_at': 123.456}
    assert pins.set(SESSION, False) is False
    assert pins.get(SESSION) is None and pins.all() == {}


@pytest.mark.parametrize('key', [SESSION, SESSION + '/agent-a9bc_123-xyz',
                               'session:opencode:ses_12345678', 'program:5CKYAT',
                               'session:antigravity:agy-01234567-89ab-cdef-0123-456789abcdef'])
def test_contract_key_forms(tmp_path, key):
    pins = SessionPins(tmp_path / 'pins.json')
    pins.set(key)
    assert key in pins.all()


@pytest.mark.parametrize('key', ['', None, '5CKYAT', 'program:bad', 'program:abcdef',
                                'session:claude:cc-NOT-A-UUID', 'session:opencode:ses_',
                                'session:antigravity:agy-NOT-A-UUID',
                                'session:antigravity:agy-01234567-89ab-cdef-0123-456789abcdef/agent-x',
                                SESSION.upper(), SESSION + '/agent-'])
def test_bad_key_raises_before_writing(tmp_path, key):
    pins = SessionPins(tmp_path / 'pins.json')
    with pytest.raises(ValueError):
        pins.set(key)
    assert not pins.path.exists()


def test_atomic_owner_only_replace(tmp_path):
    path = tmp_path / 'private' / 'pins.json'
    path.parent.mkdir(mode=0o755)
    folder_mode = stat.S_IMODE(path.parent.stat().st_mode)
    pins = SessionPins(path)
    replace = os.replace
    observations = []

    def observed_replace(source, target):
        observations.append(json.loads(Path(source).read_text()))
        assert Path(source).parent == path.parent
        assert stat.S_IMODE(Path(source).stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == folder_mode  # never chmod the data folder
        replace(source, target)

    with patch('mark_files.os.replace', side_effect=observed_replace), \
            patch('mark_files.os.fsync', wraps=os.fsync) as fsync:
        pins.set('program:5CKYAT')
    assert fsync.call_count == 1 and observations[0]['schemaVersion'] == 1
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    # The JSON file is replaced; its fcntl sidecar is a separate, surviving file.
    assert sorted(item.name for item in path.parent.iterdir()) == ['pins.json']


def test_missing_malformed_and_unreadable_are_empty(tmp_path):
    path = tmp_path / 'pins.json'
    pins = SessionPins(path)
    assert pins.all() == {}
    path.write_text('not json')
    assert pins.all() == {}
    path.write_text(json.dumps({'pins': {SESSION: {'pinned_at': 10}}}))
    with patch.object(Path, 'read_text', side_effect=PermissionError('unreadable')):
        assert pins.all() == {}


def test_cache_by_mtime_size_and_return_copies(tmp_path):
    path = tmp_path / 'pins.json'
    pins = SessionPins(path, clock=lambda: 1)
    pins.set(SESSION)
    data = pins.all()
    data[SESSION]['pinned_at'] = 99
    with patch.object(Path, 'read_text', side_effect=AssertionError('cache reread')):
        assert pins.get(SESSION) == {'pinned_at': 1}
    stamp = path.stat()
    path.write_text(path.read_text().replace('"pinned_at": 1', '"pinned_at": 2'))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1000000))
    assert pins.get(SESSION) == {'pinned_at': 2}
    stamp = path.stat()
    path.write_text(path.read_text().replace('"pinned_at": 2', '"pinned_at": 300'))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert pins.get(SESSION) == {'pinned_at': 300}


def test_unknown_schema_and_no_cap_or_eviction(tmp_path):
    path = tmp_path / 'pins.json'
    existing = {f'program:{n:06d}': {'pinned_at': n} for n in range(5000)}
    path.write_text(json.dumps({'schemaVersion': 99, 'pins': existing}))
    pins = SessionPins(path, clock=lambda: 1)
    assert pins.all() == existing
    pins.set(SESSION)
    assert len(pins.all()) == 5001
    assert pins.get('program:000000') == {'pinned_at': 0}


def test_birth_star_uses_one_store_and_retains_existing_timestamp(tmp_path, monkeypatch, capsys):
    pins = SessionPins(tmp_path / 'pins.json', clock=lambda: 17)
    monkeypatch.setattr(oc_pins, 'SessionPins', lambda: pins)
    pins.set(SESSION)
    star_new_program('[ap:5CKYAT]')
    assert capsys.readouterr().out == '★ starred [ap:5CKYAT] (Favorite programs)\n'
    before = pins.path.read_bytes()
    pins.clock = lambda: 99
    star_new_program('[ap:5CKYAT]')
    assert capsys.readouterr().out == '★ already starred [ap:5CKYAT] (Favorite programs)\n'
    assert pins.path.read_bytes() == before
    assert pins.all() == {SESSION: {'pinned_at': 17}, 'program:5CKYAT': {'pinned_at': 17}}


def test_birth_dry_run_never_opens_store(monkeypatch, capsys):
    def forbidden():
        raise AssertionError('dry run opened the store')
    monkeypatch.setattr(oc_pins, 'SessionPins', forbidden)
    star_new_program('[ap:‹ROOT›]', dry_run=True)
    assert capsys.readouterr().out == '★ would star [ap:‹ROOT›] (Favorite programs)\n'


@pytest.mark.parametrize('failure', ['construct', 'write'])
def test_birth_store_failure_is_one_warning_and_never_raises(tmp_path, monkeypatch, capsys, failure):
    def broken(*args, **kwargs):
        raise PermissionError('not writable\nmore detail')
    if failure == 'construct':
        monkeypatch.setattr(oc_pins, 'SessionPins', broken)
    else:
        pins = SessionPins(tmp_path / 'pins.json')
        monkeypatch.setattr(oc_pins, 'SessionPins', lambda: pins)
        monkeypatch.setattr(pins, 'set', broken)
    star_new_program('[ap:5CKYAT]')
    out = capsys.readouterr().out
    assert len(out.splitlines()) == 1 and out.count('⚠️') == 1
    assert 'program [ap:5CKYAT] was not starred' in out and 'PermissionError: not writable more detail' in out


@pytest.mark.parametrize('program', ['[ap:bad]', 'session:opencode:ses_abc', 'program:5CKYAT', 'no AP-ID'])
def test_birth_helper_never_creates_other_pin_kinds(tmp_path, monkeypatch, capsys, program):
    pins = SessionPins(tmp_path / 'pins.json')
    monkeypatch.setattr(oc_pins, 'SessionPins', lambda: pins)
    star_new_program(program)
    assert 'was not starred' in capsys.readouterr().out
    assert not pins.path.exists()


def test_sidecar_lock_is_separate_private_and_survives_replace(tmp_path):
    path = tmp_path / 'private' / 'pins.json'
    pins = SessionPins(path)
    pins.set('program:5CKYAT')
    lock = pins.lock_path
    assert lock == Path(oc_history_settings.load().mark_lock('stars')) and lock != path
    assert stat.S_IMODE(lock.stat().st_mode) == 0o600
    assert stat.S_IMODE(lock.parent.stat().st_mode) == 0o700
    inode, before = lock.stat().st_ino, path.read_bytes()
    pins.set(SESSION)
    assert path.read_bytes() != before and lock.stat().st_ino == inode
    assert sorted(item.name for item in path.parent.iterdir()) == ['pins.json']


def test_every_mutation_holds_the_sidecar_lock(tmp_path, monkeypatch):
    import mark_files
    pins = SessionPins(tmp_path / 'pins.json', clock=lambda: 1)
    pins.set('program:5CKYAT')
    calls, real_flock = [], fcntl.flock

    def observed(fd, operation):
        calls.append(operation)
        return real_flock(fd, operation)

    monkeypatch.setattr(mark_files, 'fcntl', SimpleNamespace(
        flock=observed, LOCK_EX=fcntl.LOCK_EX, LOCK_UN=fcntl.LOCK_UN))
    pins.set('program:AAAAAA')
    pins.mark('program:AAAAAA', 'keep')
    pins.remove_many(['program:AAAAAA'])
    pins.restore({'program:AAAAAA': {'pinned_at': 1, 'mark': 'keep'}})
    assert calls == [fcntl.LOCK_EX] * 4  # closing the context's fd releases its flock


def test_interprocess_lost_update_is_impossible(tmp_path, monkeypatch):
    import mark_files
    path = tmp_path / 'pins.json'
    ready, go = tmp_path / 'child-ready', tmp_path / 'child-go'
    script = tmp_path / 'child.py'
    script.write_text(_CHILD)
    child = subprocess.Popen([sys.executable, str(script), str(SCRIPTS), str(path),
                              str(ready), str(go), 'program:BBBBBB'],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.time() + 30
        while not ready.exists():
            assert child.poll() is None, child.communicate()
            assert time.time() < deadline, 'the first writer never reached its write'
            time.sleep(0.01)
        attempted = threading.Event()
        real_flock = fcntl.flock

        def observed(fd, operation):
            attempted.set()
            return real_flock(fd, operation)

        monkeypatch.setattr(mark_files, 'fcntl', SimpleNamespace(
            flock=observed, LOCK_EX=fcntl.LOCK_EX, LOCK_UN=fcntl.LOCK_UN))
        written = []

        def write():
            written.append(SessionPins(path).set('program:CCCCCC'))

        writer = threading.Thread(target=write)
        writer.start()
        assert attempted.wait(30), 'the second writer never reached the sidecar lock'
        writer.join(0.5)
        assert writer.is_alive(), 'the second writer was not serialised behind the first'
        go.write_text('go')
        writer.join(30)
        assert not writer.is_alive() and written == [True]
        assert child.wait(timeout=30) == 0, child.communicate()
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate()
    assert set(SessionPins(path).all()) == {'program:BBBBBB', 'program:CCCCCC'}


def test_set_merges_and_mark_removal_with_unstar(tmp_path):
    pins = SessionPins(tmp_path / 'pins.json', clock=lambda: 5)
    assert pins.set('program:5CKYAT') is True
    assert pins.mark('program:5CKYAT', 'keep') is True
    assert pins.get('program:5CKYAT') == {'pinned_at': 5, 'mark': 'keep'}
    pins.clock = lambda: 99
    assert pins.set('program:5CKYAT') is True  # A repeated star keeps the exact entry.
    assert pins.get('program:5CKYAT') == {'pinned_at': 5, 'mark': 'keep'}
    assert pins.mark('program:5CKYAT', None) is True
    assert pins.get('program:5CKYAT') == {'pinned_at': 5}
    pins.mark('program:5CKYAT', 'keep')
    assert pins.set('program:5CKYAT', False) is False
    assert pins.get('program:5CKYAT') is None and pins.all() == {}
    assert pins.set('program:5CKYAT') is True
    assert pins.get('program:5CKYAT') == {'pinned_at': 5, 'mark': 'keep'}


@pytest.mark.parametrize('clear', [False, True])
def test_program_off_on_preserves_full_entry_across_cycles_and_processes(tmp_path, clear):
    path = tmp_path / 'pins.json'
    key = 'program:5CKYAT'
    entry = {'pinned_at': 12.345, 'mark': 'keep', 'hand_added': {'雪': [1, None, True]}}
    unrelated = {SESSION: {'pinned_at': 7, 'note': 'leave alone'},
                 'program:OTHER1': {'pinned_at': 20}}
    # Legacy schema 1, with no retained section, loads without migration or field loss.
    path.write_text(json.dumps({'schemaVersion': 1, 'pins': {key: entry, **unrelated}}))
    assert SessionPins(path).all() == {key: entry, **unrelated}
    for cycle in range(3):
        pins = SessionPins(path, clock=lambda: 9999)
        if clear:
            assert pins.remove_many([key, key]) == {key: entry}
        else:
            assert pins.set(key, False) is False
        assert pins.get(key) is None and pins.all() == unrelated
        assert json.loads(path.read_text())['retained'] == {key: entry}
        before = path.read_bytes()
        assert pins.mark(key, 'keep') is False
        assert pins.mark(key, None) is False
        assert pins.set(key, False) is False
        assert pins.remove_many([key]) == {}
        assert path.read_bytes() == before  # No hidden Keep edit or repeated-off write.
        if cycle == 1:
            subprocess.run([sys.executable, '-c',
                'import sys; sys.path.insert(0, sys.argv[1]); from oc_pins import SessionPins; '
                'SessionPins(sys.argv[2], clock=lambda: 9999).set(sys.argv[3])',
                str(SCRIPTS), str(path), key], check=True, timeout=30)
        else:
            assert SessionPins(path, clock=lambda: 9999).set(key) is True
        assert SessionPins(path).all() == {key: entry, **unrelated}
        assert json.loads(path.read_text()).get('retained', {}) == {}


def test_retained_program_entries_survive_fresh_locked_atomic_writes(tmp_path):
    path = tmp_path / 'private' / 'pins.json'
    first, stale = SessionPins(path, clock=lambda: 1), SessionPins(path, clock=lambda: 2)
    first.set('program:FIRST1')
    first.mark('program:FIRST1', 'keep')
    original = first.get('program:FIRST1')
    assert stale.all() == {'program:FIRST1': original}  # Prime an older cache.
    first.set('program:FIRST1', False)
    replace = os.replace
    writes = []

    def observed_replace(source, target):
        value = json.loads(Path(source).read_text())
        assert value['retained'] == {'program:FIRST1': original}
        assert stat.S_IMODE(Path(source).stat().st_mode) == 0o600
        writes.append(value)
        replace(source, target)

    with patch('mark_files.os.replace', side_effect=observed_replace):
        stale.set('program:SECOND')
    assert len(writes) == 1 and writes[0]['pins'] == {'program:SECOND': {'pinned_at': 2}}
    first.set('program:FIRST1')
    assert first.all() == {'program:FIRST1': original, 'program:SECOND': {'pinned_at': 2}}


def test_retained_records_are_not_stars_to_the_base_reader(tmp_path):
    pins = SessionPins(tmp_path / 'pins.json', clock=lambda: 1)
    pins.set('program:5CKYAT')
    pins.mark('program:5CKYAT', 'keep')
    pins.set(SESSION)
    pins.set('program:5CKYAT', False)
    data = json.loads(pins.path.read_text())
    assert data['retained'] == {'program:5CKYAT': {'pinned_at': 1, 'mark': 'keep'}}
    # Exact base-3cc52d8 _read acceptance logic, not a new-code active filter.
    active = data.get('pins') if isinstance(data, dict) else None
    base_read = {key: dict(value) for key, value in active.items()
                 if isinstance(value, dict) and type(value.get('pinned_at')) in (int, float)} \
        if isinstance(active, dict) else {}
    assert base_read == pins.all() == {SESSION: {'pinned_at': 1}}


def test_program_clear_restar_then_undo_keeps_newer_active_fields(tmp_path):
    pins = SessionPins(tmp_path / 'pins.json', clock=lambda: 1)
    original = {'pinned_at': 0.5, 'mark': 'keep', 'extra': ['exact']}
    pins.restore({'program:5CKYAT': original})
    removed = pins.remove_many(['program:5CKYAT'])
    pins.clock = lambda: 99
    pins.set('program:5CKYAT')
    assert pins.get('program:5CKYAT') == original
    pins.mark('program:5CKYAT', None)  # A real edit after reactivation wins over old Undo.
    before = pins.path.read_bytes()
    assert pins.restore(removed) == {}
    assert pins.path.read_bytes() == before
    assert pins.get('program:5CKYAT') == {'pinned_at': 0.5, 'extra': ['exact']}
    pins.set('program:5CKYAT', False)
    pins.set('program:5CKYAT')
    assert pins.get('program:5CKYAT') == {'pinned_at': 0.5, 'extra': ['exact']}


def test_p1_library_defaults_and_wsl_lock_even_for_explicit_path(tmp_path):
    settings = oc_history_settings.load()
    pins = SessionPins()
    assert pins.path == Path(settings.mark_path('stars'))
    assert pins.lock_path == Path(settings.mark_lock('stars'))
    explicit = SessionPins(tmp_path / 'elsewhere' / 'stars.json')
    assert explicit.lock_path == pins.lock_path
    pins.set('program:ABC123')
    assert not list(Path(settings.library_dir).rglob('*.lock'))
    assert pins.lock_path.is_file()


def test_p2_lineage_survives_every_mutation(tmp_path):
    path = tmp_path / 'stars.json'
    lineage = {'from': 'cutover', 'at': 123.5, 'extra': ['verbatim']}
    path.write_text(json.dumps({'schemaVersion': 1, 'pins': {}, 'lineage': lineage}))
    pins = SessionPins(path, clock=lambda: 5)
    for change in (lambda: pins.set('program:ABC123'), lambda: pins.mark('program:ABC123', 'keep'),
                   lambda: pins.remove_many(['program:ABC123']),
                   lambda: pins.restore({'program:ABC123': {'pinned_at': 5, 'mark': 'keep'}})):
        change()
        assert json.loads(path.read_text())['lineage'] == lineage


def test_p3_standing_is_fresh_and_distinguishes_every_state(tmp_path, monkeypatch):
    path = tmp_path / 'stars.json'
    pins = SessionPins(path)
    assert pins.standing() == {'state': 'absent', 'pins': {}, 'path': str(path), 'detail': ''}
    pins.set('program:ABC123')
    assert pins.standing()['state'] == 'no-lineage'
    data = json.loads(path.read_text())
    for bad in (None, {}, {'from': '', 'at': 1}, {'from': 'cutover', 'at': True}):
        path.write_text(json.dumps({**data, 'lineage': bad}))
        assert pins.standing()['state'] == 'no-lineage'
    path.write_text(json.dumps({**data, 'lineage': {'from': 'cutover', 'at': 1}}))
    assert pins.standing()['state'] == 'ok'
    assert pins.standing()['pins'] == {'program:ABC123': {'pinned_at': data['pins']['program:ABC123']['pinned_at']}}
    read_text = Path.read_text
    monkeypatch.setattr(Path, 'read_text', lambda self, *a, **k: (_ for _ in ()).throw(PermissionError('denied'))
                        if self == path else read_text(self, *a, **k))
    assert pins.standing()['state'] == 'unreadable' and 'denied' in pins.standing()['detail']
    monkeypatch.setattr(Path, 'read_text', read_text)
    for text in ('{', '', '[]'):
        path.write_text(text)
        standing = pins.standing()
        assert standing['state'] == 'unreadable' and standing['pins'] == {} and standing['detail']
    path.unlink()
    assert pins.standing()['state'] == 'absent'


@pytest.mark.parametrize('operation', ['set', 'mark', 'remove_many', 'restore'])
def test_p4_unreadable_mutation_leaves_bytes_unchanged(tmp_path, monkeypatch, operation):
    path = tmp_path / 'stars.json'
    path.write_text('{"schemaVersion":1,"pins":{"program:ABC123":{"pinned_at":1}}}')
    before = path.read_bytes()
    pins = SessionPins(path)
    read_text = Path.read_text
    monkeypatch.setattr(Path, 'read_text', lambda self, *a, **k: (_ for _ in ()).throw(PermissionError('denied'))
                        if self == path else read_text(self, *a, **k))
    changes = {'set': lambda: pins.set('program:NEW001'), 'mark': lambda: pins.mark('program:ABC123', 'keep'),
               'remove_many': lambda: pins.remove_many(['program:ABC123']),
               'restore': lambda: pins.restore({'program:NEW001': {'pinned_at': 2}})}
    with pytest.raises(PermissionError, match='denied'):
        changes[operation]()
    assert path.read_bytes() == before


def test_p5_unparseable_mutation_preserves_bytes_without_lineage(tmp_path):
    path = tmp_path / 'stars.json'
    path.write_bytes(b'{not json')
    pins = SessionPins(path)
    pins.set('program:ABC123')
    saved = list(tmp_path.glob('stars.json.unreadable-*'))
    assert len(saved) == 1 and saved[0].read_bytes() == b'{not json'
    assert pins.standing()['state'] == 'no-lineage'
    assert 'lineage' not in json.loads(path.read_text())


@pytest.mark.parametrize('operation', ['set', 'mark', 'remove_many', 'restore'])
@pytest.mark.parametrize('copy_error', [PermissionError, FileNotFoundError])
def test_p8_preserve_copy_failure_propagates_and_leaves_damaged_bytes(tmp_path, monkeypatch, operation, copy_error):
    path = tmp_path / 'stars.json'
    before = b'{"schemaVersion":1,"pins":{"program:ABC123":{"pinned_at":1}}'
    path.write_bytes(before)
    pins = SessionPins(path)
    assert pins.all() == {}  # Display is fail-soft and never copies.
    assert not list(tmp_path.glob('stars.json.unreadable-*'))
    change = {'set': lambda: pins.set('program:NEW001'),
              'mark': lambda: pins.mark('program:ABC123', 'keep'),
              'remove_many': lambda: pins.remove_many(['program:ABC123']),
              'restore': lambda: pins.restore({'program:NEW001': {'pinned_at': 2}})}[operation]
    read_bytes = Path.read_bytes

    def refuse(self, *args, **kwargs):
        if self == path:
            raise copy_error('copy denied')
        return read_bytes(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_bytes', refuse)
    with pytest.raises(copy_error, match='copy denied'):
        change()
    assert read_bytes(path) == before
    assert not list(tmp_path.glob('stars.json.unreadable-*'))


@pytest.mark.parametrize('root', [b'[]', b'"root"', b'42'])
def test_p9_wrong_json_root_is_preserved_before_a_strict_mutation(tmp_path, root):
    path = tmp_path / 'stars.json'
    path.write_bytes(root)
    pins = SessionPins(path)
    assert pins.all() == {}  # A non-object root displays as empty, with no copy.
    assert not list(tmp_path.glob('stars.json.unreadable-*'))
    pins.set('program:ABC123')
    saved = list(tmp_path.glob('stars.json.unreadable-*'))
    assert len(saved) == 1 and saved[0].read_bytes() == root
    assert 'program:ABC123' in json.loads(path.read_text())['pins']


def test_p10_preserved_bytes_retain_retained_and_lineage_text_exactly(tmp_path):
    path = tmp_path / 'stars.json'
    before = (b'{"schemaVersion":1,"pins":{"program:ABC123":{"pinned_at":1}},'
              b'"retained":{"program:DEF456":{"pinned_at":2,"mark":"keep"}},'
              b'"lineage":{"from":"cutover","at":3.5,"extra":["verbatim"]},')
    path.write_bytes(before)
    pins = SessionPins(path)
    pins.set('program:NEW001')
    saved = list(tmp_path.glob('stars.json.unreadable-*'))
    assert len(saved) == 1 and saved[0].read_bytes() == before


def test_p6_data_fchmod_failure_is_tolerated(tmp_path, monkeypatch):
    path = tmp_path / 'library' / 'stars.json'
    pins = SessionPins(path)
    fchmod = os.fchmod

    def refused(fd, mode):
        target = Path(os.readlink(f'/proc/self/fd/{fd}'))
        if target.parent == path.parent and target.name.startswith('.'):
            raise OSError('DrvFs modes')
        return fchmod(fd, mode)

    monkeypatch.setattr(os, 'fchmod', refused)
    pins.set('program:ABC123')
    assert pins.get('program:ABC123')


def test_p7_legacy_wsl_stars_are_never_used_even_at_birth(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    legacy = Path.home() / '.local/state/opencode-companion/transcription-pane/session-pins.json'
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b'{"schemaVersion":1,"pins":{"program:OLD001":{"pinned_at":1}}}')
    before = legacy.read_bytes()
    pins = SessionPins()
    assert pins.all() == {}
    star_new_program('[ap:NEW001]')
    assert set(pins.all()) == {'program:NEW001'}
    assert pins.path == Path(oc_history_settings.load().mark_path('stars'))
    assert legacy.read_bytes() == before


def test_session_unstar_still_discards_the_entry(tmp_path):
    pins = SessionPins(tmp_path / 'pins.json', clock=lambda: 1)
    pins.restore({SESSION: {'pinned_at': 0, 'mark': 'keep', 'extra': 1}})
    pins.set(SESSION, False)
    assert pins.all() == {} and json.loads(pins.path.read_text()).get('retained', {}) == {}
    pins.set(SESSION)
    assert pins.get(SESSION) == {'pinned_at': 1}


def test_retained_reads_unknown_schema_and_ignores_malformed_entries(tmp_path):
    path = tmp_path / 'pins.json'
    original = {'pinned_at': 0, 'mark': 'keep', 'extra': [1]}
    path.write_text(json.dumps({'schemaVersion': 99, 'pins': {'program:ACTIVE': {'pinned_at': 2}},
                               'retained': {'program:5CKYAT': original, SESSION: original,
                                            'program:bad': original, 'program:ACTIVE': original,
                                            'program:BOOL01': {'pinned_at': True}, 'program:NODICT': []}}))
    pins = SessionPins(path, clock=lambda: 99)
    assert pins.all() == {'program:ACTIVE': {'pinned_at': 2}}
    pins.set('program:5CKYAT')
    assert pins.get('program:5CKYAT') == original
    pins.set(SESSION)
    assert pins.get(SESSION) == {'pinned_at': 99}
    for body in ('not json', '[]', '{"pins": [], "retained": []}',
                 '{"pins": {}, "retained": {"program:5CKYAT": {}}}'):
        path.write_text(body)
        assert pins.all() == {}
        pins.set('program:5CKYAT')
        assert pins.get('program:5CKYAT') == {'pinned_at': 99}


def test_mark_never_creates_a_star_and_validates_before_writing(tmp_path):
    pins = SessionPins(tmp_path / 'pins.json')
    assert pins.mark('program:5CKYAT', 'keep') is False
    assert pins.mark('program:5CKYAT', None) is False
    assert pins.get('program:5CKYAT') is None and not pins.path.exists()
    with pytest.raises(ValueError):
        pins.mark('program:5CKYAT', 'maybe')
    with pytest.raises(ValueError):
        pins.mark('not a key', 'keep')
    assert not pins.path.exists()


def test_set_and_mark_retain_unknown_entry_fields(tmp_path):
    path = tmp_path / 'pins.json'
    path.write_text(json.dumps({'schemaVersion': 1, 'pins': {
        SESSION: {'pinned_at': 4, 'mark': 'keep', 'note': 'hand-added'}}}))
    pins = SessionPins(path, clock=lambda: 9)
    assert pins.set(SESSION) is True
    assert pins.mark(SESSION, 'keep') is True
    assert pins.get(SESSION) == {'pinned_at': 4, 'mark': 'keep', 'note': 'hand-added'}
    pins.mark(SESSION, None)
    assert pins.get(SESSION) == {'pinned_at': 4, 'note': 'hand-added'}


def test_remove_many_and_restore_round_trip(tmp_path):
    pins = SessionPins(tmp_path / 'pins.json', clock=lambda: 10)
    pins.set(SESSION)
    pins.mark(SESSION, 'keep')
    pins.set('program:5CKYAT')
    pins.set('program:000000')
    original = pins.all()
    removed = pins.remove_many([SESSION, 'program:5CKYAT', 'program:ZZZZZZ'])
    assert removed == {SESSION: {'pinned_at': 10, 'mark': 'keep'},
                       'program:5CKYAT': {'pinned_at': 10}}
    assert pins.all() == {'program:000000': {'pinned_at': 10}}
    assert pins.restore(removed) == removed
    assert pins.all() == original


def test_restore_never_overwrites_a_newer_pin(tmp_path):
    pins = SessionPins(tmp_path / 'pins.json', clock=lambda: 10)
    pins.set(SESSION)
    pins.set('program:5CKYAT')
    removed = pins.remove_many([SESSION, 'program:5CKYAT'])
    pins.clock = lambda: 99
    pins.set(SESSION)  # Re-starred and marked before the undo arrives.
    pins.mark(SESSION, 'keep')
    assert pins.restore(removed) == {'program:5CKYAT': {'pinned_at': 10}}
    assert pins.get(SESSION) == {'pinned_at': 99, 'mark': 'keep'}
    assert pins.get('program:5CKYAT') == {'pinned_at': 10}


def test_bulk_operations_validate_and_only_write_when_changed(tmp_path):
    pins = SessionPins(tmp_path / 'pins.json', clock=lambda: 3)
    pins.set(SESSION)
    before = pins.path.read_bytes()
    with pytest.raises(ValueError):
        pins.remove_many(['program:5CKYAT', 'not a key'])
    assert pins.path.read_bytes() == before
    for entries in ({'program:5CKYAT': {}}, {'program:5CKYAT': {'pinned_at': True}},
                    {'not a key': {'pinned_at': 1}}, []):
        with pytest.raises(ValueError):
            pins.restore(entries)
    assert pins.all() == {SESSION: {'pinned_at': 3}}
    assert pins.remove_many(['program:5CKYAT']) == {}
    assert pins.restore({}) == {}
    assert pins.path.read_bytes() == before


BATCH_SEED = {'schemaVersion': 1,
              'pins': {'program:AAAAAA': {'pinned_at': 1, 'mark': 'keep', 'note': 'whole'}},
              'lineage': {'from': 'cut-over', 'at': 0},
              'retained': {'program:BBBBBB': {'pinned_at': 0, 'extra': ['kept']}}}


def seed_batch_store(path):
    path.write_text(json.dumps(BATCH_SEED), encoding='utf-8')
    return SessionPins(path, clock=lambda: 10)


def test_apply_batch_is_one_publication_answering_each_keys_prior_and_result(tmp_path, monkeypatch):
    path = tmp_path / 'pins.json'
    pins = seed_batch_store(path)
    publishes = []
    real = mark_files.publish
    monkeypatch.setattr(mark_files, 'publish', lambda target, body: (publishes.append(target), real(target, body))[1])
    batch = pins.apply_batch([
        ('program:CCCCCC', pins._set_change('program:CCCCCC', True)),
        ('program:BBBBBB', pins._set_change('program:BBBBBB', True)),
        ('program:AAAAAA', pins._set_change('program:AAAAAA', False)),
        ('program:CCCCCC', pins._mark_change('program:CCCCCC', 'keep')),
    ])
    assert publishes == [path]
    assert batch['published'] is True
    assert batch['outcomes'] == [
        ('program:CCCCCC', None, {'pinned_at': 10}),
        ('program:BBBBBB', None, {'pinned_at': 0, 'extra': ['kept']}),
        ('program:AAAAAA', {'pinned_at': 1, 'mark': 'keep', 'note': 'whole'}, None),
        ('program:CCCCCC', {'pinned_at': 10}, {'pinned_at': 10, 'mark': 'keep'}),
    ]
    assert batch['entries'] == {'program:BBBBBB': {'pinned_at': 0, 'extra': ['kept']},
                                'program:CCCCCC': {'pinned_at': 10, 'mark': 'keep'}}
    stat = path.stat()
    assert batch['revision'] == f'{stat.st_mtime_ns}-{stat.st_size}'
    assert json.loads(path.read_text())['retained']['program:AAAAAA'] == {'pinned_at': 1, 'mark': 'keep', 'note': 'whole'}
    assert json.loads(path.read_text())['lineage'] == BATCH_SEED['lineage']


def test_apply_batch_leaves_the_same_document_as_the_same_changes_one_by_one(tmp_path):
    sequential, batched = tmp_path / 'one.json', tmp_path / 'two.json'
    one, two = seed_batch_store(sequential), seed_batch_store(batched)
    for key, pinned in (('program:CCCCCC', True), ('program:BBBBBB', True), ('program:AAAAAA', False)):
        one.set(key, pinned)
    two.apply_batch([('program:CCCCCC', two._set_change('program:CCCCCC', True)),
                     ('program:BBBBBB', two._set_change('program:BBBBBB', True)),
                     ('program:AAAAAA', two._set_change('program:AAAAAA', False))])
    assert json.loads(batched.read_text()) == json.loads(sequential.read_text())


def test_apply_batch_with_no_effect_publishes_nothing_and_answers_the_current_witness(tmp_path, monkeypatch):
    path = tmp_path / 'pins.json'
    pins = seed_batch_store(path)
    before = path.read_bytes()
    monkeypatch.setattr(mark_files, 'publish', lambda target, body: pytest.fail('an unchanged batch publishes nothing'))
    batch = pins.apply_batch([('program:AAAAAA', pins._set_change('program:AAAAAA', True))])
    assert batch['published'] is True
    assert batch['outcomes'] == [('program:AAAAAA', {'pinned_at': 1, 'mark': 'keep', 'note': 'whole'},
                                  {'pinned_at': 1, 'mark': 'keep', 'note': 'whole'})]
    assert batch['entries'] == BATCH_SEED['pins']
    assert path.read_bytes() == before


def test_apply_batch_publication_failure_answers_uncertain_and_nothing_partial(tmp_path, monkeypatch):
    path = tmp_path / 'pins.json'
    pins = seed_batch_store(path)
    before = path.read_bytes()

    def refused(target, body):
        raise OSError('publication refused')
    monkeypatch.setattr(mark_files, 'publish', refused)
    batch = pins.apply_batch([('program:CCCCCC', pins._set_change('program:CCCCCC', True)),
                              ('program:AAAAAA', pins._set_change('program:AAAAAA', False))])
    assert batch['published'] is False and 'OSError' in batch['error']
    assert batch['outcomes'] == [('program:CCCCCC', None, {'pinned_at': 10}),
                                 ('program:AAAAAA', {'pinned_at': 1, 'mark': 'keep', 'note': 'whole'}, None)]
    assert path.read_bytes() == before  # never a half-applied document
    assert 'entries' not in batch and 'revision' not in batch


def test_apply_batch_strict_read_failure_writes_nothing(tmp_path, monkeypatch):
    path = tmp_path / 'pins.json'
    pins = seed_batch_store(path)
    before = path.read_bytes()
    monkeypatch.setattr(mark_files, 'publish', lambda target, body: pytest.fail('a failed read never publishes'))
    read_text = Path.read_text
    monkeypatch.setattr(Path, 'read_text', lambda self, *a, **k: (_ for _ in ()).throw(PermissionError('denied'))
                        if self == path else read_text(self, *a, **k))
    with pytest.raises(PermissionError, match='denied'):
        pins.apply_batch([('program:CCCCCC', pins._set_change('program:CCCCCC', True))])
    assert path.read_bytes() == before


@pytest.mark.parametrize('shape', ['truncated', 'non-object'])
def test_apply_batch_no_effect_on_a_damaged_document_answers_read_failure(tmp_path, monkeypatch, shape):
    """A no-effect batch over damaged bytes answers read_failure, not a confirmed empty document.

    Red before the fix. The canonical file stays byte-identical; preserve_unreadable's one copy
    is the only publish, and it is not the canonical path.
    """
    path = tmp_path / 'pins.json'
    pins = seed_batch_store(path)
    damaged = path.read_bytes()[:-1] if shape == 'truncated' else b'[1, 2]'
    path.write_bytes(damaged)
    calls = []
    real = mark_files.publish

    def recording(target, body):
        calls.append(Path(target))
        return real(target, body)

    monkeypatch.setattr(mark_files, 'publish', recording)
    batch = pins.apply_batch([('program:AAAAAA', pins._set_change('program:AAAAAA', False))])
    copies = list(path.parent.glob(path.name + '.unreadable-*'))
    assert set(batch) == {'read_failure'}, batch
    assert isinstance(batch['read_failure'], str) and batch['read_failure']
    if shape == 'non-object':
        assert batch['read_failure'] == 'expected a JSON object'
    assert 'entries' not in batch and 'outcomes' not in batch and 'published' not in batch
    assert path.read_bytes() == damaged
    assert len(copies) == 1 and copies[0].read_bytes() == damaged
    assert path not in calls, calls
