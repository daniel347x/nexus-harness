"""Line R2 · group sync: the store's syncs leave the core's thread (contract [ap:GVRRGJ] rev 1; ruling [ap:IYPVIN]).

Two modes, chosen once per start from ``meta.sync_mode`` (absent: ``inline``):

- **inline**, today's host: SQLite syncs the log at every commit (``synchronous=FULL``), ``Store.append_bytes`` fsyncs
  each host append and ``Reader.retained`` each channel read. :func:`attach` answers None and changes nothing.
- **group**: the core's connection runs ``synchronous=NORMAL`` and ``wal_autocheckpoint=0`` and its thread makes no
  sync. The :class:`Syncer`'s thread makes them, in cycles: the channel files that grew past their marks (inotify says
  which; every file is swept every 50 ms) and, after ``target = store.commit_seq`` is read, the host-appended files
  dirtied so far, up to 16 syncs at once; then one sync of the log covering every commit through ``target`` (and any
  commit made on the connection outside the store's two funnels); then one wake of the loop: readers whose mark moved,
  and every barrier waiter now covered. A channel file is read only below its mark, so no committed event names a
  channel byte that is not on disk; nothing is acknowledged before the sync that covers its commit. The converted
  paths commit deferred and wait at :meth:`Syncer.durable` (the barrier) before they write to a CLI, answer a caller
  or start a process: the stdout/stderr read batches, the writer, ``send`` and ``Host.launch``. Every other commit is
  synced inline before its call returns (the dirty host-appended files, then the log): as durable as today, named by
  site in ``health``. Checkpoints are a checkpoint thread's, on its own ``synchronous=FULL`` connection, PASSIVE only.

A machine crash under group mode is known at the next start: ``meta.sync_run`` names the boot that ran group mode and
a clean stop removes it; found with another boot id, ``meta.store_epoch`` rises by one, the next event's seq jumps
1,000,000 past the newest and one incident tells Dan, before anything else attaches. A sync error, or no completed
cycle for 5 s with work waiting, falls back to inline for the rest of the run (R2.8).

Entry points, and nothing else is imported from this module: :func:`attach`, :func:`start_override`; on the
:class:`Syncer` that :func:`attach` answers, :meth:`Syncer.durable` and :meth:`Syncer.health` (``health``'s ``sync``),
plus the serve-part pair ``start``/``stop`` and ``close`` (``Host.drain_and_exit``'s last inline sync).
"""
import asyncio
from bisect import bisect_left
import json
import os
from pathlib import Path
import select
import sqlite3
import struct
import sys
import threading
import time

from . import channels

MODES = ('inline', 'group')
META_KEY = 'sync_mode'          # the next start's mode: written by sync_switch only
RUN_KEY = 'sync_run'            # {boot_id}: group mode ran on this boot and has not stopped cleanly
EPOCH_KEY = 'store_epoch'       # raised by one after a machine crash under group mode
ENV_KEY = 'CLAUDE_HOST_SYNC'    # scratch hosts built with a test launch_builder or auth_check only
SWEEP_SECONDS = .05             # every watched channel file at least this often (any session, as today's tail)
POLL_SECONDS = .005             # with no inotify: every file this often
PARALLEL = 16                   # syncs at once
CHECKPOINT_BYTES = 64 * 1024 * 1024
CHECKPOINT_SECONDS = 5.0
STALL_SECONDS = 5.0
SEQ_FLOOR_GAP = 1_000_000
TICK_SECONDS = .25              # the loop's own pass: the stall watch and retiring readers no session holds
BUCKETS_MS = (.5, 1, 2, 3, 5, 7.5, 10, 15, 20, 30, 50, 100, 200, 500, 1000, 2000, 5000)
IN_MODIFY, IN_Q_OVERFLOW = 0x2, 0x4000

_override = None
_active = {}                    # str(root) -> the running Syncer of a group-mode host in this process


def start_override(mode):
    """Scratch hosts only: the sync mode of every ``Host`` built after this call in this process (``None`` goes back to
    the stored key). Never honoured on the live state root. Answers the previous override."""
    global _override
    if mode not in (None, *MODES):
        raise ValueError("the sync start override is 'inline', 'group' or None")
    previous, _override = _override, mode
    return previous


def _meta(db, key):
    row = db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
    return row[0] if row else None


def _stored(db):
    value = _meta(db, META_KEY)
    return value if value in MODES else 'inline'


def _start_mode(host):
    """``(mode, next)``: the mode this start runs in, and the stored key (what the next start reads)."""
    from .host import STATE_ROOT
    stored = _stored(host.store.db)
    if os.path.realpath(host.root) == os.path.realpath(STATE_ROOT):
        return stored, stored
    if _override is not None:
        return _override, stored
    env = os.environ.get(ENV_KEY)
    if env in MODES and (getattr(host, 'launch_builder', None) is not None or getattr(host, 'auth_check', None) is not None):
        return env, stored
    return stored, stored


