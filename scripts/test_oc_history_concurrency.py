"""Kernel publication-lock interleavings, with no polling or live stores."""
import fcntl
import hashlib
import os
from pathlib import Path

import pytest

import history_trim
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


@pytest.mark.parametrize('holder_verb', ['sweep', 'purge', 'compact-month'])
def test_held_history_lock_blocks_capture_archive_and_capture_neon(tmp_path, holder_verb):
    """WO-3 (F2): holding unified history_lock blocks capture, mutating archive, and capture_neon immediately."""
    settings = oc_history_settings.load()
    con = history.open_archive(settings.archive_path)
    src_file = tmp_path / 'transcript.jsonl'
    src_file.write_text('{}\n', encoding='utf-8')
    try:
        assert not hasattr(history, 'HISTORY_CAPTURE_LOCK_NAME')
        assert not hasattr(history, 'HISTORY_MAINTENANCE_LOCK_NAME')
        assert not hasattr(history, 'history_capture_lock')
        with history.history_lock(settings, holder_verb):
            with pytest.raises(history.HistoryBusy):
                history.capture(con, settings)
            with pytest.raises(history.HistoryBusy):
                history.archive(con, history.Selection(), settings=settings)
            with pytest.raises(history.HistoryBusy):
                history.capture_neon(
                    'agy-11111111-2222-4333-8444-555555555555',
                    source_path=str(src_file),
                    con=con,
                    settings=settings,
                )
    finally:
        con.close()


def test_held_capture_history_lock_blocks_sweep_purge_restore_and_compact_month(tmp_path):
    """WO-3 (F2): holding history_lock for capture blocks sweep, purge, replan, restore, and compact-month."""
    from engine.mark import schema as mark_schema
    from engine.purge import ensure as ensure_purge
    from engine.room import Room
    from engine.state import schema as state_schema
    from engine.store import Store

    settings = oc_history_settings.load()
    store = Store.open(tmp_path / 'engine.sqlite3', create=True)
    state_schema.ensure(store)
    mark_schema.ensure(store)
    ensure_purge(store)
    room = Room.over(store)
    con = history.open_archive(settings.archive_path)
    try:
        with history.history_lock(settings, 'capture'):
            with pytest.raises(history.HistoryBusy):
                history.sweep(con, settings, room=room, engine_store=store, blocking=False)
            with pytest.raises(history.HistoryBusy):
                history.compact_month('2026-10', con=con, settings=settings, room=room, store=store)
            with pytest.raises(history.HistoryBusy):
                history_trim.sweep_purges(
                    con=con, settings=settings, room=room, store=store, blocking=False,
                )
            with pytest.raises(history.HistoryBusy):
                history_trim.purge_one(
                    'cc-11111111-2222-4333-8444-555555555555',
                    con=con, settings=settings, room=room, store=store,
                )
            with pytest.raises(history.HistoryBusy):
                history_trim.purge_batch(
                    ['cc-11111111-2222-4333-8444-555555555555'],
                    con=con, settings=settings, room=room, store=store,
                )
            with pytest.raises(history.HistoryBusy):
                history_trim.replan_purge(
                    'cc-11111111-2222-4333-8444-555555555555',
                    settings=settings, room=room, store=store,
                )
            with pytest.raises(history.HistoryBusy):
                history_trim.restore_purged(
                    'cc-11111111-2222-4333-8444-555555555555',
                    con=con, settings=settings, room=room, store=store,
                )
    finally:
        con.close()
        store.close()
