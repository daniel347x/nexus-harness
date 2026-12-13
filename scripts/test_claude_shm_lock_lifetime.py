"""A fence header read must not release a live SQLite snapshot's POSIX WAL-index locks."""
import os
import subprocess
import sys

from claude_headless import syncer
from claude_headless.store import Store


# SQLite os_unix.c: UNIX_SHM_BASE is 120; the dead-man-switch byte follows its eight WAL locks.
# A fresh process must be unable to take this byte exclusively while our SQLite connection is attached.
PROBE = r"""
import errno
import fcntl
import os
import sys

fd = os.open(sys.argv[1], os.O_RDWR)
try:
    try:
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 128)
    except OSError as error:
        if error.errno not in (errno.EACCES, errno.EAGAIN):
            raise
        print('held')
    else:
        print('free')
finally:
    os.close(fd)
"""


def test_fence_header_reads_keep_the_live_snapshot_shm_locks(tmp_path):
    """[ap:Y7HXGK]'s reproducer, without racing a truncation or crashing pytest: probe the DMS lock from
    another process before and after both fence paths. The original open/close implementation releases it."""
    store = Store(tmp_path / 'host')

    def lock_state():
        # The probe has no SQLite connection, so closing its descriptor cannot release our process's locks.
        return subprocess.run(
            [sys.executable, '-B', '-c', PROBE, str(store.root / 'host.sqlite3-shm')],
            check=True, capture_output=True, text=True, timeout=10).stdout.strip()

    try:
        store.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (syncer.RUN_KEY, 'fixture-run'))
        store.db.commit()
        store.db.execute('BEGIN')
        assert store.db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0] == 0
        assert lock_state() == 'held'

        receipt = {'status': 'accepted', 'durable': True, 'written': False}
        fence = syncer.reader_fence(store, 'receipt', receipt)
        assert fence is not None and fence[0] == 'fixture-run' and fence[1][0] is not None
        assert store.db.in_transaction and lock_state() == 'held'

        unknown = ('fixture-run', (None, None, None))
        assert syncer.fence_covered(store.root, unknown, boundary=None, check_run=False) is False
        assert store.db.in_transaction and lock_state() == 'held'

        before = len(syncer._SHM_POSITION_OWNED)
        assert syncer._shm_position(store.root) == fence[1]
        assert len(syncer._SHM_POSITION_OWNED) == before

        # Negative control: the old extra open/close really does release this process's DMS lock.
        # No other process opens SQLite here, so this proves the hazard without truncating a live mapping.
        unsafe = os.open(store.root / 'host.sqlite3-shm', os.O_RDONLY)
        os.close(unsafe)
        assert lock_state() == 'free'
    finally:
        store.db.rollback()
        store.db.close()
