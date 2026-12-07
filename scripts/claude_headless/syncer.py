"""Line R2 · group sync: the store's syncs leave the core's thread (contract [ap:GVRRGJ] rev 1; ruling [ap:IYPVIN];
revised by clarification 94 / DECISION [ap:L6JE0A]; R2.13's second slice by clarification 91 / [ap:EDEBZA]).

Two modes, chosen once per start from ``meta.sync_mode`` (absent: ``inline``):

- **inline**, today's host: SQLite syncs the log at every commit (``synchronous=FULL``), ``Store.append_bytes`` fsyncs
  each host append and ``Reader.retained`` each channel read. :func:`attach` answers None and changes nothing.
- **group**: the core's connection runs ``synchronous=NORMAL`` and ``wal_autocheckpoint=0``; its thread makes no sync
  but the small ones named below. A channel file is read as inline reads it, with no sync on the read path
  (clarification 105): the :class:`Syncer`'s thread is the tail (a one-shot watch on each reader that has caught up,
  and a 50 ms sweep; a reader whose file grew is woken when a ``COALESCE_SECONDS`` read-coalescing window ends, at
  once when the new bytes hold a control frame or a turn's result, so one read pays its fixed cost for several frames: clarification
  110(5); a control frame's wake, and its reader's task, go to the front of the loop's ready queue: clarification
  132(2)(a)) and syncs the log: after ``target = store.commit_seq`` is read, the host-appended files dirtied
  so far and the channel files a waiting barrier needs (one at a time; a scratch host's adaptive wave runs a burst's
  round of ``WAVE_FROM`` or more at once: clarification 129), then one sync of the log covering every commit through
  ``target`` (and any commit made on the connection outside the store's two funnels); at once when a barrier waits,
  else at least every 25 ms while commits are pending; then one wake of the loop. Nothing is acknowledged before the
  sync that covers it: the converted paths commit deferred and wait at :meth:`Syncer.durable` (the barrier) before
  they write to a CLI, answer a caller or start a process (the stdout/stderr read batches, the writer, ``send``,
  ``Host.launch``, ``collection.collect_session`` and the control path, clarification 134(2)(i)); ``Host.launch``'s
  pre-spawn step also makes its new directories and files with no sync on the core's thread (:meth:`Syncer.private_dir`,
  :meth:`Syncer.private_file`), and the log round syncs them before its log, as it does the host-appended files, so
  the barrier before the spawn covers them (clarification 134(2)(ii)); and a barrier that acts for a session waits too for that
  session's channel files to be synced through everything its readers have read, so whatever was decided from them is
  on disk first; a writer's barrier for an answer decided in a read waits for that read's commit and the bytes read
  then, not for later ones (clarifications 121 and 123(1)). Every other commit is synced inline before its call returns
  (the dirty host-appended files, then the log): as durable as today, named by site in ``health``.
- **The log restarts** (item 94(a)): a checkpoint thread copies the log back on its own connection, PASSIVE only, a
  thousand frames at a time; once the log holds ``RESTART_FRAMES`` frames the core's thread, right after a commit,
  copies the few frames left itself (one PASSIVE checkpoint that never waits on a lock: two syncs), so its next write
  transaction restarts the log (SQLite syncs the log's header then). Each is counted by site. So that a device stall
  never becomes a long step on the core's thread (clarification 110(3)), the core skips that tail while a log round's
  syncs are in flight on the Syncer's thread, and for ``TAIL_QUIET_SECONDS`` after a tail or a log round took over
  ``TAIL_SLOW_MS``; the log then grows until the device recovers, and past ``LOG_BOUND_FRAMES`` only a sync in flight
  holds the tail, so the log stays bounded.
- **R2.13's second slice:** ``Store.batch`` writes a session record only when it changed beyond the volatile keys
  since its last write (:class:`_Records`); a held record is written once due (held 200 ms) by its session's own next
  batch, else by a flush step (about ``FLUSH_BUDGET_MS`` of writing a step, overdue records first: clarification
  110(2); checked record by record, so a step ends at its budget: clarification 129), so within about 250 ms; also by
  its next real change, or at a clean stop. :func:`rederive` restores those
  keys from committed events after a crash or a rolled-back read. A held write never holds the card's live fields: when
  the session's settled clock or collection check moved, the Catalog's touch writes them in that step (clarification
  137(5)).

A machine crash under group mode is known at the next start: ``meta.sync_run`` names the boot that ran group mode and
a clean stop removes it; found with another boot id, ``meta.store_epoch`` rises by one, the next event's seq jumps
1,000,000 past the newest and one incident tells Dan, before anything else attaches. After such a crash an event may
name a channel byte that never reached the disk, one no acknowledgement depended on (R2.6 as amended by clarification
105); its readers answer ``short-read``. A clean stop syncs every channel file read past its durable length, so none
is left after one. A sync error, or a cycle stalled for 5 s with work waiting, falls back to inline for the rest of
the run (R2.8).

Clarifications 141 and 143, the acknowledgement fence: under group sync a committed row is not acceptance, on any
route. :func:`unsynced_acceptance` is the one rule naming the answers that report an admission (a Send's or steer's
receipt not yet written, ``session``'s ``last_receipt``, a callback's decision, a pending control); the core answers
them after :meth:`Syncer.durable`, and the Reader, another process that sees a commit before its sync, after the
boundary the Syncer publishes (``BOUNDARY`` in the state root, rewritten only after a sync completed) covers its
snapshot: :func:`reader_fence` inside the snapshot, then the Reader front's non-blocking :func:`fence_covered`
once it ended (part 1 R8: the query worker never waits on the boundary). A file of another run is never
trusted; inline there is nothing to fence.

Entry points, and nothing else is imported from this module: :func:`attach`, :func:`start_override` and
:func:`rederive`; :func:`unsynced_acceptance`, :func:`reader_fence` and :func:`fence_covered` (clarification 143,
part 1 R8); on the
:class:`Syncer` that :func:`attach` answers, :meth:`Syncer.durable` and :meth:`Syncer.health`
(``health``'s ``sync``), ``Host.launch``'s :meth:`Syncer.private_dir`, :meth:`Syncer.private_file`,
:meth:`Syncer.write_private` (the builder's writer) and :meth:`Syncer.laps` (with :data:`NO_LAPS` inline), plus the
serve-part pair ``start``/``stop`` and ``close`` (``Host.drain_and_exit``'s last
inline sync).
"""
import asyncio
from bisect import bisect_left
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import select
import sqlite3
import struct
import sys
import threading
import time

from . import channels
from .store import private_dir as store_private_dir, private_file as store_private_file
from .supervision import newest_activity  # fix θ: the journal's last_activity_at, by the live stamp's own rule

MODES = ('inline', 'group')
META_KEY = 'sync_mode'          # the next start's mode: written by sync_switch only
RUN_KEY = 'sync_run'            # {boot_id}: group mode ran on this boot and has not stopped cleanly
EPOCH_KEY = 'store_epoch'       # raised by one after a machine crash under group mode
ENV_KEY = 'CLAUDE_HOST_SYNC'    # scratch hosts built with a test launch_builder or auth_check only
SWEEP_SECONDS = .05             # every watched channel file at least this often (inotify finds growth at once)
POLL_SECONDS = .005             # with no inotify: every file this often
CYCLE_SECONDS = .001            # the Syncer thread's shortest cycle: a burst of inotify wakes is one cycle
COALESCE_SECONDS = .1           # clarification 110(5): a waiting reader's new bytes gather this long before its wake ...
CONTROL_FRAME = b'"control_'    # ... unless they hold a control frame (request, response, cancel) ...
TURN_END = b'"result"'          # ... or a turn's result (it settles the pending inputs a caller's next Send waits on)
PEEK_BYTES = 1 << 20            # the most new bytes the tail reads to look for one; more than this wakes at once
FIRST_READ_BYTES = 65536        # NativeSession.stdout's read: a control frame past it is read after its fairness yield
# While group sync runs, the interpreter's thread switch interval (0: Python's own, 5 ms by default): the Syncer's thread
# needs the interpreter lock back after every sync and at every wake. Off: at 1 ms a full W1 showed no gain over the
# default (leg 4); a scratch host's CLAUDE_HOST_SYNC_SWITCH_MS still sets it, for measuring.
SWITCH_SECONDS = 0.0
FIRST_SYNCS = 16                # owed channel files (adopted of unknown durability, retired unsynced) synced a cycle
LOG_IDLE_SECONDS = .025         # commits no barrier waits for are synced at least this often
INTENTS_KEPT = 4096             # clarification 121: decision-time needs kept for their writers' barriers (oldest dropped)
BULK_FRAMES = 1000              # the checkpoint thread's batch (SQLite's own autocheckpoint size)
RESTART_FRAMES = 4096           # a log this long is finished by the core, so that it restarts (item 94(a))
TAIL_FRAMES = 256               # ... when at most this many frames are left to copy
TAIL_SLOW_MS = 25.0             # a tail (or a log round's syncs) this slow says the device stalls (clarification 110(3)):
TAIL_QUIET_SECONDS = 2.0        # ... the core skips its tail this long after it, and while a log round syncs
LOG_BOUND_FRAMES = 262_144      # past this (about 1 GiB at 4 KiB pages) a recent slowness no longer holds the tail
CHECKPOINT_SECONDS = 5.0
STALL_SECONDS = 5.0
SEQ_FLOOR_GAP = 1_000_000
TICK_SECONDS = .25              # the loop's own pass: the stall watch and retiring readers no session holds
FLUSH_SECONDS = .25             # R2.13: a held record is written at most this long after its first held change
FLUSH_STEP = .05                # the loop's flush pass; a record held FLUSH_SECONDS - FLUSH_STEP is due
FLUSH_BUDGET_MS = 5.0           # one flush step's writing time (clarification 110(2), B6); the rest go in the next step
FLUSH_FIRST_MS = .5             # one record write's cost assumed until a flush step has measured it
BUCKETS_MS = (.5, 1, 2, 3, 5, 7.5, 10, 15, 20, 30, 50, 100, 200, 500, 1000, 2000, 5000)
CALL_BUCKETS_MS = (.01, .02, .05, .1, .2, .5, 1, 2, 3, 5, 7.5, 10, 20, 50)  # one syscall on the Syncer's thread
COUNT_BUCKETS = (0, 1, 2, 3, 5, 10, 20, 50, 100, 200, 500, 1000)  # commits made between a decision and its barrier
# Clarifications 123(1) and 129, the adaptive wave: with a width over one, a log round's file syncs run one after
# another on the Syncer's thread while the round has fewer than WAVE_FROM (two or three syncs in flight made each about
# 3.4 times slower on this device: leg 6), and as one wave of at most that width only for a burst's round (R2.4:
# several at once). Off by default (1: one after another, no pool): over W1 (leg 7, B C B C, no device stall) a wave of
# 16 at four or more shortened those rounds (4-7 files 4.2 ms a round, 8-15 files 6.1 ms, against about 1.8 ms a file
# in turn) and kept B1, but cost B2 about 20 ms at p99 in both runs (91-93 ms against 64-76), so it stays a scratch
# host's CLAUDE_HOST_SYNC_WAVE (the width) and CLAUDE_HOST_SYNC_WAVE_FROM (the threshold), for measuring.
WAVE_WIDTH = 1
WAVE_FROM = 4
RING = 1024                     # clarification 123(1): the cycles kept for the barrier split (their start and end)
SPLIT_SLOW_MS = 50.0            # ... a waiter this slow keeps its parts' sums, the slowest SLOWEST_KEPT their account
SLOWEST_KEPT = 12
SLOW_SECONDS_KEPT = 1200        # clarification 129: the seconds a slow waiter is counted by (a W1 run is 600 s)
IN_MODIFY, IN_Q_OVERFLOW, IN_ONESHOT = 0x2, 0x4000, 0x80000000
# R2.13's volatile keys (clarification 91): nothing durable is decided from their stored value after a crash, and
# rederive restores them. last_subagent_cursor is volatile only between two non-null values: its one reader
# (settlement's never_tasked) decides None against not-None, so None to a cursor (or back) always writes.
VOLATILE = frozenset(('last_native_cursor', 'last_activity_at'))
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


def _scratch_seconds(host, name, default):
    """A group-sync timing in seconds: ``default``, or for a scratch host where ``CLAUDE_HOST_SYNC`` is honoured, the
    milliseconds in ``CLAUDE_HOST_SYNC_<name>_MS`` (a smoke's choice: ``COALESCE``, the read-coalescing window of
    clarification 110(5); ``SWITCH``, the interpreter's switch interval). Never on the live root."""
    from .host import STATE_ROOT
    text = os.environ.get(f'{ENV_KEY}_{name}_MS')
    if text is None or os.path.realpath(host.root) == os.path.realpath(STATE_ROOT) or not (
            getattr(host, 'launch_builder', None) is not None or getattr(host, 'auth_check', None) is not None):
        return default
    try:
        return max(0.0, float(text) / 1000)
    except ValueError:
        return default


def _scratch_count(host, name, default):
    """A group-sync count: ``default``, or for a scratch host where ``CLAUDE_HOST_SYNC`` is honoured, the whole number
    in ``CLAUDE_HOST_SYNC_<name>`` (a measurement's choice: ``WAVE``, a log round's file syncs at once). Never on the
    live root."""
    from .host import STATE_ROOT
    text = os.environ.get(f'{ENV_KEY}_{name}')
    if text is None or os.path.realpath(host.root) == os.path.realpath(STATE_ROOT) or not (
            getattr(host, 'launch_builder', None) is not None or getattr(host, 'auth_check', None) is not None):
        return default
    try:
        return max(1, int(text))
    except ValueError:
        return default


def _boot_id():
    try:
        return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    except OSError:
        for line in Path('/proc/stat').read_text().splitlines():
            if line.startswith('btime '):
                return 'btime-' + line.split()[1]
        raise


def _site():
    """Who asked for a sync on the core's thread: the first two callers outside the store and this module (and the
    rig's store instrumentation, ``host_main.py``, which would otherwise name itself for every event's commit)."""
    frame, names = sys._getframe(2), []
    while frame is not None and len(names) < 2:
        code = frame.f_code
        name = os.path.basename(code.co_filename)
        if name not in ('store.py', 'syncer.py', 'contextlib.py', 'host_main.py'):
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


def _fsync_fd(fd):
    """One host file's sync in a log round's wave: ``(ms, None, error)``."""
    began = time.monotonic()
    try:
        os.fsync(fd)
    except OSError as error:
        return (time.monotonic() - began) * 1000, None, error
    return (time.monotonic() - began) * 1000, None, None


def _fsync_channel(path):
    """One channel file's sync by path in a log round's wave (its open and close included): ``(ms, length, error)``,
    the length None when the file is gone."""
    began = time.monotonic()
    try:
        size = _fsync_path(path)
    except OSError as error:
        return (time.monotonic() - began) * 1000, None, error
    return (time.monotonic() - began) * 1000, size, None


def _job(job):
    return job[0](job[1])


SIZE_CLASSES = ('1', '2-3', '4-7', '8-15', '16-63', '64+')


def _size_class(files):
    """Clarification 129: a log round's file syncs counted by size, so a burst's round (``WAVE_FROM`` or more) can be
    compared in turn and as a wave: one of ``SIZE_CLASSES``."""
    for top, name in zip((1, 3, 7, 15, 63), SIZE_CLASSES):
        if files <= top:
            return name
    return SIZE_CLASSES[-1]


