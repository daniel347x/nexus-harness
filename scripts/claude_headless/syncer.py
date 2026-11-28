"""Line R2 · group sync: the store's syncs leave the core's thread (contract [ap:GVRRGJ] rev 1; ruling [ap:IYPVIN];
revised by clarification 94 / DECISION [ap:L6JE0A]; R2.13's second slice by clarification 91 / [ap:EDEBZA]).

Two modes, chosen once per start from ``meta.sync_mode`` (absent: ``inline``):

- **inline**, today's host: SQLite syncs the log at every commit (``synchronous=FULL``), ``Store.append_bytes`` fsyncs
  each host append and ``Reader.retained`` each channel read. :func:`attach` answers None and changes nothing.
- **group**: the core's connection runs ``synchronous=NORMAL`` and ``wal_autocheckpoint=0``; its thread makes no sync
  but the small ones named below. A channel file is read only below its mark, the length already on disk: when its
  reader has read everything below the mark, that file is synced on demand by one of at most four helper threads and
  the mark moves to the length sampled before the sync (item 94(b): one sync covers what the reader finds there, as a
  read's sync does inline). The :class:`Syncer`'s thread syncs the log: after ``target = store.commit_seq`` is read,
  the host-appended files dirtied so far, then one sync of the log covering every commit through ``target`` (and any
  commit made on the connection outside the store's two funnels); at once when a barrier waits, else at least every
  25 ms while commits are pending; then one wake of the loop. Nothing is acknowledged before the sync that covers its
  commit: the converted paths commit deferred and wait at :meth:`Syncer.durable` (the barrier) before they write to a
  CLI, answer a caller or start a process: the stdout/stderr read batches, the writer, ``send``, ``Host.launch`` and
  ``collection.collect_session``. Every other commit is synced inline before its call returns (the dirty
  host-appended files, then the log): as durable as today, named by site in ``health``.
- **The log restarts** (item 94(a)): a checkpoint thread copies the log back on its own connection, PASSIVE only, a
  thousand frames at a time; once the log holds ``RESTART_FRAMES`` frames the core's thread, right after a commit,
  copies the few frames left itself (one PASSIVE checkpoint that never waits on a lock: two syncs), so its next write
  transaction restarts the log (SQLite syncs the log's header then). Each is counted by site.
- **R2.13's second slice:** ``Store.batch`` writes a session record only when it changed beyond the volatile keys
  since its last write (:class:`_Records`); a held record is written within 250 ms (at most ``FLUSH_LIMIT`` a flush
  step, clarification 104), by its next real change, or at a clean stop, and :func:`rederive` restores those keys from
  committed events after a crash or a rolled-back read.

A machine crash under group mode is known at the next start: ``meta.sync_run`` names the boot that ran group mode and
a clean stop removes it; found with another boot id, ``meta.store_epoch`` rises by one, the next event's seq jumps
1,000,000 past the newest and one incident tells Dan, before anything else attaches. A sync error, a channel sync or
a cycle stalled for 5 s with work waiting, falls back to inline for the rest of the run (R2.8).

Entry points, and nothing else is imported from this module: :func:`attach`, :func:`start_override` and
:func:`rederive`; on the :class:`Syncer` that :func:`attach` answers, :meth:`Syncer.durable` and :meth:`Syncer.health`
(``health``'s ``sync``), plus the serve-part pair ``start``/``stop`` and ``close`` (``Host.drain_and_exit``'s last
inline sync).
"""
import asyncio
from bisect import bisect_left
from collections import deque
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
SWEEP_SECONDS = .05             # every watched channel file at least this often (inotify finds growth at once)
POLL_SECONDS = .005             # with no inotify: every file this often
CYCLE_SECONDS = .001            # the Syncer thread's shortest cycle: a burst of inotify wakes is one cycle
HELPERS = 8                     # channel-file syncs at once (item 94(b); up to 16 by clarification 100: 8 chosen)
LOG_IDLE_SECONDS = .025         # commits no barrier waits for are synced at least this often
BULK_FRAMES = 1000              # the checkpoint thread's batch (SQLite's own autocheckpoint size)
RESTART_FRAMES = 4096           # a log this long is finished by the core, so that it restarts (item 94(a))
TAIL_FRAMES = 256               # ... when at most this many frames are left to copy
CHECKPOINT_SECONDS = 5.0
STALL_SECONDS = 5.0
SEQ_FLOOR_GAP = 1_000_000
TICK_SECONDS = .25              # the loop's own pass: the stall watch and retiring readers no session holds
FLUSH_SECONDS = .25             # R2.13: a held record is written at most this long after its first held change
FLUSH_STEP = .05                # the loop's flush pass
FLUSH_LIMIT = 16                # records one flush step writes (clarification 104, B6); the rest go in the next step
RECENT_EVENTS = 256             # rederive: the newest events of a generation read for last_activity_at
URGENT_FIRST = True             # helpers take first a file whose unsynced bytes hold a control request (a peek;
PEEK_BYTES = 256 * 1024         # clarification 100): read past the mark only to order the queue, never parsed or acted on
BUCKETS_MS = (.5, 1, 2, 3, 5, 7.5, 10, 15, 20, 30, 50, 100, 200, 500, 1000, 2000, 5000)
IN_MODIFY, IN_Q_OVERFLOW, IN_ONESHOT = 0x2, 0x4000, 0x80000000
# R2.13's volatile keys (clarification 91): nothing durable is decided from their stored value after a crash, and
# rederive restores them. last_subagent_cursor is volatile only between two non-null values: its one reader
# (settlement's never_tasked) decides None against not-None, so None to a cursor (or back) always writes.
VOLATILE = frozenset(('last_native_cursor', 'settled_age_seconds', 'last_activity_at'))
SUBAGENT_CURSOR = 'last_subagent_cursor'

_override = None
_active = {}                    # str(root) -> the running Syncer of a group-mode host in this process
_rederive_roots = set()         # realpath(root): this start found a group run that did not stop cleanly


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
    """Who asked for a sync on the core's thread: the first two callers outside the store and this module."""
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


def _generation(salt):
    """The log's generation: salt-1 of the WAL-index header, which SQLite stores big-endian and raises by one at every
    restart (so a newer generation compares by serial-number arithmetic, never as a plain integer)."""
    return struct.unpack('>I', salt[:4])[0]


