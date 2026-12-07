"""Line R1, Audit 2's F2 and F3 (WorkOrder [ap:P6XFH2] W2; Report [ap:D2V2HQ]): a rows file that does not match its store's
history is put right. A new rows file (deleted, or set aside) is made whole again in the background: every conversation
with events in the store ends with a complete set, a legacy set's as legacy debt, one born in file mode from an empty set,
with no new event of its own, and health says so until it has. A file that is ahead of its store (a restored
host.sqlite3) is set aside, never deleted, and made again, so no reply carries a row of an event the store does not
hold. One conversation's unreadable set metadata is saved unreadable without stopping the others.

The first three tests are Audit 2's scratch reproductions (``audit-2/repro/test_audit2_r1.py``), taken in; the
Projector runs in-process (``projector.main`` until idle)."""
import gc
import json
import os
import shutil
import sqlite3

from claude_headless import projector
from test_claude_projector_identity import (SID, SID2, close, feed, fixture, host_in, other, project, walk,
                                            without)

EID, EID2 = 'cc-' + SID, 'cc-' + SID2


def finished(host, source):
    for receipt in source.receipts.values():
        receipt['completed'] = True  # a finished conversation: the next start writes no event for it
    host.store.put('sessions', SID, {'native_uuid': SID, 'execution_id': EID, 'generation': 1,
                                     'state': 'exited', 'owner': 'gone'})


def drop(state):
    for suffix in ('', '-wal', '-shm'):  # the derived file is dropped
        path = state / f'rows.sqlite3{suffix}'
        if path.exists():
            path.unlink()


def test_r1_drop_quiet_file_born_conversation_is_rebuilt(tmp_path):
    """R1.3 "Droppable ... loses nothing: the Projector makes it again". A conversation born and finished in file
    mode (no legacy set), quiet since this start: after the rows file is dropped, its set is made again."""
    source = fixture('synthetic')
    root = tmp_path / 'store'
    first = host_in(root, 'file')
    try:
        finished(first, source)
        feed(first, source)
        project(first, events_from=first.projector.events_from)
        before = first.rows(EID, limit=1)
        assert before['status'] == 'complete' and before['as_of'] == len(source.events)
        expected = without(walk(first), 'epoch')
        assert first.store.db.execute('SELECT COUNT(*) FROM row_sets').fetchone()[0] == 0  # no legacy set
    finally:
        close(first)
    drop(root / 'state')  # while the host is down
    second = host_in(root, 'file')  # the next start, file mode again
    try:
        other(second, 3)  # another conversation is live in this run
        numbers = project(second, events_from=second.projector.events_from)
        live = second.rows(EID2, limit=1)
        assert live['status'] == 'complete' and len(live['rows']) >= 1  # the live one is rebuilt
        head = second.rows(EID, limit=1)
        assert head['status'] == 'complete' and head['as_of'] == len(source.events), head
        assert without(walk(second), 'epoch') == expected  # the four verbs as before the drop, the epoch aside
        assert numbers['backfill'] == 'complete' and numbers['behind_sets'] == 0
    finally:
        close(second)


def test_r1_drop_while_running_same_start_is_rebuilt(tmp_path):
    """Audit 2's control: the same drop inside the start in which the conversation's events were written is rebuilt
    too (events_from precedes them)."""
    source = fixture('synthetic')
    root = tmp_path / 'store'
    host = host_in(root, 'file')
    try:
        finished(host, source)
        feed(host, source)
        project(host, events_from=host.projector.events_from)
        expected = without(walk(host), 'epoch')
        cached = getattr(host.store, '_rows_file_reader', None)
        if cached is not None:
            cached[1].db.close()
            host.store._rows_file_reader = None
        drop(root / 'state')
        project(host, events_from=host.projector.events_from)
        head = host.rows(EID, limit=1)
        assert head['status'] == 'complete' and head['as_of'] == len(source.events), head
        assert without(walk(host), 'epoch') == expected
    finally:
        close(host)