def _front(loop):
    """Clarification 127: the ready queue of a plain CPython selector loop (a deque, with the self-pipe that wakes
    it), where a barrier's wake may be put first; None for any other loop, whose wakes go through
    ``call_soon_threadsafe`` at the back of its queue."""
    ready = getattr(loop, '_ready', None)
    if (isinstance(loop, asyncio.SelectorEventLoop) and isinstance(ready, deque)
            and callable(getattr(loop, '_write_to_self', None))):
        return ready
    return None


def _first_resume(loop):
    """Clarification 132(2)(a), probed once at start on the loop's thread: does a future's result schedule its done
    callbacks through ``call_soon`` looked up on the loop object (CPython 3.12: the C future and the Python one alike),
    so that a callback on the loop's thread can catch the task wakeup a reader's ``wake.set()`` schedules and put it at
    the front of the ready queue (:meth:`Syncer._resume_first`)? A loop that already carries its own ``call_soon``
    (an instrumented one) is left alone. The probe's one handle is dropped, never run."""
    if _front(loop) is None or 'call_soon' in vars(loop):
        return False
    future, caught = loop.create_future(), []
    future.add_done_callback(lambda _: None)

    def first(callback, *args, context=None):
        caught.append(callback)
        return asyncio.Handle(callback, args, loop, context)
    loop.call_soon = first
    try:
        future.set_result(None)
    except Exception:
        return False
    finally:
        del loop.call_soon
    return len(caught) == 1


def _generation(salt):
    """The log's generation: salt-1 of the WAL-index header, which SQLite stores big-endian and raises by one at every
    restart (so a newer generation compares by serial-number arithmetic, never as a plain integer)."""
    return struct.unpack('>I', salt[:4])[0]


def _newer(generation, than):
    return 0 < (generation - than) % (1 << 32) < (1 << 31)


def _wal_header(fd):
    """The WAL-index header (``host.sqlite3-shm``, read only; SQLite's own layout, two copies compared against a torn
    read): the log's frames, frames checkpointed, page size, write-transaction counter and salts."""
    for _ in range(3):
        try:
            data = os.pread(fd, 104, 0)
        except OSError:
            break
        if len(data) >= 104 and data[:48] == data[48:96]:
            page = struct.unpack_from('=H', data, 14)[0]
            return (struct.unpack_from('=I', data, 16)[0], struct.unpack_from('=I', data, 96)[0],
                    65536 if page == 1 else page, struct.unpack_from('=I', data, 8)[0], data[32:40])
    return None, None, None, None, None


def _position(frames, page, salt):
    """A log position as the boundary names it: (generation, bytes through its last frame); (None, None) unknown."""
    if frames is None or page is None or salt is None:
        return None, None
    return _generation(salt), 32 + frames * (page + 24)


# Clarifications 141 and 143, the acknowledgement fence: under group sync a committed row is not acceptance. The Syncer
# publishes its synced boundary for the Reader (another process, whose read-only connection sees a commit before it is
# synced): BOUNDARY in the state root, one record written twice in place (a torn read never matches its copy), rewritten
# with no sync only after a sync completed (so it never runs ahead of the disk), never moving back: the log position
# through which every commit is on disk with its host-appended files (a log round's position is sampled before it takes
# its dirty set), or ``inline`` (every visible commit synced: after a fall back's last sync, or a clean stop's), and the
# digest of this run's ``meta.sync_run``, so a file left by another run is never trusted. An inline start removes one.
BOUNDARY = 'sync-boundary'
BOUNDARY_MAGIC, BOUNDARY_VERSION, BOUNDARY_GROUP, BOUNDARY_INLINE = b'R2SB', 1, 0, 1
_BOUNDARY = struct.Struct('<4sBBxxIxxxxQ32sQ')   # magic, version, mode, generation, bytes, run digest, publications
FENCE_POLL_SECONDS = .001       # the Reader front's poll cadence while any fenced answer is held (part 1 R8)
FENCE_RUN_POLLS = 50            # ... and meta.sync_run is re-checked at most every 50 ms (zero busy timeout)
FENCE_RUN_SECONDS = FENCE_POLL_SECONDS * FENCE_RUN_POLLS
_RUN_UNKNOWN = object()
_UNSET = object()


def _run_digest(text):
    return hashlib.sha256(text.encode()).digest()


def _boundary_open(root):
    """This run's boundary file, made new (a file left by another run is overwritten); owner-only, never followed."""
    return os.open(Path(root) / BOUNDARY, os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)


def _boundary_unlink(root):
    try:
        os.unlink(Path(root) / BOUNDARY)
    except FileNotFoundError:
        pass