def _newer(generation, than):
    return 0 < (generation - than) % (1 << 32) < (1 << 31)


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
#   comment=Host.__init__'s seam, first of the attaches and before reconstruction: reads this start's sync mode once (key, or a scratch host's override); in either mode a sync_run left by another boot raises store_epoch, jumps seq_floor 1M and tells Dan, and any sync_run left behind makes reconstruction re-derive the volatile record keys; inline answers None and the host is today's; group writes sync_run with an inline sync, sets synchronous=NORMAL and wal_autocheckpoint=0 on the core's connection only (read back), installs the store's sync and raw hooks, its record filter and the readers' mark gate, and registers the Syncer's serve and health parts.,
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
    root = os.path.realpath(host.root)
    _rederive_roots.discard(root)
    if text is not None:
        # The last group run did not stop cleanly: its records may trail memory by volatile keys (R2.13).
        _rederive_roots.add(root)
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


# @beacon[
#   id=opc@syncer.rederive,
#   slice_labels=opc-claude-restart,opc-basic,
#   kind=ast,
#   comment=R2.13: a record that may trail memory by volatile keys gets them back from committed events: last_native_cursor from the generation's newest native or unknown frame event, last_activity_at the larger of the stored value and the newest events' time, settled_age_seconds from the live session; only after a group run that did not stop cleanly (Host.reconstruct, records that had a live process) or a rolled-back read under group sync (restore_committed). last_subagent_cursor keeps its stored nullness, exact by its write rule.,
# ]
def rederive(host, record, session=None):
    """R2.13 (clarification 91): restore the volatile keys of ``record`` (in place) from what the store committed.

    Called by ``Host.reconstruct`` for every record (``session`` None) and by ``NativeSession.restore_committed``
    after a rolled-back read (with its session). It reads nothing unless the record may trail: at start only when the
    last group run did not stop cleanly and the record had a live process; in a run only under group sync's record
    filter. ``last_subagent_cursor`` is not touched: its None/not-None, all its one reader decides on, is written at
    once, so the stored nullness is exact (a crash comparison judges that key by its nullness)."""
    store = host.store
    if session is None:
        if (not _rederive_roots or not record.get('process_witness')
                or os.path.realpath(host.root) not in _rederive_roots):
            return False
    elif getattr(store, 'record_filter', None) is None:
        return False
    sid, generation = record.get('native_uuid'), record.get('generation')
    if not sid or generation is None:
        return False
    db, changed = store.db, False
    try:
        row = db.execute("SELECT seq FROM events WHERE sid=? AND generation=? AND kind IN ('native_frame','unknown_frame') "
                         'ORDER BY seq DESC LIMIT 1', (sid, generation)).fetchone()
        times = db.execute('SELECT MAX(time) FROM (SELECT time FROM events WHERE sid=? AND generation=? '
                           'ORDER BY seq DESC LIMIT ?)', (sid, generation, RECENT_EVENTS)).fetchone()
    except (sqlite3.Error, OSError):
        return False                        # the store cannot be read: the committed record stands
    stored = record.get('last_native_cursor')
    try:
        identity, seq = stored.rsplit(':', 1) if isinstance(stored, str) else (None, '0')
        stored_seq = int(seq) if identity == store.identity else 0
    except ValueError:
        stored_seq = 0
    if row is not None and row[0] > stored_seq:
        record['last_native_cursor'] = store.cursor(row[0])
        changed = True
    newest = times[0] if times else None
    if newest is not None and (not isinstance(record.get('last_activity_at'), (int, float))
                               or newest > record['last_activity_at']):
        record['last_activity_at'] = newest
        changed = True
    if session is not None:
        record['settled_age_seconds'] = (max(0, host.monotonic() - session.settled_since)
                                         if session.settled_since is not None else None)
        records = store.record_filter
        if isinstance(records, _Records):
            records.hold(sid, record)  # memory now differs from the table in volatile keys only: flushed in 250 ms
    if changed and isinstance(getattr(host, 'syncer', None), Syncer):
        host.syncer.rederived += 1
    return changed


def _volatile_only(record, last):
    """True when ``record`` differs from ``last`` (the record as the table holds it) in the volatile keys only."""
    matched = 0
    for key, value in record.items():
        if key in last:
            matched += 1
            if key in VOLATILE:
                continue
            stored = last[key]
            if key == SUBAGENT_CURSOR:
                if (value is None) != (stored is None):
                    return False
            elif stored != value:
                return False
        elif not (key in VOLATILE or (key == SUBAGENT_CURSOR and value is None)):
            return False
    if matched != len(last):
        return all(key in record or key in VOLATILE or (key == SUBAGENT_CURSOR and last[key] is None) for key in last)
    return True