def _boot_id():
    try:
        return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    except OSError:
        for line in Path('/proc/stat').read_text().splitlines():
            if line.startswith('btime '):
                return 'btime-' + line.split()[1]
        raise


def _site():
    """Who asked for an inline sync: the first two callers outside the store and this module."""
    frame, names = sys._getframe(2), []
    while frame is not None and len(names) < 2:
        code = frame.f_code
        name = os.path.basename(code.co_filename)
        if name not in ('store.py', 'syncer.py', 'contextlib.py'):
            names.append(f"{name[:-3] if name.endswith('.py') else name}.{getattr(code, 'co_qualname', code.co_name)}")
        frame = frame.f_back
    return ' < '.join(names) or 'unknown'


def _fsync_path(path):
    """One host-appended file made durable from a descriptor of our own: the length now on disk (None: already gone)."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        return None
    try:
        size = os.fstat(fd).st_size
        os.fsync(fd)
    finally:
        os.close(fd)
    return size


def _machine_crash(host, run, epoch):
    """A boot other than the one that ran group mode: commits after its last completed cycle may be gone. Before
    anything else: the epoch rises, no cursor handed out for a lost commit can name another event, one incident."""
    store = host.store
    newest = store.db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
    epoch += 1
    with store.batch():
        store.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (EPOCH_KEY, str(epoch)))
    store.seq_floor = max(store.seq_floor, newest + SEQ_FLOOR_GAP)
    # Its event takes the floor at once and commits it, so a crash before any other write still keeps the jump.
    host.supervisor.incident(None, 'group_sync_machine_crash', 'escalate', attention=True, sid='',
        key=f'store-epoch-{epoch}', detail={
            'store_epoch': epoch, 'previous_run': run, 'events_resume_after': newest + SEQ_FLOOR_GAP,
            'reason': 'the machine went down while the host ran group sync: commits after its last completed cycle '
                      'may be gone, none of them acknowledged',
            'execution_action': 'none; derived positions resync on the new store_epoch'})
    return epoch


# @beacon[
#   id=opc@syncer.attach,
#   slice_labels=opc-claude-restart,opc-basic,
#   kind=ast,
#   comment=Host.__init__'s seam, first of the attaches and before reconstruction: reads this start's sync mode once (key, or a scratch host's override); in either mode a sync_run left by another boot raises store_epoch, jumps seq_floor 1M and tells Dan; inline answers None and the host is today's; group writes sync_run with an inline sync, sets synchronous=NORMAL and wal_autocheckpoint=0 on the core's connection only (read back), installs the store's sync and raw hooks and the readers' mark gate, and registers the Syncer's serve and health parts.,
# ]
def attach(host):
    """Answer the Syncer in group mode, else None (and the host is exactly today's)."""
    store = host.store
    mode, stored = _start_mode(host)
    text = _meta(store.db, RUN_KEY)
    try:
        epoch = int(_meta(store.db, EPOCH_KEY) or 0)
    except ValueError:
        epoch = 0
    crashed = False
    if text is not None:
        try:
            run = json.loads(text)
        except ValueError:
            run = {'unreadable': text[:200]}
        if not isinstance(run, dict) or run.get('boot_id') != _boot_id():
            epoch, crashed = _machine_crash(host, run, epoch), True
    if mode != 'group':
        if text is not None:
            with store.batch():
                store.db.execute('DELETE FROM meta WHERE key=?', (RUN_KEY,))
        return None
    with store.batch():
        store.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (RUN_KEY, json.dumps(
            {'boot_id': _boot_id(), 'pid': os.getpid(), 'at': time.time()})))
    syncer = Syncer(host, stored, epoch, crashed)
    host.serve_parts.append(syncer)
    host.health_parts.append(lambda: {'sync': syncer.health()})
    return syncer


class _Hist:
    """A fixed-bucket histogram of milliseconds: count, mean, p50/p99 (bucket bounds) and max."""
    __slots__ = ('buckets', 'count', 'total', 'longest')

    def __init__(self):
        self.buckets = [0] * (len(BUCKETS_MS) + 1)
        self.count, self.total, self.longest = 0, 0.0, 0.0

    def add(self, ms):
        self.buckets[bisect_left(BUCKETS_MS, ms)] += 1
        self.count += 1
        self.total += ms
        self.longest = max(self.longest, ms)

    def point(self, fraction):
        need, seen = fraction * self.count, 0
        for index, count in enumerate(self.buckets):
            seen += count
            if count and seen >= need:
                return BUCKETS_MS[index] if index < len(BUCKETS_MS) else f'>{BUCKETS_MS[-1]}'
        return None

    def view(self):
        return {'count': self.count, 'mean': round(self.total / self.count, 3) if self.count else None,
                'p50': self.point(.5), 'p99': self.point(.99), 'max': round(self.longest, 3),
                'buckets_ms': list(BUCKETS_MS), 'buckets': list(self.buckets)}


