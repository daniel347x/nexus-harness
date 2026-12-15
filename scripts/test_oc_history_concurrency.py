"""Kernel publication-lock interleavings, with no polling or live stores."""
import fcntl
import hashlib
import os
from pathlib import Path

import pytest

import oc_history as history
import oc_history_settings


def key_path(settings, key):
    return Path(settings.lock_dir) / 'history-sessions' / (
        hashlib.sha256(key.encode()).hexdigest() + '.lock')


def test_key_lock_failure_releases_the_already_acquired_prefix():
    settings = oc_history_settings.load()
    path = key_path(settings, 'b')
    path.parent.mkdir(parents=True, exist_ok=True)
    held = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(history.HistoryBusy):
            with history.history_session_locks(settings, ['a', 'b'], 'restore'):
                pytest.fail('the held key was admitted')
        first = os.open(key_path(settings, 'a'), os.O_RDWR)
        try:
            fcntl.flock(first, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(first)
    finally:
        os.close(held)


def test_unrelated_key_publication_does_not_wait_for_a_held_key():
    settings = oc_history_settings.load()
    with history.history_session_locks(settings, ['held'], 'restore'):
        with history.history_session_locks(settings, ['unrelated'], 'archive'):
            pass
        with pytest.raises(history.HistoryBusy):
            with history.history_session_locks(settings, ['held'], 'archive'):
                pytest.fail('the same key was admitted')


def test_capture_and_maintenance_admission_are_independent():
    settings = oc_history_settings.load()
    with history.history_lock(settings, 'sweep'):
        with history.history_capture_lock(settings):
            pass