# @beacon[
#   id=opc@syncer._Records,
#   slice_labels=opc-claude-restart,opc-basic,
#   kind=ast,
#   comment=R2.13's record filter, Store.batch's record_filter under group sync only: a session record is written only when it changed beyond the volatile keys (last_native_cursor, settled_age_seconds, last_activity_at; last_subagent_cursor between two non-null values, since its one reader, settlement's never_tasked, decides None against not-None) since the record as the table holds it (the store's record cache; none cached: written); a held record is written by its next real change, a flush at most 250 ms later (at most FLUSH_LIMIT records a flush step, oldest first: clarification 104), or at a clean stop; record_hook and the cache follow the write.,
# ]
class _Records:
    """``Store.batch``'s ``record_filter`` under group sync (R2.13, clarification 91): ``__call__(sid, record)``
    answers False to hold the write. The comparison base is the store's record cache, the record exactly as the table
    holds it (both record-write points keep it; a failure drops it, and then the record is written).

    ``last_subagent_cursor`` is held only between two non-null values. Its one reader, settlement's ``never_tasked``,
    decides only None against not-None, so a change from None to a cursor (or back) is written at once and that
    decision stays exact after any crash. If a reader of its exact value ever appears, the key leaves the list."""

    def __init__(self, store):
        self.store = store
        self.held = {}          # sid -> (monotonic first held, the record object held): in order of first hold
        self.forcing = None     # the sids a flush writes as they are
        self.written = self.skipped = self.flushed = self.flushes = self.dropped = self.errors = 0
        self.capped = 0         # flush steps that stopped at FLUSH_LIMIT with due records left for the next step
        self.due_left = False   # the last flush step left due records: the next comes at once
        self.flush_ms = _Hist()
        self.oldest_ms = 0.0    # the longest a record stayed held before its write

    def __call__(self, sid, record):
        forcing = self.forcing
        if forcing is None or sid not in forcing:
            cache = self.store.session_cache
            last = cache.get(sid) if cache is not None else None
            if last is not None and last[1] is not None and _volatile_only(record, last[0]):
                self.hold(sid, record)
                self.skipped += 1
                return False
        entry = self.held.pop(sid, None)
        if entry is not None:
            self.oldest_ms = max(self.oldest_ms, (time.monotonic() - entry[0]) * 1000)
        self.written += 1
        return True

    def hold(self, sid, record):
        entry = self.held.get(sid)
        self.held[sid] = (entry[0] if entry is not None else time.monotonic(), record)

    def flush(self, sessions, everything=False):
        """Write the records held for a flush period, oldest first and at most ``FLUSH_LIMIT`` of them, so one flush
        step stays short (clarification 104, for B6); ``due_left`` then says the next step comes at once.
        ``everything`` (a clean stop, a fall back) writes all of them. One deferred batch, on the loop's thread. A
        record whose session is gone or replaced is dropped: its own writes stand."""
        self.due_left = False
        if not self.held or self.store.depth:
            return 0
        now = time.monotonic()
        due = []
        for sid, (since, record) in list(self.held.items()):
            if not everything:
                if now - since < FLUSH_SECONDS - FLUSH_STEP:
                    continue
                if len(due) >= FLUSH_LIMIT:
                    self.due_left = True
                    self.capped += 1
                    break
            del self.held[sid]
            session = sessions.get(sid)
            if session is not None and session.record is record:
                due.append((sid, record, since))
            else:
                self.dropped += 1
        if not due:
            return 0
        started = time.monotonic()
        self.forcing = {sid for sid, _, _ in due}
        try:
            with self.store.batch(defer_sync=True):
                for sid, record, _ in due:
                    self.store.put('sessions', sid, record)
        except Exception as error:
            self.errors += 1
            for sid, record, since in due:
                self.held.setdefault(sid, (since, record))  # the session's own failure path reports the storage
            print(f'claude host group sync: record flush failed ({type(error).__name__}: {error})', file=sys.stderr,
                  flush=True)
            return 0
        finally:
            self.forcing = None
        done = time.monotonic()
        self.flushed += len(due)
        self.flushes += 1
        self.flush_ms.add((done - started) * 1000)
        self.oldest_ms = max(self.oldest_ms, max((done - since) * 1000 for _, _, since in due))
        return len(due)

    def view(self):
        return {'written': self.written, 'held_writes': self.skipped, 'held_now': len(self.held),
                'flushed': self.flushed, 'flushes': self.flushes, 'flush_limit': FLUSH_LIMIT, 'capped': self.capped,
                'dropped': self.dropped, 'errors': self.errors, 'flush_ms': self.flush_ms.view(),
                'longest_held_ms': round(self.oldest_ms, 3)}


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
    """One watched channel file: the reader the loop owns, the Syncer's own duplicate of its descriptor, and its
    on-demand sync's state (``want``: its reader waits at the mark for growth; ``queued``: a sync asked or running)."""
    __slots__ = ('reader', 'fd', 'wd', 'key', 'mark', 'base', 'asked', 'asked_size', 'born', 'busy', 'dead', 'want',
                 'queued', 'urgent', 'ticket', 'taken')

    def __init__(self, reader, fd, wd, key):
        self.reader, self.fd, self.wd, self.key = reader, fd, wd, key
        self.mark = reader.mark          # the Syncer's copy: the length known to be on disk
        self.base = self.asked = self.born = time.monotonic()
        self.asked_size = self.mark
        self.busy = self.dead = self.queued = self.urgent = False
        self.ticket = self.taken = 0     # one per request: a promoted request is taken once
        self.want = True                 # its reader starts at the committed checkpoint: whatever lies past it is due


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

    def watch(self, path, oneshot=False):
        wd = self._add(self.fd, os.fsencode(path), IN_MODIFY | (IN_ONESHOT if oneshot else 0))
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


class _Helpers:
    """At most ``HELPERS`` threads syncing channel files on demand (item 94(b)): one request per reader that has read
    everything below its mark, taken in order; each syncs one file and hands the length back to the loop."""

    def __init__(self, syncer, size):
        self.syncer = syncer
        self.cond = threading.Condition()
        self.queue, self.urgent, self.closed, self.cpu, self.running = deque(), deque(), False, 0.0, 0
        self.threads = [threading.Thread(target=self.worker, name=f'claude-sync-{n}', daemon=True) for n in range(size)]
        for thread in self.threads:
            thread.start()

    def submit(self, requests, urgent=False):
        """``requests``: (entry, ticket) pairs; urgent ones are taken first (``URGENT_FIRST``)."""
        with self.cond:
            (self.urgent if urgent else self.queue).extend(requests)
            self.cond.notify(min(len(requests), len(self.threads)))

    def worker(self):
        while True:
            with self.cond:
                while True:
                    while not self.urgent and not self.queue and not self.closed:
                        self.cond.wait()
                    if self.closed:
                        return
                    entry, ticket = (self.urgent or self.queue).popleft()
                    # A promoted request sits in both queues: only the first pop takes it, and a stale copy of an
                    # older request never runs after a newer one (tickets only grow).
                    if ticket > entry.taken:
                        entry.taken = ticket
                        break
                self.running += 1
            started = time.thread_time()
            try:
                self.syncer._raw_sync(entry)
            except BaseException as error:  # never leaves a request hanging: the loop falls back
                self.syncer._failed(f'channel sync failed: {type(error).__name__}: {error}')
            finally:
                with self.cond:
                    self.running -= 1
                    self.cpu += time.thread_time() - started

    def close(self):
        with self.cond:
            self.closed = True
            self.queue.clear()
            self.urgent.clear()
            self.cond.notify_all()


SYNCFS_ENV = 'CLAUDE_HOST_SYNC_CHANNELS'  # item 105(a)'s smoke only: 'syncfs' off the live root