class _Entry:
    """One watched channel file: the reader the loop owns, and the Syncer's own duplicate of its descriptor."""
    __slots__ = ('reader', 'fd', 'wd', 'mark', 'checked', 'born', 'busy', 'dead')

    def __init__(self, reader, fd, wd):
        self.reader, self.fd, self.wd = reader, fd, wd
        self.mark = reader.mark          # the Syncer's copy: the length known to be on disk
        self.checked = self.born = time.monotonic()
        self.busy = self.dead = False


class _Inotify:
    """The kernel's word that a watched channel file was written (IN_MODIFY): growth found without a poll."""

    def __init__(self):
        import ctypes
        import ctypes.util
        libc = ctypes.CDLL(ctypes.util.find_library('c') or None, use_errno=True)
        self.ctypes = ctypes
        self._add, self._rm = libc.inotify_add_watch, libc.inotify_rm_watch
        self._add.argtypes, self._rm.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32), (ctypes.c_int, ctypes.c_int)
        self.fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), 'inotify_init1 failed')

    def watch(self, path):
        wd = self._add(self.fd, os.fsencode(path), IN_MODIFY)
        if wd < 0:
            raise OSError(self.ctypes.get_errno(), 'inotify_add_watch failed')
        return wd

    def unwatch(self, wd):
        self._rm(self.fd, wd)

    def read(self):
        """Watch descriptors written since the last read, and whether the kernel's queue overflowed."""
        written, overflow = set(), False
        while True:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                break
            offset = 0
            while offset + 16 <= len(data):
                wd, mask, _, size = struct.unpack_from('iIII', data, offset)
                offset += 16 + size
                if mask & IN_Q_OVERFLOW:
                    overflow = True
                elif mask & IN_MODIFY:
                    written.add(wd)
            if len(data) < 32768:
                break
        return written, overflow


class _Pool:
    """Up to ``PARALLEL`` threads, each syncing one descriptor at a time: one cycle's syncs at once."""

    def __init__(self, size):
        self.cond = threading.Condition()
        self.work, self.left, self.errors, self.closed, self.cpu = [], 0, [], False, 0.0
        self.threads = [threading.Thread(target=self.worker, name=f'claude-sync-{n}', daemon=True) for n in range(size)]
        for thread in self.threads:
            thread.start()

    def run(self, fds):
        """Sync every descriptor; answer the errors (none: all durable)."""
        if len(fds) == 1:
            try:
                os.fsync(fds[0])
            except OSError as error:
                return [error]
            return []
        with self.cond:
            self.work, self.left, self.errors = list(fds), len(fds), []
            self.cond.notify(min(len(fds), len(self.threads)))
            while self.left:
                self.cond.wait()
            return self.errors

    def worker(self):
        while True:
            with self.cond:
                while not self.work and not self.closed:
                    self.cond.wait()
                if self.closed:
                    return
                fd = self.work.pop()
                if self.work:
                    self.cond.notify()
            started, error = time.thread_time(), None
            try:
                os.fsync(fd)
            except OSError as caught:
                error = caught
            with self.cond:
                self.cpu += time.thread_time() - started
                if error is not None:
                    self.errors.append(error)
                self.left -= 1
                if not self.left:
                    self.cond.notify_all()

    def close(self):
        with self.cond:
            self.closed = True
            self.cond.notify_all()


def _gate(reader):
    """``Reader.__init__``'s question: does a group-mode host watch this channel file? Then it is read only below its
    mark, which starts at the committed checkpoint. A file no host watches (the stdio probe's) keeps no limit."""
    for syncer in list(_active.values()):
        if syncer.watch(reader):
            return


