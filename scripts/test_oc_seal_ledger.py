"""The seal ledger's durable single-write appends and file-ordered read cache."""
import json
import os
import fcntl
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

import oc_seal_ledger as ledger
from oc_history_settings import load


@pytest.fixture
def ledger_path(tmp_path, monkeypatch):
    path = tmp_path / 'library' / 'app-marks' / 'program-seals.jsonl'
    config = tmp_path / 'settings.json'
    config.write_text(json.dumps({'library_dir': str(tmp_path / 'library'), 'lock_dir': str(tmp_path / 'locks'),
                                  'archive_path': str(tmp_path / 'archive.sqlite3'), 'export_dir': str(tmp_path / 'exports')}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    return path


def test_append_read_and_units(ledger_path):
    with patch.object(ledger.time, 'time', return_value=123.456), \
            patch.object(ledger.os, 'write', wraps=os.write) as write, \
            patch.object(ledger.os, 'fsync', wraps=os.fsync) as fsync:
        ledger.append('5CKYAT', 100001, '[ap:ABC123]', 'oc_seal')
    assert write.call_count == fsync.call_count == 1
    assert ledger_path.read_bytes().endswith(b'\n')
    assert ledger.read() == {'5CKYAT': {'core': '5CKYAT', 'sealed_at': 100001,
                                      'seal': '[ap:ABC123]', 'by': 'oc_seal', 'at': 123456}}


def test_latest_line_wins_in_file_order(ledger_path):
    ledger.append('5CKYAT', 99999, '[ap:ABC123]', 'oc_seal')
    ledger.append('OTHER1', 30000, None, 'backfill')
    ledger.append('5CKYAT', 10000, None, 'backfill')
    assert ledger.read()['5CKYAT']['sealed_at'] == 10000
    assert set(ledger.read()) == {'5CKYAT', 'OTHER1'}


def test_malformed_lines_skipped(ledger_path):
    ledger.append('5CKYAT', 1, None, 'backfill')
    with ledger_path.open('a') as target:
        target.write('{broken\nnull\n[]\n{"core":"5CKYAT"}\n')
    assert ledger.read()['5CKYAT']['sealed_at'] == 1


def test_missing_or_unreadable_is_empty(ledger_path):
    assert ledger.read() == {}
    ledger.append('5CKYAT', 1, None, 'backfill')
    original_open = Path.open

    def unreadable(path, *args, **kwargs):
        if path == ledger_path:
            raise PermissionError('unreadable')
        return original_open(path, *args, **kwargs)

    with patch.object(Path, 'open', autospec=True, side_effect=unreadable):
        assert ledger.read() == {}


def test_cache_uses_mtime_and_size_and_returns_copies(ledger_path):
    ledger.append('5CKYAT', 1, None, 'backfill')
    result = ledger.read()
    result['5CKYAT']['sealed_at'] = 50
    original_open = Path.open

    def cached(path, *args, **kwargs):
        if path == ledger_path:
            raise AssertionError('cache reread')
        return original_open(path, *args, **kwargs)

    with patch.object(Path, 'open', autospec=True, side_effect=cached):
        assert ledger.read()['5CKYAT']['sealed_at'] == 1
    stamp = ledger_path.stat()
    body = ledger_path.read_text().replace('"sealed_at":1', '"sealed_at":2')
    ledger_path.write_text(body)
    os.utime(ledger_path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1000000))
    assert ledger.read()['5CKYAT']['sealed_at'] == 2
    stamp = ledger_path.stat()
    with ledger_path.open('a') as target:
        target.write('\n')
    os.utime(ledger_path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    with patch.object(Path, 'open', autospec=True, side_effect=original_open) as opened:
        assert ledger.read()['5CKYAT']['sealed_at'] == 2
    assert sum(call.args[0] == ledger_path for call in opened.call_args_list) == 1


def test_path_is_part_of_cache_identity(ledger_path, tmp_path, monkeypatch):
    ledger.append('5CKYAT', 1, None, 'backfill')
    assert ledger.read()
    other_config = tmp_path / 'other-settings.json'
    other_config.write_text(json.dumps({'library_dir': str(tmp_path / 'other-library'), 'lock_dir': str(tmp_path / 'locks')}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(other_config))
    assert ledger.read() == {}


def test_append_failure_has_no_retry(ledger_path):
    with patch.object(ledger.os, 'write', side_effect=OSError('disk full')) as write:
        with pytest.raises(OSError, match='disk full'):
            ledger.append('5CKYAT', 1, None, 'backfill')
    assert write.call_count == 1


def test_l1_ledger_home_and_lock(ledger_path):
    settings = load()
    assert ledger_path == Path(settings.mark_path('seals'))
    ledger.append('ABC123', 1, None, 'backfill')
    assert ledger_path.is_file()
    assert Path(settings.mark_lock('seals')).is_file()
    assert not list(Path(settings.library_dir).rglob('*.lock'))


def test_l2_append_waits_for_the_wsl_lock(ledger_path, tmp_path):
    lock_path = tmp_path / 'locks' / 'program-seals.jsonl.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    code = ('import sys; sys.path.insert(0, sys.argv[1]); import oc_seal_ledger; '
            'print("started", flush=True); oc_seal_ledger.append("ABC123", 1, None, "backfill")')
    proc = subprocess.Popen([sys.executable, '-c', code, str(Path(ledger.__file__).parent)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == 'started'
        with pytest.raises(subprocess.TimeoutExpired):
            proc.wait(timeout=.2)
        assert not ledger_path.exists()
    finally:
        os.close(fd)
        stdout, stderr = proc.communicate(timeout=10)
    assert proc.returncode == 0, (stdout, stderr)
    assert ledger_path.is_file()


def test_via_outcome_and_reopen_lines(ledger_path):
    with patch.object(ledger.time, 'time', return_value=1.0):
        ledger.append('ABC123', 500, '[ap:SEAL01]', 'oc_seal', via='app:phone', outcome='stopped')
    assert ledger.read()['ABC123'] == {'core': 'ABC123', 'sealed_at': 500, 'seal': '[ap:SEAL01]', 'by': 'oc_seal',
                                       'at': 1000, 'via': 'app:phone', 'outcome': 'stopped'}
    assert ledger.outcome(ledger.read()['ABC123']) == 'stopped'
    ledger.append('ABC123', 500, '[ap:SEAL01]', 'oc_seal', via='app:phone', state='reopened')
    assert 'ABC123' not in ledger.read()                       # Unseal: every reader sees it unsealed
    assert ledger.latest()['ABC123']['state'] == 'reopened'    # the seal script and scan still see the line
    assert ledger.outcome(ledger.latest()['ABC123']) is None
    ledger.append('ABC123', 900, '[ap:SEAL01]', 'oc_seal', outcome='completed')   # Seal again: a fresh sealed_at
    assert ledger.read()['ABC123']['sealed_at'] == 900 and ledger.outcome(ledger.read()['ABC123']) == 'completed'


def test_outcome_helper_counts_a_line_without_outcome_as_completed(ledger_path):
    ledger.append('ABC123', 1, None, 'backfill')
    assert ledger.outcome(ledger.read()['ABC123']) == 'completed'
    assert ledger.outcome(None) is None and ledger.outcome({}) is None


def test_bad_outcome_or_state_is_refused_and_skipped(ledger_path):
    with pytest.raises(ValueError):
        ledger.append('ABC123', 1, None, 'oc_seal', outcome='accepted')
    with pytest.raises(ValueError):
        ledger.append('ABC123', 1, None, 'oc_seal', state='sealed-ish')
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    good = {'core': 'ABC123', 'sealed_at': 10, 'at': 10, 'seal': None, 'by': 'oc_seal'}
    ledger_path.write_text(json.dumps(good) + '\n' + json.dumps({**good, 'outcome': 'weird'}) + '\n'
                           + json.dumps({**good, 'state': 'weird'}) + '\n')
    assert ledger.read() == {'ABC123': good}


def test_l3_library_read_keeps_file_order_and_skips_bad_lines(ledger_path):
    ledger_path.parent.mkdir(parents=True)
    first = {'core': 'ABC123', 'sealed_at': 10, 'at': 100, 'seal': None, 'by': 'backfill'}
    last = {**first, 'sealed_at': 20, 'at': 50}
    ledger_path.write_text(json.dumps(first) + '\n{broken\n' + json.dumps(last) + '\n')
    assert ledger.read() == {'ABC123': last}


def test_get_reads_one_core_from_the_same_cache_and_returns_a_copy(ledger_path):
    """A single-program lookup pays one entry, never a copy of the whole ledger, and never leaks the cache."""
    ledger.append('5CKYAT', 100001, '[ap:ABC123]', 'oc_seal')
    ledger.append('OTHER1', 30000, None, 'backfill')
    ledger.append('5CKYAT', 10000, None, 'backfill')
    found = ledger.get('5CKYAT')
    assert found['sealed_at'] == 10000 and ledger.get('MISSIN') is None
    found['sealed_at'] = 50
    original_open = Path.open

    def cached(path, *args, **kwargs):
        if path == ledger_path:
            raise AssertionError('cache reread')
        return original_open(path, *args, **kwargs)

    with patch.object(Path, 'open', autospec=True, side_effect=cached):
        assert ledger.get('5CKYAT')['sealed_at'] == 10000 and ledger.latest()['OTHER1']['sealed_at'] == 30000
    ledger.append('5CKYAT', 900, None, 'oc_seal')          # a newer line invalidates through the same cache
    assert ledger.get('5CKYAT')['sealed_at'] == 900 and ledger.read()['5CKYAT']['sealed_at'] == 900


def test_get_follows_the_settings_path_like_latest(ledger_path, tmp_path, monkeypatch):
    ledger.append('5CKYAT', 1, None, 'backfill')
    assert ledger.get('5CKYAT') is not None
    other_config = tmp_path / 'other-settings.json'
    other_config.write_text(json.dumps({'library_dir': str(tmp_path / 'other-library'),
                                        'lock_dir': str(tmp_path / 'locks')}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(other_config))
    assert ledger.get('5CKYAT') is None and ledger.latest() == {}