class _Syncfs:
    """Item 105(a)'s smoke only (``CLAUDE_HOST_SYNC_CHANNELS=syncfs`` on a scratch host): ``_Helpers``' interface,
    one thread, and every channel-file sync queued when it starts made by ONE ``syncfs`` of the state root's
    filesystem; requests that come during it are the next call's."""

    def __init__(self, syncer):
        import ctypes
        import ctypes.util
        self.libc = ctypes.CDLL(ctypes.util.find_library('c') or None, use_errno=True)
        self.ctypes, self.syncer = ctypes, syncer
        self.cond = threading.Condition()
        self.queue, self.urgent, self.closed, self.cpu, self.running = deque(), deque(), False, 0.0, 0
        self.calls, self.files, self.ms = 0, 0, _Hist()
        self.threads = [threading.Thread(target=self.worker, name='claude-sync-0', daemon=True)]
        self.threads[0].start()

    def submit(self, requests, urgent=False):
        with self.cond:
            (self.urgent if urgent else self.queue).extend(requests)
            self.cond.notify()

    def worker(self):
        while True:
            with self.cond:
                while not self.urgent and not self.queue and not self.closed:
                    self.cond.wait()
                if self.closed:
                    return
                batch = {}
                for entry, ticket in (*self.urgent, *self.queue):
                    if ticket > entry.taken:   # a stale copy of an older request never runs after a newer one
                        entry.taken = ticket
                        batch[id(entry)] = entry
                self.urgent.clear()
                self.queue.clear()
                self.running += 1
            started = time.thread_time()
            try:
                if batch:
                    self.syncer._raw_syncfs(list(batch.values()), self)
            except BaseException as error:  # never leaves a request hanging: the loop falls back
                self.syncer._failed(f'channel syncfs failed: {type(error).__name__}: {error}')
            finally:
                with self.cond:
                    self.running -= 1
                    self.cpu += time.thread_time() - started

    def syncfs(self, fd):
        started = time.monotonic()
        if self.libc.syncfs(fd) != 0:
            error = self.ctypes.get_errno()
            raise OSError(error, os.strerror(error))
        self.ms.add((time.monotonic() - started) * 1000)

    def close(self):
        with self.cond:
            self.closed = True
            self.queue.clear()
            self.urgent.clear()
            self.cond.notify_all()


def _gate(reader):
    """``Reader.__init__``'s question: does a group-mode host watch this channel file? Then it is read only below its
    mark, which starts at the committed checkpoint. A file no host watches (the stdio probe's) keeps no limit."""
    for syncer in list(_active.values()):
        if syncer.watch(reader):
            return