def _boundary_read(root):
    """The published record, ``(mode, generation, bytes, run digest, publications)``, or None (absent, torn, unknown)."""
    try:
        fd = os.open(Path(root) / BOUNDARY, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        data = os.pread(fd, 2 * _BOUNDARY.size, 0)
    except OSError:
        return None
    finally:
        os.close(fd)
    if len(data) != 2 * _BOUNDARY.size or data[:_BOUNDARY.size] != data[_BOUNDARY.size:]:
        return None
    magic, version, mode, generation, length, run, seq = _BOUNDARY.unpack(data[:_BOUNDARY.size])
    if magic != BOUNDARY_MAGIC or version != BOUNDARY_VERSION or mode not in (BOUNDARY_GROUP, BOUNDARY_INLINE):
        return None
    return mode, generation, length, run, seq


# @beacon[
#   id=opc@syncer.unsynced_acceptance,
#   slice_labels=opc-claude-restart,opc-basic,
#   kind=ast,
#   comment=Clarifications 141 and 143, the one rule of every read route (Host.dispatch and the Reader's _Reads alike): does this answer report a Send's or steer's acceptance (a receipt, a duplicate's, session's last_receipt), a callback's decision (permission_receipt) or an admitted control (control_receipt, pending) whose covering sync may not have completed? Part 1 R5's antigravity branch, by operation: a Neon receipt or a duplicate send's stored receipt not yet written; a state, card, changes, select or list answer any of whose rows carries a pending input. A receipt written to its CLI was written only after its barrier: answered at once. True only names the answer to fence; inline has nothing to fence.,
# ]
def unsynced_acceptance(method, result, operation=None):
    """Clarifications 141 and 143: True when ``result``, the answer to ``method``, reports an admission whose covering
    sync may not be complete, so the answer must wait for it: a Send's or steer's receipt not yet written to its CLI
    (``receipt``, a duplicate Send's, ``session``'s ``last_receipt``; a written one was written only after its barrier),
    a callback's stored decision (``permission_receipt``) or a control still pending (``control_receipt``).

    Part 1 R5 ([ap:NQ6Z23] §6 R5), ``method == 'antigravity'`` with its ``operation``: a ``receipt``, or a duplicate
    ``send``'s stored receipt, while ``written`` is false; ``state``, ``card``, ``changes``, ``select`` and ``list``
    while any answered row carries a pending input (the receipt that admitted it may still be in the group round)."""
    if method == 'antigravity':
        return _antigravity_acceptance(operation, result)
    if not isinstance(result, dict):
        return False
    if method == 'receipt':
        return not result.get('written')
    if method == 'session':
        receipt = result.get('last_receipt')
        return isinstance(receipt, dict) and not receipt.get('written')
    if method == 'permission_receipt':
        return True
    if method == 'control_receipt':
        return result.get('status') == 'pending'
    return False


def _agy_pending(row):
    """A Neon answer row that carries a pending input: a stored ``state`` (``pending_message_uuids``) or a card row
    (``pending_inputs``)."""
    return isinstance(row, dict) and bool(row.get('pending_message_uuids') or row.get('pending_inputs'))


def _antigravity_acceptance(operation, result):
    """:func:`unsynced_acceptance`'s ``antigravity`` branch (part 1 R5)."""
    if operation in ('receipt', 'send'):
        return isinstance(result, dict) and not result.get('written')
    if operation == 'state':
        return _agy_pending(result)
    if operation == 'card':
        return isinstance(result, dict) and _agy_pending(result.get('card'))
    if operation in ('changes', 'select', 'list'):
        rows = result.get('rows') if isinstance(result, dict) else result
        return isinstance(rows, list) and any(_agy_pending(row) for row in rows)
    return False


def _shm_position(root):
    """Read the WAL-index header once without waiting: ``(frames, page, salt)``, or None if absent/torn/unreadable."""
    try:
        fd = os.open(Path(root) / 'host.sqlite3-shm', os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        frames, _, page, _, salt = _wal_header(fd)
    finally:
        os.close(fd)
    return (frames, page, salt) if frames is not None else None


def _sync_run_nowait(db):
    """Read ``meta.sync_run`` with zero busy timeout: stored text, None when absent, or ``_RUN_UNKNOWN`` if
    busy or unreadable."""
    if db is None:
        return _RUN_UNKNOWN
    previous = None
    try:
        row = db.execute('PRAGMA busy_timeout').fetchone()
        previous = int(row[0]) if row is not None else None
        if previous != 0:
            db.execute('PRAGMA busy_timeout=0')
        found = db.execute('SELECT value FROM meta WHERE key=?', (RUN_KEY,)).fetchone()
        return None if found is None else found[0]
    except sqlite3.Error:
        return _RUN_UNKNOWN
    finally:
        if previous not in (None, 0):
            try:
                db.execute(f'PRAGMA busy_timeout={previous}')
            except sqlite3.Error:
                pass


# @beacon[
#   id=opc@syncer.reader_fence,
#   slice_labels=opc-claude-restart,opc-basic,opc-host-store,
#   kind=ast,
#   comment=Inside a read-only answer snapshot, identify acceptance that may precede group durability and capture this sync_run plus its visible WAL position. No group run or no acceptance needs no fence; returned to the Reader front, which checks fence_covered without occupying its worker (part 1 R8).,
# ]
def reader_fence(store, method, result, operation=None):
    """Clarification 143 / part 1 R8, in the Reader worker, inside the answer's read snapshot: ``None`` when the
    answer may be sent at once, else the fence ``(text, where)`` the Reader front checks with :func:`fence_covered`:
    this run's ``meta.sync_run`` and the log position read now (the snapshot's own or later: it holds its read mark,
    so the log cannot restart under it). ``operation`` is an ``antigravity`` packet's (part 1 R5)."""
    if not unsynced_acceptance(method, result, operation):
        return None
    row = store.db.execute('SELECT value FROM meta WHERE key=?', (RUN_KEY,)).fetchone()
    if row is None:
        return None             # no group run: inline, every commit synced as it was made
    where = _shm_position(store.root) or (None, None, None)
    return row[0], where


def _covered(record, text, where):
    """Does the published ``record`` of the run ``text`` cover the log position ``where``?"""
    if record is None or record[3] != _run_digest(text):
        return False            # absent, torn, or another run's: never trusted
    if record[0] == BOUNDARY_INLINE:
        return True
    frames, page, salt = where
    if frames == 0:
        return True             # the snapshot read the database alone: checkpointed pages are synced
    generation, length = _position(frames, page, salt)
    return generation is not None and (_newer(record[1], generation) or (
        record[1] == generation and record[2] >= length))


# @beacon[
#   id=opc@syncer.fence_covered,
#   slice_labels=opc-claude-restart,opc-basic,opc-host-store,
#   kind=ast,
#   comment=Non-blocking durability-fence check called by the Reader front (part 1 R8): tests whether this run's published boundary covers the fence's WAL position (re-reading host.sqlite3-shm when unknown) or whether meta.sync_run ceased to name this run with zero busy timeout. Unreadable/torn boundary, unreadable header or busy DB count as not covered; never waits.,
# ]
def fence_covered(root, fence, *, db=None, boundary=_UNSET, shm=_UNSET, check_run=True, run=_UNSET):
    """Part 1 R8 ([ap:NQ6Z23] §6 R8): non-blocking check whether ``fence`` (``(text, where)`` from
    :func:`reader_fence`) is covered, holding no read transaction and never waiting.

    Covered when this run's published boundary covers ``where`` (or is inline; an unknown ``where`` re-reads
    ``host.sqlite3-shm`` once), or when ``check_run`` is true and ``meta.sync_run`` read with zero busy timeout
    no longer names this run. Unreadable/torn boundary, unreadable header or busy DB count as not covered.
    The Reader front passes one shared ``boundary``, optional ``shm`` and periodic ``run`` across all held fences."""
    text, where = fence
    record = _boundary_read(root) if boundary is _UNSET else boundary
    if _covered(record, text, where):
        return True
    if where[0] is None:
        resolved = _shm_position(root) if shm is _UNSET else shm
        if resolved is not None and _covered(record, text, resolved):
            return True
    if check_run:
        current = _sync_run_nowait(db) if run is _UNSET else run
        if current is not _RUN_UNKNOWN and current != text:
            return True
    return False


def _machine_crash(host, run, epoch):
    """A boot other than the one that ran group mode: commits after its last completed cycle may be gone. Before
    anything else: the epoch rises, no cursor handed out for a lost commit can name another event, one incident."""
    store = host.store
    newest = store.event_head()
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
#   slice_labels=opc-claude-restart,opc-basic,opc-host-store,
#   kind=ast,
#   comment=Attach before reconstruction: read this start's sync mode, reconcile an unclean prior run and machine-crash epoch, and remove stale boundaries inline. Group mode creates its boundary, journals sync_run durably, installs NORMAL WAL hooks and the record filter, and registers Syncer lifecycle and health; boundary creation failure leaves this start inline.,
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
    if mode == 'group':
        run = json.dumps({'boot_id': _boot_id(), 'pid': os.getpid(), 'at': time.time()})
        try:
            boundary = _boundary_open(store.root)  # clarification 143: before sync_run names this run
        except OSError as error:
            # Without its boundary a Reader could not tell what is synced: this start runs inline instead.
            print(f'claude host group sync: no sync boundary file ({type(error).__name__}: {error}); this start is '
                  'inline', file=sys.stderr, flush=True)
            mode = 'inline'
    if mode != 'group':
        if text is not None:
            with store.batch():
                store.db.execute('DELETE FROM meta WHERE key=?', (RUN_KEY,))
        _boundary_unlink(store.root)  # clarification 143: no group run, no boundary (none is trusted without one)
        return None
    with store.batch():
        store.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (RUN_KEY, run))
    syncer = Syncer(host, stored, epoch, crashed, trusted=text is None, boundary=(boundary, run))
    host.serve_parts.append(syncer)
    host.health_parts.append(lambda: {'sync': syncer.health()})
    return syncer


# @beacon[
#   id=opc@syncer.rederive,
#   slice_labels=opc-claude-restart,opc-basic,
#   kind=ast,
#   comment=R2.13 and fix θ: a record's volatile keys from what the store committed. last_activity_at is the journal's answer, the session's newest activity-kind event (supervision.newest_activity: its launch, an input, a frame of its own; never host traffic). At every start, either sync mode, every record the start walks (Host.reconstruct: adopted or not) has a stamp later than it lowered to it (an older host's restart, readback, collection or control stamp). A record that may trail (after a group run that did not stop cleanly, records that had a live process; a rolled-back read under group sync, restore_committed) has one before it raised to it, last_native_cursor from the generation's newest native or unknown frame event. last_subagent_cursor keeps its stored nullness, exact by its write rule.,
# ]
def rederive(host, record, session=None):
    """R2.13 (clarification 91) and fix θ (DECISION [ap:NAH43J]): restore the volatile keys of ``record`` (in place)
    from what the store committed.

    Called by ``Host.reconstruct`` for every record a start walks (``session`` None, either sync mode) and by
    ``NativeSession.restore_committed`` after a rolled-back read (with its session). ``last_activity_at`` is the
    journal's answer, the time of the session's newest activity-kind event (``supervision.newest_activity``, by the
    rule ``NativeSession.frame``'s live stamp follows: a frame dates the record by its own event's time, so in steady
    state the two agree). At start a stamp later than it is lowered to it: an older host wrote it for its own traffic
    (a restart's readback, a collection, a control). A journal with no activity event leaves the stamp alone. A
    record that may trail (at start only when the last group run did not stop cleanly and the record had a live
    process; in a run only under group sync's record filter) also has a stamp before it raised to it, and its
    ``last_native_cursor`` restored from the generation's newest native or unknown frame event.
    ``last_subagent_cursor`` is not touched: its None/not-None, all its one reader decides on, is written at once, so
    the stored nullness is exact (a crash comparison judges that key by its nullness)."""
    store = host.store
    if session is None:
        trailing = bool(_rederive_roots and record.get('process_witness')
                        and os.path.realpath(host.root) in _rederive_roots)
    elif getattr(store, 'record_filter', None) is None:
        return False
    else:
        trailing = True
    sid, generation = record.get('native_uuid'), record.get('generation')
    if not sid:
        return False
    trailing = trailing and generation is not None
    db, changed = store.db, False
    try:
        newest = newest_activity(db, sid)
        row = db.execute("SELECT seq FROM events WHERE sid=? AND generation=? AND kind IN ('native_frame','unknown_frame') "
                         'ORDER BY seq DESC LIMIT 1', (sid, generation)).fetchone() if trailing else None
    except (sqlite3.Error, OSError):
        return False                        # the store cannot be read: the committed record stands
    if trailing:
        stored = record.get('last_native_cursor')
        try:
            identity, seq = stored.rsplit(':', 1) if isinstance(stored, str) else (None, '0')
            stored_seq = int(seq) if identity == store.identity else 0
        except ValueError:
            stored_seq = 0
        if row is not None and row[0] > stored_seq:
            record['last_native_cursor'] = store.cursor(row[0])
            changed = True
    stamp = record.get('last_activity_at')
    dated = type(stamp) in (int, float) and math.isfinite(stamp)
    if newest is not None and (not dated or stamp > newest or (trailing and stamp < newest)):
        record['last_activity_at'] = newest  # fix θ: lowered at every start, raised only where the record may trail
        changed = True
    if session is not None:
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
#   slice_labels=opc-claude-restart,opc-basic,opc-host-store,
#   kind=ast,
#   comment=Coalesce Claude session-record changes only in volatile cursor and activity fields against their last committed write. Real changes write immediately; held records become due after 200 ms and flush in budgeted steps around 250 ms or at clean stop. Catalog live fields still commit with each deciding step; Neon records do not use this filter.,
# ]
class _Records:
    """``Store.batch``'s ``record_filter`` under group sync (R2.13, clarification 91): ``__call__(sid, record)``
    answers False to hold the write. The comparison base is the store's record cache, the record exactly as the table
    holds it (both record-write points keep it; a failure drops it, and then the record is written).

    A held record is due once held ``FLUSH_SECONDS - FLUSH_STEP`` (200 ms). Its session's own next batch then writes
    it (clarification 110(2): a streaming session's record never waits for a flush step, which a saturated loop runs
    about once a turn); a session that stopped reading has it written by :meth:`flush`. Inside a flush step's batch
    this filter is its time check too (clarification 129): it answers False for a due record once the step's writes
    and its commit have reached ``FLUSH_BUDGET_MS``, and holds it again as it was, for the next step.

    ``last_subagent_cursor`` is held only between two non-null values. Its one reader, settlement's ``never_tasked``,
    decides only None against not-None, so a change from None to a cursor (or back) is written at once and that
    decision stays exact after any crash. If a reader of its exact value ever appears, the key leaves the list.

    Clarification 137(5): the card's live fields ``settled_at`` and ``collecting`` come from the session's memory
    (``settled_since``, ``collection_in_progress``) and reach the card with a record write, so a held write must not
    hold them. Every answer notes those two as they are then; an answer of False (a hold) that finds them moved since
    this filter's last answer for the session has the Catalog's ``touch`` write the card's live fields into the batch's
    own transaction (``Cards.touch`` inside a batch), committed in that same step; the held write's other bytes still
    wait, and the card's other columns stay those of the committed record. A write that goes through carries them
    itself (``record_hook`` derives the card with them)."""

    def __init__(self, store, host=None):
        self.store = store
        self.host = host        # clarification 137(5): its sessions' live inputs and its Catalog (None: no live carry)
        self.live = {}          # sid -> (settled_since, collection_in_progress) at this filter's last answer for it
        self.live_touched = 0   # held writes whose live fields the Catalog's touch carried to the card
        self.held = {}          # sid -> (monotonic first held, the record object held): in order of first hold
        self.forcing = None     # the sids a flush writes as they are
        self.written = self.skipped = self.flushed = self.flushes = self.dropped = self.errors = 0
        self.carried = 0        # due records written by their own session's next batch
        self.capped = 0         # flush steps that stopped at their time budget with due records left for the next
        self.due_left = False   # the last flush step left due records: the next comes at once
        self.flush_ms = _Hist()
        self.record_ms = FLUSH_FIRST_MS  # one record write's cost in a flush step, a moving average
        self.oldest_ms = 0.0    # the longest a record stayed held before its write
        # Clarification 129, the flush step's time check, record by record as Store.batch writes them (this filter is
        # asked before each write): the step's start, the records it wrote, when its last write began, when its commit
        # ended (_sync_hook notes it), and the commit's cost, a moving average kept for it; the due records the check
        # left for the next step; the slowest step, by part.
        self.flush_began = None
        self.budgeted = False
        self.flush_written = 0
        self.last_write_at = self.committed_at = None
        self.commit_ms = 0.0
        self.over_budget = 0
        self.slowest = None

    def __call__(self, sid, record):
        forcing = self.forcing
        if forcing is None or sid not in forcing:
            cache = self.store.session_cache
            last = cache.get(sid) if cache is not None else None
            if last is not None and last[1] is not None and _volatile_only(record, last[0]):
                entry = self.held.get(sid)
                if entry is None or time.monotonic() - entry[0] < FLUSH_SECONDS - FLUSH_STEP:
                    self.hold(sid, record)
                    self.skipped += 1
                    self._live(sid, held=True)
                    return False
                self.carried += 1           # due: this batch writes it (clarification 110(2))
        else:
            # Clarification 129: a flush step ends at its budget. Once its writes so far and the commit after them
            # (at most half the budget is set aside for it) reach FLUSH_BUDGET_MS, this due record and the rest stay
            # held as they were, for the next step, which comes at once; the step's first record is always written.
            now = time.monotonic()
            if (self.budgeted and self.flush_written
                    and (now - self.flush_began) * 1000 + min(self.commit_ms, FLUSH_BUDGET_MS / 2) >= FLUSH_BUDGET_MS):
                self.held[sid] = (forcing[sid], record)
                self.over_budget += 1
                self.due_left = True
                self._live(sid, held=True)
                return False
            self.flush_written += 1
            self.last_write_at = now
        entry = self.held.pop(sid, None)
        if entry is not None:
            self.oldest_ms = max(self.oldest_ms, (time.monotonic() - entry[0]) * 1000)
        self.written += 1
        self._live(sid, held=False)
        return True

    def _live(self, sid, held):
        """Clarification 137(5), at each answer: note the session's two live inputs (its ``settled_since``, the card's
        ``settled_at``; its ``collection_in_progress``, its ``collecting``). A write that goes through carries them to
        the card itself (``record_hook`` derives the card with them). A held one whose inputs moved since this filter's
        last answer for the session has the Catalog's ``touch`` write the card's live fields now, into this batch's
        transaction (``Cards.touch`` inside an open batch: no commit of its own; it writes nothing when the card
        already shows them), so they reach the card by the end of this step while the record still waits."""
        host = self.host
        session = host.sessions.get(sid) if host is not None else None
        if session is None:
            return
        live = (session.settled_since, session.collection_in_progress)
        if held and self.live.get(sid) != live:
            catalog = getattr(host, 'catalog', None)
            if catalog is not None:
                catalog.touch(sid)
                self.live_touched += 1
        self.live[sid] = live

    def hold(self, sid, record):
        entry = self.held.get(sid)
        self.held[sid] = (entry[0] if entry is not None else time.monotonic(), record)

    def flush(self, sessions, everything=False):
        """Write the due records (held 200 ms), overdue ones first (oldest first), as many as about
        ``FLUSH_BUDGET_MS`` of writing allows (clarification 110(2), for B6): at most the budget over the measured
        cost of one record write, and (clarification 129) only while the step's own writes so far and its commit stay
        within the budget, checked record by record as the batch writes them (:meth:`__call__`), so a step that runs
        slower than its estimate still ends at its budget; at least one record. ``due_left`` then says the next step
        comes at once. ``everything`` (a clean stop, a fall back) writes all of them. One deferred batch, on the
        loop's thread. A record whose session is gone or replaced is dropped: its own writes stand."""
        self.due_left = False
        if not self.held or self.store.depth:
            return 0
        now, count_capped = time.monotonic(), False
        if everything:
            chosen = list(self.held.items())
        else:
            chosen = sorted(((sid, entry) for sid, entry in self.held.items()
                             if now - entry[0] >= FLUSH_SECONDS - FLUSH_STEP), key=lambda item: item[1][0])
            limit = max(1, int(FLUSH_BUDGET_MS / max(self.record_ms, .001)))
            if len(chosen) > limit:
                chosen = chosen[:limit]
                self.due_left = count_capped = True
                self.capped += 1
        due = []
        for sid, (since, record) in chosen:
            del self.held[sid]
            session = sessions.get(sid)
            if session is not None and session.record is record:
                due.append((sid, record, since))
            else:
                self.dropped += 1
        if not due:
            return 0
        started = time.monotonic()
        self.forcing = {sid: since for sid, _, since in due}
        self.flush_began, self.budgeted, self.flush_written = started, not everything, 0
        self.last_write_at = self.committed_at = None
        left_before = self.over_budget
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
            self.forcing, self.flush_began, self.budgeted = None, None, False
        done = time.monotonic()
        ms = (done - started) * 1000
        left = self.over_budget - left_before     # clarification 129: left by the time check for the next step
        if left:
            self.due_left = True
            if not count_capped:
                self.capped += 1                  # a step that stopped with due records left, counted once
        written = [(sid, since) for sid, _, since in due if sid not in self.held]  # the re-held ones are back
        count = len(written)
        self.flushed += count
        self.flushes += 1
        self.flush_ms.add(ms)
        self.record_ms = .7 * self.record_ms + .3 * ms / max(1, count)  # the next step's count follows the device
        if self.last_write_at is not None and self.committed_at is not None:
            commit_ms = (self.committed_at - self.last_write_at) * 1000
            self.commit_ms = .7 * self.commit_ms + .3 * commit_ms
        if written:
            self.oldest_ms = max(self.oldest_ms, max((done - since) * 1000 for _, since in written))
        if self.slowest is None or ms > self.slowest['ms']:
            writing = (self.last_write_at - started) * 1000 if self.last_write_at is not None else None
            committed = (self.committed_at - started) * 1000 if self.committed_at is not None else None
            self.slowest = {'ms': round(ms, 3), 'written': count, 'left': left,
                            'to_last_write_ms': round(writing, 3) if writing is not None else None,
                            'to_commit_end_ms': round(committed, 3) if committed is not None else None}
        return count

    def view(self):
        return {'written': self.written, 'held_writes': self.skipped, 'held_now': len(self.held),
                'carried': self.carried, 'flushed': self.flushed, 'flushes': self.flushes,
                'flush_budget_ms': FLUSH_BUDGET_MS, 'record_ms': round(self.record_ms, 4), 'capped': self.capped,
                'over_budget': self.over_budget, 'commit_ms': round(self.commit_ms, 4),
                'dropped': self.dropped, 'errors': self.errors, 'flush_ms': self.flush_ms.view(),
                'slowest_flush': self.slowest, 'longest_held_ms': round(self.oldest_ms, 3),
                'live_touched': self.live_touched}


class _Hist:
    """A fixed-bucket histogram of milliseconds: count, mean, p50/p99 (bucket bounds), max and the total."""
    __slots__ = ('bounds', 'buckets', 'count', 'total', 'longest')

    def __init__(self, bounds=BUCKETS_MS):
        self.bounds = bounds
        self.buckets = [0] * (len(bounds) + 1)
        self.count, self.total, self.longest = 0, 0.0, 0.0

    def add(self, ms):
        self.buckets[bisect_left(self.bounds, ms)] += 1
        self.count += 1
        self.total += ms
        if ms > self.longest:
            self.longest = ms

    def point(self, fraction):
        need, seen = fraction * self.count, 0
        for index, count in enumerate(self.buckets):
            seen += count
            if count and seen >= need:
                return self.bounds[index] if index < len(self.bounds) else f'>{self.bounds[-1]}'
        return None

    def view(self):
        return {'count': self.count, 'mean': round(self.total / self.count, 3) if self.count else None,
                'p50': self.point(.5), 'p99': self.point(.99), 'max': round(self.longest, 3),
                'total_ms': round(self.total, 1), 'buckets_ms': list(self.bounds), 'buckets': list(self.buckets)}


class _Split:
    """Clarification 123(1): where each barrier waiter's time went, from its registration on the loop's thread to the
    release that let it go, against the cycle whose wake released it. ``missed``: in cycles that began before it was
    covered and did not cover it (the rest of one running at its registration, and any after); ``restart``: from
    then (or the registration) to the covering cycle's start, the kick's wake and the interpreter lock (``idle_wake``:
    a waiter that found the Syncer idle, until its select returned); ``tail_work``: that cycle's tail work until its
    log round read its target; ``syncs``: the log round's host files, channel files and log; ``after``: the
    Syncer's bookkeeping until it scheduled the wake; ``crossing``: from that to the release running on the loop's
    thread. A waiter over ``SPLIT_SLOW_MS`` adds to the slow sums, and the slowest ``SLOWEST_KEPT`` keep their whole
    account (with the covering cycle's syscall waits); clarification 129: it is counted too by the wall-clock second
    of its registration (at most ``SLOW_SECONDS_KEPT`` seconds), so a window's tail shows whether it is one burst
    (the rig's 150 Sends at once) or spread over the run. Released by an inline sync: counted apart."""
    PARTS = ('missed', 'restart', 'tail_work', 'syncs', 'after', 'crossing')

    def __init__(self):
        self.parts = {name: _Hist() for name in self.PARTS}
        self.idle_wake = _Hist()
        self.ready = _Hist(COUNT_BUCKETS)   # callbacks queued on the loop when the release ran (its crossing's cause)
        self.rounds_missed = [0, 0, 0, 0]   # 0, 1, 2, 3 or more cycles began before the covering one
        self.released = self.inline = 0
        self.slow, self.slow_sums, self.slowest = 0, dict.fromkeys(self.PARTS, 0.0), []
        self.slow_seconds = {}              # the wall-clock second of a slow waiter's registration -> how many

    def add(self, registered, context, info, released, ring, queued=None):
        self.released += 1
        if info is None or context is None:
            self.inline += 1
            return
        if queued is not None:
            self.ready.add(queued)
        cycle, woke, start, log_start, log_end, sched, calls = info
        missed = cycle - context[0]
        self.rounds_missed[min(missed, 3)] += 1
        previous = ring[(cycle - 1) % RING] if missed > 0 else None
        before = previous[2] if previous is not None and previous[0] == cycle - 1 else registered
        parts = (max(0.0, before - registered), max(0.0, start - max(registered, before)),
                 max(0.0, log_start - max(registered, start)), max(0.0, log_end - max(registered, log_start)),
                 max(0.0, sched - max(registered, log_end)), max(0.0, released - max(registered, sched)))
        for name, seconds in zip(self.PARTS, parts):
            self.parts[name].add(seconds * 1000)
        if missed == 0 and not context[1] and woke is not None and woke > registered:
            self.idle_wake.add((woke - registered) * 1000)
        total = (released - registered) * 1000
        if total > SPLIT_SLOW_MS:
            self.slow += 1
            for name, seconds in zip(self.PARTS, parts):
                self.slow_sums[name] += seconds * 1000
            at = time.time() - (time.monotonic() - registered)
            second = int(at)
            if second in self.slow_seconds or len(self.slow_seconds) < SLOW_SECONDS_KEPT:
                self.slow_seconds[second] = self.slow_seconds.get(second, 0) + 1
            if len(self.slowest) < SLOWEST_KEPT or total > self.slowest[-1][0]:
                record = {'at': round(at, 3), 'ms': round(total, 3),
                          'missed_cycles': missed, 'in_cycle_at_registration': context[1],
                          **{name: round(seconds * 1000, 3) for name, seconds in zip(self.PARTS, parts)},
                          'covering_cycle_calls': {'cheap': calls[0], 'cheap_ms': round(calls[1], 3),
                                                   'cheap_longest_ms': round(calls[2], 3), 'fsyncs': calls[3],
                                                   'fsync_ms': round(calls[4], 3)}}
                self.slowest = sorted([*self.slowest, (total, record)], key=lambda item: -item[0])[:SLOWEST_KEPT]

    def view(self):
        return {'released': self.released, 'released_inline': self.inline,
                'rounds_missed': dict(zip(('0', '1', '2', '3+'), self.rounds_missed)),
                'parts_ms': {name: hist.view() for name, hist in self.parts.items()},
                'idle_wake_ms': self.idle_wake.view(), 'ready_at_release': self.ready.view(),
                'slow': {'over_ms': SPLIT_SLOW_MS, 'count': self.slow,
                         'sums_ms': {name: round(value, 1) for name, value in self.slow_sums.items()},
                         'by_second': {str(second): count for second, count in sorted(self.slow_seconds.items())},
                         'slowest': [record for _, record in self.slowest]}}


class _Laps:
    """Clarification 134(2)(iii): one launch's parts by wall time, on the loop's thread. ``lap(part)`` ends the part
    begun at the last lap (or at ``begin``); ``parts`` is also ``channels.spawn``'s ``timing``, which adds the spawn's
    own parts; ``done()`` hands them to the Syncer (``health``'s ``launch``). :data:`NO_LAPS` (no Syncer: inline) does
    nothing and passes no ``timing``."""
    __slots__ = ('syncer', 'mark', 'parts')

    def __init__(self, syncer):
        self.syncer, self.mark, self.parts = syncer, time.monotonic(), ({} if syncer is not None else None)

    def begin(self):
        if self.parts is not None:
            self.mark = time.monotonic()

    def lap(self, part):
        if self.parts is not None:
            now = time.monotonic()
            self.parts[part] = (now - self.mark) * 1000
            self.mark = now

    def spawn(self):
        """``channels.spawn``'s keyword arguments: its ``timing`` under group sync, none inline."""
        return {'timing': self.parts} if self.parts is not None else {}

    def done(self):
        if self.parts is not None:
            self.syncer.launch_timed(self.parts)


NO_LAPS = _Laps(None)


class _Entry:
    """One watched channel file for the tail: the reader the loop owns, the Syncer's own duplicate of its descriptor
    and its one-shot watch. ``want``: the reader has caught up and waits for the file to change from ``seen``. What is
    known durable is the Syncer's ``durable_files[key]``; the reader reads past it. ``due``: the file grew with no
    control frame in it, and the reader is woken then (clarification 110(5)); ``peeked``: how far its new bytes were
    looked at for one. ``woke_at``/``woke_path``: when the cycle that woke it found the growth, and which way the wake
    went (``'first'`` or ``'back'``), for the crossing split its next catch-up measures (clarification 132(2)(a))."""
    __slots__ = ('reader', 'fd', 'wd', 'key', 'path', 'seen', 'base', 'born', 'busy', 'dead', 'want', 'due', 'peeked',
                 'woke_at', 'woke_path')

    def __init__(self, reader, fd, key):
        self.reader, self.fd, self.wd, self.key, self.path = reader, fd, None, key, reader.path
        self.seen = self.peeked = reader.offset
        self.base = self.born = time.monotonic()
        self.busy = self.dead = self.want = False
        self.due = self.woke_at = self.woke_path = None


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


def _gate(reader):
    """``Reader.__init__``'s question: does a group-mode host watch this channel file? Then it is read only below its
    mark, which starts at the committed checkpoint. A file no host watches (the stdio probe's) keeps no limit."""
    for syncer in list(_active.values()):
        if syncer.watch(reader):
            return


class _Taken:
    """R2 leg 13 (WorkOrder [ap:NXP6NK] §1): the raw obligations one covering sync took (:meth:`Syncer._owned`): the
    host-appended files and a launch's new files and directories, and whether their syncs completed."""
    __slots__ = ('files', 'created', 'synced')

    def __init__(self, files, created):
        self.files, self.created, self.synced = files, created, False


# @beacon[
#   id=opc@Syncer,
#   slice_labels=opc-host-store,
#   kind=ast,
#   comment=Own group durability for one host: channel-tail wakeups and raw obligations, WAL sync rounds, acknowledgement barriers, Reader boundaries, checkpoints and fallback to inline. SQLite commit visibility alone is not proof that an external effect may be acknowledged.,
# ]
class Syncer:
    """Group sync for one host: the log's thread (also the channel files' tail), the checkpoints, the barrier, the
    record filter and the fall back."""

    def __init__(self, host, stored, epoch, crashed, trusted=True, boundary=None):
        self.host, self.store = host, host.store
        # Clarification 143: this run's boundary file (attach made it) and its sync_run digest; what was last published,
        # once inline always inline, and how many publications and write errors (health's boundary).
        self.boundary_fd, run = boundary if boundary is not None else (None, None)
        self.boundary_run = _run_digest(run) if run is not None else bytes(32)
        self.boundary, self.boundary_inline = (None, 0), False
        self.boundary_seq = self.boundary_errors = 0
        self.settled = None     # R2 leg 11: a fall back's settle, a future on the loop the barriers after it await
        # R2 leg 13 (WorkOrder [ap:NXP6NK] §2): every raw obligation the fall back left is synced, then the log (by the
        # settle, or after a failed one by a barrier's own inline sync); until then each barrier after it covers them.
        self.settle_complete = False
        self.trusted = trusted              # the committed checkpoints are on disk (the last run inline or clean)
        self.root, self.next, self.epoch, self.crashed = Path(host.root), stored, epoch, crashed
        self.mode, self.state, self.reason = 'group', 'starting', None
        self.lock = threading.Lock()        # entries and their flags, dirty files, durable_seq, durable lengths
        self.raw_lock = threading.Lock()    # one host-appended round at a time: the Syncer's, or an inline sync
        self.entries, self.by_wd, self.owed, self.dirty, self.gone = {}, {}, [], set(), set()
        # [ap:BQKQDF] 82: each synced file's length at its last completed sync (the log's: its synced frames), for
        # line F's powercut, which cuts every file back to it.
        self.durable_files = {}             # keyed by path relative to the state root, as line F's cut_back reads it
        self.wal_durable = (None, 0)        # (the log's generation, its synced length)
        self.wal_path = 'host.sqlite3-wal'
        self.durable_seq = self.store.commit_seq
        self.waiters = []                   # (seq, future, started, needs, write): the loop's; needs: (key, path, offset)
        # Clarification 121: the channel needs each input was decided from, by its stdin_intent cursor (prepare, inside
        # the read's batch; its writer's barrier pops them); the needs and the commit the next round syncs with no
        # waiter yet, so the sync runs while the writer is on its way; and how the writers' barriers ended.
        self.intents, self.prepared, self.wanted, self.kick_after = {}, [], 0, False
        self.met_at_call = self.written_in_release = self.prepares = 0
        self.withheld_in_release = 0        # Audit 3 F3: writes the writer's storage guard held back at the release
        self.replied_in_release = 0         # clarification 125(b): Send and steer replies written by the release
        # Clarification 123(1): an input decided inside a read's batch has that batch's commit as its writer's log
        # target (sealing: its intents, until the commit names its seq); how many barriers took it, and how many
        # commits later the call-time target would have been.
        self.sealing, self.decided_targets, self.target_gap = [], 0, _Hist(COUNT_BUCKETS)
        self.kick_soon = False              # clarification 125(a): a kick waits for the end of the deciding step
        self.loop = self.thread = self.checkpointer = self.tick_handle = self.flush_handle = None
        self.stopping = False
        self.hold = threading.Event()       # tests only: a held Syncer completes no cycle and no channel sync
        self.in_cycle = False               # a cycle is running on the Syncer's thread
        self.checkpoint_lock = threading.Lock()  # held across each checkpoint (a crash imitation freezes them)
        self.cover_ok = True                # after a fall back: a FULL commit has covered every earlier one
        self.cycles = self.log_syncs = self.raw_syncs = self.file_syncs = self.inline_count = 0
        self.checkpoints = self.checkpoint_frames = self.log_restarts = self.overflows = self.sweeps = 0
        self.wakes_by_watch = self.wakes_by_sweep = self.rederived = 0
        # Clarification 110(5), the read-coalescing window: waiting readers the next cycle looks at again (a write the
        # loop found as its watch was armed, or one after a peek), and how the windows ended.
        self.recheck, self.windowed, self.next_window = [], set(), None
        self.windows = self.woken_by_control = self.woken_by_window = self.peeked_bytes = 0
        self.coalesce = _scratch_seconds(host, 'COALESCE', COALESCE_SECONDS)
        self.switch, self.switch_was = _scratch_seconds(host, 'SWITCH', SWITCH_SECONDS), None
        self.channel_syncs = self.first_syncs = self.stop_syncs = 0  # channel files synced: for barriers, owed, at stop
        self.log_frames_written = self.core_frames = 0  # the log's frames across its restarts, as the core saw them
        self.tail_checkpoints = self.tail_skipped = self.core_sync_count = 0
        # Clarification 110(3): the tail waits while a log round syncs (log_syncing, the Syncer's thread sets it) and
        # until tail_quiet_until after a slow tail or log round; why each skip happened, by reason.
        self.log_syncing, self.tail_quiet_until, self.tail_slow, self.tail_bound_runs = False, 0.0, 0, 0
        self.tail_skips = {}
        self.checkpoint_ms, self.tail_ms, self.log_round_ms = _Hist(), _Hist(), _Hist()
        self.inline_sites, self.core_sites = {}, {}
        self.barrier_ms, self.raw_lag_ms, self.channel_ms = _Hist(), _Hist(), _Hist()
        # Clarification 123(1): each waiter's time by part (_Split), apart for a writer's barrier (B1's), a Send's (B2's)
        # and any other, against a ring of the cycles' start and end; the Syncer thread's syscalls by wall time (a cheap
        # one's is mostly the wait for the interpreter lock back); a log round's time by phase (opening the host files,
        # the wave of file syncs, the log's sync) and its wave's width; the wave's pool (started with the thread).
        self.split, self.ring = {kind: _Split() for kind in ('writer', 'send', 'other')}, [None] * RING
        self.cheap_call_ms, self.fsync_call_ms = _Hist(CALL_BUCKETS_MS), _Hist(CALL_BUCKETS_MS)
        self.calls = [0, 0.0, 0.0, 0, 0.0]  # this cycle's: cheap calls, their ms, the longest; fsyncs, their ms
        self.round_parts = [0, 0.0, 0.0, 0.0]  # log rounds; ms opening the host files, their wave, the log's sync
        self.wave_width, self.pool = _Hist(COUNT_BUCKETS), None
        self.wave = _scratch_count(host, 'WAVE', WAVE_WIDTH)  # the wave's width (1: one sync at a time, no pool)
        # Clarification 129: a round of at least wave_from file syncs runs them as a wave, a smaller one in turn; per
        # way, the rounds, their files and the wall time of their file syncs (so a burst's wave and the serial sum
        # can be compared from health alone).
        self.wave_from = _scratch_count(host, 'WAVE_FROM', WAVE_FROM)
        self.wave_ways = {'serial': [0, 0, 0.0], 'wave': [0, 0, 0.0]}
        self.wave_sizes = {'serial': {}, 'wave': {}}  # the same by the round's file count (_size_class)
        self.wake_burst = _Hist(COUNT_BUCKETS)  # readers woken by one cycle (the reads the loop is handed at once)
        # Clarification 127: the barrier's wake goes to the front of the loop's ready queue when the loop allows it
        # (_front, decided at start), else to the back as any call_soon_threadsafe; how many went each way.
        self.front, self.wakes_front, self.wakes_back = None, 0, 0
        # Clarification 132(2)(a): a reader whose new bytes hold a control frame is woken at the front of that queue too
        # (its wake, and its task's resume when _first_resume allows it); every other wake keeps its order at the back.
        # The front wakes and the tasks put first, and by way ('first', 'back') the time from the cycle that found the
        # growth to the wake being set on the loop (lag) and to the reader's task running again (resume).
        self.first_resume, self.reader_wakes_first, self.resumed_first = False, 0, 0
        self.control_past_first_read = 0    # control frames that began past the woken read's first FIRST_READ_BYTES
        self.wake_lag = {'first': _Hist(), 'back': _Hist()}
        self.resume_lag = {'first': _Hist(), 'back': _Hist()}
        # Clarification 134(2)(ii): the new files and directories a launch's pre-spawn step made with no sync on the
        # core's thread (private_file, private_dir), synced by the next log round before its log, as the dirty
        # host-appended files are; how many were handed over and synced. (iii): each launch's parts by wall time.
        self.created, self.created_made, self.created_syncs = set(), 0, 0
        self.launch_ms = {}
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
        self.records = _Records(self.store, host)
        if self.pragmas != (1, 0):
            self._restore_pragmas()
            self.mode, self.state, self.reason = 'inline', 'fallen_back', f'pragma readback {self.pragmas}'
            self._publish(inline=True)      # clarification 143: every commit of this run is synced as it is made
            self.settle_complete = True     # nothing was ever left unsynced: no group commit was made
            return
        self.store.sync_hook, self.store.raw_hook = self._sync_hook, self._raw_hook
        self.store.group_files = self  # part 1 R5: the files Neon retains go through private_dir/private_file
        self.store.record_filter = self.records
        channels.Reader.sync_gate = _gate
        _active[str(self.root)] = self
        frames, _, page, _, salt = self._shm()
        self._publish(*_position(frames, page, salt))  # 143: every commit so far was synced (FULL) before NORMAL

    # ------------------------------------------------------------------------------------------ the loop's side

    def watch(self, reader):
        """The gate, on the loop's thread (or reconstruction's): watch a channel file under this host's root. Its
        reader reads as inline reads but makes no sync (``at_end`` is set). What is known durable starts at the
        committed checkpoint when the last run left every byte it read synced (inline, or a clean group stop), else at
        nothing, and the file is then owed one sync in the background."""
        if self.state not in ('starting', 'running') or not reader.path.is_relative_to(self.root):
            return False
        fd = os.dup(reader.fd)
        reader.at_end = self._caught_up
        entry = _Entry(reader, fd, self._key(reader.path))  # watched only while its reader waits (_arm)
        with self.lock:
            self.entries[id(reader)] = entry
            known = reader.offset if self.trusted else 0
            self.durable_files[entry.key] = max(self.durable_files.get(entry.key, 0), known)
            if reader.offset > self.durable_files[entry.key]:
                self.owed.append((entry.key, entry.path))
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

    # @beacon[
    #   id=opc@syncer.Syncer._caught_up,
    #   slice_labels=opc-claude-restart,opc-basic,
    #   kind=ast,
    #   comment=Clarification 105, Reader.read's word on the loop's thread: this reader has read everything in its channel file and waits. A one-shot watch is armed so the Syncer's thread wakes it at the file's next change (the tail; the 50 ms sweep backs it up), after the read-coalescing window unless the new bytes hold a control frame or a turn's result (clarification 110(5)); a control frame's wake goes to the front of the loop's ready queue and its task resumes first (clarification 132(2)(a)), and here the last wake's crossing (growth found to the task running again) is counted by way; a write before the watch was armed is found here and handed to the Syncer's next cycle. No sync on the read path: a barrier acting for the session syncs the bytes before anything decided from them is acknowledged.,
    # ]
    def _caught_up(self, reader, size):
        entry = self.entries.get(id(reader))
        if entry is None or self.state not in ('starting', 'running'):
            return
        if entry.woke_at is not None:       # clarification 132(2)(a): the last wake's crossing, now its read is done
            resumed, path = getattr(reader, 'resumed_at', None), entry.woke_path
            if resumed is not None and resumed >= entry.woke_at:
                self.resume_lag[path].add((resumed - entry.woke_at) * 1000)
            entry.woke_at = None
        with self.lock:
            if entry.dead:
                return
            entry.want, entry.seen, entry.base = True, size, time.monotonic()
            entry.due, entry.peeked = None, size
            self.windowed.discard(entry)    # in the window set exactly while due is set
        self._arm(entry)
        try:
            changed = os.fstat(entry.fd).st_size != size  # a write before the watch was armed
        except OSError:
            return
        if changed:
            with self.lock:
                self.recheck.append(entry)  # the next cycle applies the window
            self._kick()

    def _wake_now(self, entry, size, now):
        """Clarification 110(5), on the Syncer's thread, for a waiting reader whose file grew: wake it now, or hold it
        in the read-coalescing window so that its next read takes more frames (and the loop pays a read's fixed cost
        once for them). At once when the file is shorter than what was read (its read says why), the new bytes hold a
        control frame (a request, a response or a cancel, so a callback or a control is never held behind the
        batching), the window is off or over, the new bytes hold a turn's result (so the pending inputs it settles,
        which a caller's next Send waits on, are never held either), or they are too many to look at. Answers
        ``'control'`` for a control frame (clarification 132(2)(a): looked for first, window or not, and its wake goes
        to the front of the loop's ready queue, its reader's task resumed first), ``'now'``, ``'window'`` for a wake
        whose window simply ended (clarification 123(1): the cycle queues those after its barrier wake), or False to
        hold it. Every wake but a control frame's is decided exactly as before."""
        if size < entry.seen:
            return 'now'
        start = max(entry.seen, entry.peeked - len(CONTROL_FRAME) + 1)  # a marker split by two writes is still found
        data = b''
        if size > entry.peeked and size - start <= PEEK_BYTES:
            data = os.pread(entry.fd, size - start, start)
            self.peeked_bytes += len(data)
            if (at := data.find(CONTROL_FRAME)) >= 0:
                self.woken_by_control += 1
                if start + at >= entry.seen + FIRST_READ_BYTES:
                    self.control_past_first_read += 1  # reached after the reader's own fairness yield, as today
                return 'control'
        if self.coalesce <= 0:
            return 'now'
        if entry.due is not None and now >= entry.due:
            self.woken_by_window += 1
            return 'window'
        if size - start > PEEK_BYTES or TURN_END in data:
            self.woken_by_control += 1
            return 'now'
        return False

    def _woken(self, entries, seen):
        """The tail's wake, on the loop's thread: each waiting reader whose file the Syncer found changed reads on."""
        if self.state != 'running':
            return
        now = time.monotonic()
        lag = self.wake_lag['back']
        for entry in entries:
            entry.woke_at, entry.woke_path = seen, 'back'
            entry.reader.wake.set()
            self.raw_lag_ms.add((now - seen) * 1000)  # found on the Syncer's thread, woken on the loop's
            lag.add((now - seen) * 1000)

    def _schedule_first(self, entries, seen):
        """Clarification 132(2)(a), from the Syncer's thread: the wake of readers whose new bytes hold a control frame,
        at the front of the loop's ready queue as :meth:`_schedule_wake` puts the barrier's (``self.front``, decided at
        start), so a callback request is never held behind the hundreds of callbacks a busy loop queues; any other loop:
        the back, as every other wake. Safe to jump the queue: the wake only sets these readers' events (and puts their
        tasks first), microseconds of work; the read it starts is the step the loop would run for them anyway, and
        every other wake keeps its order behind. Two front wakes scheduled while the loop runs one long step run
        newest first, as two barrier wakes do."""
        loop, front = self.loop, self.front
        if front is not None and not loop.is_closed():
            front.appendleft(asyncio.Handle(self._woken_first, (entries, seen), loop))
            loop._write_to_self()
            self.reader_wakes_first += 1
        else:
            loop.call_soon_threadsafe(self._woken, entries, seen)

    def _woken_first(self, entries, seen):
        """Clarification 132(2)(a), the front wake on the loop's thread: each reader's wake is set and, where
        ``_first_resume`` found it possible, its task (the event's one waiter, ``Reader.read``) is resumed in the
        loop's very next callback, ahead of everything queued, rather than through its event's waiter at the back."""
        if self.state != 'running':
            return
        now = time.monotonic()
        lag = self.wake_lag['first']
        for entry in entries:
            entry.woke_at, entry.woke_path = seen, 'first'
            self.raw_lag_ms.add((now - seen) * 1000)
            lag.add((now - seen) * 1000)
        if self.first_resume and 'call_soon' not in vars(self.loop):
            self.resumed_first += self._resume_first([entry.reader for entry in entries])
        else:
            for entry in entries:
                entry.reader.wake.set()

    def _resume_first(self, readers):
        """Clarification 132(2)(a), inside the front wake: set each reader's wake so that the task wakeups it schedules
        (its waiter's future resolved, which schedules through ``loop.call_soon``) go to the front of the ready queue
        in their order, not its back. The loop's ``call_soon`` is shadowed on the loop object for exactly these
        ``set()`` calls, on the loop's own thread; another thread schedules through ``call_soon_threadsafe``, which
        never looks it up, so nothing else is moved. Answers how many task wakeups went first."""
        loop, handles = self.loop, []

        def first(callback, *args, context=None):
            handle = asyncio.Handle(callback, args, loop, context)
            handles.append(handle)
            return handle
        loop.call_soon = first
        try:
            for reader in readers:
                reader.wake.set()
        finally:
            del loop.call_soon
        self.front.extendleft(reversed(handles))  # in the order they were scheduled, before everything queued
        return len(handles)

    def _sync_paths(self, paths):
        """Channel files synced by path on the calling thread, each once: ``(key, path)`` pairs. Each one's length is
        sampled before its sync and recorded as durable; a file that is gone (forgotten) needs nothing more."""
        synced = 0
        for key, path in paths:
            size = _fsync_path(path)
            with self.lock:
                if size is None:
                    self.gone.add(key)
                else:
                    self.durable_files[key] = max(self.durable_files.get(key, 0), size)
                    synced += 1
        self.raw_syncs += synced
        return synced

    def _needs(self, session):
        """The channel files ``session``'s readers have read past what is known durable: ``(key, path, offset)``."""
        process = getattr(session, 'process', None) if session is not None else None
        needs = []
        for reader in (getattr(process, 'stdout', None), getattr(process, 'stderr', None)):
            entry = self.entries.get(id(reader)) if reader is not None else None
            if entry is not None and reader.offset > self.durable_files.get(entry.key, 0):
                needs.append((entry.key, entry.path, reader.offset))
        return tuple(needs)

    def _met(self, needs):
        return all(key in self.gone or self.durable_files.get(key, 0) >= offset for key, _, offset in needs)

    def _unmet(self, waiters, prepared=()):
        """The channel files waiting barriers need synced, and the ones decided inputs will need (``prepared``,
        clarification 121): ``(key, path)`` pairs, each once."""
        unmet = {}
        with self.lock:
            for needs in [waiter[3] for waiter in waiters] + [prepared]:
                for key, path, offset in needs:
                    if key not in self.gone and self.durable_files.get(key, 0) < offset:
                        unmet[key] = path
        return list(unmet.items())

    def prepare(self, session, intent):
        """Clarification 121, NativeSession.enqueue's word on the loop's thread, as an input is decided (inside its
        read's batch, or just after its own commit): the channel bytes it was decided from are what its session's
        readers have read now. They are kept for its writer's barrier, by the intent's cursor, and synced by the round
        that the deciding commit kicks (_sync_hook), so that sync and the log's run while the writer is on its way
        instead of starting only at its barrier. Decided inside a batch, its writer's log target is that batch's
        commit, sealed by _sync_hook (clarification 123(1)): the request's event, its decision and its intent are that
        one transaction, so the round its commit kicks covers it whatever other sessions commit meanwhile. Decided
        outside a batch (a Send's step), the writer keeps the call-time target and the round is kicked when the step
        ends, after its last commit (clarification 125(a))."""
        if self.state != 'running':
            return
        needs = self._needs(session)
        if len(self.intents) >= INTENTS_KEPT:
            self.intents.pop(next(iter(self.intents)))  # its barrier then takes its needs and target at its call
        self.intents[intent] = (needs, None)
        self.prepares += 1
        if needs:
            with self.lock:
                self.prepared.extend(needs)
        if self.store.depth:
            # Inside the read's batch: its commit kicks the round, and (clarification 123(1)) that commit, which holds
            # the request's event, its decision and its intent (R2.5's one transaction), is its writer's log target.
            self.sealing.append(intent)
            self.kick_after = True
        elif not self.kick_soon:
            # Clarification 125(a): outside a batch (a Send's step), the round it wants starts when the step ends, so
            # it reads a target after the step's last commit (the receipt's, after the intent's); a round kicked here
            # could read it between the two and miss the step's own barrier, which kicks in the step anyway.
            self.kick_soon = True
            self.loop.call_soon(self._kick_soon)

    def _kick_soon(self):
        """Clarification 125(a), on the loop's thread at the end of the step that decided an input outside a batch:
        every commit of that step is made, so the round it wants covers them all."""
        self.kick_soon = False
        if self.state == 'running':
            self.wanted = max(self.wanted, self.store.commit_seq)
            self._kick()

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

    def private_dir(self, path):
        """Clarification 134(2)(ii), ``store.private_dir``'s group variant for ``Host.launch``'s pre-spawn step: the same
        owner-only directory (made, checked and moded on the loop's thread) with no sync there; it and its parent are
        synced by the next log round before that round's log sync (:meth:`_made`), so the barrier before the spawn
        covers them. Outside a run (starting, fallen back, stopped): ``store.private_dir``, synced now."""
        if self.state != 'running':
            return store_private_dir(path)
        path = Path(path)
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.is_symlink() or path.stat().st_uid != os.getuid():
            raise ValueError('state directory must be owned, not a symlink')
        path.chmod(0o700)
        self._made(path, path.parent)
        return path

    # @beacon[
    #   id=opc@syncer.Syncer.private_file,
    #   slice_labels=opc-claude-restart,opc-basic,
    #   kind=ast,
    #   comment=Clarification 134(2)(ii), the group variants of store.private_file and store.private_dir (private_dir beside it), and of launch._write_private (write_private, the builder's writer: item 139), for Host.launch's pre-spawn step: the same owner-only file or directory, written on the loop's thread with no sync there, handed with its parent directory to the next log round, which syncs them before its log sync as it does the dirty host-appended files; the barrier before the spawn waits for that round, so no process starts before its journal and its files are durable (R2.5 rule 3). Outside a run, store's own, synced at once.,
    # ]
    def private_file(self, path, data):
        """Clarification 134(2)(ii), ``store.private_file``'s group variant: the same new owner-only file, written on the
        loop's thread with no sync there; it and its directory are synced by the next log round before that round's log
        sync (:meth:`_made`), so the barrier before the spawn covers them. Outside a run, ``store.private_file``."""
        if self.state != 'running':
            return store_private_file(path, data)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
        self._made(Path(path), Path(path).parent)

    def write_private(self, path, data):
        """[ap:BQKQDF] 139, ``launch._write_private``'s group variant: ``build_launch``'s ``write``, which ``Host.launch``
        passes to the builder under group sync. The same owner-only snapshot write, never following a symlink and
        truncating a file an earlier attempt at this generation left, with no sync on the loop's thread; the file and its
        directory are synced by the next log round before that round's log sync (:meth:`_made`), so the barrier before
        the spawn covers them. Outside a run, synced here as ``_write_private`` syncs: the file, then its directory."""
        running = self.state == 'running'
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0)
        with os.fdopen(os.open(path, flags, 0o600), 'wb') as handle:
            handle.write(data)
            handle.flush()
            if not running:
                os.fsync(handle.fileno())
        os.chmod(path, 0o600)  # O_CREAT's mode is ignored when the file already existed
        if running:
            self._made(Path(path), Path(path).parent)
        else:
            _fsync_path(Path(path).parent)

    def _made(self, *paths):
        """New files and directories the next log round (or inline sync) syncs before its log sync. A log round reads
        its target before it takes this set, so whatever was handed over before a commit is synced before the log sync
        that covers that commit: the same rule as the dirty host-appended files."""
        with self.lock:
            self.created.update(str(path) for path in paths)
            self.created_made += len(paths)

    def laps(self):
        """Clarification 134(2)(iii): ``Host.launch``'s timer for one launch's parts (:class:`_Laps`), begun now."""
        return _Laps(self)

    def launch_timed(self, parts):
        """Clarification 134(2)(iii), on the loop's thread: one launch's parts by wall time in milliseconds (``Host.launch``
        under group sync: its pre-spawn section around the builder, ``channels.spawn`` and the parts it timed, the
        post-spawn section), each into its own histogram; ``health``'s ``launch``."""
        for part, ms in parts.items():
            hist = self.launch_ms.get(part)
            if hist is None:
                hist = self.launch_ms[part] = _Hist()
            hist.add(ms)

    # @beacon[
    #   id=opc@Syncer._sync_hook,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=After each Store commit, defer only explicitly deferred work while running; every other commit calls _inline on the core thread. Then seal decision targets, finish the WAL tail and kick prepared work. Every Neon write commits deferred (part 1 R5), so no Neon site reaches _inline.,
    # ]
    def _sync_hook(self, deferred):
        """After every commit of the two funnels: a deferred one is the next log round's; any other is synced here.
        Then the log's restart (item 94(a)). A record flush's commit notes when it ended, before that (clarification
        129: the flush step's time check sets aside what its commit costs)."""
        if self.records.flush_began is not None:
            self.records.committed_at = time.monotonic()
        if self.state == 'fallen_back':
            self.cover_ok = True            # SQLite synced this commit itself (FULL), and with it every earlier one
            return
        if not deferred or self.state != 'running':
            self._inline(_site())
        if self.state == 'running':
            if self.sealing:                # clarification 123(1): the inputs this commit decided have it as target
                seq, sealing, self.sealing = self.store.commit_seq, self.sealing, []
                for intent in sealing:
                    kept = self.intents.get(intent)
                    if kept is not None and kept[1] is None:
                        self.intents[intent] = (kept[0], seq)
            self._finish_log()
            if self.kick_after:             # clarification 121: this commit decided an input; its round starts now
                self.kick_after = False
                self.wanted = max(self.wanted, self.store.commit_seq)
                self._kick()

    def _core_sync(self, site, count):
        self.core_sync_count += count
        self.core_sites[site] = self.core_sites.get(site, 0) + count

    # @beacon[
    #   id=opc@syncer.Syncer._finish_log,
    #   slice_labels=opc-claude-restart,opc-basic,
    #   kind=ast,
    #   comment=Item 94(a) on the core's thread right after a commit: once the log holds RESTART_FRAMES frames and the checkpoint thread has left at most TAIL_FRAMES to copy, one PASSIVE checkpoint on the core's connection copies the rest (two syncs, never waiting: a held checkpoint lock or a busy log skips it), so the next write transaction restarts the log (SQLite syncs the header then, counted by site). Clarification 110(3): it waits (skips, by reason) while a log round's syncs are in flight, and for TAIL_QUIET_SECONDS after a tail or a log round took over TAIL_SLOW_MS, so a device stall never becomes a long core step; past LOG_BOUND_FRAMES only a sync in flight holds it, so the log stays bounded.,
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
        wait = self._tail_wait(frames)
        if wait is not None:
            return self._tail_skip(wait)
        if not self.checkpoint_lock.acquire(blocking=False):
            return self._tail_skip('checkpointing')
        try:
            started = time.monotonic()
            bound_run = started < self.tail_quiet_until  # only the log's bound let it run
            try:
                _, log, done = self.store.db.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone()
            except sqlite3.Error:
                return self._tail_skip('error')
            ended = time.monotonic()
            if (ended - started) * 1000 > TAIL_SLOW_MS:
                self.tail_slow += 1
                self.tail_quiet_until = max(self.tail_quiet_until, ended + TAIL_QUIET_SECONDS)
            if done <= backfill:
                return self._tail_skip('nothing_copied')
            self.tail_checkpoints += 1
            self.tail_bound_runs += bound_run
            self.tail_ms.add((ended - started) * 1000)
            self._core_sync('checkpoint tail < ' + _site(), 2)  # the log's sync, then the database's
            with self.lock:
                self._wal(_generation(salt), 32 + log * (page + 24))
        finally:
            self.checkpoint_lock.release()

    def _tail_wait(self, frames):
        """Clarification 110(3): why the core's checkpoint tail waits now (None: it may run). A log round syncing on
        the Syncer's thread means the device is busy, so the tail's two syncs would queue behind it; a recent slow
        tail or log round means it may be stalling. Past ``LOG_BOUND_FRAMES`` only the first holds the tail."""
        if self.log_syncing:
            return 'log_sync_in_flight'
        if frames < LOG_BOUND_FRAMES and time.monotonic() < self.tail_quiet_until:
            return 'recently_slow'
        return None

    def _tail_skip(self, reason):
        self.tail_skipped += 1
        self.tail_skips[reason] = self.tail_skips.get(reason, 0) + 1

    # @beacon[
    #   id=opc@syncer.Syncer._publish,
    #   slice_labels=opc-claude-restart,opc-basic,
    #   kind=ast,
    #   comment=Clarification 143, after a sync completed and never before: the boundary file a Reader waits on, rewritten in place with no sync (one record twice, so a torn read never matches): the log position through which every commit is on disk with its host-appended files, never moving back, or inline (a fall back's last sync, a clean stop: every visible commit synced; once inline, always). It follows the Syncer's own state and decides nothing; a write error is counted, never raised.,
    # ]
    def _publish(self, generation=None, length=None, inline=False):
        """Clarification 143: publish the synced boundary for the Reader, called only once a sync has completed (a log
        round's, an inline sync's, the start's): ``(generation, length)`` the log position every commit through which
        is on disk with its host-appended files, or ``inline``. Never moves back; once inline, always inline. Any
        thread; a write error is counted (``health.sync.boundary.errors``), never raised: a Reader then waits on."""
        if self.boundary_fd is None:
            return
        with self.lock:
            if inline:
                self.boundary_inline = True
            elif not self.boundary_inline:
                if generation is None:
                    return
                old_generation, old_length = self.boundary
                if old_generation is not None and not (_newer(generation, old_generation) or (
                        generation == old_generation and length > old_length)):
                    return
                self.boundary = (generation, length)
            self.boundary_seq += 1
            generation, length = self.boundary
            record = _BOUNDARY.pack(BOUNDARY_MAGIC, BOUNDARY_VERSION,
                                    BOUNDARY_INLINE if self.boundary_inline else BOUNDARY_GROUP,
                                    generation or 0, length or 0, self.boundary_run, self.boundary_seq)
            try:
                os.pwrite(self.boundary_fd, record + record, 0)
            except OSError:
                self.boundary_errors += 1

    def _give_back(self, files, created):
        """R2 leg 11 (WorkOrder [ap:KE8UDC] §2): host-appended files and a launch's new ones a sync took and did not
        complete (it failed, or never ran) return to the shared sets, so they stay owned until a sync covers them: an
        empty shared set is never taken as proof they are on disk. Called by :meth:`_owned` with ``raw_lock`` still
        held (R2 leg 13), so no other covering sync can come in between."""
        with self.lock:
            self.dirty.update(files)
            self.created.update(created)

    # @beacon[
    #   id=opc@syncer.Syncer._owned,
    #   slice_labels=opc-claude-restart,opc-basic,
    #   kind=ast,
    #   comment=R2 leg 13 (WorkOrder [ap:NXP6NK] §1), the one owner of the raw obligations a covering sync takes (a log round, an inline sync, the fall back's settle), entered with raw_lock held: the dirty host-appended files and a launch's new files are taken from the shared sets, and unless the caller marks them synced they are given back on the way out, whatever ends the block (an error result, an escaping exception), before raw_lock is released. So every covering operation, which takes raw_lock first, finds each obligation synced or in the shared sets: under raw_lock an empty set is a completion witness.,
    # ]
    @contextmanager
    def _owned(self):
        """R2 leg 13 (WorkOrder [ap:NXP6NK] §1): the raw obligations a covering sync takes, inside ``raw_lock`` (the
        caller holds it): the dirty host-appended files and a launch's new files and directories, taken from the
        shared sets as one :class:`_Taken`. Unless the caller marks it ``synced`` once its syncs completed, it is given
        back on the way out, whatever ends the block (an error result, an escaping exception), before ``raw_lock`` is
        released: so every covering operation, which takes ``raw_lock`` first, finds each obligation either synced or
        back in the shared sets, and under ``raw_lock`` an empty set is a valid completion witness."""
        with self.lock:
            taken = _Taken(self.dirty, self.created)
            self.dirty, self.created = set(), set()
        try:
            yield taken
        finally:
            if not taken.synced:
                self._give_back(taken.files, taken.created)

    def _settle(self):
        """Clarification 143, after a fall back, on a thread of its own (a round stalled on the device may still hold
        ``raw_lock``, and the loop never waits on it): once any round in flight has ended (its files synced, or given
        back under ``raw_lock`` if it failed: :meth:`_owned`), every host-appended file and launch file left unsynced,
        then the log; only then is the boundary marked inline, every later commit being synced as it is made (FULL, and
        the store's own appends), and the barriers after the fall back go on. A failed attempt gives its files back,
        marks nothing and ends the barriers waiting on it with that error (an unexpected one as an OSError: none is left
        waiting on a settle that died); a Reader waits on, never early; inputs are withheld. It is no verdict for later
        barriers: each covers the owned work itself (R2 leg 13, WorkOrder [ap:NXP6NK] §2)."""
        try:
            with self.raw_lock:
                with self._owned() as taken:
                    for path in (*taken.files, *taken.created):
                        _fsync_path(path)
                    os.fsync(self.log_fd)
                    taken.synced = True
        except Exception as error:
            self._settled(error if isinstance(error, OSError) else
                          OSError(f"the fall back's settle failed: {type(error).__name__}: {error}"))
            return
        self.settle_complete = True
        self._publish(inline=True)
        self._settled(None)

    def _settled(self, error):
        """The fall back's settle ended (``error`` None: every raw obligation it took is on disk, then the log): the
        barriers waiting on it go on, or answer that error (their input withheld, their Send an error). The error is the
        future's result, never its exception (R2 leg 13): one attempt's outcome, which no later barrier takes for its
        own. Any thread."""
        future, loop = self.settled, self.loop
        if future is None or loop is None or loop.is_closed():
            return

        def done():
            if not future.done():
                future.set_result(error)
        loop.call_soon_threadsafe(done)

    # @beacon[
    #   id=opc@Syncer._inline,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Synchronously cover a commit outside a deferred barrier: own and sync dirty raw and new files, required channels, then WAL; publish the durable boundary and release covered waiters. Waits for raw_lock and fsync on the calling thread; counted by site in health's inline_syncs (no Neon site since part 1 R5).,
    # ]
    def _inline(self, site, needs=()):
        """Today's durability for a commit no barrier covers: its host-appended files and a launch's new files and
        directories (clarification 134(2)(ii)), and the channel files a barrier outside a run needs, then the log, on
        this thread. Counted by site with its wall time (clarification 132(2)(c): which launch-phase commits sync
        inline, and what they cost a step). Its log position is then the boundary a Reader may answer through
        (clarification 143; inline once this run fell back or stopped). After a fall back it covers whatever the fall
        back left, a failed settle's given-back work included, so its success completes the settle's work (R2 leg 13)."""
        began = time.monotonic()
        try:
            with self.raw_lock:             # waits for a log round already syncing files this commit may need
                target = self.store.commit_seq
                with self._owned() as taken:  # R2 leg 13: given back under raw_lock unless synced
                    lengths = {path: _fsync_path(path) for path in taken.files}
                    made = sum(_fsync_path(path) is not None for path in taken.created)
                    taken.synced = True
                channels_synced = self._sync_paths({key: path for key, path, _ in needs}.items())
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
        # Clarification 143: on the loop's thread no commit came between taking the files and reading the log's state.
        self._publish(*(log or (None, None)), inline=self.state in ('fallen_back', 'stopped'))
        if self.state == 'fallen_back':
            self.settle_complete = True     # R2 leg 13: everything the fall back left is synced, then the log
        self.created_syncs += made
        self.inline_count += 1
        entry = self.inline_sites.setdefault(site, [0, 0, 0.0, 0.0])
        entry[0] += 1
        fsyncs = sum(size is not None for size in lengths.values()) + made + channels_synced + 1
        entry[1] += fsyncs
        ms = (time.monotonic() - began) * 1000
        entry[2] += ms
        entry[3] = max(entry[3], ms)
        self._core_sync('inline < ' + site, fsyncs)
        if self.loop is not None and self.waiters:
            self._release(self.durable_seq)

    # @beacon[
    #   id=opc@syncer.Syncer.durable,
    #   slice_labels=opc-claude-restart,opc-basic,opc-host-store,
    #   kind=ast,
    #   comment=Wait for the deciding commit and required channel bytes to be durable before a CLI write, launch or accepted reply. The release may perform the exact write or reply on the loop thread, rechecking its storage guard. Fallback fails existing waiters and later barriers cover all remaining raw obligations before WAL; no timer substitutes for durability.,
    # ]
    async def durable(self, seq=None, session=None, intent=None, write=None, reply=None):
        """Wait until every commit through ``seq`` (default: the store's ``commit_seq`` now; for an ``intent`` decided
        inside a read's batch, that batch's commit, which holds the request's event, its decision and its intent:
        clarification 123(1)) is on disk and, with a
        ``session``, its channel files through the bytes its input was decided from: the needs :meth:`prepare` kept
        for ``intent`` (its stdin_intent cursor; clarification 121), else everything its readers have read now
        (clarification 105). ``write``, the writer's stdin write, is made by :meth:`_release` the moment both hold, on
        the loop's thread, before the waiter resumes: the answer is then ``'written'``, ``'withheld'`` (the write's own
        storage guard held the input back: Audit 3 F3) or the write's own exception (returned, never raised, so a
        broken pipe stays the writer's stdin_uncertain, never a fall back's withheld).
        ``reply``, a Send's or steer's answer to its caller (clarification 125(b): the connection's one-shot, which
        never raises and keeps its own error for the connection), is made by the release the same way, so the caller
        is answered in that callback rather than after the Send's task resumes. Met at the call (or outside a run, or
        failed by a fall back) neither is made: the answer is None (or the OSError) and the caller writes, as
        before. After a fall back a call awaits a settle in progress (its failure is the call's error) and, while the
        settle's work is not complete, covers it by an inline sync of its own (R2 leg 13)."""
        target = self.store.commit_seq if seq is None else seq
        kept = self.intents.pop(intent, None) if intent is not None else None
        if kept is None:
            needs = self._needs(session)
        else:
            needs = tuple(need for need in kept[0] if not self._met((need,)))
            if seq is None and kept[1] is not None:
                self.decided_targets += 1   # clarification 123(1): its deciding commit, not the commits made since
                self.target_gap.add(target - kept[1])
                target = kept[1]
        if target <= self.durable_seq and not needs:
            if write is not None:
                self.met_at_call += 1
            return None
        if self.state == 'fallen_back':
            if not self.cover_ok:
                raise OSError('group sync fell back before these commits were synced')
            settling = self.settled
            if settling is not None and not settling.done():
                # R2 legs 11 and 13 (WorkOrder [ap:KE8UDC] §2, [ap:NXP6NK] §2): a settle in progress syncs every raw
                # obligation the fall back left (pending, taken by a round in flight, given back by a failed one) before
                # the log. Its outcome is this barrier's (shielded: a cancelled waiter never cancels it), its failure the
                # current storage error (the input withheld); a settle already over is no barrier's answer.
                error = await asyncio.shield(settling)
                if error is not None:
                    raise error
            if needs or self.created or self.dirty or not self.settle_complete:
                # A launch's files (134(2)(ii)), anything still owed, or a failed settle's work: this barrier's own
                # inline sync covers them, then the log (its own error while storage still fails, never an old one).
                self._inline('barrier after a fall back', needs)
            return None
        if self.state != 'running':
            self._inline('barrier outside a run', needs)
            return None
        future = self.loop.create_future()
        # The sixth field is the split's (clarification 123(1)): the cycles completed, whether one is running, the kind.
        kind = 'writer' if write is not None else 'send' if session is not None else 'other'
        self.waiters.append((target, future, time.monotonic(), needs, write, (self.cycles, self.in_cycle, kind), reply))
        self._kick()
        return await future

    def _release(self, durable, info=None):
        """Every barrier waiter whose commits are durable through ``durable`` and whose channel files are synced
        through the bytes its input was decided from goes on; the loop's thread. A waiter that brought its write
        (clarification 121) has it made here, under exactly that condition and before its future resolves, so the
        bytes reach the CLI in this callback and the writer resumes only to drain and journal them; waiters are
        released in the order they came (one session's writer holds one at a time). The write is the writer's own: it
        answers 'withheld' when the session's storage guard holds the input back (a failure while it waited: Audit 3
        F3), and that is its future's result. A cancelled writer's waiter is skipped and writes nothing; a write's
        error is its future's result, for the writer's stdin_uncertain. A Send's
        waiter that brought its caller's reply (clarification 125(b)) has it written here the same way: the caller is
        answered in this callback, its connection writes no second packet, and a cancelled Send's waiter answers
        nothing. ``info``, the releasing cycle's times (a log round's wake), splits each waiter's time (clarification
        123(1))."""
        now, keep = time.monotonic(), []
        queued = len(getattr(self.loop, '_ready', ())) if info is not None else None  # the split's: the loop's queue
        for waiter in self.waiters:
            seq, future, started, needs, write = waiter[:5]
            if future.done():
                continue
            if seq <= durable and self._met(needs):
                outcome = None
                if write is not None:
                    try:
                        # The writer's own write answers 'withheld' when its storage guard holds the input back
                        # (Audit 3 F3: a failure while it waited); anything else it answers counts as written.
                        outcome = 'withheld' if write() == 'withheld' else 'written'
                        if outcome == 'written':
                            self.written_in_release += 1
                        else:
                            self.withheld_in_release += 1
                    except Exception as error:  # e.g. BrokenPipeError: the writer journals it as it would its own
                        outcome = error
                elif len(waiter) > 6 and waiter[6] is not None:
                    waiter[6]()                 # the caller's one reply packet; its connection keeps any error
                    self.replied_in_release += 1
                future.set_result(outcome)
                self.barrier_ms.add((now - started) * 1000)
                context = waiter[5] if len(waiter) > 5 else None
                self.split[context[2] if context else 'other'].add(started, context, info, now, self.ring, queued)
            else:
                keep.append(waiter)
        self.waiters = keep

    def _wake(self, durable, info=None):
        """The log round's one wake, on the loop's thread: the waiters it covered go on."""
        if self.state == 'running' and self.waiters:
            self._release(durable, info)

    def _schedule_wake(self, durable, info=None):
        """Clarification 127, from the Syncer's thread: the log round's wake, at the front of the loop's ready queue
        when the loop is a plain CPython selector loop (``self.front``), so a release no longer waits behind the
        hundreds of callbacks a 75%-busy loop queues (the split measured 100–500 at the release for most Sends). It is
        ``call_soon_threadsafe`` with ``appendleft`` for ``append`` (one handle, then the self-pipe write that wakes a
        selecting loop); the loop pops it next, and the batch it is running finishes in its next turn. Safe to jump
        the queue: the release only makes its waiters' writes (a few non-blocking bytes each) and resolves their
        futures, microseconds of work, so nothing behind it waits long and nothing else is reordered. Any other loop
        (none here today): the back of the queue, as before."""
        loop, front = self.loop, self.front
        if front is not None and not loop.is_closed():
            front.appendleft(asyncio.Handle(self._wake, (durable, info), loop))
            loop._write_to_self()
            self.wakes_front += 1
        else:
            loop.call_soon_threadsafe(self._wake, durable, info)
            self.wakes_back += 1

    def _tick(self):
        """Keep both backends' live channel readers; retire only files no owner reads any more.

        Every 250 ms also checks the existing stall watch. A retired read past
        what is known durable is owed its sync first, in the background.
        """
        if self.state != 'running':
            return
        now = time.monotonic()
        if not self.thread.is_alive():
            return self._fall_back('the Syncer thread ended')
        if (self.waiters or self.store.commit_seq > self.durable_seq) and now - self.last_cycle > STALL_SECONDS:
            return self._fall_back(f'no completed cycle for {STALL_SECONDS:g} s with work waiting')
        live = set()
        native = getattr(getattr(self.host, 'antigravity', None), 'sessions', {})
        for session in (*self.host.sessions.values(), *native.values()):
            process = session.process
            live.update((id(getattr(process, 'stdout', None)), id(getattr(process, 'stderr', None))))
        noted = self.records.live           # clarification 137(5): the filter's notes on sessions this core let go of
        for sid in [sid for sid in noted if sid not in self.host.sessions]:
            del noted[sid]
        with self.lock:
            for key, entry in list(self.entries.items()):
                if not entry.dead and (entry.reader.fd is None or key not in live) and now - entry.born > TICK_SECONDS:
                    entry.dead = True
                    if entry.reader.offset > self.durable_files.get(entry.key, 0):
                        self.owed.append((entry.key, entry.path))  # read past durable: synced in the background
                if entry.dead and not entry.busy:
                    self._retire(entry)
                    del self.entries[key]
        self.tick_handle = self.loop.call_later(TICK_SECONDS, self._tick)

    def _flush_tick(self):
        """R2.13's flush, every 50 ms on the loop's thread: records held for 200 ms are written (at most 250 ms), about
        ``FLUSH_BUDGET_MS`` of writing a step, overdue first (clarification 110(2)), the step ending at its budget
        (clarification 129: checked record by record); while due records remain, the next step comes at once."""
        if self.state != 'running':
            return
        self.records.flush(self.host.sessions)
        if self.records.due_left:
            self.flush_handle = self.loop.call_soon(self._flush_tick)  # its own step: other work runs in between
        else:
            self.flush_handle = self.loop.call_later(FLUSH_STEP, self._flush_tick)

    def _retire(self, entry):
        """Its duplicate closed and its watch removed, on the loop's thread, once nothing uses it (lock held)."""
        self.windowed.discard(entry)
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
    #   slice_labels=opc-claude-restart,opc-basic,opc-host-store,
    #   kind=ast,
    #   comment=On sync failure or stalled work, make the rest of the run inline: fail pending barriers, restore FULL durability and channel reading, flush held Claude records and record one incident. A separate settle syncs remaining raw files before WAL and publishes the inline boundary; subsequent barriers await or complete that coverage without acknowledging early.,
    # ]
    def _fall_back(self, reason):
        if self.state in ('fallen_back', 'stopped'):
            return
        self.mode, self.state, self.reason = 'inline', 'fallen_back', reason
        self.cover_ok = False
        self.stopping = True
        self._restore_switch()
        self._stop_pool()
        self._kick()
        self.hold.clear()
        _active.pop(str(self.root), None)
        self.store.raw_hook = None          # sync_hook stays: it only notes that a FULL commit covered the earlier ones
        self.store.group_files = None
        self.store.record_filter = None
        for handle in (self.flush_handle,):
            if handle is not None:
                handle.cancel()
        waiters, self.waiters = self.waiters, []
        for waiter in waiters:              # none of their writes is made: each writer withholds its input
            if not waiter[1].done():
                waiter[1].set_exception(OSError('group sync fell back to inline: ' + reason))
        self._restore_pragmas()
        with self.lock:
            entries = list(self.entries.values())
        for entry in entries:
            entry.reader.at_end = None      # inline again: Reader.retained syncs every read, tail_tick wakes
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
        # Clarification 143: the files left unsynced, then the log, off the loop's thread; then the boundary is inline,
        # and (R2 leg 11) the barriers after the fall back go on, once that settle is done.
        if self.loop is not None and not self.loop.is_closed():
            self.settled = self.loop.create_future()
        threading.Thread(target=self._settle, name='claude-syncer-settle', daemon=True).start()

    def _stop_pool(self):
        """The wave's pool ends (a stop, a fall back): a wave already running finishes, and none starts after."""
        if self.pool is not None:
            self.pool.shutdown(wait=False)

    def _restore_switch(self):
        """The interpreter's switch interval as it was before group sync ran (a stop, a fall back)."""
        if self.switch_was is not None:
            sys.setswitchinterval(self.switch_was)
            self.switch_was = None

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
        self.front = _front(self.loop)      # clarification 127: where the barrier's wake goes
        self.first_resume = _first_resume(self.loop)  # 132(2)(a): a control frame's reader task can be resumed first
        self.state = 'running'
        self.last_cycle = time.monotonic()
        self.switch_was = sys.getswitchinterval()
        if 0 < self.switch < self.switch_was:
            sys.setswitchinterval(self.switch)  # the Syncer's thread gets the lock back soon after each sync
        self.thread = threading.Thread(target=self._run, name='claude-syncer', daemon=True)
        self.checkpointer = threading.Thread(target=self._checkpoints, name='claude-checkpoint', daemon=True)
        # Clarifications 123(1) and 129: the pool of a burst's wave of file syncs, when wider than one (its threads made
        # as the first burst uses them, after the fork); a round of fewer files, the Syncer's own thread syncs in turn.
        if self.wave > 1:
            self.pool = ThreadPoolExecutor(max_workers=self.wave, thread_name_prefix='claude-syncer-wave')
        self.thread.start()
        self.checkpointer.start()
        self.tick_handle = self.loop.call_later(TICK_SECONDS, self._tick)
        self.flush_handle = self.loop.call_later(FLUSH_STEP, self._flush_tick)

    async def stop(self):
        self.close()

    def close(self):
        """A clean stop (the end of ``Host.serve``, or ``drain_and_exit`` just before ``os._exit``, which joins no
        thread): every held record written, the cycles ended, every channel file read past what is known durable
        synced (so a clean stop leaves no event naming an unsynced channel byte), one last inline sync of everything
        (the Reader's boundary then inline: clarification 143), then ``sync_run`` removed and the boundary file with
        it. Never raises."""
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
        self._restore_switch()
        self._kick()
        for handle in (self.tick_handle, self.flush_handle):
            if handle is not None:
                handle.cancel()
        for thread in (self.thread, self.checkpointer):
            if thread is not None and thread is not threading.current_thread():
                thread.join(2)
        self._stop_pool()
        self.state = 'stopped'
        _active.pop(str(self.root), None)
        try:
            with self.lock:
                owed = {**{entry.key: entry.path for entry in self.entries.values()
                           if entry.reader.offset > self.durable_files.get(entry.key, 0)}, **dict(self.owed)}
                self.owed = []
            synced = self._sync_paths(owed.items())
            self.stop_syncs += synced
            self._core_sync('clean stop: channel files read past durable', synced)
            if not fallen:
                self._inline('clean stop')
            with self.store.batch():        # its own commit: inline (or FULL after a fall back), so durable
                self.store.db.execute('DELETE FROM meta WHERE key=?', (RUN_KEY,))
            # Clarification 143: no run, no boundary (a Reader answers at once without sync_run). Its descriptor stays
            # open, as the log's two do, so a late publication never writes into a reused one.
            _boundary_unlink(self.store.root)
        except Exception as error:
            print(f'claude host group sync: clean stop incomplete, sync_run kept ({type(error).__name__}: {error})',
                  file=sys.stderr, flush=True)
        with self.lock:                     # the duplicates, the watch and the kick pipe; the log's two stay for health
            for entry in self.entries.values():
                if entry.fd is not None and not entry.busy:
                    os.close(entry.fd)
                    entry.fd = None
            self.entries, self.by_wd = {}, {}
            self.windowed.clear()
            self.recheck = []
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
            watched, dirty, owed = len(self.entries), len(self.dirty), len(self.owed)
            gaps = [entry.reader.offset - self.durable_files.get(entry.key, 0) for entry in self.entries.values()]
        frames, backfill, _ = self._shm_read()
        try:
            log_file = os.fstat(self.log_fd).st_size
        except OSError:
            log_file = None
        return {'mode': self.mode, 'next': self.next, 'state': self.state, 'reason': self.reason, 'epoch': self.epoch,
                'machine_crash_at_start': self.crashed, 'cycles': self.cycles, 'log_syncs': self.log_syncs,
                'raw_syncs': self.raw_syncs, 'host_file_syncs': self.file_syncs, 'sweeps': self.sweeps,
                'barrier_ms': self.barrier_ms.view(), 'raw_lag_ms': self.raw_lag_ms.view(),
                'barrier': {'met_at_call': self.met_at_call, 'written_in_release': self.written_in_release,
                            'withheld_in_release': self.withheld_in_release,
                            'replied_in_release': self.replied_in_release,
                            'prepared': self.prepares, 'intents_kept': len(self.intents),
                            'decided_targets': self.decided_targets, 'target_gap_commits': self.target_gap.view()},
                'channels': {'synced_for_barriers': self.channel_syncs, 'synced_owed': self.first_syncs,
                             'synced_at_stop': self.stop_syncs, 'sync_ms': self.channel_ms.view(),
                             'wakes': {'by_watch': self.wakes_by_watch, 'by_sweep': self.wakes_by_sweep},
                             'coalescing': {'seconds': self.coalesce, 'windows': self.windows,
                                            'woken_by_window': self.woken_by_window,
                                            'woken_by_control': self.woken_by_control,
                                            'peeked_bytes': self.peeked_bytes, 'held_now': len(self.windowed)},
                             'read_past_durable': sum(gap > 0 for gap in gaps),
                             'bytes_past_durable': sum(gap for gap in gaps if gap > 0), 'owed': owed},
                'inline_syncs': {'count': self.inline_count, 'by_site': {
                    site: {'count': n, 'fsyncs': f, 'ms': round(ms, 1), 'max_ms': round(longest, 3)}
                    for site, (n, f, ms, longest) in sorted(self.inline_sites.items(), key=lambda item: -item[1][0])}},
                'core_syncs': {'count': self.core_sync_count, 'by_site': dict(sorted(
                    self.core_sites.items(), key=lambda item: -item[1]))},
                'checkpoints': {'count': self.checkpoints, 'frames': self.checkpoint_frames,
                                'ms': self.checkpoint_ms.view(),
                                'tail': {'count': self.tail_checkpoints, 'skipped': self.tail_skipped,
                                         'skipped_by': dict(self.tail_skips), 'slow': self.tail_slow,
                                         'bound_runs': self.tail_bound_runs, 'ms': self.tail_ms.view()}},
                'log_round_ms': self.log_round_ms.view(),
                # Clarification 123(1): each barrier waiter's time by part; the Syncer thread's syscalls by wall time;
                # the log rounds' summed milliseconds by phase.
                'barrier_split': {kind: split.view() for kind, split in self.split.items()},
                'syscalls_ms': {'cheap': self.cheap_call_ms.view(), 'fsync': self.fsync_call_ms.view()},
                'log_round_parts_ms': dict(zip(('rounds', 'opening', 'wave', 'log'),
                                               [self.round_parts[0], *(round(ms, 1) for ms in self.round_parts[1:])])),
                'wave': {'width': self.wave_width.view(), 'pool': self.wave if self.pool is not None else 0,
                         'from': self.wave_from, 'ways': {way: {
                             'rounds': rounds, 'files': files, 'ms': round(ms, 1),
                             'by_files': {size: dict(zip(('rounds', 'files', 'ms'),
                                                         (*self.wave_sizes[way][size][:2],
                                                          round(self.wave_sizes[way][size][2], 1))))
                                          for size in SIZE_CLASSES if size in self.wave_sizes[way]}}
                             for way, (rounds, files, ms) in self.wave_ways.items()}},
                'wake_burst': self.wake_burst.view(),
                'barrier_wake': {'path': 'front' if self.front is not None else 'back',
                                 'front': self.wakes_front, 'back': self.wakes_back},
                # Clarification 132(2)(a): a control frame's reader wake, its path, and each way's crossing.
                'reader_wake': {'path': ('front+resume' if self.first_resume else 'front') if self.front is not None
                                else 'back', 'first': self.reader_wakes_first, 'resumed_first': self.resumed_first,
                                'control_past_first_read': self.control_past_first_read,
                                'lag_ms': {way: hist.view() for way, hist in self.wake_lag.items()},
                                'resume_ms': {way: hist.view() for way, hist in self.resume_lag.items()}},
                # Clarification 134(2)(ii)-(iii): a launch's new files and directories handed to the log round (made
                # with no sync on the core's thread) and synced there, and each launch's parts by wall time.
                'launch': {'created': {'handed_over': self.created_made, 'synced': self.created_syncs,
                                       'waiting': len(self.created)},
                           'parts_ms': {part: hist.view() for part, hist in sorted(self.launch_ms.items())}},
                'log_bytes': {'file': log_file, 'largest': max(self.log_largest, log_file or 0), 'frames': frames,
                              'frames_written': self.log_frames_written + (frames or 0),
                              'outstanding_frames': (frames - backfill)
                              if frames is not None and backfill is not None else None,
                              'restarts': self.log_restarts},
                'records': {**self.records.view(), 'rederived': self.rederived},
                # Clarification 143: the boundary published for the Reader's acknowledgement fence.
                'boundary': {'mode': 'inline' if self.boundary_inline else 'group', 'generation': self.boundary[0],
                             'bytes': self.boundary[1], 'publications': self.boundary_seq,
                             'errors': self.boundary_errors},
                'watched': watched, 'dirty_files': dirty, 'waiters': len(self.waiters), 'inotify': self.inotify is not None,
                'inotify_overflows': self.overflows, 'commit_seq': self.store.commit_seq, 'durable_seq': self.durable_seq,
                'pragmas': {'synchronous': self.pragmas[0], 'wal_autocheckpoint': self.pragmas[1]},
                'thread_cpu_s': round(self.cpu, 3), 'switch_interval_s': sys.getswitchinterval(),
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
        header (``host.sqlite3-shm``, read only: :func:`_wal_header`, which the Reader's fence reads too)."""
        return _wal_header(self.shm_fd)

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
                window = self.next_window     # the first read-coalescing window to end (clarification 110(5))
                if window is not None:
                    due = min(due, window - now)
                watched = [self.kick_r] + ([self.inotify.fd] if self.inotify is not None else [])
                if due > 0:
                    select.select(watched, [], [], due)
                woke = time.monotonic()     # the split's (clarification 123(1)): the kick's wake, the lock back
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
                self._cycle(woke)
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
    #   comment=One cycle on the Syncer's thread, the tail and the log: a waiting reader whose channel file its one-shot watch (or the 50 ms sweep) found changed is woken when its read-coalescing window ends (queued after the cycle's barrier wake, so a release's writes and a Send's resume never wait behind the cycle's reads: clarification 123(1)), at once when the new bytes hold a turn's result, and at the front of the loop's ready queue, its task resumed first, when they hold a control frame (clarifications 110(5) and 132(2)(a): one read, and its fixed cost, for the frames of a window; a callback request never held behind anything, every other wake in its order); owed channel files (adopted of unknown durability, retired unsynced) are synced in the background; then, for a barrier the last sync did not cover, or at least every 25 ms while commits are pending, the log round: target = commit_seq read BEFORE the dirty host-appended set and a launch's new files and directories (clarification 134(2)(ii)) are taken, those files and the channel files a waiting barrier needs synced in turn (clarification 105; a scratch host's adaptive wave runs a burst's round of four or more at once: 129), then one log sync for every commit through target and any commit made outside the funnels; then one wake of the loop, carrying the cycle's times for the barrier split. A test's hold, set under the Syncer's lock, is re-checked under it here, so a held Syncer begins no cycle (clarification 136).,
    # ]
    def _cycle(self, woke=None):
        with self.lock:
            # Tests' hold, exact (clarification 136): set under this lock, it is seen here even when it came after the
            # thread's own check in _run (in its 1 ms gap), so a held Syncer begins no cycle once the holder has read
            # in_cycle False; a crash imitation's frozen lengths are then the last ones any release relied on.
            if self.hold.is_set():
                return
            self.in_cycle = True
        try:
            self._round(woke)
        finally:
            self.in_cycle = False

    def _cheap(self, began):
        """A cheap syscall's wall time on the Syncer's thread (clarification 123(1)): it takes microseconds itself, so
        the rest is the wait for the interpreter lock back."""
        ms = (time.monotonic() - began) * 1000
        self.cheap_call_ms.add(ms)
        calls = self.calls
        calls[0] += 1
        calls[1] += ms
        if ms > calls[2]:
            calls[2] = ms

    def _round(self, woke=None):
        started_cpu, now = time.thread_time(), time.monotonic()
        cycle, self.calls = self.cycles, [0, 0.0, 0.0, 0, 0.0]
        log_times = (None, None)
        written, overflow = self.inotify.read() if self.inotify is not None else (set(), False)
        sweep = overflow or self.inotify is None or now - self.last_sweep >= SWEEP_SECONDS
        self.overflows += overflow
        with self.lock:
            fired = []
            for wd in written:              # one-shot: each watch is spent by the write it reports
                for entry in self.by_wd.pop(wd, ()):
                    entry.wd = None
                    fired.append(entry)
            if sweep:                       # every waiting reader's file
                candidates = [entry for entry in self.entries.values() if entry.want and not entry.dead]
            else:                           # spent watches, writes found as a watch was armed, windows that ended
                candidates = fired + self.recheck + [entry for entry in self.windowed if entry.due <= now]
            self.recheck = []
            due = list({id(entry): entry for entry in candidates if entry.want and not entry.dead}.values())
            for entry in due:
                entry.busy = True
            owed, self.owed = self.owed[:FIRST_SYNCS], self.owed[FIRST_SYNCS:]
        if sweep:
            self.last_sweep, self.sweeps = now, self.sweeps + 1
        woken, first, held, rearm, later = [], [], [], [], []
        try:
            for entry in due:
                began = time.monotonic()
                size = os.fstat(entry.fd).st_size
                self._cheap(began)
                if size == entry.seen:
                    if entry.wd is None:
                        rearm.append(entry)  # a spent watch whose write changed nothing it waits for
                elif (why := self._wake_now(entry, size, now)):
                    # grown (or shorter than its checkpoint: its read says so); a control frame's wake goes to the
                    # front of the loop's queue (clarification 132(2)(a)), a window that simply ended is woken after
                    # this cycle's barrier wake (clarification 123(1)), a turn's end and the rest at once, in order
                    if why == 'control' and self.front is not None:
                        first.append(entry)
                    else:
                        (later if why == 'window' else woken).append(entry)
                else:
                    held.append((entry, size))  # in its window: woken when it ends, or at a control frame
                    if entry.wd is None:
                        rearm.append(entry)
        finally:
            with self.lock:
                for entry in due:
                    entry.busy = False
                for entry in (*first, *woken, *later):
                    entry.want, entry.due = False, None
                    self.windowed.discard(entry)
                for entry, size in held:
                    entry.peeked = max(entry.peeked, size)
                    if entry.due is None:
                        entry.due = now + self.coalesce
                        self.windowed.add(entry)
                        self.windows += 1
        for entry in rearm:
            self._arm(entry)
            try:
                size = os.fstat(entry.fd).st_size if entry.fd is not None else None
            except OSError:
                continue
            if size is not None and size != (entry.peeked if entry.due is not None else entry.seen):
                with self.lock:
                    if entry.want:
                        self.recheck.append(entry)  # written as its watch was armed: the next cycle looks at it
        with self.lock:
            self.next_window = min((entry.due for entry in self.windowed), default=None)
            again = bool(self.recheck)
        if again:
            self._kick()
        if first or woken or later:
            if sweep:
                self.wakes_by_sweep += len(first) + len(woken) + len(later)
            else:
                self.wakes_by_watch += len(first) + len(woken) + len(later)
            self.wake_burst.add(len(first) + len(woken) + len(later))
        if first:   # clarification 132(2)(a): a control request is never held behind the loop's queue
            self._schedule_first(first, now)
        if woken:
            self.loop.call_soon_threadsafe(self._woken, woken, now)
        if owed:
            self.first_syncs += self._sync_paths(owed)
        frames, _, page, change, salt = self._shm()
        pending = self.store.commit_seq > self.durable_seq or (change is not None and change != self.synced_change)
        waiters = list(self.waiters)
        with self.lock:
            prepared, self.prepared = self.prepared, []
        unmet = self._unmet(waiters, prepared)
        # A waiter the last log sync already covered is only waiting for the loop's wake: no second sync for it. A
        # decided input's commit (wanted, clarification 121) is synced now, before its writer's barrier asks.
        waiting = bool(unmet) or max(max((waiter[0] for waiter in waiters), default=0), self.wanted) > self.durable_seq
        synced = False
        if waiting or (pending and now - self.last_log >= LOG_IDLE_SECONDS):
            log_times = self._log_round(unmet)
            synced = True
        self.cycles += 1
        self.last_cycle = time.monotonic()
        self.ring[cycle % RING] = (cycle, now, self.last_cycle)
        self.cpu += time.thread_time() - started_cpu
        if synced and self.waiters:
            info = (cycle, woke, now, *log_times, time.monotonic(), self.calls)  # the split's (clarification 123(1))
            self._schedule_wake(self.durable_seq, info)  # the front of the loop's queue (clarification 127)
        if later:   # behind the barrier wake: the release (its writes, a Send's resume) runs before this cycle's reads
            self.loop.call_soon_threadsafe(self._woken, later, now)

    def _wave(self, fds, paths):
        """Clarifications 123(1) and 129, the adaptive wave: a log round's file syncs, the host files' (open
        descriptors) and the channel files' (``(key, path)``) a waiting barrier needs, one after another on this thread
        by default (``WAVE_WIDTH`` 1, no pool: a wave cost B2 about 20 ms at p99 over W1). With a scratch host's wave
        wider than one, fewer than ``self.wave_from`` still run in turn (two or three syncs in flight each ran about 3.4
        times slower on this device), and a burst's round, at least ``self.wave_from`` (a burst of answers or Sends
        dirties a ``stdin.bin`` each and needs its session's channel file), runs as one wave on the Syncer's pool, at
        most ``self.wave`` at once (R2.4: several at once), so it lasts about its waves' slowest syncs rather than the
        sum of them all. The log's sync follows either way (files before the log). Each sync's wall time is kept, and each
        way's rounds, files and wall time; a channel file's length is recorded as durable, a gone one needs nothing
        more. Answers the errors (none: all durable)."""
        jobs = [(_fsync_fd, fd) for fd in fds] + [(_fsync_channel, path) for _, path in paths]
        if not jobs:
            return []
        self.wave_width.add(len(jobs))
        began = time.monotonic()
        if len(jobs) == 1 or len(jobs) < self.wave_from or self.pool is None:
            way, results = 'serial', [_job(job) for job in jobs]
        else:
            way, results = 'wave', list(self.pool.map(_job, jobs))
        ms = (time.monotonic() - began) * 1000
        for ways in (self.wave_ways[way], self.wave_sizes[way].setdefault(_size_class(len(jobs)), [0, 0, 0.0])):
            ways[0] += 1
            ways[1] += len(jobs)
            ways[2] += ms
        errors, calls, synced = [], self.calls, 0
        for ms, _, error in results:
            self.fsync_call_ms.add(ms)
            calls[3] += 1
            calls[4] += ms
            if error is not None:
                errors.append(error)
        with self.lock:
            for (key, _), (_, size, error) in zip(paths, results[len(fds):]):
                if error is not None:
                    continue
                if size is None:
                    self.gone.add(key)
                else:
                    self.durable_files[key] = max(self.durable_files.get(key, 0), size)
                    synced += 1
        self.raw_syncs += synced
        self.channel_syncs += synced
        return errors

    def _sync_fds(self, fds):
        """Sync each descriptor in turn, each one's wall time kept (clarification 123(1)); answer the errors (none:
        all durable)."""
        errors, calls = [], self.calls
        for fd in fds:
            began = time.monotonic()
            try:
                os.fsync(fd)
            except OSError as error:
                errors.append(error)
            ms = (time.monotonic() - began) * 1000
            self.fsync_call_ms.add(ms)
            calls[3] += 1
            calls[4] += ms
        return errors

    # @beacon[
    #   id=opc@Syncer._log_round,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=On the Syncer thread capture the commit target before taking dirty raw and launch files, sync those and required channels, then WAL once; only successful coverage advances durable_seq and the Reader boundary. Failed rounds return unsynced obligations to their shared owner.,
    # ]
    def _log_round(self, unmet=()):
        """Target first, then the host-appended files dirtied for it, a launch's new files and directories handed over
        for it (clarification 134(2)(ii): synced, never given a durable length) and the channel files waiting barriers
        need (clarification 105), in turn or, for a burst's round, as one wave (:meth:`_wave`, clarification 129), then
        the log: every commit through ``target``.
        While its syncs run the core's checkpoint
        tail waits, and a slow round makes it wait a while longer (clarification 110(3)). Answers when it read its
        target and when every sync was done, and times its phases and syscalls (clarification 123(1)). The files it
        took are :meth:`_owned`: a failed round (a sync's error result, or an escaping exception) gives them back
        before ``raw_lock`` is released, so a settle or inline sync waiting on it finds them (R2 leg 13)."""
        with self.raw_lock:
            target = self.store.commit_seq
            read_at = time.monotonic()
            # Clarification 143: where the log stands before the dirty set is taken. Every frame through it was committed
            # first, its host-appended bytes already in that set, so once this round's log sync is done it is the
            # boundary a Reader may answer through (the later sample below may name frames whose files it did not take).
            boundary = self._shm()
            with self._owned() as taken:    # R2 leg 13 (WorkOrder [ap:NXP6NK] §1): owned until synced or given back
                files, created = taken.files, taken.created
                opened = []                 # (path, descriptor, its length before the sync)
                made = []                   # a launch's new files and directories: their descriptors
                began = None
                try:
                    for path in files:
                        try:
                            fd = os.open(path, os.O_RDONLY)
                        except FileNotFoundError:
                            continue
                        opened.append((path, fd, os.fstat(fd).st_size))
                    for path in created:
                        try:
                            made.append(os.open(path, os.O_RDONLY))
                        except FileNotFoundError:
                            continue        # gone (a failed launch's, or forgotten): nothing left to make durable
                    frames, _, page, change, salt = self._shm()
                    self.log_syncing, began = True, time.monotonic()
                    errors = self._wave([fd for _, fd, _ in opened] + made, unmet)  # host and channel files (123(1))
                    files_at = time.monotonic()
                    if unmet:
                        self.channel_ms.add((files_at - began) * 1000)  # the wave that synced them
                    if not errors:
                        errors = self._sync_fds([self.log_fd])
                finally:
                    self.log_syncing = False
                    if began is not None:
                        ended = time.monotonic()
                        self.log_round_ms.add((ended - began) * 1000)
                        if (ended - began) * 1000 > TAIL_SLOW_MS:
                            self.tail_quiet_until = max(self.tail_quiet_until, ended + TAIL_QUIET_SECONDS)
                    for _, fd, _ in opened:
                        os.close(fd)
                    for fd in made:
                        os.close(fd)
                if errors:
                    raise errors[0]         # its files given back by _owned first, raw_lock still held
                taken.synced = True
        parts = self.round_parts
        parts[0] += 1
        parts[1] += (began - read_at) * 1000
        parts[2] += (files_at - began) * 1000
        parts[3] += (ended - files_at) * 1000
        self.file_syncs += len(opened)
        self.created_syncs += len(made)
        self.log_syncs += 1
        with self.lock:
            self.durable_files.update((self._key(path), size) for path, _, size in opened)
            self.durable_seq = max(self.durable_seq, target)
            if frames is not None:
                self._wal(_generation(salt), 32 + frames * (page + 24))
        self._publish(*_position(boundary[0], boundary[2], boundary[4]))  # clarification 143: its sync is done
        self.synced_change = change
        self.last_log = time.monotonic()
        if salt is not None and self.salt is not None and salt != self.salt:
            self.log_restarts += 1          # the log restarted since the last log round
        self.salt = salt if salt is not None else self.salt
        try:
            began = time.monotonic()
            self.log_largest = max(self.log_largest, os.fstat(self.log_fd).st_size)
            self._cheap(began)
        except OSError:
            pass
        return read_at, ended

    # @beacon[
    #   id=opc@Syncer._checkpoints,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Copy WAL frames with PASSIVE checkpoints on a separate FULL-synchronous connection, while the core handles the final tail. This makes WAL space reusable and publishes OS file truncation after incremental_vacuum once held readers release snapshots; it neither deletes logical records nor VACUUMs the main database.,
    # ]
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