def test_r1_rows_file_ahead_of_a_restored_store_shows_nothing_past_the_store(tmp_path):
    """R1.7 "rows later, never wrong ones". host.sqlite3 goes back to an earlier copy (the safety net restores it from
    its own 6-hourly group) while the rows file beside it is newer: same identity, same store_epoch. The file is set
    aside, never deleted, made again, and the conversation written after the restore is projected."""
    source = fixture('synthetic')
    half = len(source.events) // 2
    root = tmp_path / 'store'
    state = root / 'state'
    first = host_in(root, 'file')
    try:
        finished(first, source)
        feed(first, source, source.events[:half])
        project(first, events_from=first.projector.events_from)
    finally:
        close(first)
    source_db, copy_db = sqlite3.connect(state / 'host.sqlite3'), sqlite3.connect(tmp_path / 'backup.sqlite3')
    source_db.backup(copy_db)  # the backup, as the safety net takes it (an online backup): the store at `half`
    source_db.close()
    copy_db.close()
    second = host_in(root, 'file')
    try:
        feed(second, source, source.events[half:])
        project(second, events_from=second.projector.events_from)
        assert second.rows(EID, limit=1)['as_of'] == len(source.events)
    finally:
        close(second)
    for suffix in ('-wal', '-shm'):
        (state / f'host.sqlite3{suffix}').unlink(missing_ok=True)
    gc.collect()  # this process's own leftover connections
    shutil.copy(tmp_path / 'backup.sqlite3', state / 'host.sqlite3.restored')
    os.replace(state / 'host.sqlite3.restored', state / 'host.sqlite3')  # the restore (a new inode); rows.sqlite3 stays
    ahead = (state / 'rows.sqlite3').stat().st_size
    third = host_in(root, 'file')
    try:
        # Before the Projector looks, the read path already refuses the file that is ahead: legacy (none) answers.
        early = third.rows(EID, limit=1)
        assert early['as_of'] <= half and early['rows'] == [], early
        other(third, 3)  # a new conversation after the restore: its events reuse seqs the old rows file had seen
        numbers = project(third, events_from=third.projector.events_from)
        newest = third.store.db.execute('SELECT MAX(seq) FROM events').fetchone()[0]
        mine = third.store.db.execute('SELECT MAX(seq) FROM events WHERE sid=?', (SID,)).fetchone()[0]
        head, live = third.rows(EID, limit=1), third.rows(EID2)  # (the scratch test asked limit=1 of the live one)
        assert head['as_of'] <= (mine or 0), 'rows of events the restored store does not hold'
        assert head['status'] == 'complete' and head['as_of'] == mine  # made again from the store it now has
        assert live['status'] == 'complete' and len(live['rows']) == 3, 'the new conversation was never projected'
        assert numbers['events_through'] == newest
        aside = [p for p in state.glob('rows.sqlite3.bad-*') if not p.name.endswith(('-wal', '-shm'))]
        assert len(aside) == 1 and aside[0].stat().st_size == ahead  # set aside whole, never deleted
    finally:
        close(third)


def test_a_file_written_after_a_restore_is_still_found_foreign_by_its_newest_event(tmp_path):
    """The same restore, but the store has since written past the rows file's newest event (an inline run, say) before
    file mode starts again: the store's event at that seq is another event now, so the file is still not this store's
    history and is set aside, never deleted."""
    source = fixture('synthetic')
    half = len(source.events) // 2
    root = tmp_path / 'store'
    state = root / 'state'
    first = host_in(root, 'file')
    try:
        finished(first, source)
        feed(first, source, source.events[:half])
        project(first, events_from=first.projector.events_from)
    finally:
        close(first)
    source_db, copy_db = sqlite3.connect(state / 'host.sqlite3'), sqlite3.connect(tmp_path / 'backup.sqlite3')
    source_db.backup(copy_db)
    source_db.close()
    copy_db.close()
    second = host_in(root, 'file')
    try:
        feed(second, source, source.events[half:])
        project(second, events_from=second.projector.events_from)
    finally:
        close(second)
    for suffix in ('-wal', '-shm'):
        (state / f'host.sqlite3{suffix}').unlink(missing_ok=True)
    gc.collect()
    shutil.copy(tmp_path / 'backup.sqlite3', state / 'host.sqlite3.restored')
    os.replace(state / 'host.sqlite3.restored', state / 'host.sqlite3')
    inline = host_in(root, 'inline')  # the restored store runs inline and writes well past the old file's newest event
    try:
        other(inline, len(source.events))
    finally:
        close(inline)
    third = host_in(root, 'file')
    try:
        newest = third.store.db.execute('SELECT MAX(seq) FROM events').fetchone()[0]
        assert newest > len(source.events)  # a sequence comparison alone would accept the old file
        assert third.rows(EID, limit=1)['as_of'] <= half  # the read path already refuses it
        project(third, events_from=third.projector.events_from)
        head = third.rows(EID, limit=1)
        assert head['status'] == 'complete' and head['as_of'] <= half
        assert [p for p in state.glob('rows.sqlite3.bad-*') if not p.name.endswith(('-wal', '-shm'))]
    finally:
        close(third)