class Syncer:
    """Group sync for one host: the log's thread, the channel files' helpers, the checkpoints, the barrier, the record
    filter and the fall back."""

    def __init__(self, host, stored, epoch, crashed):
        self.host, self.store = host, host.store
        self.root, self.next, self.epoch, self.crashed = Path(host.root), stored, epoch, crashed
        self.mode, self.state, self.reason = 'group', 'starting', None
        self.lock = threading.Lock()        # entries and their flags, dirty files, durable_seq, durable lengths
        self.raw_lock = threading.Lock()    # one host-appended round at a time: the Syncer's, or an inline sync
        self.entries, self.by_wd, self.fresh, self.dirty, self.done = {}, {}, [], set(), []
        # [ap:BQKQDF] 82: each synced file's length at its last completed sync (the log's: its synced frames), for
        # line F's powercut, which cuts every file back to it.
        self.durable_files = {}             # keyed by path relative to the state root, as line F's cut_back reads it
        self.wal_durable = (None, 0)        # (the log's generation, its synced length)
        self.wal_path = 'host.sqlite3-wal'
        self.durable_seq = self.store.commit_seq
        self.waiters = []                   # (seq, future, started): the loop's only
        self.loop = self.thread = self.checkpointer = self.helpers = self.tick_handle = self.flush_handle = None
        self.stopping = False
        self.hold = threading.Event()       # tests only: a held Syncer completes no cycle and no channel sync
        self.in_cycle = False               # a cycle is running on the Syncer's thread
        self.checkpoint_lock = threading.Lock()  # held across each checkpoint (a crash imitation freezes them)
        self.cover_ok = True                # after a fall back: a FULL commit has covered every earlier one
        self.cycles = self.log_syncs = self.raw_syncs = self.file_syncs = self.inline_count = 0
        self.checkpoints = self.checkpoint_frames = self.log_restarts = self.overflows = self.sweeps = 0
        self.requests_by_reader = self.requests_by_watch = self.rederived = self.promoted = 0
        self.log_frames_written = self.core_frames = 0  # the log's frames across its restarts, as the core saw them
        self.tail_checkpoints = self.tail_skipped = self.core_sync_count = 0
        self.checkpoint_ms, self.tail_ms = _Hist(), _Hist()
        self.inline_sites, self.core_sites = {}, {}
        self.barrier_ms, self.raw_lag_ms, self.raw_wait_ms = _Hist(), _Hist(), _Hist()
        self.urgent_wait_ms, self.normal_wait_ms = _Hist(), _Hist()  # a control request's file against the others
        self.cpu = 0.0
        self.last_cycle = self.last_sweep = self.last_checkpoint = self.last_log = self.cycle_started = time.monotonic()
        self.synced_change = self.salt = self.core_salt = None
        self.log_largest = 0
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
        self.records = _Records(self.store)
        if self.pragmas != (1, 0):
            self._restore_pragmas()
            self.mode, self.state, self.reason = 'inline', 'fallen_back', f'pragma readback {self.pragmas}'
            return
        self.store.sync_hook, self.store.raw_hook = self._sync_hook, self._raw_hook
        self.store.record_filter = self.records
        channels.Reader.sync_gate = _gate
        _active[str(self.root)] = self

    # ------------------------------------------------------------------------------------------ the loop's side

    def watch(self, reader):
        """The gate, on the loop's thread (or reconstruction's): watch a channel file under this host's root."""
        if self.state not in ('starting', 'running') or not reader.path.is_relative_to(self.root):
            return False
        fd = os.dup(reader.fd)
        reader.mark = reader.offset         # the committed checkpoint
        reader.at_mark = self.want
        entry = _Entry(reader, fd, None, self._key(reader.path))  # watched only while its reader waits (_arm)
        with self.lock:
            self.entries[id(reader)] = entry
            self.durable_files[entry.key] = max(self.durable_files.get(entry.key, 0), reader.offset)
            self.fresh.append(entry)        # its first check at once: bytes may already lie past the checkpoint
        self._kick()
        return True

    def _arm(self, entry):
        """A one-shot watch on a waiting reader's file: the Syncer hears of its next write, and of nothing else."""
        if self.inotify is None:
            return
        with self.lock:
            if entry.wd is not None or entry.dead:
                return
        try:
            wd = self.inotify.watch(entry.reader.path, oneshot=True)
        except OSError:
            return                          # the 50 ms sweep finds its growth
        with self.lock:
            entry.wd = wd
            self.by_wd.setdefault(wd, []).append(entry)

    def _peek(self, entry, start, end):
        """``URGENT_FIRST``: do the bytes past the mark hold a control request? Only the queue's order reads them."""
        if not URGENT_FIRST or end <= start or entry.fd is None:
            return False
        try:
            return b'control_request' in os.pread(entry.fd, min(end - start, PEEK_BYTES), start)
        except OSError:
            return False

    def _request(self, entry, size, now, urgent):
        """One sync asked of a waiting reader's file (lock held): its ticket."""
        entry.queued, entry.asked, entry.asked_size, entry.urgent = True, now, size, urgent
        entry.ticket += 1
        return entry, entry.ticket

    # @beacon[
    #   id=opc@syncer.Syncer.want,
    #   slice_labels=opc-claude-restart,opc-basic,
    #   kind=ast,
    #   comment=Item 94(b), Reader.read's word on the loop's thread: this reader has read everything below its durable mark. A file already longer gets its sync now (one of at most HELPERS helpers samples its length, fsyncs it and moves the mark there); otherwise a one-shot watch is armed and the Syncer asks for that sync as soon as the file grows. One sync covers whatever the reader finds there; nothing past a mark is parsed or acted on.,
    # ]
    def want(self, reader, size):
        entry = self.entries.get(id(reader))
        if entry is None or self.state != 'running':
            return
        now = time.monotonic()
        with self.lock:
            if entry.queued or entry.dead or reader.mark is None:
                return
            watched = size <= reader.mark
            if watched:
                entry.want, entry.base = True, now  # nothing past the mark: its growth is the watch's to find
        if watched:
            self._arm(entry)
            try:
                size = os.fstat(entry.fd).st_size  # a write before the watch was armed is found here
            except OSError:
                return
        urgent = self._peek(entry, reader.mark, size)
        with self.lock:
            if entry.queued or entry.dead or reader.mark is None or size <= reader.mark:
                return
            request = self._request(entry, size, now, urgent)
            self.requests_by_reader += 1
        self.helpers.submit((request,), urgent)

    def _raw_sync(self, entry):
        """One channel file synced on a helper's thread: its length sampled, then its fsync; held while the Syncer is."""
        sampled, fd = time.monotonic(), entry.fd
        if fd is None:
            return                          # retired while it waited: no reader is left to wake
        size = os.fstat(fd).st_size
        os.fsync(fd)
        with self.lock:
            while self.hold.is_set() and not self.stopping:  # a held Syncer completes nothing (tests, the crash freeze)
                self.lock.release()
                try:
                    time.sleep(.01)
                finally:
                    self.lock.acquire()
            if size > entry.mark:
                entry.mark = size
            self.durable_files[entry.key] = max(self.durable_files.get(entry.key, 0), size)
            self.raw_syncs += 1
            first = not self.done
            self.done.append((entry, size, sampled))
        if first and self.loop is not None:
            try:
                self.loop.call_soon_threadsafe(self._raw_done)
            except RuntimeError:
                pass                        # the loop is gone: the host is stopping

    def _raw_syncfs(self, entries, batch):
        """Item 105(a)'s smoke: the lengths of every requested channel file sampled, then ONE ``syncfs`` covering
        them all; each mark moves to its sampled length (as ``_raw_sync`` does for one file)."""
        sampled = time.monotonic()
        sizes = [(entry, os.fstat(entry.fd).st_size) for entry in entries if entry.fd is not None]
        if not sizes:
            return
        batch.syncfs(self.log_fd)
        batch.calls += 1
        batch.files += len(sizes)
        with self.lock:
            while self.hold.is_set() and not self.stopping:  # a held Syncer completes nothing (tests, the crash freeze)
                self.lock.release()
                try:
                    time.sleep(.01)
                finally:
                    self.lock.acquire()
            first = not self.done
            for entry, size in sizes:
                if size > entry.mark:
                    entry.mark = size
                self.durable_files[entry.key] = max(self.durable_files.get(entry.key, 0), size)
                self.done.append((entry, size, sampled))
            self.raw_syncs += 1
        if first and self.loop is not None:
            try:
                self.loop.call_soon_threadsafe(self._raw_done)
            except RuntimeError:
                pass                        # the loop is gone: the host is stopping

    def _raw_done(self):
        """Marks forward, on the loop's thread: each reader whose file a helper synced reads on to the new mark."""
        with self.lock:
            done, self.done = self.done, []
            urgent = [entry.urgent for entry, _, _ in done]
            for entry, _, _ in done:
                entry.queued = entry.want = entry.urgent = False
        if self.state != 'running':
            return
        now = time.monotonic()
        for (entry, size, sampled), first in zip(done, urgent):
            reader = entry.reader
            if reader.mark is not None and size > reader.mark:
                reader.mark = size
            reader.wake.set()
            wait = (now - entry.asked) * 1000  # its sync, asked to done
            self.raw_wait_ms.add(wait)
            (self.urgent_wait_ms if first else self.normal_wait_ms).add(wait)
            self.raw_lag_ms.add((now - entry.base) * 1000)    # bound: from the last moment nothing lay past the mark
            entry.base = sampled

    def _kick(self):
        if self.kick_w is None:
            return                          # stopped: its pipe is closed
        try:
            os.write(self.kick_w, b'.')
        except (BlockingIOError, OSError):
            pass

    def _raw_hook(self, path, stream):
        """``Store.append_bytes``: the file's sync is the next log round's, or the next inline sync's."""
        with self.lock:
            self.dirty.add(str(path))
        return True

    def _sync_hook(self, deferred):
        """After every commit of the two funnels: a deferred one is the next log round's; any other is synced here.
        Then the log's restart (item 94(a))."""
        if self.state == 'fallen_back':
            self.cover_ok = True            # SQLite synced this commit itself (FULL), and with it every earlier one
            return
        if not deferred or self.state != 'running':
            self._inline(_site())
        if self.state == 'running':
            self._finish_log()

    def _core_sync(self, site, count):
        self.core_sync_count += count
        self.core_sites[site] = self.core_sites.get(site, 0) + count

    # @beacon[
    #   id=opc@syncer.Syncer._finish_log,
    #   slice_labels=opc-claude-restart,opc-basic,
    #   kind=ast,
    #   comment=Item 94(a) on the core's thread right after a commit: once the log holds RESTART_FRAMES frames and the checkpoint thread has left at most TAIL_FRAMES to copy, one PASSIVE checkpoint on the core's connection copies the rest (two syncs, never waiting: a held checkpoint lock or a busy log skips it), so the next write transaction restarts the log (SQLite syncs the header then, counted by site).,
    # ]
    def _finish_log(self):
        frames, backfill, page, _, salt = self._shm()
        if salt is not None and salt != self.core_salt:
            if self.core_salt is not None:  # a commit since the last restarted the log: SQLite synced its header here
                self._core_sync('log header (restart) < ' + _site(), 1)
                self.log_frames_written += self.core_frames
            self.core_salt = salt
        self.core_frames = frames or 0
        if frames is None or frames < RESTART_FRAMES or not 0 < frames - backfill <= TAIL_FRAMES:
            return
        if not self.checkpoint_lock.acquire(blocking=False):
            self.tail_skipped += 1
            return
        try:
            started = time.monotonic()
            try:
                _, log, done = self.store.db.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone()
            except sqlite3.Error:
                self.tail_skipped += 1
                return
            if done <= backfill:
                self.tail_skipped += 1
                return
            self.tail_checkpoints += 1
            self.tail_ms.add((time.monotonic() - started) * 1000)
            self._core_sync('checkpoint tail < ' + _site(), 2)  # the log's sync, then the database's
            with self.lock:
                self._wal(_generation(salt), 32 + log * (page + 24))
        finally:
            self.checkpoint_lock.release()

    def _inline(self, site):
        """Today's durability for a commit no barrier covers: its host-appended files, then the log, on this thread."""
        try:
            with self.raw_lock:             # waits for a log round already syncing files this commit may need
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
        fsyncs = sum(size is not None for size in lengths.values()) + 1
        entry[1] += fsyncs
        self._core_sync('inline < ' + site, fsyncs)
        if self.loop is not None and self.waiters:
            self._release(self.durable_seq)

    # @beacon[
    #   id=opc@syncer.Syncer.durable,
    #   slice_labels=opc-claude-restart,opc-basic,
    #   kind=ast,
    #   comment=The barrier: returns once the log sync covering the store's commit_seq at the call (or seq) is done, never given up on a timer; kicks the log round; a fall back answers every waiter OSError (its input withheld, its Send an error) and later calls return only once a FULL commit covered the earlier ones.,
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

    def _wake(self, durable, shrunk):
        """The log round's one wake, on the loop's thread: waiters released, readers of a shrunk file woken."""
        if self.state != 'running':
            return
        for entry in shrunk:
            entry.reader.wake.set()         # its read finds a file shorter than its checkpoint and says so
        if self.waiters:
            self._release(durable)

    def _failed(self, reason):
        """From a helper's thread: fall back on the loop's."""
        if self.loop is not None and not self.stopping:
            try:
                self.loop.call_soon_threadsafe(self._fall_back, reason)
            except RuntimeError:
                pass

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
            stalled = [entry for entry in self.entries.values() if entry.queued and now - entry.asked > STALL_SECONDS]
            if stalled:
                self.tick_handle = None
            else:
                for key, entry in list(self.entries.items()):
                    if not entry.dead and (entry.reader.fd is None or key not in live) and now - entry.born > TICK_SECONDS:
                        entry.dead = True
                    if entry.dead and not entry.busy and not entry.queued:
                        self._retire(entry)
                        del self.entries[key]
        if stalled:
            return self._fall_back(f'a channel sync not done for {STALL_SECONDS:g} s')
        self.tick_handle = self.loop.call_later(TICK_SECONDS, self._tick)

    def _flush_tick(self):
        """R2.13's flush, every 50 ms on the loop's thread: records held for 200 ms are written (at most 250 ms), at
        most ``FLUSH_LIMIT`` a step (clarification 104); while due records remain, the next step comes at once."""
        if self.state != 'running':
            return
        self.records.flush(self.host.sessions)
        if self.records.due_left:
            self.flush_handle = self.loop.call_soon(self._flush_tick)  # its own step: other work runs in between
        else:
            self.flush_handle = self.loop.call_later(FLUSH_STEP, self._flush_tick)

    def _retire(self, entry):
        """Its duplicate closed and its watch removed, on the loop's thread, once nothing uses it (lock held)."""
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
    #   comment=R2.8 on the loop's thread, once: a sync error or a stall (a cycle or a channel sync) makes the rest of the run inline: every barrier waiter gets OSError, synchronous=FULL and wal_autocheckpoint restored and read back, the readers' marks cleared and tail_tick restarted, the record filter removed and its held records written, one incident (its FULL commit covers every earlier commit). No session is lost; nothing was acknowledged early.,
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
        self.store.record_filter = None
        if self.helpers is not None:
            self.helpers.close()
        for handle in (self.flush_handle,):
            if handle is not None:
                handle.cancel()
        waiters, self.waiters = self.waiters, []
        for _, future, _ in waiters:
            if not future.done():
                future.set_exception(OSError('group sync fell back to inline: ' + reason))
        self._restore_pragmas()
        with self.lock:
            entries = list(self.entries.values())
        for entry in entries:
            entry.reader.mark = None        # no limit: Reader.retained syncs again
            entry.reader.at_mark = None
            entry.reader.wake.set()
        if self.loop is not None and self.loop.is_running() and self.host.channel_tail_task is None:
            self.host.channel_tail_task = self.loop.create_task(channels.tail_tick(self.host))
        if self.loop is not None and self.loop.is_running():
            self.loop.call_soon(self.records.flush, self.host.sessions, True)  # outside any open batch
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
        from .host import STATE_ROOT
        if (os.environ.get(SYNCFS_ENV) == 'syncfs'
                and os.path.realpath(self.host.root) != os.path.realpath(STATE_ROOT)):
            self.helpers = _Syncfs(self)    # item 105(a)'s smoke, scratch hosts only
        else:
            self.helpers = _Helpers(self, HELPERS)
        self.last_cycle = time.monotonic()
        self.thread = threading.Thread(target=self._run, name='claude-syncer', daemon=True)
        self.checkpointer = threading.Thread(target=self._checkpoints, name='claude-checkpoint', daemon=True)
        self.thread.start()
        self.checkpointer.start()
        self.tick_handle = self.loop.call_later(TICK_SECONDS, self._tick)
        self.flush_handle = self.loop.call_later(FLUSH_STEP, self._flush_tick)

    async def stop(self):
        self.close()

    def close(self):
        """A clean stop (the end of ``Host.serve``, or ``drain_and_exit`` just before ``os._exit``, which joins no
        thread): every held record written, the cycles ended, one last inline sync of everything, then ``sync_run``
        removed. Never raises."""
        if self.state == 'stopped':
            return
        fallen = self.state == 'fallen_back'
        self.store.record_filter = None
        try:
            self.records.flush(self.host.sessions, everything=True)  # R2.13: the flush at exit
        except Exception:
            pass
        self.stopping = True
        self.hold.clear()
        self._kick()
        for handle in (self.tick_handle, self.flush_handle):
            if handle is not None:
                handle.cancel()
        if self.helpers is not None:
            self.helpers.close()
        for thread in (self.thread, self.checkpointer, *(self.helpers.threads if self.helpers else ())):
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
        with self.lock:                     # the duplicates, the watch and the kick pipe; the log's two stay for health
            for entry in self.entries.values():
                if entry.fd is not None and not entry.queued:
                    os.close(entry.fd)
                    entry.fd = None
            self.entries, self.by_wd = {}, {}
        kick, self.kick_r, self.kick_w = (self.kick_r, self.kick_w), None, None
        for fd in (*kick, self.inotify.fd if self.inotify is not None else None):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        self.inotify = None

    def health(self):
        """``health``'s ``sync`` (R2.2)."""
        with self.lock:
            watched, dirty = len(self.entries), len(self.dirty)
            queued = sum(entry.queued for entry in self.entries.values())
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
                **({'syncfs': {'calls': self.helpers.calls, 'files': self.helpers.files,
                               'ms': self.helpers.ms.view()}} if isinstance(self.helpers, _Syncfs) else {}),
                'raw': {'helpers': HELPERS, 'asked_by_reader': self.requests_by_reader,
                        'asked_by_watch': self.requests_by_watch, 'queued': queued, 'urgent_first': URGENT_FIRST,
                        'promoted': self.promoted, 'urgent_wait_ms': self.urgent_wait_ms.view(),
                        'normal_wait_ms': self.normal_wait_ms.view()},
                'inline_syncs': {'count': self.inline_count, 'by_site': {site: {'count': n, 'fsyncs': f}
                                 for site, (n, f) in sorted(self.inline_sites.items(), key=lambda item: -item[1][0])}},
                'core_syncs': {'count': self.core_sync_count, 'by_site': dict(sorted(
                    self.core_sites.items(), key=lambda item: -item[1]))},
                'checkpoints': {'count': self.checkpoints, 'frames': self.checkpoint_frames,
                                'ms': self.checkpoint_ms.view(),
                                'tail': {'count': self.tail_checkpoints, 'skipped': self.tail_skipped,
                                         'ms': self.tail_ms.view()}},
                'log_bytes': {'file': log_file, 'largest': max(self.log_largest, log_file or 0), 'frames': frames,
                              'frames_written': self.log_frames_written + (frames or 0),
                              'outstanding_frames': (frames - backfill)
                              if frames is not None and backfill is not None else None,
                              'restarts': self.log_restarts},
                'records': {**self.records.view(), 'rederived': self.rederived},
                'watched': watched, 'dirty_files': dirty, 'waiters': len(self.waiters), 'inotify': self.inotify is not None,
                'inotify_overflows': self.overflows, 'commit_seq': self.store.commit_seq, 'durable_seq': self.durable_seq,
                'pragmas': {'synchronous': self.pragmas[0], 'wal_autocheckpoint': self.pragmas[1]},
                'thread_cpu_s': round(self.cpu, 3), 'helpers_cpu_s': round(self.helpers.cpu, 3) if self.helpers else 0.0,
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
        return None if frames is None else (_generation(salt), 32 + frames * (page + 24))

    def _wal(self, generation, length):
        """Record the log's synced length for its generation (lock held): a newer generation replaces an older one."""
        old_generation, old_length = self.wal_durable
        if old_generation is None or _newer(generation, old_generation) or (
                generation == old_generation and length > old_length):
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
                now = time.monotonic()
                due = self.last_sweep + (SWEEP_SECONDS if self.inotify is not None else POLL_SECONDS) - now
                if not self.waiters and self.store.commit_seq > self.durable_seq:
                    due = min(due, self.last_log + LOG_IDLE_SECONDS - now)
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
                gap = self.cycle_started + CYCLE_SECONDS - time.monotonic()
                if gap > 0:
                    time.sleep(gap)         # a burst of writes is one cycle
                self.cycle_started = time.monotonic()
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
    #   comment=One cycle on the Syncer's thread: a waiting reader's file that its one-shot watch (or the 50 ms sweep) found grown goes to the helpers (item 94(b); with URGENT_FIRST a file whose unsynced bytes hold a control request goes first); then, for a barrier the last sync did not cover, or at least every 25 ms while commits are pending, the log round: target = commit_seq read BEFORE the dirty host-appended set is taken, those files synced, then one log sync for every commit through target and any commit made outside the funnels; then one wake of the loop.,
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
            fired = []
            for wd in written:              # one-shot: each watch is spent by the write it reports
                for entry in self.by_wd.pop(wd, ()):
                    entry.wd = None
                    fired.append(entry)
            if sweep:                       # every waiting reader's file; with URGENT_FIRST, a queued one's new bytes
                due = [entry for entry in self.entries.values() if not entry.dead and (
                    entry.want or (URGENT_FIRST and entry.queued and not entry.urgent))]
            else:
                due = list({id(entry): entry for entry in fired + fresh if not entry.dead}.values())
            for entry in due:
                entry.busy = True
        if sweep:
            self.last_sweep, self.sweeps = now, self.sweeps + 1
        shrunk, asked, urgent, promoted, rearm = [], [], [], [], []
        try:
            sizes = [(entry, os.fstat(entry.fd).st_size) for entry in due]
            peeks = {id(entry): self._peek(entry, entry.asked_size if entry.queued else entry.mark, size)
                     for entry, size in sizes} if URGENT_FIRST else {}
            with self.lock:
                for entry, size in sizes:
                    if size < entry.mark:
                        shrunk.append(entry)
                    elif entry.queued:      # URGENT_FIRST: a control request came while its sync waited
                        if peeks.get(id(entry)) and not entry.urgent:
                            entry.urgent = True
                            promoted.append((entry, entry.ticket))
                        entry.asked_size = max(entry.asked_size, size)
                    elif not entry.want:
                        continue
                    elif size > entry.mark:
                        request = self._request(entry, size, now, bool(peeks.get(id(entry))))
                        (urgent if entry.urgent else asked).append(request)
                    else:
                        entry.base = now    # nothing past its mark at this check
                        if entry.wd is None:
                            rearm.append(entry)
        finally:
            with self.lock:
                for entry in due:
                    entry.busy = False
        for entry in rearm:                 # a spent watch whose write added nothing past the mark: armed again
            self._arm(entry)
            try:
                size = os.fstat(entry.fd).st_size if entry.fd is not None else 0
            except OSError:
                continue
            with self.lock:
                if entry.want and not entry.queued and not entry.dead and size > entry.mark:
                    asked.append(self._request(entry, size, now, False))
        self.requests_by_watch += len(asked) + len(urgent)
        self.promoted += len(promoted)
        if urgent or promoted:
            self.helpers.submit(urgent + promoted, True)
        if asked:
            self.helpers.submit(asked)
        frames, _, page, change, salt = self._shm()
        pending = self.store.commit_seq > self.durable_seq or (change is not None and change != self.synced_change)
        # A waiter the last log sync already covered is only waiting for the loop's wake: no second sync for it.
        waiting = max((seq for seq, _, _ in list(self.waiters)), default=0) > self.durable_seq
        synced = False
        if waiting or (pending and now - self.last_log >= LOG_IDLE_SECONDS):
            self._log_round()
            synced = True
        self.cycles += 1
        self.last_cycle = time.monotonic()
        self.cpu += time.thread_time() - started_cpu
        if shrunk or (synced and self.waiters):
            self.loop.call_soon_threadsafe(self._wake, self.durable_seq, shrunk)

    def _sync_fds(self, fds):
        """Sync each descriptor in turn; answer the errors (none: all durable)."""
        errors = []
        for fd in fds:
            try:
                os.fsync(fd)
            except OSError as error:
                errors.append(error)
        return errors

    def _log_round(self):
        """Target first, then the host-appended files dirtied for it, then the log: every commit through ``target``."""
        with self.raw_lock:
            target = self.store.commit_seq
            with self.lock:
                files, self.dirty = self.dirty, set()
            opened = []                     # (path, descriptor, its length before the sync)
            try:
                for path in files:
                    try:
                        fd = os.open(path, os.O_RDONLY)
                    except FileNotFoundError:
                        continue
                    opened.append((path, fd, os.fstat(fd).st_size))
                frames, _, page, change, salt = self._shm()
                errors = self._sync_fds([fd for _, fd, _ in opened])
                if not errors:
                    errors = self._sync_fds([self.log_fd])
            finally:
                for _, fd, _ in opened:
                    os.close(fd)
        if errors:
            raise errors[0]
        self.file_syncs += len(opened)
        self.log_syncs += 1
        with self.lock:
            self.durable_files.update((self._key(path), size) for path, _, size in opened)
            self.durable_seq = max(self.durable_seq, target)
            if frames is not None:
                self._wal(_generation(salt), 32 + frames * (page + 24))
        self.synced_change = change
        self.last_log = time.monotonic()
        if salt is not None and self.salt is not None and salt != self.salt:
            self.log_restarts += 1          # the log restarted since the last log round
        self.salt = salt if salt is not None else self.salt
        try:
            self.log_largest = max(self.log_largest, os.fstat(self.log_fd).st_size)
        except OSError:
            pass

    def _checkpoints(self):
        """PASSIVE checkpoints on a connection of its own (``synchronous=FULL``): once BULK_FRAMES frames are left to
        copy, or every 5 s while any frame is. Never RESTART or TRUNCATE (they stop the writer). The core's thread
        copies the last few itself so that the log restarts (``_finish_log``)."""
        db = None
        try:
            db = sqlite3.connect(self.store.root / 'host.sqlite3', timeout=0)
            db.execute('PRAGMA synchronous=FULL')
            while not self.stopping:
                time.sleep(.05)
                frames, backfill, page = self._shm_read()
                if frames is None or frames <= backfill:
                    self.last_checkpoint = time.monotonic()
                    continue
                if (frames - backfill < BULK_FRAMES
                        and time.monotonic() - self.last_checkpoint < CHECKPOINT_SECONDS):
                    continue
                started = time.monotonic()
                generation = self._log_state()
                with self.checkpoint_lock:
                    try:
                        _, synced, done = db.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone()
                    except sqlite3.Error:
                        continue
                    if done > backfill and generation is not None:  # it synced the log first: those frames are durable
                        with self.lock:
                            self._wal(generation[0], 32 + synced * (page + 24))
                self.last_checkpoint = time.monotonic()
                self.checkpoints += 1
                self.checkpoint_frames += max(0, done - backfill)
                self.checkpoint_ms.add((self.last_checkpoint - started) * 1000)
                try:
                    self.log_largest = max(self.log_largest, os.fstat(self.log_fd).st_size)
                except OSError:
                    pass
        except Exception as error:
            print(f'claude host group sync: checkpoints stopped ({type(error).__name__}: {error})', file=sys.stderr,
                  flush=True)
        finally:
            if db is not None:
                db.close()