class Syncer:
    """Group sync for one host: the cycle's thread, its sync helpers and checkpoints, the barrier and the fall back."""

    def __init__(self, host, stored, epoch, crashed):
        self.host, self.store = host, host.store
        self.root, self.next, self.epoch, self.crashed = Path(host.root), stored, epoch, crashed
        self.mode, self.state, self.reason = 'group', 'starting', None
        self.lock = threading.Lock()        # entries, dirty files, durable_seq, durable lengths
        self.raw_lock = threading.Lock()    # one host-appended round at a time: the Syncer's, or an inline sync
        self.entries, self.by_wd, self.fresh, self.dirty = {}, {}, [], set()
        # [ap:BQKQDF] 82: each synced file's length at the last completed cycle (the log's: its synced frames), for
        # line F's powercut, which cuts every file back to it.
        self.durable_files = {}             # keyed by path relative to the state root, as line F's cut_back reads it
        self.wal_durable = (-1, 0)          # (salt-1 of the log's generation, its synced length)
        self.wal_path = 'host.sqlite3-wal'
        self.durable_seq = self.store.commit_seq
        self.waiters = []                   # (seq, future, started): the loop's only
        self.loop = self.thread = self.checkpointer = self.pool = self.tick_handle = None
        self.stopping = False
        self.hold = threading.Event()       # tests only: a held Syncer completes no cycle
        self.in_cycle = False               # a cycle is running on the Syncer's thread
        self.checkpoint_lock = threading.Lock()  # held across each checkpoint (a crash imitation freezes them)
        self.cover_ok = True                # after a fall back: a FULL commit has covered every earlier one
        self.cycles = self.log_syncs = self.raw_syncs = self.file_syncs = self.inline_count = 0
        self.checkpoints = self.checkpoint_frames = self.log_restarts = self.overflows = self.sweeps = 0
        self.checkpoint_ms = _Hist()
        self.inline_sites = {}
        self.barrier_ms, self.raw_lag_ms, self.raw_wait_ms = _Hist(), _Hist(), _Hist()
        self.cpu = 0.0
        self.last_cycle = self.last_sweep = self.last_checkpoint = time.monotonic()
        self.synced_change = self.salt = None
        self.log_fd = os.open(self.store.root / 'host.sqlite3-wal', os.O_RDONLY)
        self.shm_fd = os.open(self.store.root / 'host.sqlite3-shm', os.O_RDONLY)
        self.kick_r, self.kick_w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            self.inotify = _Inotify()
        except (OSError, AttributeError):
            self.inotify = None             # polling instead: every file each POLL_SECONDS
        db = self.store.db
        self.autocheckpoint = db.execute('PRAGMA wal_autocheckpoint').fetchone()[0]
        db.execute('PRAGMA synchronous=NORMAL')   # never inside a transaction: attach runs before any batch is open
        db.execute('PRAGMA wal_autocheckpoint=0')
        self.pragmas = (db.execute('PRAGMA synchronous').fetchone()[0], db.execute('PRAGMA wal_autocheckpoint').fetchone()[0])
        if self.pragmas != (1, 0):
            self._restore_pragmas()
            self.mode, self.state, self.reason = 'inline', 'fallen_back', f'pragma readback {self.pragmas}'
            return
        self.store.sync_hook, self.store.raw_hook = self._sync_hook, self._raw_hook
        channels.Reader.sync_gate = _gate
        _active[str(self.root)] = self

    # ------------------------------------------------------------------------------------------ the loop's side

    def watch(self, reader):
        """The gate, on the loop's thread (or reconstruction's): watch a channel file under this host's root."""
        if self.state not in ('starting', 'running') or not reader.path.is_relative_to(self.root):
            return False
        fd = os.dup(reader.fd)
        try:
            wd = self.inotify.watch(reader.path) if self.inotify is not None else None
        except OSError:
            wd = None                       # this file falls to the 50 ms sweep
        reader.mark = reader.offset         # the committed checkpoint
        entry = _Entry(reader, fd, wd)
        with self.lock:
            self.entries[id(reader)] = entry
            key = self._key(reader.path)
            self.durable_files[key] = max(self.durable_files.get(key, 0), reader.offset)
            if wd is not None:
                self.by_wd.setdefault(wd, []).append(entry)
            self.fresh.append(entry)        # its first check at once: bytes may already lie past the checkpoint
        self._kick()
        return True

    def _kick(self):
        try:
            os.write(self.kick_w, b'.')
        except (BlockingIOError, OSError):
            pass

    def _raw_hook(self, path, stream):
        """``Store.append_bytes``: the file's sync is the next cycle's, or the next inline sync's."""
        with self.lock:
            self.dirty.add(str(path))
        return True

    def _sync_hook(self, deferred):
        """After every commit of the two funnels: a deferred one is the next cycle's; any other is synced here."""
        if self.state == 'fallen_back':
            self.cover_ok = True            # SQLite synced this commit itself (FULL), and with it every earlier one
            return
        if deferred and self.state == 'running':
            return
        self._inline(_site())

    def _inline(self, site):
        """Today's durability for a commit no barrier covers: its host-appended files, then the log, on this thread."""
        try:
            with self.raw_lock:             # waits for a Syncer round already syncing files this commit may need
                target = self.store.commit_seq
                with self.lock:
                    files, self.dirty = self.dirty, set()
                lengths = {path: _fsync_path(path) for path in files}
            log = self._log_state()
            os.fsync(self.log_fd)
        except OSError as error:
            self._fall_back(f'inline sync failed: {type(error).__name__}: {error}')
            raise
        with self.lock:
            self.durable_seq = max(self.durable_seq, target)
            self.durable_files.update((self._key(path), size) for path, size in lengths.items() if size is not None)
            if log is not None:
                self._wal(*log)
        self.inline_count += 1
        entry = self.inline_sites.setdefault(site, [0, 0])
        entry[0] += 1
        entry[1] += sum(size is not None for size in lengths.values()) + 1
        if self.loop is not None and self.waiters:
            self._release(self.durable_seq)

    # @beacon[
    #   id=opc@syncer.Syncer.durable,
    #   slice_labels=opc-claude-restart,opc-basic,
    #   kind=ast,
    #   comment=The barrier: returns once the log sync covering the store's commit_seq at the call (or seq) is done, never given up on a timer; kicks a cycle; a fall back answers every waiter OSError (its input withheld, its Send an error) and later calls return only once a FULL commit covered the earlier ones.,
    # ]
    async def durable(self, seq=None):
        """Wait until every commit through ``seq`` (default: the store's ``commit_seq`` now) is on disk."""
        target = self.store.commit_seq if seq is None else seq
        if target <= self.durable_seq:
            return
        if self.state == 'fallen_back':
            if self.cover_ok:
                return
            raise OSError('group sync fell back before these commits were synced')
        if self.state != 'running':
            self._inline('barrier outside a run')
            return
        future = self.loop.create_future()
        started = time.monotonic()
        self.waiters.append((target, future, started))
        self._kick()
        await future

    def _release(self, durable):
        """Every barrier waiter at or below ``durable`` goes on; the loop's thread."""
        now, keep = time.monotonic(), []
        for seq, future, started in self.waiters:
            if future.done():
                continue
            if seq <= durable:
                future.set_result(None)
                self.barrier_ms.add((now - started) * 1000)
            else:
                keep.append((seq, future, started))
        self.waiters = keep

    def _wake(self, moved, durable, shrunk):
        """The cycle's one wake, on the loop's thread: marks forward, readers woken, waiters released."""
        if self.state != 'running':
            return
        now = time.monotonic()
        for entry, size, before, seen in moved:
            reader = entry.reader
            if reader.mark is not None and size > reader.mark:
                reader.mark = size
                reader.wake.set()
                self.raw_lag_ms.add((now - before) * 1000)   # bound: from the last check that missed these bytes
                self.raw_wait_ms.add((now - seen) * 1000)    # from the check that found them
        for entry in shrunk:
            entry.reader.wake.set()         # its read finds a file shorter than its checkpoint and says so
        if self.waiters:
            self._release(durable)

    def _tick(self):
        """Every 250 ms on the loop's thread: the stall watch, and retiring files no session reads any more."""
        if self.state != 'running':
            return
        now = time.monotonic()
        if not self.thread.is_alive():
            return self._fall_back('the Syncer thread ended')
        if (self.waiters or self.store.commit_seq > self.durable_seq) and now - self.last_cycle > STALL_SECONDS:
            return self._fall_back(f'no completed cycle for {STALL_SECONDS:g} s with work waiting')
        live = set()
        for session in self.host.sessions.values():
            process = session.process
            live.update((id(getattr(process, 'stdout', None)), id(getattr(process, 'stderr', None))))
        with self.lock:
            for key, entry in list(self.entries.items()):
                if not entry.dead and (entry.reader.fd is None or key not in live) and now - entry.born > TICK_SECONDS:
                    entry.dead = True
                if entry.dead and not entry.busy:
                    self._retire(entry)
                    del self.entries[key]
        self.tick_handle = self.loop.call_later(TICK_SECONDS, self._tick)

    def _retire(self, entry):
        """Its duplicate closed and its watch removed, on the loop's thread, once no cycle uses it (lock held)."""
        if entry.wd is not None:
            sharing = [other for other in self.by_wd.get(entry.wd, ()) if other is not entry]
            if sharing:
                self.by_wd[entry.wd] = sharing
            else:
                self.by_wd.pop(entry.wd, None)
                try:
                    self.inotify.unwatch(entry.wd)
                except OSError:
                    pass
        if entry.fd is not None:
            os.close(entry.fd)
            entry.fd = None

    # @beacon[
    #   id=opc@syncer.Syncer._fall_back,
    #   slice_labels=opc-claude-restart,opc-basic,
    #   kind=ast,
    #   comment=R2.8 on the loop's thread, once: a sync error or a stalled cycle makes the rest of the run inline: every barrier waiter gets OSError, synchronous=FULL and wal_autocheckpoint restored and read back, the readers' marks cleared and tail_tick restarted, one incident (its FULL commit covers every earlier commit). No session is lost; nothing was acknowledged early.,
    # ]
    def _fall_back(self, reason):
        if self.state in ('fallen_back', 'stopped'):
            return
        self.mode, self.state, self.reason = 'inline', 'fallen_back', reason
        self.cover_ok = False
        self.stopping = True
        self._kick()
        self.hold.clear()
        _active.pop(str(self.root), None)
        self.store.raw_hook = None          # sync_hook stays: it only notes that a FULL commit covered the earlier ones
        waiters, self.waiters = self.waiters, []
        for _, future, _ in waiters:
            if not future.done():
                future.set_exception(OSError('group sync fell back to inline: ' + reason))
        self._restore_pragmas()
        with self.lock:
            entries = list(self.entries.values())
        for entry in entries:
            entry.reader.mark = None        # no limit: Reader.retained syncs again
            entry.reader.wake.set()
        if self.loop is not None and self.loop.is_running() and self.host.channel_tail_task is None:
            self.host.channel_tail_task = self.loop.create_task(channels.tail_tick(self.host))
        try:
            self.host.supervisor.incident(None, 'group_sync_fell_back', 'escalate', attention=True, sid='',
                key=f'group-sync-fallback-{os.getpid()}-{int(time.time())}', detail={
                    'reason': reason, 'barrier_waiters_failed': len(waiters),
                    'effects': 'inline sync for the rest of this run: waiting inputs withheld, waiting Sends answered '
                               'an error; nothing was acknowledged before its sync'})
        except Exception as error:
            print(f'claude host group sync: fall back incident unrecorded ({type(error).__name__})', file=sys.stderr,
                  flush=True)

    def _restore_pragmas(self):
        db = self.store.db
        if db.in_transaction:
            if self.loop is not None:
                self.loop.call_soon(self._restore_pragmas)  # a pragma cannot change inside a transaction
            return
        db.execute('PRAGMA synchronous=FULL')
        db.execute(f'PRAGMA wal_autocheckpoint={int(self.autocheckpoint)}')
        self.pragmas = (db.execute('PRAGMA synchronous').fetchone()[0], db.execute('PRAGMA wal_autocheckpoint').fetchone()[0])

    # ------------------------------------------------------------------------------------- serve part, health

    async def start(self):
        if self.state != 'starting':
            return
        self.loop = asyncio.get_running_loop()
        self.state = 'running'
        self.pool = _Pool(PARALLEL)
        self.last_cycle = time.monotonic()
        self.thread = threading.Thread(target=self._run, name='claude-syncer', daemon=True)
        self.checkpointer = threading.Thread(target=self._checkpoints, name='claude-checkpoint', daemon=True)
        self.thread.start()
        self.checkpointer.start()
        self.tick_handle = self.loop.call_later(TICK_SECONDS, self._tick)

    async def stop(self):
        self.close()

    def close(self):
        """A clean stop (the end of ``Host.serve``, or ``drain_and_exit`` just before ``os._exit``, which joins no
        thread): end the cycles, one last inline sync of everything, then remove ``sync_run``. Never raises."""
        if self.state == 'stopped':
            return
        fallen = self.state == 'fallen_back'
        self.stopping = True
        self.hold.clear()
        self._kick()
        if self.tick_handle is not None:
            self.tick_handle.cancel()
        for thread in (self.thread, self.checkpointer):
            if thread is not None and thread is not threading.current_thread():
                thread.join(2)
        self.state = 'stopped'
        _active.pop(str(self.root), None)
        try:
            if not fallen:
                self._inline('clean stop')
            with self.store.batch():        # its own commit: inline (or FULL after a fall back), so durable
                self.store.db.execute('DELETE FROM meta WHERE key=?', (RUN_KEY,))
        except Exception as error:
            print(f'claude host group sync: clean stop incomplete, sync_run kept ({type(error).__name__}: {error})',
                  file=sys.stderr, flush=True)
        if self.pool is not None:
            self.pool.close()

    def health(self):
        """``health``'s ``sync`` (R2.2)."""
        with self.lock:
            watched, dirty = len(self.entries), len(self.dirty)
        frames, backfill, _ = self._shm_read()
        try:
            log_file = os.fstat(self.log_fd).st_size
        except OSError:
            log_file = None
        return {'mode': self.mode, 'next': self.next, 'state': self.state, 'reason': self.reason, 'epoch': self.epoch,
                'machine_crash_at_start': self.crashed, 'cycles': self.cycles, 'log_syncs': self.log_syncs,
                'raw_syncs': self.raw_syncs, 'host_file_syncs': self.file_syncs, 'sweeps': self.sweeps,
                'barrier_ms': self.barrier_ms.view(), 'raw_lag_ms': self.raw_lag_ms.view(),
                'raw_wait_ms': self.raw_wait_ms.view(),
                'inline_syncs': {'count': self.inline_count, 'by_site': {site: {'count': n, 'fsyncs': f}
                                 for site, (n, f) in sorted(self.inline_sites.items(), key=lambda item: -item[1][0])}},
                'checkpoints': {'count': self.checkpoints, 'frames': self.checkpoint_frames,
                                'ms': self.checkpoint_ms.view()},
                'log_bytes': {'file': log_file, 'frames': frames, 'outstanding_frames': (frames - backfill)
                              if frames is not None and backfill is not None else None,
                              'restarts': self.log_restarts},
                'watched': watched, 'dirty_files': dirty, 'waiters': len(self.waiters), 'inotify': self.inotify is not None,
                'inotify_overflows': self.overflows, 'commit_seq': self.store.commit_seq, 'durable_seq': self.durable_seq,
                'pragmas': {'synchronous': self.pragmas[0], 'wal_autocheckpoint': self.pragmas[1]},
                'thread_cpu_s': round(self.cpu, 3), 'helpers_cpu_s': round(self.pool.cpu, 3) if self.pool else 0.0,
                'thread': 'claude-syncer', 'durable': self._durable()}

    def _key(self, path):
        try:
            return str(Path(path).relative_to(self.store.root))
        except ValueError:
            return str(path)

    def _durable(self):
        with self.lock:
            return dict(self.durable_files)

    def _log_state(self):
        """The log's generation and the bytes a sync starting now makes durable: its header and every frame so far."""
        frames, _, page, _, salt = self._shm()
        return None if frames is None else (struct.unpack('=I', salt[:4])[0], 32 + frames * (page + 24))

    def _wal(self, generation, length):
        """Record the log's synced length for its generation (lock held): a newer generation replaces an older one."""
        old_generation, old_length = self.wal_durable
        if generation > old_generation or (generation == old_generation and length > old_length):
            self.wal_durable = (generation, length)
            self.durable_files[self.wal_path] = length

    # --------------------------------------------------------------------------------------- the Syncer's thread

    def _shm(self):
        """The log's frames, frames checkpointed, page size, write-transaction counter and salts, from the WAL-index
        header (``host.sqlite3-shm``, read only; SQLite's own layout, two copies compared against a torn read)."""
        for _ in range(3):
            try:
                data = os.pread(self.shm_fd, 104, 0)
            except OSError:
                break
            if len(data) >= 104 and data[:48] == data[48:96]:
                page = struct.unpack_from('=H', data, 14)[0]
                return (struct.unpack_from('=I', data, 16)[0], struct.unpack_from('=I', data, 96)[0],
                        65536 if page == 1 else page, struct.unpack_from('=I', data, 8)[0], data[32:40])
        return None, None, None, None, None

    def _shm_read(self):
        """Frames, frames checkpointed and page size alone (the checkpoint thread's, health's)."""
        return self._shm()[:3]

    def _run(self):
        """Cycles until stopped or fallen back; a failure falls back on the loop's thread."""
        try:
            while not self.stopping:
                due = self.last_sweep + (SWEEP_SECONDS if self.inotify is not None else POLL_SECONDS) - time.monotonic()
                watched = [self.kick_r] + ([self.inotify.fd] if self.inotify is not None else [])
                if due > 0:
                    select.select(watched, [], [], due)
                try:
                    os.read(self.kick_r, 4096)
                except BlockingIOError:
                    pass
                while self.hold.is_set() and not self.stopping:
                    time.sleep(.01)
                if self.stopping:
                    break
                self._cycle()
        except BaseException as error:
            if not self.stopping:
                try:
                    self.loop.call_soon_threadsafe(self._fall_back, f'Syncer cycle failed: {type(error).__name__}: {error}')
                except RuntimeError:
                    pass

    # @beacon[
    #   id=opc@syncer.Syncer._cycle,
    #   slice_labels=opc-claude-restart,opc-basic,
    #   kind=ast,
    #   comment=One group-sync cycle on the Syncer's thread: the channel files inotify (or the 50 ms sweep) found past their marks, each mark the length sampled before its sync; target = commit_seq read BEFORE the dirty host-appended set is taken; up to 16 syncs at once (the log's in the same wave only when no host file is dirty); one log sync for every commit through target and any commit made outside the funnels; then one wake of the loop.,
    # ]
    def _cycle(self):
        self.in_cycle = True
        try:
            self._round()
        finally:
            self.in_cycle = False

    def _round(self):
        started_cpu, now = time.thread_time(), time.monotonic()
        written, overflow = self.inotify.read() if self.inotify is not None else (set(), False)
        sweep = overflow or self.inotify is None or now - self.last_sweep >= SWEEP_SECONDS
        self.overflows += overflow
        with self.lock:
            fresh, self.fresh = self.fresh, []
            if sweep:
                due = [entry for entry in self.entries.values() if not entry.dead]
            else:
                due = {id(entry): entry for wd in written for entry in self.by_wd.get(wd, ()) if not entry.dead}
                due.update((id(entry), entry) for entry in fresh if not entry.dead)
                due = list(due.values())
            for entry in due:
                entry.busy = True
        if sweep:
            self.last_sweep, self.sweeps = now, self.sweeps + 1
        moved, shrunk = [], []
        try:
            grown = []
            for entry in due:
                size = os.fstat(entry.fd).st_size
                before, entry.checked = entry.checked, now
                if size > entry.mark:
                    grown.append((entry, size, before))
                elif size < entry.mark:
                    shrunk.append(entry)
            with self.raw_lock:
                target = self.store.commit_seq      # first the target, then the files dirtied for it
                with self.lock:
                    files, self.dirty = self.dirty, set()
                opened = []                         # (path, descriptor, its length before the sync)
                try:
                    for path in files:
                        try:
                            fd = os.open(path, os.O_RDONLY)
                        except FileNotFoundError:
                            continue
                        opened.append((path, fd, os.fstat(fd).st_size))
                    frames, _, page, change, salt = self._shm()
                    log = target > self.durable_seq or change is None or change != self.synced_change
                    log_length = None if frames is None else 32 + frames * (page + 24)
                    fds = [entry.fd for entry, _, _ in grown] + [fd for _, fd, _ in opened]
                    together = log and not opened          # no host file to precede it: the log joins the wave
                    errors = self.pool.run(fds + ([self.log_fd] if together else [])) if fds or together else []
                    if not errors and log and not together:
                        errors = self.pool.run([self.log_fd])
                finally:
                    for _, fd, _ in opened:
                        os.close(fd)
            if errors:
                raise errors[0]
            self.raw_syncs += len(grown)
            self.file_syncs += len(opened)
            for entry, size, before in grown:
                entry.mark = size
                moved.append((entry, size, before, now))
            with self.lock:
                self.durable_files.update((self._key(entry.reader.path), size) for entry, size, _ in grown)
                self.durable_files.update((self._key(path), size) for path, _, size in opened)
                if log:
                    self.durable_seq = max(self.durable_seq, target)
                    if log_length is not None:
                        self._wal(struct.unpack('=I', salt[:4])[0], log_length)
            if log:
                self.log_syncs += 1
                self.synced_change = change
            if salt is not None and self.salt is not None and salt != self.salt:
                self.log_restarts += 1      # the core's connection synced the log's header once, reusing it
            self.salt = salt if salt is not None else self.salt
        finally:
            with self.lock:
                for entry in due:
                    entry.busy = False
        self.cycles += 1
        self.last_cycle = time.monotonic()
        self.cpu += time.thread_time() - started_cpu
        if moved or shrunk or self.waiters:
            self.loop.call_soon_threadsafe(self._wake, moved, self.durable_seq, shrunk)

    def _checkpoints(self):
        """PASSIVE checkpoints on a connection of its own (``synchronous=FULL``): when the log holds 64 MB not yet
        checkpointed, or every 5 s while any frame is outstanding. Never RESTART or TRUNCATE (they stop the writer)."""
        db = None
        try:
            db = sqlite3.connect(self.store.root / 'host.sqlite3', timeout=0)
            db.execute('PRAGMA synchronous=FULL')
            while not self.stopping:
                time.sleep(.1)
                frames, backfill, page = self._shm_read()
                if frames is None or frames <= backfill:
                    self.last_checkpoint = time.monotonic()
                    continue
                if ((frames - backfill) * (page + 24) < CHECKPOINT_BYTES
                        and time.monotonic() - self.last_checkpoint < CHECKPOINT_SECONDS):
                    continue
                started = time.monotonic()
                generation = self._log_state()
                with self.checkpoint_lock:
                    try:
                        _, synced, done = db.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone()
                    except sqlite3.Error:
                        continue
                    if synced > 0 and generation is not None:  # it synced the log first: those frames are durable
                        with self.lock:
                            self._wal(generation[0], 32 + synced * (page + 24))
                self.last_checkpoint = time.monotonic()
                self.checkpoints += 1
                self.checkpoint_frames += max(0, done - backfill)
                self.checkpoint_ms.add((self.last_checkpoint - started) * 1000)
        except Exception as error:
            print(f'claude host group sync: checkpoints stopped ({type(error).__name__}: {error})', file=sys.stderr,
                  flush=True)
        finally:
            if db is not None:
                db.close()