def test_health_shows_the_rebuild_until_every_conversation_is_whole(tmp_path):
    """W2(b): while a new rows file is still being made whole, the Projector's numbers (health.rows_projection, and
    line E's rows facts) say so: not complete, the rebuild still walking; then complete, nothing behind."""
    source = fixture('synthetic')
    root = tmp_path / 'store'
    first = host_in(root, 'file')
    try:
        finished(first, source)
        feed(first, source)
        project(first, events_from=first.projector.events_from)
    finally:
        close(first)
    drop(root / 'state')
    second = host_in(root, 'file')
    one = None
    try:
        one = projector._Projector(str(second.root), {'root': str(second.root),
                                                       'events_from': second.projector.events_from})
        one.open()
        before = one.numbers()
        assert before['backfill'] == 'running' and before['rebuild']['state'] == 'running', before
        passes = 0
        while True:
            _, more = one.run_pass()
            passes += 1
            if not more:
                break
            assert passes < 50
        after = one.numbers()
        assert after['backfill'] == 'complete' and after['behind_sets'] == 0, after
        assert after['rebuild']['state'] == 'done' and after['rebuild']['found'] == 1, after
        assert second.rows(EID, limit=1)['status'] == 'complete'
    finally:
        if one is not None:
            one.close()
        close(second)


def test_a_damaged_legacy_set_is_saved_unreadable_and_no_other_conversation_waits(tmp_path):
    """Audit 2's F3 (R1.4 "a failed projection ... no other set is affected"): a legacy row-set body damaged in place for
    one conversation that then gets events in file mode. That set is saved unreadable in the rows file; a healthy
    conversation beside it gets its rows in the same pass; the pass never fails."""
    source = fixture('synthetic')
    host = host_in(tmp_path / 'store', 'file')
    one = None
    try:
        with host.store.batch():
            host.store.db.execute('INSERT OR REPLACE INTO row_sets VALUES (?,?)', (SID, '{damaged'))
        feed(host, source, source.events[:3])  # the damaged conversation gets events in file mode
        other(host, 3)                          # a healthy conversation, after it
        one = projector._Projector(str(host.root), {'root': str(host.root), 'events_from': 0})
        one.open()
        _, more = one.run_pass()  # never raises: the damage is that one conversation's
        while more:
            _, more = one.run_pass()
        healthy = host.rows(EID2)
        assert healthy['status'] == 'complete' and len(healthy['rows']) == 3, healthy
        damaged = host.rows(EID, limit=1)
        assert damaged['status'] == 'unreadable' and damaged['rows'] == []
        assert one.numbers()['unreadable_ids'] == [EID] and one.error is None
        stored = json.loads(one.db.execute('SELECT body FROM main.row_sets WHERE sid=?', (SID,)).fetchone()[0])
        assert stored['status'] == 'unreadable' and 'JSONDecodeError' in stored['reason']
    finally:
        if one is not None:
            one.close()
        close(host)


def test_the_rows_file_connection_caps_its_wal_at_64_mib(tmp_path):
    """Stop-gap beside host.sqlite3's own cap (daad068d): the Projector opens rows.sqlite3 with journal_size_limit
    64 MiB, so once a checkpoint has copied the log back, a restarted rows log truncates a grown WAL file."""
    host = host_in(tmp_path / 'store', 'file')
    one = None
    try:
        other(host, 2)
        one = projector._Projector(str(host.root), {'root': str(host.root), 'events_from': 0})
        one.open()
        assert projector.ROWS_WAL_LIMIT == 67108864
        assert one.db.execute('PRAGMA main.journal_size_limit').fetchone()[0] == 67108864
        _, more = one.run_pass()  # the capped connection still projects
        while more:
            _, more = one.run_pass()
        assert one.error is None
    finally:
        if one is not None:
            one.close()
        close(host)
