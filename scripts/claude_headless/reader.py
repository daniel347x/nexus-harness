"""The Reader (contract rev 1 [ap:HHYXMF] §6, §7; line B): reads in a separate process, so a read can never stall an
agent. It is forked from the core's own code, holds no session, lock or write, and can die, freeze or drown without
the core noticing more than a refused hand-off.

The processes share the host's command line, each with its own ``comm``:

- **the core** (``claude_host.py serve``), the only writer. Its front door (``frontdoor.py``) hands a Reader verb's
  connection here with one non-blocking ``send_fds`` and never waits on it (:class:`ReaderLink`);
- **the fork parent** (``claude-forker``), forked by :func:`fork_parent` in ``claude_host.py serve`` before
  ``Host(...)``, while the process is single-threaded and holds no store, session lock or FIFO. It keeps the modules
  imported by then, which are the core's code as it started (scripts on disk move ahead of a running host), and forks
  every Reader process on the core's request (:func:`_fork_parent_loop`);
- **the Reader**, several processes, because no two query workers may share an interpreter (contract §6 as amended by
  DECISION [ap:SH1LT7]: 16 query threads in one process convoyed on the interpreter lock row by row):

  - **the front** (``claude-reader``, ``health.reader.pid``): one thread, one loop, no reads of its own. It takes the
    hand-offs and keeps every caller's connection: the queue of 256 and its ``busy``, the non-blocking senders, the
    held callers and the one ``data_version`` watcher, its status messages to the core (:class:`_Reader`);
  - **N query processes** (``claude-rq-0`` …; ``QUERY_PROCESSES``, 4, a scratch host's from
    ``CLAUDE_HOST_READER_QUERIES``) and **the bulk process** (``claude-rbulk``, ``inventory by all``): each exactly one
    worker, single-threaded, with its own read-only, autocommit, ``query_only`` connection and the 200 ms
    ``StatementBudget`` cut (:func:`_worker_main`). The front gives each one request at a time over its own socket
    pair, which the core hands both ends of (:meth:`ReaderLink.broker`), and sends the bytes it answers.

  Every one answers by the core's own functions (``Host.dispatch`` and the row pages, ``Store``'s reads, the
  Catalog's questions) on a read-only stand-in, never by a copy of them. Each is the core's child link
  (:class:`ChildLink`), restarted with its own backoff; a query process that stops, freezes or crashes costs only the
  request it holds (``ReaderUnavailable`` to that caller), never the others or the core.
- **the door** (``claude-door``; DECISION [ap:QEPPTB]; ``frontdoor.door_main``, the core's side :class:`DoorLink`):
  on while the Reader is, it accepts beside the core on the one listening socket, hands Reader verbs straight to the
  front over a channel the core brokers and passes every other verb to the core with its packet read. It holds no
  store; its numbers are a page of shared memory (:class:`DoorPage`) the core reads at any moment. A scratch host
  runs the Reader without it with ``CLAUDE_HOST_READER_DOOR=off``. At the core's end-of-file the fork parent kills at
  once, by its pidfd, every door still there, a replaced one too (a frozen one cannot close the listener itself).

Every child exits on end-of-file from the core (a warm restart ends in ``os._exit`` and never runs ``serve``'s stops),
and the core never signals one. The fork parent owns each child it forks by its pidfd until it has reaped it, whatever
the core's links did meanwhile (the Reader off and on, a child replaced; Audit 3 F1, clarification 142): at the core's
end it kills every door at once, lets every other child end by itself, and kills one still there after ``END_GRACE``
(a frozen one cannot see that end), so no process of a gone core keeps the public listener or a read snapshot
(:class:`_Children`). A host built in-process with no fork parent (most of the test suite) attaches nothing: no front
door, no Reader, no ``health`` key; it behaves exactly as before. A fork parent that could not be forked leaves the
host running without a Reader, and ``health.reader`` says ``failed`` with the error, never an absent key.

The Catalog's verbs (``list``, ``state``, ``program_activity``, the six questions) are handed off only while the core's
Catalog serves (every record has its card), with the core's own ``Cards.context()`` at that moment: its wall clock,
its settled-age clock and its cursor scope. The Reader answers them by ``Cards.answer`` itself on its read-only
connection, so its bytes are the core's.

Where each answered request's time goes, from the front door's ``take`` to its caller hanging up, is timed by stage
(``STAGES``) into per-kind histograms, ``health.reader.stages``; a scratch host can also trace each request's stamps
(``CLAUDE_HOST_READER_TRACE``).
"""
import asyncio
import bisect
import collections
import importlib
import json
import mmap
import os
from pathlib import Path
import pkgutil
import select
import selectors
import signal
import socket
import sqlite3
import struct
import sys
import threading
import time
import traceback
from urllib.parse import quote

from session_card import WRITER_STALL_MS

from . import agy_delivery  # noqa: F401 — preloaded before fork for _NoDiskImport Reader workers
from . import agy_reads
from . import catalog
from . import host as _host  # host.py imports this module; Host is read at run time, never at import
from . import metrics
from .catalog.cards import Cards
from .store import Store
from .errors import OPERATION_FAILED, failure_envelope
from .wire import write_packet

# The verb table, fixed by §6. Everything else (every verb that changes anything, health, context_status and
# get_context_usage, control_receipt, tool_snapshot, the observation family, account_status) stays on
# the core.
QUESTIONS = frozenset(('session', 'live', 'inventory', 'changes', 'quota', 'seat_facts'))
READER_VERBS = QUESTIONS | frozenset((
    'list', 'state', 'program_activity', 'receipt', 'permission_receipt', 'replay', 'subscribe', 'raw', 'raw_frames',
    'rows', 'rows_changed', 'row_witnesses', 'row_diagnostics', 'incidents', 'incident', 'recoveries', 'quota_checks',
    'working_store_status'))
# Answered from the Catalog's cards (§2: the live fields ride on them): handed off only once a Catalog is attached.
CATALOG_VERBS = QUESTIONS | frozenset(('list', 'state', 'program_activity'))
# Part 1 R4 ([ap:NQ6Z23] §6 R4): the stored Neon reads, answered by agy_reads.answer on a worker's read-only connection.
NEON_READER_OPERATIONS = frozenset((
    'state', 'card', 'list', 'changes', 'select', 'inputs', 'events', 'tool_step', 'turn_reply', 'receipt', 'resolve',
    'delivery', 'export_original'))


# @beacon[
#   id=opc-host-core@reader.reader_bound,
#   slice_labels=opc-host-core,
#   kind=ast,
#   comment=The one routing predicate of the front door, the door and the Reader's admission: a Reader verb, or an antigravity stored read (NEON_READER_OPERATIONS, or context without a binding); every mutation and native boundary stays on the core, and a 'method' that is not a string (a dict, a list, a number, None) is never any verb and answers False without a membership test that could raise.,
# ]
def reader_bound(packet):
    """Whether ``packet`` is the Reader's to answer (P1 [ap:NQ6Z23] §6 R4): a Reader verb (``READER_VERBS``), or
    ``antigravity`` with a stored ``operation`` (``NEON_READER_OPERATIONS``) or ``context`` without a ``binding``.
    ``FrontDoor.route``, the door's ``_route`` and the Reader's ``_admit`` ask this and nothing else."""
    method = packet.get('method') if isinstance(packet, dict) else None
    if not isinstance(method, str):
        return False  # never a membership test on an unhashable method: a dict method is no verb at all
    if method in READER_VERBS:
        return True
    params = packet.get('params') if method == 'antigravity' else None
    if not isinstance(params, dict) or not isinstance(params.get('operation'), str):
        return False
    operation = params['operation']
    return operation in NEON_READER_OPERATIONS or (operation == 'context' and 'binding' not in params)

QUEUE_MAX = 256            # connections waiting for a worker; beyond it the Reader answers ReaderUnavailable: busy
# §6 as amended (DECISION [ap:SH1LT7]): no two query workers share an interpreter. N query processes of one worker
# each, N sized by line F's sweep at the B10 mix (health.reader.query_processes); the bulk worker alone in its own.
QUERY_PROCESSES = 4        # line F's reader sweep (leg 3): per-answer CPU flat 1 to 50 callers; 8 gained nothing
QUERY_WORKERS, BULK_WORKERS = 1, 1   # per query process, and the one bulk process: never two in one interpreter
QUERIES_ENV = 'CLAUDE_HOST_READER_QUERIES'   # a scratch host's (the rig's) N, read once when the fork parent forks
QUERIES_MAX = 64
HELD_MAX = 1024            # callers held at once (subscribe beyond it: busy; wait beyond it: answered at once)
FENCED_MAX = 128           # P1 R8: fenced answers held in the front (outside HELD_MAX); beyond it answers busy
# §6's cut, on every worker: 200 ms of one statement's own SQLite work: measured here at about 34,000 VM steps per ms on the unindexed sort the
# questions refuse to run (row_diagnostics over 300,000 rows), so the cut is 7 million steps; an indexed page of 500
# large rows takes about 2,000.
STATEMENT_STEPS = 7_000_000
PROGRESS_STEPS = 100_000   # SQLite VM steps between two counts (each count takes the interpreter lock once)
SLOW_CALLER = 30.0         # a caller that stops reading (or sits idle after its reply) is dropped after this
WATCH_EVERY = 0.02         # PRAGMA data_version while anyone is held
REASK_EVERY = 0.05         # held callers are re-asked at most 20 times a second
IN_FLIGHT_MAX = 256        # hand-offs not yet taken off the Reader's socket; beyond it the core refuses at once
INLINE_MAX = 64 * 1024     # a larger request rides beside the connection in a memfd
START_BOUND = 5.0          # serve's start waits at most this long for a Reader that takes hand-offs
BACKOFF_FIRST, BACKOFF_MAX, BACKOFF_RESET = 1.0, 30.0, 60.0
EXIT_GRACE = 1.0           # on the core's end-of-file: in-flight answers get this long, held callers are dropped
# The fork parent's wait at the core's end for its children to end by themselves (each needs at most EXIT_GRACE once
# it has seen that end); one still there then cannot see it (frozen) and is killed by its pidfd (clarification 142).
END_GRACE = 2 * EXIT_GRACE
STATUS_EVERY = 0.25
WORKER_STATUS_EVERY = 1.0  # a query process's own numbers (answered, CPU, memory) to the core
WAKE_STALE = 1.0           # a wake its query process has not answered by then is given to another one
READ_BUSY_TIMEOUT = 0.05   # SQLite busy wait inside a statement: never longer than its cut
# Where a read's time goes (line B leg 4, [ap:BQKQDF] 131): every answered request's stages, per kind (its verb;
# ``inventory_all`` on the bulk process), as fixed-bucket histograms in health.reader.stages, cumulative since this
# core started (an ended front's kept). Each stage is one stretch of one request's path, on one machine clock:
#   door        the core's front door, take() to the hand-off's send (routing, a Catalog verb's flush and context)
#   flush       of door, the core's pending card touches written (cards.flush(), Catalog verbs only)
#   transit     the hand-off sent, until the front took it off its socket
#   queue       the front's queue, until a query process was given it
#   to_worker   the give, until the query process read it
#   run         the query process's own work: the read, the answer, its reply bytes
#   from_worker its reply, until the front read it
#   send        the front writing the reply into the caller's socket (a reply larger than the socket waits on the
#               caller reading)
#   drain       the last byte written, until the caller hung up (it read, parsed and closed: its receive)
#   answer      take() until the reply's last byte was written: the host's own time for the request, door to send
#   total       take() until the caller hung up (answer, then drain)
# What no host stamp sees: the caller's connect until take() (the core's accept and its first packet on its loop),
# and the caller's own work after its close; a caller's probe measures those. A held request (subscribe, since and
# wait) is counted in ``held``, never timed: it waits on purpose.
STAGE_BOUNDS_MS = (0.25, 0.5, 1, 2, 3, 5, 7, 10, 15, 20, 30, 50, 70, 100, 150, 200, 300, 500, 1000, 2000, 5000, 10000)
STAGES = ('door', 'flush', 'transit', 'queue', 'to_worker', 'run', 'from_worker', 'send', 'drain', 'answer', 'total')
STAGES_EVERY = 1.0         # the front's histograms to the core at most once a second
STAGE_KINDS = 64           # distinct kinds timed; the rest under '(other)'
TRACE_ENV = 'CLAUDE_HOST_READER_TRACE'  # a scratch host's per-request trace directory (the rig's runs); never set live
# The door (DECISION [ap:QEPPTB]): one more child of the fork parent, on while the Reader is.
DOOR_ENV = 'CLAUDE_HOST_READER_DOOR'    # a scratch host's 'off': the Reader without its door (the core accepts alone)
DOOR_ENTRY = __name__.rpartition('.')[0] + '.frontdoor:door_main'
DOOR_LOOK_EVERY = 0.1                    # the core tells its door when its Catalog's serving state moved
PAGE_FIELDS = ('accepted', 'to_reader', 'to_core', 'held', 'refused_not_running', 'refused_not_answering',
               'refused_one_request', 'dropped', 'late', 'listening', 'in_flight', 'beat_ms', 'cpu_ms', 'rss_kb')
PAGE_BYTES = 4096
_PAGE_AT = {field: 8 * index for index, field in enumerate(PAGE_FIELDS)}

ONE_REQUEST = {'ok': False, 'error': 'ValueError', 'message': 'one request per connection', 'code': OPERATION_FAILED}
OVERSIZE = {'ok': False, 'error': 'oversize_response', 'message': 'response exceeds 64 MiB; read raw records in slices',
            'code': OPERATION_FAILED}


def unavailable(message):
    """The refusal a required client retries and an observer reports as a host gap. Keeps its exact 3-key
    wire shape (Contract C §1, amended [ap:S1WYLR]) so old readers and key-set checks keep working while
    new decoders map it to code ``reader_unavailable``. Its message never says "cursor" or "gap"."""
    return {'ok': False, 'error': 'ReaderUnavailable', 'message': message}


class StatementCut(RuntimeError):
    """One statement ran past its 200 ms cut; the reply says so, and nothing is retried for the caller."""


def envelope(error):
    """The core's error reply, exactly as ``Host.connection`` builds it (Contract C §1, [ap:S1WYLR]):
    legacy exception type name and public message plus semantic ``code`` and optional ``extra``."""
    return failure_envelope(error)


class _Collect:
    def __init__(self):
        self.parts = []

    def write(self, data):
        self.parts.append(data)

    async def drain(self):
        return None


def frame(value):
    """One reply's bytes by the core's own ``wire.write_packet`` (its encoding and its 64 MiB check: ValueError)."""
    sink = _Collect()
    work = write_packet(sink, value)
    try:
        work.send(None)
    except StopIteration:
        return b''.join(sink.parts)
    work.close()
    raise RuntimeError('write_packet waited on a collector')


def reply_bytes(response):
    """What the core writes for ``response``: its frame, or the oversize refusal when it exceeds the IPC limit."""
    try:
        return frame(response)
    except ValueError:
        return frame(OVERSIZE)


def _pack(header, payload=b''):
    """One message between the front and a query process: a JSON header and raw payload bytes (a request's text, or
    a reply's frame), inline in one datagram, or in a memfd beside it when larger than a datagram carries."""
    head = json.dumps(header, ensure_ascii=True, separators=(',', ':')).encode('ascii')
    if 5 + len(head) + len(payload) <= INLINE_MAX:
        return b'I' + struct.pack('!I', len(head)) + head + payload, []
    memfd = os.memfd_create('claude-reader-message', os.MFD_CLOEXEC)
    try:
        for part in (struct.pack('!I', len(head)), head, payload):
            view = memoryview(part)
            while view:
                view = view[os.write(memfd, view):]
        os.lseek(memfd, 0, os.SEEK_SET)
    except BaseException:
        os.close(memfd)
        raise
    return b'F', [memfd]


def _unpack(data, fds):
    """``(header, payload)`` of one :func:`_pack` message; every descriptor that came with it is closed."""
    try:
        if data[:1] == b'F' and fds:
            with os.fdopen(fds.pop(0), 'rb') as body:
                data = b'F' + body.read()
    finally:
        for fd in fds:
            os.close(fd)
    view = memoryview(data)[1:]
    length = struct.unpack('!I', view[:4])[0]
    return json.loads(bytes(view[4:4 + length])), view[4 + length:]


class DoorPage:
    """The door's numbers in one page of shared memory (DECISION [ap:QEPPTB]): a memfd the core makes for each door
    and maps too (``fd``; None: a private page). One writer, the door, as it goes: one 64-bit integer per field of
    ``PAGE_FIELDS``. The core reads it for ``health`` at any moment, exactly, and once its door has ended reads what
    that door still held (``stranded``). No message per connection, and nothing the core waits on."""

    def __init__(self, fd):
        self.map = mmap.mmap(-1 if fd is None else fd, PAGE_BYTES)

    def add(self, field, n=1):
        at = _PAGE_AT[field]
        struct.pack_into('<q', self.map, at, struct.unpack_from('<q', self.map, at)[0] + n)

    def set(self, field, value):
        struct.pack_into('<q', self.map, _PAGE_AT[field], int(value))

    def read(self):
        return dict(zip(PAGE_FIELDS, struct.unpack_from(f'<{len(PAGE_FIELDS)}q', self.map, 0)))

    def close(self):
        self.map.close()


# @beacon[
#   id=opc@reader.CorePage,
#   slice_labels=opc-host-core,
#   kind=ast,
#   comment=The core's one memory-only tick page, written at serve and each measure_loop_lag wake and handed by descriptor to every Reader child; readers compute writer age locally without a store write or a wait on the core.,
# ]
class CorePage:
    """P2 §3.6's three 64-bit fields in one memfd: tick_mono_ns, tick_wall_ms and ticks.

    The core creates it at serve. A child maps a handed descriptor read-only; either object owns its own descriptor.
    The monotonic stamp is one aligned 64-bit field. Wall time and count are observations, never a clock for age.
    """
    fields = ('tick_mono_ns', 'tick_wall_ms', 'ticks')

    def __init__(self, fd=None):
        self.fd = os.memfd_create('claude-core-page', os.MFD_CLOEXEC) if fd is None else os.dup(fd)
        try:
            if fd is None:
                os.ftruncate(self.fd, PAGE_BYTES)
            self.map = mmap.mmap(self.fd, PAGE_BYTES, access=mmap.ACCESS_WRITE if fd is None else mmap.ACCESS_READ)
        except BaseException:
            os.close(self.fd)
            raise

    def write(self, *, tick_mono_ns=None, tick_wall_ms=None):
        mono = time.monotonic_ns() if tick_mono_ns is None else tick_mono_ns
        wall = time.time_ns() // 1_000_000 if tick_wall_ms is None else tick_wall_ms
        ticks = struct.unpack_from('<Q', self.map, 16)[0] + 1
        struct.pack_into('<Q', self.map, 0, mono)
        struct.pack_into('<Q', self.map, 8, wall)
        struct.pack_into('<Q', self.map, 16, ticks)

    def read(self):
        return dict(zip(self.fields, struct.unpack_from('<3Q', self.map, 0)))

    def writer(self, kind, *, now_ns=None):
        tick = struct.unpack_from('<Q', self.map, 0)[0]
        now = time.monotonic_ns() if now_ns is None else now_ns
        age = max(0, now - tick) / 1_000_000
        return {'tick_age_ms': age, 'stalled': age > WRITER_STALL_MS[kind]}

    def close(self):
        self.map.close()
        os.close(self.fd)


def _usage():
    """This process's own CPU seconds (every thread) and resident memory, for its status to the core."""
    try:
        with open('/proc/self/statm') as statm:
            resident = int(statm.read().split()[1])
        rss = round(resident * os.sysconf('SC_PAGE_SIZE') / 1048576, 1)
    except (OSError, ValueError, IndexError):
        rss = None
    return {'cpu_s': round(time.process_time(), 3), 'rss_mb': rss}


class _Stages:
    """The front's stage histograms: per kind, one count list per stage of ``STAGES``, bucket ``i`` holding the
    times of at most ``STAGE_BOUNDS_MS[i]`` and the last one the rest (one bisect a stage: cheap enough to leave on)."""
    __slots__ = ('by_kind', 'answers', 'held')

    def __init__(self):
        self.by_kind, self.answers, self.held = {}, 0, 0

    def add(self, kind, values):
        rows = self.by_kind.get(kind)
        if rows is None:
            kind = kind if len(self.by_kind) < STAGE_KINDS else '(other)'
            rows = self.by_kind.setdefault(kind, [[0] * (len(STAGE_BOUNDS_MS) + 1) for _ in STAGES])
        for row, stage in zip(rows, STAGES):
            value = values.get(stage)
            if value is not None:
                row[bisect.bisect_left(STAGE_BOUNDS_MS, value)] += 1
        self.answers += 1

    def view(self):
        """``{answers, held, by_kind: {kind: {stage: counts}}}``, each count list without its trailing zeros."""
        def trimmed(row):
            end = len(row)
            while end and not row[end - 1]:
                end -= 1
            return row[:end]
        return {'answers': self.answers, 'held': self.held,
                'by_kind': {kind: {stage: trimmed(row) for stage, row in zip(STAGES, rows) if any(row)}
                            for kind, rows in self.by_kind.items()}}


def stage_merge(*views):
    """The sum of stage views (``_Stages.view()`` shapes; None skipped): an ended front's and the current one's."""
    answers, held, by_kind = 0, 0, {}
    for view in views:
        if not isinstance(view, dict):
            continue
        answers += int(view.get('answers') or 0)
        held += int(view.get('held') or 0)
        for kind, stages in (view.get('by_kind') or {}).items():
            into = by_kind.setdefault(kind, {})
            for stage, counts in stages.items():
                row = into.setdefault(stage, [])
                row.extend([0] * (len(counts) - len(row)))
                for index, count in enumerate(counts):
                    row[index] += count
    return {'answers': answers, 'held': held, 'by_kind': by_kind}


def verbs_merge(*maps):
    """The sum of per-operation (or per-caller) maps (``VerbCounters.view_map`` shapes; None skipped): an ended
    front's and the current one's, each entry today's per-verb fields recomputed from the summed counts, at most
    ``metrics.MAP_KEYS`` keys (the rest under ``(other)``)."""
    summed = {}
    for table in maps:
        for key, row in (table or {}).items():
            if key not in summed and len(summed) >= metrics.MAP_KEYS - 1:
                key = '(other)'
            into = summed.setdefault(key, {'count': 0, 'errors': 0, 'lost_replies': 0, 'total_ms': 0.0,
                                           'max_ms': 0.0, 'reply_max_bytes': 0, 'reply_total_bytes': 0,
                                           'buckets': [0] * (len(metrics.BUCKETS_MS) + 1)})
            for field in ('count', 'errors', 'lost_replies', 'total_ms', 'reply_total_bytes'):
                into[field] += row.get(field) or 0
            for field in ('max_ms', 'reply_max_bytes'):
                into[field] = max(into[field], row.get(field) or 0)
            for index, count in enumerate((row.get('buckets') or [])[:len(into['buckets'])]):
                into['buckets'][index] += count
    rows = {}
    for key, into in summed.items():
        rows[key] = {'verb': key, 'count': into['count'], 'errors': into['errors'],
                     'lost_replies': into['lost_replies'], 'total_ms': round(into['total_ms'], 3),
                     'mean_ms': round(into['total_ms'] / into['count'], 3) if into['count'] else None,
                     'max_ms': round(into['max_ms'], 3), 'p50_ms': metrics.bucket_p(into['buckets'], .5),
                     'p99_ms': metrics.bucket_p(into['buckets'], .99), 'reply_max_bytes': into['reply_max_bytes'],
                     'reply_total_bytes': into['reply_total_bytes'], 'buckets': into['buckets']}
    return dict(sorted(rows.items(), key=lambda item: (-item[1]['total_ms'], item[0])))


def stage_summary(stages, before=None, fractions=(0.5, 0.99)):
    """Per kind and stage of ``stages`` (``health.reader.stages``), or of what it gained since ``before`` (an earlier
    one: a phase's own requests): ``{n, p50, p99}``, each fraction the upper bound in ms of the bucket holding it
    (``'>10000'`` beyond the last). For reports: the host never reads it."""
    bounds = list((stages or {}).get('bounds_ms') or STAGE_BOUNDS_MS)
    old = (before or {}).get('by_kind') or {}
    out = {}
    for kind, rows in ((stages or {}).get('by_kind') or {}).items():
        for stage, counts in rows.items():
            prior = (old.get(kind) or {}).get(stage) or []
            counts = [count - (prior[index] if index < len(prior) else 0) for index, count in enumerate(counts)]
            total = sum(counts)
            if total <= 0:
                continue
            row = {'n': total}
            for fraction in fractions:
                need, seen = fraction * total, 0
                for index, count in enumerate(counts):
                    seen += count
                    if seen >= need:
                        row[f'p{round(fraction * 100):g}'] = bounds[index] if index < len(bounds) else f'>{bounds[-1]}'
                        break
            out.setdefault(kind, {})[stage] = row
    return out


class _Trace:
    """A scratch host's per-request trace (``CLAUDE_HOST_READER_TRACE``, the rig's runs; never set live): one JSON line
    per answered or held request with its every stamp on the machine's monotonic clock and its caller's pid, so a
    caller's own probe can be matched to it. Buffered; written out on the front's tick and at its end."""

    def __init__(self, directory):
        self.file = open(os.path.join(directory, f'front-{os.getpid()}.jsonl'), 'a', buffering=1 << 16)
        self.write({'front_pid': os.getpid(), 'wall_minus_monotonic': time.time() - time.monotonic()})

    def write(self, entry):
        try:
            self.file.write(json.dumps(entry, separators=(',', ':')) + '\n')
        except (OSError, ValueError):
            pass

    def flush(self):
        try:
            self.file.flush()
        except (OSError, ValueError):
            pass


def _report(what):
    try:
        print(f'{time.strftime("%Y-%m-%dT%H:%M:%S%z")} Claude host Reader: {what} (pid {os.getpid()})\n'
              f'{traceback.format_exc()}', file=sys.stderr, flush=True)
    except Exception:
        pass


def _set_comm(name):
    try:
        with open('/proc/self/comm', 'w') as comm:
            comm.write(name)
    except OSError:
        pass


def _keep_only(keep):
    """Close every inherited descriptor but ``keep``: a child must never hold the host lock, a socket's other end or an
    earlier Reader's, so the core's exit is everyone's end-of-file. Close, never unlock: the host lock's open-file
    description is the core's own."""
    for name in os.listdir('/proc/self/fd'):
        fd = int(name)
        if fd not in keep:
            try:
                os.close(fd)
            except OSError:
                pass


# ------------------------------------------------------------------------------------------------- the fork parent

class _ForkParent:
    """The core's handle on its fork parent: pid, the core's end of the control socket, the start override, the
    Reader's number of query processes, and the children it keeps (the Reader's processes, and item 69's second
    kind): each reply reaches the asking link by its token."""
    def __init__(self, pid, control, mode, queries=QUERY_PROCESSES, door=True):
        self.pid, self.control, self.mode, self.queries, self.door = pid, control, mode, queries, door
        self.claimed, self.alive = False, True
        self.loop, self.token, self.waiting, self.children = None, 0, {}, set()

    def listen(self, loop):
        if self.loop is None and self.alive:
            self.loop = loop
            loop.add_reader(self.control.fileno(), self._replies)

    def spawn(self, link, entry, comm, config, fd):
        """Ask for one child, never waiting: the token its reply will carry, or None when the request cannot go. The
        fork parent owns every child it forks until that child has ended, and ends each with the core
        (:class:`_Children`); a link whose child holds the public listening socket (the door) asks for it to be ended
        at once then."""
        if not self.alive:
            return None
        self.token += 1
        fds = [fd]
        page = getattr(link.host, 'core_page', None)
        if page is not None and isinstance(link, (ReaderLink, _WorkerLink, DoorLink)):
            config = {**config, 'core_page': True}
            fds.append(page.fd)
        request = json.dumps({'op': 'spawn', 'token': self.token, 'entry': entry, 'comm': comm, 'config': config,
                              'holds_listener': bool(getattr(link, 'holds_listener', False))}).encode()
        try:
            socket.send_fds(self.control, [request], fds, socket.MSG_DONTWAIT)
        except OSError:
            return None
        self.waiting[self.token] = link
        return self.token

    def _replies(self):
        while True:
            try:
                data = self.control.recv(65536)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                data = b''
            if not data:
                self.close()
                return
            try:
                message = json.loads(data)
            except ValueError:
                continue
            link = self.waiting.pop(message.get('token'), None) if isinstance(message, dict) else None
            if link is not None and link.token == message.get('token'):
                link.parent_said(message)

    def close(self):
        """The fork parent is gone, or this core is done with it: no child can be started again."""
        if not self.alive:
            return
        self.alive = False
        if self.loop is not None:
            try:
                self.loop.remove_reader(self.control.fileno())
            except (ValueError, OSError):
                pass
        try:
            self.control.close()  # the fork parent ends on this end-of-file
        except OSError:
            pass
        for link in list(self.children):
            link.parent_gone()


class _FailedFork:
    """A fork parent that could not be forked this run (no socket pair, no fork): the host runs without a Reader, and
    ``health.reader`` says ``failed`` with this error rather than reading like an older host (ruling 73.3)."""
    alive = False

    def __init__(self, error, mode, queries=QUERY_PROCESSES):
        self.error, self.mode, self.claimed = f'{type(error).__name__}: {error}', mode, False
        self.queries, self.door = queries, False


_REGISTERED = None


def registered():
    """Whether this process started (or tried to start) a fork parent no Host has claimed yet (``claude_host.py
    serve`` and the rig)."""
    return _REGISTERED is not None and not _REGISTERED.claimed


def _preload():
    """Import, before the fork, every module of the host package: a Reader verb's lazy import (the Catalog's own
    modules included) then finds the core's code in memory and never reads a newer one from disk."""
    package = sys.modules[__name__.rpartition('.')[0]]
    for info in pkgutil.walk_packages(package.__path__, package.__name__ + '.'):
        if not info.name.rpartition('.')[2].startswith('test_'):
            importlib.import_module(info.name)


# @beacon[
#   id=opc@reader.fork_parent,
#   slice_labels=opc-claude-restart,opc-runtime-code,opc-host-core,
#   kind=ast,
#   comment=Preloads bound published-snapshot host modules and forks one single-threaded parent before Host opens its store. Later Reader, door and projector children inherit that fixed commit snapshot; descriptor cleanup and no-Reader fallback stay here.,
# ]
def fork_parent(*, host_lock_fd=None, mode=None, queries=None):
    """Fork the fork parent now, before ``Host(...)`` opens the store, adopts locks or starts any thread.

    ``host_lock_fd`` is the inherited host lock the child closes first; ``mode`` (``'on'``/``'off'``) is a scratch
    host's start override of the stored Reader switch; ``queries`` is the Reader's number of query processes (else
    ``CLAUDE_HOST_READER_QUERIES``, else ``QUERY_PROCESSES``). Answers the fork parent's pid. An OSError (no socket
    pair, no fork) is raised after it is registered as a failure: the host then starts without a Reader and says so."""
    global _REGISTERED
    if _REGISTERED is not None:
        raise RuntimeError('this process already started its fork parent')
    if mode not in (None, 'on', 'off'):
        raise ValueError("the Reader's start override is 'on' or 'off'")
    queries = _query_processes(queries)
    if threading.active_count() != 1:
        raise RuntimeError('the fork parent is forked only while the process is single-threaded')
    _preload()
    try:
        core_end, parent_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    except OSError as error:
        _REGISTERED = _FailedFork(error, mode, queries)
        raise
    sys.stdout.flush()
    sys.stderr.flush()  # never written twice
    try:
        pid = os.fork()
    except OSError as error:
        core_end.close()
        parent_end.close()
        _REGISTERED = _FailedFork(error, mode, queries)
        raise
    if pid == 0:
        try:
            core_end.close()
            if host_lock_fd is not None:
                try:
                    os.close(host_lock_fd)  # close, NOT LOCK_UN: unlocking here would unlock the core
                except OSError:
                    pass
            _keep_only({0, 1, 2, parent_end.fileno()})
            _fork_parent_loop(parent_end)
        except BaseException:
            _report('fork parent failed')
        finally:
            os._exit(0)
    parent_end.close()
    core_end.setblocking(False)
    _REGISTERED = _ForkParent(pid, core_end, mode, queries, _door_wanted())
    return pid


def _door_wanted():
    """Whether the Reader runs its door (DECISION [ap:QEPPTB]): yes, unless a scratch host's ``CLAUDE_HOST_READER_DOOR``
    says ``off`` (the rig's or a test's comparison of the core's own accept), read once when the fork parent forks."""
    return os.environ.get(DOOR_ENV, '').strip().lower() not in ('off', '0', 'no', 'false')


def _query_processes(queries):
    """The Reader's N: ``queries`` as given (1 to 64, else ValueError), else a scratch host's
    ``CLAUDE_HOST_READER_QUERIES`` (unreadable: the default, reported, and the host still starts), else
    ``QUERY_PROCESSES``."""
    if queries is not None:
        if type(queries) is not int or not 1 <= queries <= QUERIES_MAX:
            raise ValueError(f'the Reader takes 1 to {QUERIES_MAX} query processes')
        return queries
    given = os.environ.get(QUERIES_ENV)
    if given:
        try:
            value = int(given)
            if 1 <= value <= QUERIES_MAX:
                return value
        except ValueError:
            pass
        print(f'Claude host Reader: {QUERIES_ENV}={given!r} is not 1 to {QUERIES_MAX}; '
              f'{QUERY_PROCESSES} query processes', file=sys.stderr, flush=True)
    return QUERY_PROCESSES


# @beacon[
#   id=opc@reader._Children,
#   slice_labels=opc-claude-restart,
#   kind=ast,
#   comment=The fork parent's ownership of every child it forks (Audit 3 F1, clarification 142): the Reader's front, query and bulk processes, the door, and every reader.child (R1's Projector), each held by its pidfd from its fork until this process reaps it (SIGCHLD at its default, so its pid and pidfd stay that one process's), whatever the core's links did meanwhile (the Reader off and on, a child replaced). At the core's end-of-file every door is killed at once (the public socket free at once), every other child gets END_GRACE to end by itself, one still there (frozen) is killed by its pidfd and named in service.log, and the fork parent ends once all are reaped. It never signals anything but these exact children, and never while the core runs.,
# ]
class _Children:
    """The fork parent's children, each owned by its pidfd from its fork until this process reaps it: the Reader's
    processes (the front, every query process, the bulk one), the door, and every ``reader.child`` (R1's Projector),
    whatever the core's links did meanwhile (the Reader off and on, a child replaced: its link closed, it is still
    owned until it has ended). SIGCHLD stays at its default, so a child that ended is a zombie until :meth:`reap`:
    from its fork to its reap its pid and its pidfd name that one process. Only these are ever signalled, only by
    their pidfds and only once the core is gone (:meth:`end_with_core`): never a native session (the core starts those
    itself), never a process found by its name, never a pid that could have been reused."""

    def __init__(self, poller):
        self.poller = poller
        self.owned = {}  # pidfd -> (pid, comm, door): a door holds the public listening socket

    def own(self, pid, comm, door):
        """Own the child just forked as ``pid`` (not reaped yet, so the pid is still that child's). One that cannot be
        owned is not left running: killed and reaped at once, and False (its link then restarts it, with backoff)."""
        try:
            pidfd = os.pidfd_open(pid)
        except (OSError, AttributeError):
            try:
                os.kill(pid, signal.SIGKILL)  # unreaped: this pid is still that child
                os.waitpid(pid, 0)
            except OSError:
                pass
            return False
        self.owned[pidfd] = (pid, comm, door)
        self.poller.register(pidfd, select.POLLIN)
        return True

    def reap(self, pidfd):
        """``pidfd`` became readable: that child ended. Reaped, and no longer owned."""
        pid = self.owned[pidfd][0]
        try:
            ended = os.waitid(os.P_PIDFD, pidfd, os.WEXITED | os.WNOHANG) is not None
        except ChildProcessError:
            ended = True  # reaped already: nothing left of it
        except (OSError, AttributeError):  # no P_PIDFD here: its pid, still its own until it is reaped
            try:
                ended = os.waitpid(pid, os.WNOHANG)[0] == pid
            except ChildProcessError:
                ended = True
        if not ended:
            return  # not reapable yet: still owned
        del self.owned[pidfd]
        self.poller.unregister(pidfd)
        os.close(pidfd)

    def end_with_core(self):
        """The core is gone. Every door is killed at once: it holds the public listening socket, which a frozen one
        cannot close, and the next host's probe must find the path free. Every other child ends by itself on that
        same end-of-file (the front answers what it has in flight within ``EXIT_GRACE``, a query process ends its
        statement within its cut), so each gets ``END_GRACE``; one still there then cannot see the end (frozen), and
        is killed by its pidfd and named in ``service.log``. Answers once every child has been reaped."""
        for pidfd, (_, _, door) in list(self.owned.items()):
            if door:
                self._kill(pidfd)
        self._wait(time.monotonic() + END_GRACE)
        for pidfd, (pid, comm, _) in list(self.owned.items()):
            self._kill(pidfd)
            try:
                print(f'{time.strftime("%Y-%m-%dT%H:%M:%S%z")} Claude host Reader: the core is gone and {comm} '
                      f'(pid {pid}) had not ended {END_GRACE:g} s after; it was ended by its pidfd', file=sys.stderr,
                      flush=True)
            except Exception:
                pass
        self._wait()

    def _wait(self, deadline=None):
        """Reap children as they end, until none is left or ``deadline`` (``None``: until none is left)."""
        while self.owned:
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                return
            for fd, _ in self.poller.poll(None if left is None else max(1, int(left * 1000))):
                if fd in self.owned:
                    self.reap(fd)

    @staticmethod
    def _kill(pidfd):
        """SIGKILL to exactly that process (a stopped one too); one that ended meanwhile is reaped all the same."""
        try:
            signal.pidfd_send_signal(pidfd, signal.SIGKILL)
        except OSError:
            pass


def _fork_parent_loop(control):
    """The fork parent's whole life: fork one child per request and own it until it has ended (:class:`_Children`);
    at the core's end-of-file end them all (:meth:`_Children.end_with_core`), then itself."""
    _set_comm('claude-forker')
    signal.signal(signal.SIGINT, signal.SIG_IGN)   # the core's operator stop is the core's; we follow its exit
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)  # never ignored: an ended child waits for _Children to reap it
    poller = select.poll()
    poller.register(control.fileno(), select.POLLIN)
    children = _Children(poller)
    while True:
        for fd, _ in poller.poll():
            if fd != control.fileno():
                children.reap(fd)
            elif not _fork_one(control, children):
                poller.unregister(control.fileno())
                children.end_with_core()
                return  # the core is gone, so is its fork parent


def _fork_one(control, children):
    """One request from the core: fork the child it asks for (its entry, its comm, its end of a socket pair) and own
    it. False at the core's end-of-file."""
    try:
        data, fds, _, _ = socket.recv_fds(control, 65536, 4)
    except InterruptedError:
        return True
    except OSError:
        return False
    if not data:
        for fd in fds:
            os.close(fd)
        return False
    try:
        request = json.loads(data)
    except ValueError:
        request = {}
    config = request.get('config') or {} if isinstance(request, dict) else {}
    expected = 2 if config.get('core_page') else 1
    if not isinstance(request, dict) or request.get('op') != 'spawn' or len(fds) != expected:
        for fd in fds:
            os.close(fd)
        _tell(control, {'op': 'refused', 'error': 'not a spawn request'})
        return True
    try:
        pid = os.fork()
    except OSError as error:
        for fd in fds:
            os.close(fd)
        _tell(control, {'op': 'spawn_failed', 'token': request.get('token'), 'error': type(error).__name__})
        return True
    if pid == 0:
        try:
            control.close()
            _keep_only({0, 1, 2, *fds})  # everything else closed: its siblings' pidfds and sockets too
            signal.signal(signal.SIGCHLD, signal.SIG_DFL)
            if len(fds) == 2:
                config['core_page_fd'] = fds[1]
            _child_main(request.get('entry') or 'reader', request.get('comm'), fds[0], config)
        except BaseException:
            _report(f"child {request.get('entry')!r} failed")
        finally:
            os._exit(0)
    for fd in fds:
        os.close(fd)
    if not children.own(pid, request.get('comm') or 'claude-child', bool(request.get('holds_listener'))):
        _tell(control, {'op': 'spawn_failed', 'token': request.get('token'), 'error': 'not owned'})
        return True
    _tell(control, {'op': 'spawned', 'token': request.get('token'), 'pid': pid})
    return True


def _child_main(entry, comm, fd, config):
    """In a fresh fork of the fork parent: the Reader, or another line's ``module:function`` the fork parent already
    holds (in memory since before the fork: never imported from disk here), called as ``function(sock, config)``."""
    if entry == 'reader':
        _reader_main(fd, config)
        return
    module, _, function = entry.partition(':')
    target = getattr(sys.modules[module], function)
    _set_comm(comm or 'claude-child')
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    sys.meta_path.insert(0, _NoDiskImport())
    target(socket.socket(fileno=fd), config)


def _tell(sock, message):
    try:
        sock.send(json.dumps(message).encode())
    except OSError:
        pass


# ---------------------------------------------------------------------------------------- the core's side: the link

def _stored_mode(host):
    """The operator's stored switch, ``catalog.reader_mode(host)`` (``catalog_meta.reader``, line A's entry point,
    ruling 30), read once at start. Unreadable: the Reader stays off this run, and the host still starts."""
    try:
        mode = catalog.reader_mode(host)
    except Exception:
        _report('the stored Reader switch could not be read; the Reader stays off this run')
        return 'off'
    return mode if mode in ('on', 'off') else 'off'


def _store_mode(host, mode):
    """``catalog.set_reader_mode(host, mode)``: committed at once, so the next start reads it (raises when the store
    cannot take it now; the switch is then left as it was)."""
    catalog.set_reader_mode(host, mode)
    return True


def _handoff_message(packet, context=None, took=None, flushed=None, via=None):
    """The request as the Reader reads it back: inline JSON, or a memfd beside the connection when it is large. It
    carries the packet, the core's Catalog context for a Catalog verb (None for the others) and the monotonic clock at
    the hand-off (one machine clock: a held request's later looks advance the context by the time since), and the
    sender's own stamps for the request's stages (``took``: its routing began; ``flushed``: after a core-routed
    Catalog verb's card touches were written; ``STAGES``). ``via``: ``'door'`` when the door sent it (the core's own,
    None). The core and the door send exactly this format."""
    request = {'packet': packet, 'context': context, 'at': time.monotonic(), 'took': took, 'flushed': flushed,
               'via': via}
    text = json.dumps(request, ensure_ascii=True, separators=(',', ':')).encode('ascii')
    if len(text) <= INLINE_MAX:
        return b'H' + text, []
    memfd = os.memfd_create('claude-reader-request', os.MFD_CLOEXEC)
    try:
        view = memoryview(text)
        while view:
            view = view[os.write(memfd, view):]
        os.lseek(memfd, 0, os.SEEK_SET)
    except BaseException:
        os.close(memfd)
        raise
    return b'M', [memfd]


# @beacon[
#   id=opc@reader.ChildLink,
#   slice_labels=opc-claude-restart,opc-host-core,
#   kind=ast,
#   comment=A child of the fork parent the core keeps alive (Reader front, query/bulk workers, door and Projector): forked on request running an entry already in memory with its own comm and socket pair, ended by core EOF, restarted with 1 s to 30 s backoff, reading non-blocking packets with recvmsg(65536) and failing visibly on MSG_TRUNC or malformed JSON/non-dict payloads. start() waits a bounded time for ready; send() never blocks.,
# ]
class ChildLink:
    """One child of the fork parent, kept alive by the core: forked on request running ``entry`` (``'reader'``, or a
    ``'module:function'`` the fork parent already holds, called as ``function(sock, config)``), with the Reader's
    descriptor hygiene and its own ``comm``, one SEQPACKET socket pair to the core, ended by the core's end-of-file and
    restarted with backoff from 1 s doubling to 30 s, each child on its own. The child says ``{"op": "ready"}`` when
    it serves; every message either way is one JSON datagram (``send`` may add descriptors). Registered in
    ``host.serve_parts`` (the Reader's own processes through its link)."""

    def __init__(self, host, fork, name, entry, comm, *, config=None, on_message=None, wanted=None):
        self.host, self.fork, self.name, self.entry, self.comm = host, fork, name, entry, comm
        self.config, self.on_message = config or (lambda: {}), on_message
        self.wanted = wanted or (lambda: True)
        self.state = 'off'
        self.loop = self.sock = self.pid = self.ready = None
        self.restarts, self.backoff = 0, BACKOFF_FIRST
        self.serving_since = self.restart_handle = self.token = None
        self.counts = collections.Counter()
        fork.children.add(self)

    def prepare(self, loop):
        self.loop, self.ready = loop, asyncio.Event()
        self.fork.listen(loop)

    async def start(self):
        self.prepare(asyncio.get_running_loop())
        if self.wanted():
            self._spawn()
            try:
                await asyncio.wait_for(self.ready.wait(), START_BOUND)
            except asyncio.TimeoutError:
                pass  # the host still starts; describe() says so

    async def stop(self):
        """An in-process host's ordinary end (a warm restart never runs this: every child follows the core's exit)."""
        self._cancel_restart()
        self._close('off')
        self.fork.close()

    def send(self, data, fds=()):
        """One non-blocking datagram (with descriptors) to the child; False when it cannot take it now."""
        if self.sock is None or self.state != 'serving':
            return False
        try:
            socket.send_fds(self.sock, [data], list(fds), socket.MSG_DONTWAIT) if fds else self.sock.send(
                data, socket.MSG_DONTWAIT)
        except OSError:
            return False
        return True

    def describe(self):
        return {'state': self.state, 'pid': self.pid, 'restarts': self.restarts}

    def _spawn(self):
        if not self.wanted() or not self.fork.alive or self.loop is None:
            return
        core_sock, child_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            self.token = self.fork.spawn(self, self.entry, self.comm, self.config(), child_sock.fileno())
        finally:
            child_sock.close()  # only the child keeps its end: its exit is our end-of-file, ours is its
        if self.token is None:
            core_sock.close()
            self.counts['spawn_failed'] += 1
            self.state = 'restarting'
            self._schedule_restart()
            return
        core_sock.setblocking(False)
        self.sock, self.state, self.pid = core_sock, 'starting', None
        self.spawned()
        self.loop.add_reader(core_sock.fileno(), self._from_child)

    def spawned(self):
        """A fresh child's counters start again (the Reader's hand-off count)."""

    def parent_said(self, message):
        if message.get('op') == 'spawned':
            self.pid = self.pid or message.get('pid')
        elif message.get('op') == 'spawn_failed':
            self.counts['spawn_failed'] += 1
            self._gone()

    def parent_gone(self):
        if self.sock is None and self.state in ('restarting', 'starting'):
            self.state = 'unavailable'

    def _from_child(self):
        sock = self.sock
        while sock is not None and sock is self.sock:
            try:
                data, _anc, flags, _addr = sock.recvmsg(65536)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                data, flags = b'', 0
            if not data:
                self._gone()
                return
            if flags & socket.MSG_TRUNC:
                if self.on_message is not None:
                    self.on_message({'op': 'failed', 'error': 'child link packet truncated (MSG_TRUNC)'})
                self._gone()
                return
            try:
                message = json.loads(data)
            except ValueError:
                if self.on_message is not None:
                    self.on_message({'op': 'failed', 'error': 'child link packet malformed'})
                self._gone()
                return
            if not isinstance(message, dict):
                if self.on_message is not None:
                    self.on_message({'op': 'failed', 'error': 'child link packet malformed'})
                self._gone()
                return
            self.heard(message)

    def heard(self, message):
        if message.get('op') == 'ready' and self.state == 'starting':
            self.state, self.pid = 'serving', message.get('pid') or self.pid
            self.serving_since = time.monotonic()
            self.ready.set()
        if self.on_message is not None:
            self.on_message(message)

    def _gone(self):
        if self.serving_since is not None and time.monotonic() - self.serving_since >= BACKOFF_RESET:
            self.backoff = BACKOFF_FIRST
        self._close('restarting')
        if self.wanted() and self.fork.alive:
            self._schedule_restart()
        else:
            self.state = 'off' if not self.wanted() else 'unavailable'

    def _close(self, state):
        sock, self.sock = self.sock, None
        self.serving_since = None
        if sock is not None:
            try:
                self.loop.remove_reader(sock.fileno())
            except (ValueError, OSError):
                pass
            sock.close()  # the child's end-of-file: it finishes what it holds and exits
        self.state = state

    def _schedule_restart(self):
        if self.restart_handle is not None or self.loop is None:
            return
        delay, self.backoff = self.backoff, min(self.backoff * 2, BACKOFF_MAX)
        self.restart_handle = self.loop.call_later(delay, self._restart)

    def _restart(self):
        self.restart_handle = None
        if self.wanted() and self.sock is None:
            self.restarts += 1
            self._spawn()

    def _cancel_restart(self):
        if self.restart_handle is not None:
            self.restart_handle.cancel()
            self.restart_handle = None


# @beacon[
#   id=opc@reader.ReaderLink,
#   slice_labels=opc-claude-restart,opc-host-core,
#   kind=ast,
#   comment=The core's side of the Reader, a ChildLink for its front plus one per query process, the bulk one and the door (DECISION [ap:QEPPTB]; each restarted with its own backoff): started by serve before the public socket binds while the switch is on, all of them awaited within the start bound; broker and broker_door hand each worker, and the door, and the current front the two ends of one socket pair, never waiting; numbers read from status messages and the door's page without waiting (the front's stage histograms among them, kept across its restarts for health.reader.stages; handed_off and refused count the core's hand-offs and the door's); hand_off is one non-blocking send_fds carrying the front door's stamps, refused at once while it cannot take one; watch_file names an extra database whose data_version wakes held callers (item 69, 3). Never awaited, never an automatic fallback onto the core.,
# ]
class ReaderLink(ChildLink):
    """The core's side of the Reader: its switch, its numbers and the one non-blocking hand-off to its front, and the
    life of every Reader process (``self.workers``: the N query processes, then the bulk one)."""

    def __init__(self, host, fork):
        super().__init__(host, fork, 'reader', 'reader', 'claude-reader', config=self._config,
                         wanted=lambda: self.mode == 'on')
        self.mode = 'off'
        self.handed = self.taken = 0  # this Reader's hand-offs, and how many of them it has taken off its socket
        self.status = {}
        self.watch_files = []
        self.epoch = 0                # fronts started by this core: a worker's channel belongs to one of them
        self.ended_cpu = 0.0          # CPU seconds of fronts that ended (each process's own, as it last said)
        self.stages = None            # the current front's stage histograms, as it last said (STAGES)
        self.ended_stages = None      # every ended front's, summed
        self.verbs = {}               # P1 §5.2: the current front's per-operation and per-caller maps, as it last said
        self.ended_verbs = {}         # every ended front's, summed
        queries = getattr(fork, 'queries', QUERY_PROCESSES)
        self.workers = [_WorkerLink(self, 'query', slot) for slot in range(queries)] + [_WorkerLink(self, 'bulk', 0)]
        self.door = DoorLink(self) if getattr(fork, 'door', True) else None  # DECISION [ap:QEPPTB]

    def _config(self):
        return {'root': str(self.host.root), 'cursor_scope': getattr(self.host, 'list_cursor_scope', None),
                'core_pid': os.getpid(), 'watch': list(self.watch_files), 'operations': self._operations()}

    def _operations(self):
        """The Antigravity operations the core advertises (``Runtime.health``), the front's §5.2 operation keys."""
        try:
            return list(self.host.antigravity.health()['antigravity_operations'])
        except Exception:  # a host without the Runtime: every Neon operation counts under antigravity.(other)
            return []

    def watch_file(self, path):
        """Item 69, 3: one more database file (R1's rows file) whose ``data_version`` moving re-asks held callers;
        named before ``serve`` starts (an attach), it reaches every Reader started after."""
        if str(path) not in self.watch_files:
            self.watch_files.append(str(path))

    def links(self):
        return (self, *self.workers, *(() if self.door is None else (self.door,)))

    async def start(self):
        """Read the switch and, when on, start the front and every worker and return only once all of them serve,
        each worker attached to the front (or the bound passed: the host still starts and ``health.reader`` says so).
        Runs before the public socket binds."""
        self.mode = self.fork.mode or _stored_mode(self.host)
        loop = asyncio.get_running_loop()
        for link in self.links():
            link.prepare(loop)
        if self.wanted():
            for link in self.links():
                link._spawn()
            try:
                await asyncio.wait_for(asyncio.gather(*(link.ready.wait() for link in self.links())), START_BOUND)
            except asyncio.TimeoutError:
                pass  # the host still starts; describe() says what is not serving

    async def stop(self):
        self.mode = 'off'
        for worker in self.links()[1:]:
            worker._cancel_restart()
            worker._close('off')
        await super().stop()

    def spawned(self):
        self.ended_cpu += float(self.status.get('cpu_s') or 0)
        if self.stages is not None:
            self.ended_stages, self.stages = stage_merge(self.ended_stages, self.stages), None
        for by in set(self.verbs):
            self.ended_verbs[by] = verbs_merge(self.ended_verbs.get(by), self.verbs.pop(by))
        self.handed = self.taken = 0
        self.status = {}
        self.epoch += 1  # a new front: every worker is handed a fresh channel to it once it serves

    def heard(self, message):
        if message.get('op') == 'stages':  # the front's histograms, at most once a second: never its status
            if isinstance(message.get('stages'), dict):
                self.stages = message['stages']
            return
        if message.get('op') == 'verbs':  # its per-operation and per-caller maps (P1 §5.2), beside the histograms
            if message.get('by') in ('operation', 'caller') and isinstance(message.get('map'), dict):
                self.verbs[message['by']] = message['map']
            return
        self.status = message
        self.taken = max(self.taken, int(message.get('taken') or 0))
        super().heard(message)
        if self.state == 'serving':
            for worker in self.workers:  # a worker whose last broker could not be sent is tried again here
                self.broker(worker)
            self.broker_door()

    def broker_door(self):
        """Hand the door and this core's current front the two ends of one fresh socket pair, the door's channel for
        its hand-offs (two non-blocking sends, nothing read), as :meth:`broker` does for a worker: once per pair of
        incarnations, a send that cannot go now tried again at the front's next status message."""
        door = self.door
        if (door is None or self.state != 'serving' or self.sock is None or door.state != 'serving'
                or door.sock is None or door.epoch == self.epoch):
            return
        try:
            front_end, door_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        except OSError:
            return
        try:
            if (self.send(b'D' + json.dumps({'op': 'door', 'pid': door.pid}).encode(), [front_end.fileno()])
                    and door.send(json.dumps({'op': 'front', 'epoch': self.epoch}).encode(), [door_end.fileno()])):
                door.epoch = self.epoch
        finally:
            front_end.close()  # only the two processes keep their ends: either one's exit is the other's EOF
            door_end.close()

    def broker(self, worker):
        """Hand ``worker`` and this core's current front the two ends of one fresh socket pair, the worker's own
        channel to the front (two non-blocking sends; nothing waits, and nothing of either side is read). Once per
        pair of incarnations; a send that cannot go now is tried again at the front's next status message."""
        if (self.state != 'serving' or self.sock is None or worker.state != 'serving' or worker.sock is None
                or worker.epoch == self.epoch):
            return
        try:
            front_end, worker_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        except OSError:
            return
        try:
            told = {'op': 'worker', 'role': worker.role, 'slot': worker.slot, 'pid': worker.pid}
            if (worker.send(json.dumps({'op': 'front', 'epoch': self.epoch}).encode(), [worker_end.fileno()])
                    and self.send(b'W' + json.dumps(told).encode(), [front_end.fileno()])):
                worker.epoch = self.epoch
        finally:
            front_end.close()  # only the two processes keep their ends: either one's exit is the other's EOF
            worker_end.close()

    # the switch ----------------------------------------------------------------------------------------------------
    def switch(self, to):
        """``reader_switch``: ``status``, or ``on``/``off`` stored through the Catalog and applied at once, to the
        front and every worker."""
        if to == 'status':
            return self.describe()
        if to not in ('on', 'off'):
            raise ValueError("reader_switch takes to: on | off | status")
        stored = _store_mode(self.host, to)
        self.mode = to
        for link in self.links():
            if to == 'off':
                link._cancel_restart()
                link._close('off')
            elif link.sock is None and link.restart_handle is None:
                link.backoff = BACKOFF_FIRST
                link._spawn()
        return {**self.describe(), 'stored': stored}

    def handing_off(self):
        return self.mode == 'on'

    def card_computes_on_read(self):
        """§7 T3: card computations made under a read by every Reader worker since this core started."""
        return sum(worker.card_computes_on_read() for worker in self.workers)

    # the hand-off --------------------------------------------------------------------------------------------------
    def hand_off(self, packet, fd, context=None, took=None, flushed=None):
        """One non-blocking ``send_fds`` of the packet (with ``context``, the core's Catalog context for a Catalog verb,
        and the front door's stamps ``took`` and ``flushed`` for the request's stages) and a duplicate of the
        connection; answers None when sent, else the ``ReaderUnavailable`` message the front door writes at once.
        Never waits, never runs the verb."""
        if self.state != 'serving' or self.sock is None:
            self.counts['refused_not_running'] += 1
            return 'the read process is not running'
        if self.handed - self.taken >= IN_FLIGHT_MAX:
            self.counts['refused_not_answering'] += 1
            return 'the read process is not taking requests'
        try:
            data, extra = _handoff_message(packet, context, took, flushed)
        except (OSError, ValueError, TypeError):
            self.counts['refused_not_answering'] += 1
            return 'the read process is not taking requests'
        duplicate = os.dup(fd)
        try:
            socket.send_fds(self.sock, [data], [duplicate, *extra], socket.MSG_DONTWAIT)
        except OSError:
            self.counts['refused_not_answering'] += 1
            return 'the read process is not taking requests'
        finally:
            os.close(duplicate)
            for memfd in extra:
                os.close(memfd)
        self.handed += 1
        self.counts['handed_off'] += 1
        return None

    # health_parts --------------------------------------------------------------------------------------------------
    def describe(self):
        """``health.reader``: the front's numbers (``pid`` is the front's, the process that holds the callers), the
        core's hand-off counts, and ``processes``, one row per Reader process (the front, each query process, the bulk
        one: role, slot, state, pid, restarts, whether attached to the front, answered, CPU seconds and memory as the
        process last said); ``cpu_s`` (every Reader process since this core started) and ``rss_mb`` (now) sum them.
        ``stages``: where each answered request's time went, per kind and stage (``STAGES``), as counts in the buckets
        of ``bounds_ms`` since this core started, every front's (``stage_summary`` reads it, or a phase's delta);
        ``accepted``: how the front door's one-pass listener took connections (:meth:`_accepted`).
        ``verbs_by_operation`` and ``verbs_by_caller``: the Reader's answers under P1 §5.2's keys and the core's
        per-verb fields, every front's since this core started (:func:`verbs_merge`). With the door
        (DECISION [ap:QEPPTB]): ``handed_off``, ``refused`` and ``in_flight`` count the whole read path, the core's
        hand-offs and the door's; ``door`` is the door's own (:meth:`DoorLink.describe`), and its row is in
        ``processes``."""
        status = self.status if self.state == 'serving' else {}
        front = {'role': 'front', 'slot': 0, 'state': self.state, 'pid': self.pid, 'restarts': self.restarts,
                 'attached': None, 'busy': None, 'answered': status.get('answered', 0), 'cpu_s': self.status.get('cpu_s'),
                 'rss_mb': status.get('rss_mb')}
        door = self.door.describe() if self.door is not None else None
        processes = [front, *(worker.describe() for worker in self.workers),
                     *(() if self.door is None else (self.door.process_row(),))]
        cpu = self.ended_cpu + sum(worker.ended_cpu for worker in self.workers) + sum(
            row['cpu_s'] or 0 for row in processes) + (self.door.ended_cpu if self.door is not None else 0)
        by_door = door['refused'] if door is not None else {}
        return {'mode': self.mode, 'state': self.state, 'pid': self.pid, 'fork_parent_pid': self.fork.pid,
                'fork_parent': 'alive' if self.fork.alive else 'gone', 'restarts': self.restarts,
                'query_processes': sum(worker.role == 'query' for worker in self.workers),
                'queued': status.get('queued', 0), 'held': status.get('held', 0),
                'fenced': {'count': status.get('fenced', 0),
                           'oldest_age_s': status.get('fenced_oldest_age_s'),
                           'oldest_age_ms': status.get('fenced_oldest_age_ms'),
                           'peak': status.get('fenced_peak', 0)},
                'running': status.get('running', 0), 'sending': status.get('sending', 0),
                'in_flight': (self.handed - self.taken if self.state == 'serving' else 0) + (
                    door['in_flight'] if door is not None else 0),
                'handed_off': self.counts['handed_off'] + (door['to_reader'] if door is not None else 0),
                'refused': {'not_running': self.counts['refused_not_running'] + by_door.get('not_running', 0),
                            'not_answering': self.counts['refused_not_answering'] + by_door.get('not_answering', 0),
                            'one_request': self.counts['refused_one_request'] + by_door.get('one_request', 0)},
                'door': door,
                'answered': status.get('answered', 0), 'busy': status.get('busy', 0), 'cut': status.get('cut', 0),
                'lost': status.get('lost', 0), 'stuck': status.get('stuck', 0),
                'dropped': {'slow': status.get('dropped_slow', 0), 'gone': status.get('dropped_gone', 0),
                            'idle': status.get('dropped_idle', 0)},
                'later_refused': status.get('later_refused', 0), 'held_peak': status.get('held_peak', 0),
                'spawn_failed': self.counts['spawn_failed'] + sum(w.counts['spawn_failed'] for w in self.workers),
                'processes': processes, 'cpu_s': round(cpu, 3),
                'rss_mb': round(sum(row['rss_mb'] or 0 for row in processes), 1),
                'stages': {'bounds_ms': list(STAGE_BOUNDS_MS), 'order': list(STAGES),
                           **stage_merge(self.ended_stages, self.stages)},
                'verbs_by_operation': verbs_merge(self.ended_verbs.get('operation'), self.verbs.get('operation')),
                'verbs_by_caller': verbs_merge(self.ended_verbs.get('caller'), self.verbs.get('caller')),
                'accepted': self._accepted(),
                'children': {link.name: link.describe() for link in self.fork.children
                             if link is not self and not isinstance(link, (_WorkerLink, DoorLink))}}

    def _accepted(self):
        """``health.reader.accepted``: how the front door's listener took connections ([ap:BQKQDF] 133): ``one_pass``
        (its listener is in place), ``in_pass`` (the first packet read in the accept's own pass), ``handed_in_pass``
        (of those, handed off in it), ``read_later`` (not all there yet: today's path read it)."""
        door = getattr(self.host, 'frontdoor', None)
        counts = getattr(door, 'accepted', None) or {}
        return {'one_pass': bool(getattr(door, 'listening', False)), 'in_pass': counts.get('in_pass', 0),
                'handed_in_pass': counts.get('handed_in_pass', 0), 'read_later': counts.get('read_later', 0)}

    def health(self):
        answer = {'reader_handoff': 1, 'reader': self.describe()}
        if self.mode == 'on' and catalog_waits() is not None:
            answer['since_wait'] = 1
        return answer


class _WorkerLink(ChildLink):
    """The core's link to one Reader worker process (a query process, or the bulk one): its life and backoff are its
    own, it is on exactly while the Reader is, and once it serves the core brokers its channel to the current front.
    Its numbers come from its own status messages (``answered``, ``cpu_s``, ``rss_mb``), read without waiting."""

    def __init__(self, front, role, slot):
        name, comm = (f'reader-query-{slot}', f'claude-rq-{slot}') if role == 'query' else ('reader-bulk',
                                                                                             'claude-rbulk')
        super().__init__(front.host, front.fork, name, f'{__name__}:_worker_main', comm, config=self._config,
                         wanted=lambda: front.mode == 'on')
        self.front, self.role, self.slot = front, role, slot
        self.epoch = None      # the front whose channel it holds (ReaderLink.epoch at the broker)
        self.numbers = {}
        self.ended_cpu = 0.0
        self.ended_computes = 0

    def _config(self):
        return {'root': str(self.host.root), 'cursor_scope': getattr(self.host, 'list_cursor_scope', None),
                'core_pid': os.getpid(), 'role': self.role, 'slot': self.slot}

    def spawned(self):
        self.ended_cpu += float(self.numbers.get('cpu_s') or 0)
        self.ended_computes += int(self.numbers.get('card_computes_on_read') or 0)
        self.numbers, self.epoch = {}, None

    def card_computes_on_read(self):
        """§7 T3: the card computations this slot's processes made under a read, as each last said."""
        return self.ended_computes + int(self.numbers.get('card_computes_on_read') or 0)

    def heard(self, message):
        if message.get('op') in ('ready', 'status'):
            self.numbers = {**self.numbers, **message}
        super().heard(message)
        if self.state == 'serving':
            self.front.broker(self)

    def describe(self):
        numbers = self.numbers if self.state == 'serving' else {}
        attached = self.state == 'serving' and self.front.state == 'serving' and self.epoch == self.front.epoch
        return {'role': self.role, 'slot': self.slot, 'state': self.state, 'pid': self.pid, 'restarts': self.restarts,
                'attached': attached,  # busy: the front has given it a request it has not answered yet
                'busy': attached and f'{self.role}-{self.slot}' in (self.front.status.get('holding') or ()),
                'answered': numbers.get('answered', 0), 'cpu_s': self.numbers.get('cpu_s'),  # its last word, kept
                'rss_mb': numbers.get('rss_mb')}                                            # until the next one starts


# @beacon[
#   id=opc@reader.DoorLink,
#   slice_labels=opc-claude-restart,
#   kind=ast,
#   comment=The core's link to the door process (DECISION [ap:QEPPTB]): on exactly while the Reader is, its own life and backoff; it holds the listener, so the fork parent kills every door (a replaced one too) at once at the core's end-of-file; once it serves the core sends it its hello (a fresh shared page for its numbers, the Catalog's context anchors and serving state), the bound listening socket (and again to every new door; never once begin_shutdown stopped accepting), and brokers its channel to the current front; it reads the connections the door passes (one recv_fds, the packet already read) into FrontDoor.door_passed in one pass; its numbers are the page's, read without waiting, and what a door still held when it ended is counted stranded.,
# ]
class DoorLink(ChildLink):
    """The core's link to the door (``frontdoor.door_main``): on exactly while the Reader is, with its own life and
    backoff. Once it serves, the core sends it its hello (the page its numbers go in, one per door, and the Catalog's
    context anchors and serving state), the bound listening socket and its channel to the current front
    (:meth:`ReaderLink.broker_door`); it takes the connections the door passes into ``FrontDoor.door_passed``. Nothing
    of the door is ever awaited."""
    holds_listener = True  # the fork parent kills it at once at the core's end-of-file (a frozen one cannot close it)

    def __init__(self, front):
        super().__init__(front.host, front.fork, 'reader-door', DOOR_ENTRY, 'claude-door',
                         wanted=lambda: front.mode == 'on')
        self.front = front
        self.epoch = None             # the front whose channel it holds (ReaderLink.epoch at the broker)
        self.page = self.page_fd = None
        self.ended = collections.Counter()  # every ended door's numbers, summed
        self.stranded = 0             # connections ended doors still held when they ended
        self.ended_cpu = 0.0
        self.said = None              # the serving state (and a test clock's context) last told the door
        self.stopped = False          # begin_shutdown: no door is sent the listener again
        self.look = None

    def spawned(self):
        """A fresh door: a fresh page for its numbers (the last one's were kept when it ended)."""
        self._end_page()
        self.epoch, self.said = None, None
        try:
            fd = os.memfd_create('claude-door-page', os.MFD_CLOEXEC)
        except OSError:
            return
        try:
            os.ftruncate(fd, PAGE_BYTES)
            self.page, self.page_fd = DoorPage(fd), fd
        except (OSError, ValueError):
            os.close(fd)

    def _close(self, state):
        super()._close(state)
        self._end_page()
        if self.look is not None:
            self.look.cancel()
            self.look = None

    def _end_page(self):
        """The door this page was for has ended (or been ended): its numbers kept, and what it still held stranded."""
        if self.page is not None:
            numbers = self.page.read()
            for field in PAGE_FIELDS:
                if field not in ('held', 'listening', 'in_flight', 'beat_ms', 'cpu_ms', 'rss_kb'):
                    self.ended[field] += numbers[field]
            self.stranded += max(0, numbers['held'])
            self.ended_cpu += numbers['cpu_ms'] / 1000
            self.page.close()
            self.page = None
        if self.page_fd is not None:
            os.close(self.page_fd)
            self.page_fd = None

    def heard(self, message):
        super().heard(message)
        if message.get('op') == 'ready' and self.state == 'serving':
            told = {'op': 'hello', **self._said()}
            if self.send(json.dumps(told).encode(), [self.page_fd] if self.page_fd is not None else []):
                self.said = (told['serving'], None if told['real'] else json.dumps(told['context'], sort_keys=True))
            self.listening()
            self.front.broker_door()
            self.look = self.loop.call_later(DOOR_LOOK_EVERY, self._look)

    def _said(self):
        """What the door needs to route the Catalog's verbs as the core would: whether the Catalog serves, its context
        now (``Cards.context()``) and its anchors; ``real``: the core's clocks are the machine's, so the door computes
        the context itself at each hand-off (a test's clocks: the readings sent are used as they are)."""
        cards = getattr(self.host, 'catalog', None)
        if cards is None:
            return {'serving': False, 'context': None, 'real': True, 'anchor': None}
        real = (getattr(self.host.supervisor, 'clock', None) is time.time
                and getattr(self.host, 'monotonic', None) is time.monotonic)
        return {'serving': bool(cards.serving()), 'context': cards.context(), 'real': real,
                'anchor': [cards.anchor_wall, cards.anchor_mono]}

    def _look(self):
        """Every ``DOOR_LOOK_EVERY`` while the door serves: tell it when the Catalog's serving state moved (a test's
        clocks: their readings too). A door's view is at most this old; the core's own hand-off reads it exactly."""
        self.look = None
        if self.state != 'serving':
            return
        said = self._said()
        key = (said['serving'], None if said['real'] else json.dumps(said['context'], sort_keys=True))
        if key != self.said and self.send(json.dumps({'op': 'context', **said}).encode()):
            self.said = key
        self.look = self.loop.call_later(DOOR_LOOK_EVERY, self._look)

    def listening(self):
        """Send the door the bound listening socket (``FrontDoor.listen`` calls it once bound; a door that becomes ready
        after asks here itself). Never after begin_shutdown stopped accepting."""
        door = getattr(self.host, 'frontdoor', None)
        listeners = list(getattr(door, 'listeners', None) or ())
        if self.state != 'serving' or self.stopped or getattr(door, 'stopping', False) or not listeners:
            return
        self.send(json.dumps({'op': 'listener'}).encode(), [listeners[0].fileno()])

    def stop_accepting(self):
        """``begin_shutdown`` (through ``FrontDoor.stop_accepting``): the door closes its copy of the listener."""
        self.stopped = True
        self.send(json.dumps({'op': 'stop'}).encode())

    def _from_child(self):
        """The door's messages, read without waiting: JSON (``ready``), or a connection it passes (``C``: one
        descriptor, the packet read or not, ``_pack``'s format), routed at once in this pass."""
        sock = self.sock
        while sock is not None and sock is self.sock:
            try:
                data, fds, flags, _ = socket.recv_fds(sock, INLINE_MAX + 64, 3, socket.MSG_DONTWAIT)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                data, fds, flags = b'', [], 0
            if not data and not fds:
                self._gone()
                return
            if data[:1] == b'C':
                self._passed(data[1:], fds, flags)
                continue
            for fd in fds:
                os.close(fd)
            try:
                message = json.loads(data)
            except ValueError:
                continue
            if isinstance(message, dict):
                self.heard(message)

    def _passed(self, data, fds, flags):
        if not fds or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
            for fd in fds:
                os.close(fd)
            return
        try:
            conn = socket.socket(fileno=fds.pop(0))
        except OSError:
            for fd in fds:
                os.close(fd)
            return
        try:
            header, payload = _unpack(data, fds)  # closes the rest
            packet = json.loads(bytes(payload)) if header.get('read') else None
            if header.get('read') and not isinstance(packet, dict):
                raise ValueError('not a packet')
            self.host.frontdoor.door_passed(conn, packet, bool(header.get('trailing')), header.get('took'),
                                            b'' if header.get('read') else bytes(payload))
        except Exception:
            conn.close()

    def attached(self):
        return self.state == 'serving' and self.front.state == 'serving' and self.epoch == self.front.epoch

    def numbers(self):
        """The door's numbers since this core started: every ended door's plus the current one's page."""
        now = self.page.read() if self.page is not None and self.state == 'serving' else {}
        total = {field: self.ended[field] + now.get(field, 0) for field in PAGE_FIELDS}
        return now, total

    def describe(self):
        """``health.reader.door`` (DECISION [ap:QEPPTB]): ``state``, ``pid``, ``restarts``; ``accepted`` (connections
        the door took off the listener), ``to_reader`` (handed to the front), ``to_core`` (passed to the core),
        ``stranded`` (held by doors that ended), each since this core started; ``held`` (now: accepted and not yet
        sent on), its own refusals, ``late`` (passed bare after ``DOOR_WAIT``), ``dropped``, ``in_flight`` (handed and
        not yet taken by the front), ``listening``, ``attached`` (it holds the current front's channel), ``beat_age_s``
        (since its last heartbeat: a frozen door's grows), ``cpu_s`` and ``rss_mb``."""
        now, total = self.numbers()
        beat = now.get('beat_ms')
        return {'state': self.state, 'pid': self.pid, 'restarts': self.restarts, 'accepted': total['accepted'],
                'to_reader': total['to_reader'], 'to_core': total['to_core'], 'stranded': self.stranded,
                'held': max(0, now.get('held', 0)),
                'refused': {'not_running': total['refused_not_running'],
                            'not_answering': total['refused_not_answering'],
                            'one_request': total['refused_one_request']},
                'late': total['late'], 'dropped': total['dropped'], 'in_flight': now.get('in_flight', 0),
                'listening': bool(now.get('listening')), 'attached': self.attached(),
                'beat_age_s': round(max(0.0, time.monotonic() - beat / 1000), 3) if beat else None,
                'cpu_s': round(self.ended_cpu + now.get('cpu_ms', 0) / 1000, 3),
                'rss_mb': round(now.get('rss_kb', 0) / 1024, 1) if now.get('rss_kb') else None}

    def process_row(self):
        """The door's row of ``health.reader.processes`` (role ``door``): the read path's processes, all of them."""
        now, _ = self.numbers()
        return {'role': 'door', 'slot': 0, 'state': self.state, 'pid': self.pid, 'restarts': self.restarts,
                'attached': self.attached(), 'busy': None, 'answered': 0,
                'cpu_s': round(now.get('cpu_ms', 0) / 1000, 3) if now else None,
                'rss_mb': round(now.get('rss_kb', 0) / 1024, 1) if now.get('rss_kb') else None}


# @beacon[
#   id=opc@reader.child,
#   slice_labels=opc-claude-restart,
#   kind=ast,
#   comment=Item 69, 1: a second kind of child of the fork parent for another line (R1's projector.main), with the Reader's life: the entry must already be in memory (every host module is preloaded before the fork); answers its ChildLink, registered in serve_parts, or None on a core with no fork parent.,
# ]
def child(host, name, entry, *, comm, config=None, on_message=None, wanted=None):
    """Keep one more child of the fork parent alive for this core (item 69, 1). ``entry`` is ``'module:function'`` of
    a module the fork parent already holds (every host module is imported before the fork), called in the child as
    ``function(sock, config)`` with ``config()``'s dict; ``comm`` is its process name (at most 15 bytes); ``on_message``
    gets each JSON datagram it sends; ``wanted()`` (default always) decides whether it runs. Its ``describe()`` (state,
    pid, restarts) is the caller's to publish in ``health``, and ``health.reader.children`` lists it too. Answers the
    ChildLink (call it from an attach, before ``serve`` starts), or None when this core has no fork parent."""
    link = getattr(host, 'reader', None)
    if not isinstance(link, ReaderLink):
        return None
    if len(comm.encode()) > 15 or ':' not in entry:
        raise ValueError("a child needs entry 'module:function' and a comm of at most 15 bytes")
    sibling = ChildLink(host, link.fork, name, entry, comm, config=config, on_message=on_message, wanted=wanted)
    host.serve_parts.append(sibling)
    return sibling


def catalog_waits():
    """Line B's two hold entry points (ruling 34), once ``catalog/waits.py`` exports them; None before."""
    terms, ready = getattr(catalog, 'hold_terms', None), getattr(catalog, 'hold_ready', None)
    return (terms, ready) if terms is not None and ready is not None else None


# @beacon[
#   id=opc@reader.attach,
#   slice_labels=opc-claude-restart,
#   kind=ast,
#   comment=Host.__init__'s seam: claim the fork parent this process started (claude_host.py serve, the rig) and register the ReaderLink in serve_parts and health_parts; a fork parent that failed to fork gets a link that says failed in health and answers the switch; without either answer None, so an in-process Host behaves exactly as before.,
# ]
def attach(host):
    """Answer the core's :class:`ReaderLink` when this process started a fork parent (a :class:`_FailedLink` when it
    could not), else None (nothing attached)."""
    fork = _REGISTERED
    if fork is None or fork.claimed:
        return None
    fork.claimed = True
    if isinstance(fork, _FailedFork):
        link = _FailedLink(host, fork)
    else:
        link = ReaderLink(host, fork)
        host.serve_parts.append(link)
    host.health_parts.append(link.health)
    return link


class _FailedLink:
    """``host.reader`` for a core whose fork parent could not be forked (ruling 73.3): no Reader this run, nothing is
    handed off, every verb is the core's as with the switch off; ``health.reader`` says ``failed`` with the error,
    never an absent key (which reads like an older host). The switch is still stored, for the next start."""

    def __init__(self, host, fork):
        self.host, self.fork = host, fork
        self.mode = fork.mode or _stored_mode(host)
        self.counts = collections.Counter()

    def handing_off(self):
        return False

    def describe(self):
        return {'mode': self.mode, 'state': 'failed', 'error': self.fork.error, 'pid': None, 'fork_parent_pid': None,
                'fork_parent': 'failed', 'restarts': 0, 'query_processes': self.fork.queries, 'processes': [],
                'queued': 0, 'held': 0,
                'fenced': {'count': 0, 'oldest_age_s': None, 'oldest_age_ms': None, 'peak': 0},
                'handed_off': 0}

    def switch(self, to):
        if to == 'status':
            return self.describe()
        if to not in ('on', 'off'):
            raise ValueError("reader_switch takes to: on | off | status")
        stored = _store_mode(self.host, to)
        self.mode = to
        return {**self.describe(), 'stored': stored}

    def health(self):
        return {'reader_handoff': 1, 'reader': self.describe()}


# --------------------------------------------------------------------------------------------- the Reader process

class _NoDiskImport:
    """The Reader runs the core's code as it was at start: a module the fork parent did not already hold is refused,
    never read (possibly newer) from disk."""
    @staticmethod
    def find_spec(name, path=None, target=None):
        raise ImportError(f'the Reader reads no module from disk ({name})')


def _reader_main(fd, config):
    """The Reader's front, in a fresh fork of the fork parent: one thread and its loop (:class:`_Reader`)."""
    _set_comm('claude-reader')
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    sys.meta_path.insert(0, _NoDiskImport())
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(_Reader(socket.socket(fileno=fd), config).main())


def _connect(root, path=None):
    """One read-only, autocommit, query-only connection (the store's, or ``path``'s): a write through it fails loudly."""
    path = quote(str(path or Path(root) / 'host.sqlite3'))
    db = sqlite3.connect(f'file:{path}?mode=ro', uri=True, autocommit=True, timeout=READ_BUSY_TIMEOUT,
                         check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=1')
    return db


def read_store(root, db):
    """The core's ``Store`` on a read-only connection, built without ``Store.__init__`` (which writes: pragmas, the
    schema, ``meta``, migrations): its read methods run unchanged; ``identity`` comes from ``meta`` (cursors check it)."""
    store = Store.__new__(Store)
    store.root, store.db = Path(root), db
    store.identity = db.execute("SELECT value FROM meta WHERE key='identity'").fetchone()[0]
    store.depth, store.dirty, store.batch_high, store.seq_floor = 0, {}, 0, 0
    store.synced, store.rows_writer, store.record_hook, store.commit_hook = set(), None, None, None
    store._rows_counters, store.rows_changed, store.rows_deleted = None, set(), {}
    store.session_cache, store.unreadable_sessions, store.older_writer = None, {}, False
    return store


class _NoWake:
    """``Host.changed`` for the Reader: ``replay`` clears it; the Reader holds a subscriber itself."""
    @staticmethod
    def clear():
        return None


class _ReadCatalog:
    """``host.catalog`` for the Reader: the core's own ``Cards.answer`` (its v1 ``list``, ``state``,
    ``program_activity`` and question dispatch, unchanged) bound to this worker's read-only connection. ``context()``
    is the core's own ``Cards.context()`` taken at the hand-off (its wall clock, settled-age clock and cursor scope), so
    the answer is the one the core would give. The front door hands a Catalog verb off only while the core's Catalog
    serves, and writes the core's pending touches first; the Reader has nothing to flush and writes nothing."""
    answer = Cards.answer

    def __init__(self, db, cursor_scope):
        self.db, self.cursor_scope, self.given = db, cursor_scope, None

    def serving(self):
        return True

    def flush(self):
        return None

    def context(self):
        # No context handed over (never for a Catalog verb): the Catalog's own reading for a Reader, its clocks from
        # this machine and catalog_meta's clock anchor (v1.Context).
        return self.given if self.given is not None else {'cursor_scope': self.cursor_scope}


def read_host(store, config):
    """The core's own read methods over the read-only store: ``Host.dispatch``, the row pages and the Catalog's
    ``answer``, unbound, so every Reader verb runs exactly the core's code (its parameter handling and its errors
    included)."""
    Host = _host.Host

    class ReadHost:
        stopping = False
        dispatch = Host.dispatch
        row_state = Host.row_state
        rows = Host.rows
        rows_changed = Host.rows_changed
        row_witnesses = Host.row_witnesses
        row_diagnostics = Host.row_diagnostics

    shim = ReadHost()
    shim.store, shim.changed = store, _NoWake()
    shim.list_cursor_scope = config.get('cursor_scope')
    shim.catalog = _ReadCatalog(store.db, config.get('cursor_scope'))
    return shim


def complete(work):
    """Drive one of the core's coroutines that never awaits on a Reader verb; one that does needs the live core."""
    try:
        work.send(None)
    except StopIteration as done:
        return done.value
    work.close()
    raise RuntimeError('this verb needs the live core')


# @beacon[
#   id=opc@StatementBudget,
#   slice_labels=opc-host-core,
#   kind=ast,
#   comment=Interrupts each read-only SQLite statement after the calibrated VM-step budget; this is not a request wall-clock timeout and does not preempt Python, encoding or durability waits.,
# ]
class StatementBudget:
    """§6's cut on one read connection (item 69, 4: R1 applies it to the connection ``projector.open_read`` returns):
    200 ms of one statement's own SQLite work, ``STATEMENT_STEPS`` counted from each statement's start, never a clock
    (under a storm the workers trade the interpreter lock on every row: a 4 ms replay measured 408 ms of CPU and 3.5 s
    of wall time here, while the scan the cut is for costs the same steps either way). ``arm()`` before a read;
    ``check(error)`` raises StatementCut for a statement it interrupted."""

    def __init__(self, db):
        self.steps, self.cut = 0, False
        db.set_trace_callback(self._statement)
        db.set_progress_handler(self._progress, PROGRESS_STEPS)

    def _statement(self, _sql):
        self.steps = 0  # each statement's own count: the cut is never per conversation

    def _progress(self):
        self.steps += PROGRESS_STEPS
        if self.steps > STATEMENT_STEPS:
            self.cut = True
            return 1
        return 0

    def arm(self):
        self.cut = False

    def check(self, error):
        if self.cut and isinstance(error, sqlite3.OperationalError):
            raise StatementCut('a read statement ran past its 200 ms cut; ask a narrower question') from error


def _writer_carrier(packet):
    """Whether ``packet`` is a verb/operation whose answer carries ``CorePage`` writer age."""
    if not isinstance(packet, dict):
        return False
    method = packet.get('method')
    if method == 'antigravity':
        params = packet.get('params')
        return isinstance(params, dict) and params.get('operation') in ('card', 'changes', 'select', 'list')
    return method in QUESTIONS


# @beacon[
#   id=opc@reader.decorate_writer,
#   slice_labels=opc-host-core,
#   kind=ast,
#   comment=Shared pure CorePage writer-age helper (part 1 R8): stamps fresh tick_age_ms/stalled on card1 carriers and every changes answer (including unchanged deadline answers) with one 8-byte monotonic read and zero SQLite, lock or core waits; called in workers for unfenced answers and in the Reader front for fenced answers only after syncer.fence_covered releases them.,
# ]
def decorate_writer(core_page, packet, result):
    """Decorate only ``card1`` carriers, and every ``changes`` answer (including unchanged held ``changes`` deadline
    answers), with one 8-byte monotonic read from ``CorePage`` (zero SQLite reads, zero locks, zero waits on the core).

    Shared by query workers (unfenced answers) and the Reader front (fenced answers, only after
    ``syncer.fence_covered`` releases them; part 1 R8). The stored body is unchanged. In particular filtered Neon
    ``list`` rows are state projections without ``card1``: they gain neither ``card1`` nor ``writer``. The nested
    ``card1`` and its enclosing body carry the same fresh age.
    """
    if core_page is None or not isinstance(result, dict) or not _writer_carrier(packet):
        return result
    method, params = packet.get('method'), packet.get('params') or {}
    operation = params.get('operation') if method == 'antigravity' else None
    writer = core_page.writer('host_neon' if method == 'antigravity' else 'host_claude')

    def decorate(value):
        if isinstance(value, dict):
            if isinstance(value.get('card1'), dict):
                value['writer'] = {**value.get('writer', {}), **writer}
                value['card1']['writer'] = {**value['card1'].get('writer', {}), **writer}
            else:
                for child in value.values():
                    decorate(child)
        elif isinstance(value, list):
            for child in value:
                decorate(child)

    decorate(result)
    if operation == 'changes' or method == 'changes':
        result['writer'] = writer
    return result


def _pack_fence(fence):
    """Serialize a ``syncer.reader_fence`` tuple ``(text, (frames, page, salt))`` for the worker->front header."""
    if fence is None:
        return None
    text, where = fence
    frames, page, salt = where
    return [text, [frames, page, None if salt is None else salt.hex()]]


def _unpack_fence(raw):
    """Reconstruct a ``syncer.reader_fence`` tuple from its worker->front header form."""
    if raw is None:
        return None
    text, where = raw
    frames, page, salt = where
    return text, (frames, page, None if salt is None else bytes.fromhex(salt))


def _reply(packet, response, fence):
    """Build a worker outcome tuple for :meth:`_Job.run`.

    Unfenced: ``('reply', reply_bytes(response))``.
    Fenced non-writer-age carrier: ``('fenced', (reply_bytes(response), fence, False))``.
    Fenced writer-age carrier: ``('fenced', (undecorated_json_bytes, fence, True))`` so the Reader front stamps
    fresh ``CorePage`` writer age only after ``syncer.fence_covered`` releases the entry (part 1 R8).
    """
    if fence is None:
        return 'reply', reply_bytes(response)
    if isinstance(response, dict) and response.get('ok') and _writer_carrier(packet):
        payload = json.dumps(response, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        return 'fenced', (payload, fence, True)
    return 'fenced', (reply_bytes(response), fence, False)


class _Reads:
    """One worker's reads: its connection with the per-statement cut, the store stand-in and the core's methods."""

    def __init__(self, root, config):
        self.db = _connect(root)
        self.budget = StatementBudget(self.db)
        self.store = read_store(root, self.db)
        self.host = read_host(self.store, config)
        self.config = config
        self.core_page = CorePage(config['core_page_fd']) if config.get('core_page_fd') is not None else None

    def snapshot(self, read):
        """Run ``read()`` in one short explicit read transaction (one snapshot), ended before anything is sent."""
        self.store.session_cache = None  # never a cache across verbs: each answer reads its own snapshot
        self.store._rows_counters = None
        self.budget.arm()
        self.db.execute('BEGIN')
        try:
            return read()
        except sqlite3.OperationalError as error:
            self.budget.check(error)
            raise
        finally:
            if self.db.in_transaction:
                self.db.execute('ROLLBACK')

    def result(self, packet):
        """The core's answer to ``packet`` inside the open snapshot, and its ``antigravity`` operation (else None): a
        stored Neon read by ``agy_reads.answer`` on this worker's read-only connection (part 1 R4), the one function
        the core answers it by; every other Reader verb by the core's ``Host.dispatch``."""
        if packet.get('method') == 'antigravity':
            params = dict(packet['params'])
            operation = params.pop('operation')
            return agy_reads.answer(self.db, operation, **params), operation
        return complete(self.host.dispatch(packet)), None

    # @beacon[
    #   id=opc@reader._Reads.answer,
    #   slice_labels=opc-host-core,
    #   kind=ast,
    #   comment=Run one Reader answer inside its read-only snapshot, capture any durability fence via syncer.reader_fence, and return immediately without waiting (part 1 R8); stamps CorePage writer age via decorate_writer only when unfenced.,
    # ]
    def answer(self, packet, context=None, *, with_fence=False):
        """The core's reply to ``packet``, as ``Host.connection`` would build it: result or error envelope.
        ``context`` is the core's Catalog context for a Catalog verb (its clocks and cursor scope at the hand-off).
        Under group sync an answer reporting an admission (a receipt not yet written, ``session``'s last one, a
        callback's decision; an ``antigravity`` answer by its operation, the same rule: part 1 R5) captures its fence
        inside the snapshot (``syncer.reader_fence``) and returns it immediately without waiting (part 1 R8): the
        Reader front holds fenced answers until ``syncer.fence_covered`` releases them. Unfenced answers gain
        ``CorePage`` writer age here via :func:`decorate_writer`; fenced writer-age carriers leave ``writer`` unstamped
        for the front to stamp post-fence."""
        from . import syncer
        self.host.catalog.given = context
        try:
            fence = []

            def read():
                result, operation = self.result(packet)
                fence.append(syncer.reader_fence(self.store, packet.get('method'), result, operation))
                return result
            result = self.snapshot(read)
            captured = fence[0] if fence else None
            if captured is None:
                result = decorate_writer(self.core_page, packet, result)
            response = {'ok': True, 'result': result}
            return (response, captured) if with_fence else response
        except Exception as error:
            response = envelope(error)
            return (response, None) if with_fence else response

    # @beacon[
    #   id=opc@reader._Reads.look,
    #   slice_labels=opc-host-core,
    #   kind=ast,
    #   comment=Run one held-request look inside its read-only snapshot, capture any durability fence via syncer.reader_fence, and return immediately without waiting (part 1 R8); stamps CorePage writer age via decorate_writer only when unfenced.,
    # ]
    def look(self, packet, ready, since, context=None, *, with_fence=False):
        """One snapshot for a held request: its ordinary answer (so its own refusals come at once, never after a
        wait) and whether it already has something past ``since`` (``catalog.hold_ready``). Raises what dispatch
        raises. Under group sync captures its durability fence inside the snapshot and returns it without waiting
        (part 1 R8); writer age is stamped via :func:`decorate_writer` here only when unfenced."""
        from . import syncer
        self.host.catalog.given = context
        method, params = packet['method'], packet.get('params', {})
        fence = []

        def read():
            result = complete(self.host.dispatch(json.loads(json.dumps(packet))))  # dispatch consumes its params
            found = bool(ready(self.db, method, json.loads(json.dumps(params)), since, store=self.store))
            fence.append(syncer.reader_fence(self.store, method, result, params.get('operation')))
            return result, found
        result, found = self.snapshot(read)
        captured = fence[0] if fence else None
        if captured is None:
            result = decorate_writer(self.core_page, packet, result)
        return (result, found, captured) if with_fence else (result, found)


class _Conn:
    """One handed-off connection in the Reader: its request (the packet, the core's Catalog context and the core's
    monotonic clock at the hand-off), its reply in flight, its hold, and the stamps of its stages (``STAGES``: the
    front door's ``took`` and ``flushed``, the front's ``received``, ``gave``, ``answered`` and ``written``, the query
    process's ``began`` and ``ended``)."""
    __slots__ = ('sock', 'fd', 'text', 'method', 'out', 'progress', 'phase', 'hold', 'arrived', 'deadline', 'key',
                 'expired', 'timer', 'given', 'at', 'looked', 'kind', 'took', 'flushed', 'received', 'gave', 'began',
                 'ended', 'answered', 'written', 'was_held', 'size', 'peer', 'via', 'subscribe_rev', 'operation',
                 'caller', 'ok')

    def __init__(self, sock, text, method, given=None, at=None):
        self.sock, self.fd, self.text, self.method = sock, sock.fileno(), text, method
        self.out, self.progress, self.phase = None, time.monotonic(), 'queued'
        self.hold = self.deadline = self.timer = None
        self.expired = self.looked = False
        self.arrived = time.monotonic()
        self.given, self.at = given, at if type(at) in (int, float) else self.arrived
        self.key = id(self)
        self.kind = method
        self.took = self.flushed = self.received = self.gave = self.began = self.ended = None
        self.answered = self.written = self.size = self.peer = None
        self.was_held, self.via = False, 'core'
        self.subscribe_rev = None
        self.operation = self.caller = self.ok = None  # its §5.2 keys, and whether its answer was ok

    def packet(self):
        """A fresh copy of the request's packet each run (dispatch consumes its params)."""
        return json.loads(self.text)['packet']

    def context(self):
        """The core's Catalog context for this look: exactly as handed off for the first look (the core's answer at
        that moment); a held request's later looks advance its two clocks by the time since the hand-off (the core's
        clocks are this machine's: they move together)."""
        given, first = self.given, not self.looked
        self.looked = True
        if given is None or first:
            return given
        elapsed = max(0.0, time.monotonic() - self.at)
        return {**given, **{key: given[key] + elapsed for key in ('now', 'settled_now')
                            if type(given.get(key)) in (int, float)}}


HOLD_METHODS = frozenset(('session', 'changes', 'rows_changed'))


class _Job:
    """A connection's request for a worker: answer it, or hold it while nothing is there yet (subscribe; §7's since
    and wait). In the front ``conn`` is the caller's :class:`_Conn`; in a query process it is the :class:`_Request`
    the front sent (the packet, the context for this look, whether its wait ran out)."""
    __slots__ = ('conn', 'id', 'given', 'abandoned')

    def __init__(self, conn):
        self.conn = conn
        self.id, self.given, self.abandoned = None, None, False

    def run(self, reads):
        packet = self.conn.packet()
        method = packet.get('method')
        if method == 'subscribe':
            return _subscribe(reads, packet, initial_rev=getattr(self.conn, 'subscribe_rev', None))
        if method == 'antigravity':
            return _neon(reads, packet, self.conn)
        if method in HOLD_METHODS and catalog_waits() is not None:
            return _since(reads, packet, self.conn)
        response, fence = reads.answer(packet, self.conn.context(), with_fence=True)
        return _reply(packet, response, fence)


def _neon(reads, packet, conn):
    """A stored Neon read (part 1 R4): its answer, by ``agy_reads.answer``. A ``changes`` with ``hold_ms`` is the held
    ``changes`` of §5.8: one look; rows, a refusal, or a run-out wait answer at once; otherwise a hold the front keeps
    (no worker, no read transaction) until a ``data_version`` wake finds a version above ``since``, or ``hold_ms``."""
    response, fence = reads.answer(packet, with_fence=True)
    params = packet['params']
    if (params.get('operation') != 'changes' or not params.get('hold_ms') or not response['ok']
            or response['result']['rows'] or conn.expired):
        return _reply(packet, response, fence)
    return 'hold', ('since', 'antigravity', params, params.get('since', 0), params['hold_ms'] / 1000)


def _since(reads, packet, conn):
    """§7: ``since`` and ``wait`` split out by ``catalog.hold_terms``; one look (the ordinary answer and
    ``catalog.hold_ready`` in one snapshot): the ordinary answer when something is past V, else a hold until the wait
    ends, then ``{changed: false, version}``. A malformed request is refused at once, never held."""
    terms, ready = catalog_waits()
    method, params = packet['method'], packet.get('params', {})
    try:
        params, since, wait = terms(method, params)
    except Exception as error:
        return 'reply', reply_bytes(envelope(error))
    ordinary = {**packet, 'params': params}
    context = conn.context()
    if since is None:
        response, fence = reads.answer(ordinary, context, with_fence=True)
        return _reply(ordinary, response, fence)
    try:
        result, found, fence = reads.look(ordinary, ready, since, context, with_fence=True)
    except Exception as error:
        return 'reply', reply_bytes(envelope(error))
    if found:
        return _reply(ordinary, {'ok': True, 'result': result}, fence)
    if not wait or conn.expired:
        return _reply(ordinary, _unchanged(method, result, since), fence)
    return 'hold', ('since', method, params, since, wait)


def _unchanged(method, result, since):
    """The deadline answer ``{changed: false, version}``: for a question, the version its ordinary answer (taken in
    the same look) is complete through, the caller's next ``since``; for ``rows_changed``, the rows' stamp it waited
    past."""
    version = since if method == 'rows_changed' else result.get('version') if isinstance(result, dict) else None
    return {'ok': True, 'result': {'changed': False, 'version': version,
                                  **({'writer': result['writer']} if method == 'changes' and
                                     isinstance(result, dict) and 'writer' in result else {})}}


def _subscribe(reads, packet, initial_rev=None):
    """``subscribe`` is ``replay`` that waits for an event or own-sid revision/forget change."""
    params = packet.get('params', {})
    sid = params.get('execution_id') if isinstance(params, dict) else None
    replay_packet = {**packet, 'method': 'replay'}
    response, fence = reads.answer(replay_packet, with_fence=True)
    if not response['ok']:
        return _reply(replay_packet, response, fence)
    result = response['result']
    rev = int(((result.get('retention') or {}).get('revision')) or 0)
    if result['events'] or result.get('gap') or (initial_rev is not None and rev != initial_rev):
        return _reply(replay_packet, response, fence)
    after = int(str(result['cursor']).rpartition(':')[2])
    return 'hold', ('subscribe', _host.native_id(sid) if sid is not None else None, after, rev)


class _Wake:
    """One re-ask of every held caller, in one snapshot: which of them now has something to answer. The front gives
    one to an idle query process, ahead of the queue, with every caller held at that moment."""
    __slots__ = ('entries', 'id', 'given', 'abandoned')

    def __init__(self, entries):
        self.entries = entries
        self.id, self.given, self.abandoned = None, None, False

    def run(self, reads):
        waits = catalog_waits()

        def ready():
            heads, revs, tombs, asked, found = {}, {}, {}, {}, []
            for key, hold in self.entries:
                if hold[0] == 'subscribe':
                    _, sid, after, rev = hold
                    if sid not in heads:
                        sql, args = 'SELECT COALESCE(MAX(seq),0) FROM events', ()
                        if sid is not None:
                            sql, args = sql + ' WHERE sid=?', (sid,)
                        heads[sid] = reads.db.execute(sql, args).fetchone()[0]
                    if sid not in revs:
                        revs[sid] = reads.store.source_revision(sid)
                    if sid not in tombs:
                        tombs[sid] = sid is not None and reads.store._tombstone_working_store(sid) is not None
                    if heads[sid] > after or revs[sid] != rev or tombs[sid]:
                        found.append(key)
                elif hold[1] == 'antigravity':  # a held Neon changes (part 1 R4): any version above since
                    _, _, params, since, _ = hold
                    if agy_reads.changed_since(reads.db, since, params.get('ids')):
                        found.append(key)
                elif waits is not None:
                    _, method, params, since, _ = hold
                    same = (method, json.dumps(params, sort_keys=True), since)  # one look per distinct question
                    if same not in asked:
                        try:
                            asked[same] = waits[1](reads.db, method, json.loads(same[1]), since, store=reads.store)
                        except Exception:
                            asked[same] = True  # its own run answers its own error
                    if asked[same]:
                        found.append(key)
            return found
        try:
            return 'woke', reads.snapshot(ready)
        except Exception:
            return 'woke', [key for key, _ in self.entries]  # each re-runs its own question and answers its own error


class _Fenced:
    """One worker reply waiting in the Reader front for the Syncer's published durability boundary (part 1 R8)."""
    __slots__ = ('conn', 'payload', 'fence', 'needs_writer', 'since')

    def __init__(self, conn, payload, fence, needs_writer, since):
        self.conn = conn
        self.payload = payload
        self.fence = fence
        self.needs_writer = bool(needs_writer)
        self.since = since


# @beacon[
#   id=opc@reader._Reader,
#   slice_labels=opc-basic,opc-host-core,
#   kind=ast,
#   comment=The Reader front loop (one thread): maps handed core_page_fd via CorePage, accepts hand-offs from core and door that reader_bound admits (overflow past 256 answers ReaderUnavailable busy), dispatches to idle query workers (inventory by all and Neon changes from 0 to bulk), streams replies non-blockingly (30 s slow-caller drop), holds subscribe/since/wait and held Neon changes on one data_version watcher, and holds fenced replies in its own bounded fenced set (FENCED_MAX=128; busy on overflow; no timer release) re-checked via non-blocking syncer.fence_covered on each wake and every 1 ms, stamping CorePage writer age via decorate_writer on fenced card/changes answers only after release (part 1 R8). Tracks stage histograms, per-operation/per-caller maps and health.reader.fenced, and exits cleanly on core EOF.,
# ]
class _Reader:
    """The Reader's front: one loop for hand-offs, the queue, the workers' channels, senders, holds, fenced answers
    and status. It reads nothing from SQLite itself but the watcher's ``PRAGMA data_version`` and (while fences are
    held, at most every 50 ms with zero busy timeout) ``meta.sync_run``: every answer comes from a worker process. It
    maps the core's shared ``CorePage`` read-only to stamp post-fence writer age on fenced card/changes replies
    immediately after ``syncer.fence_covered`` releases them (part 1 R8). It times each answered request's stages
    (``STAGES``), from the stamps the front door sent with it, its own and its query process's, when the caller hangs
    up after its reply."""

    def __init__(self, sock, config):
        self.sock = sock
        self.sock.setblocking(False)
        self.config, self.root = config, Path(config.get('root') or '.')
        self.core_page = CorePage(config['core_page_fd']) if config.get('core_page_fd') is not None else None
        self.query_jobs, self.bulk_jobs = collections.deque(), collections.deque()
        self.workers = {}       # (role, slot) -> _Worker: each query process's (and the bulk one's) channel
        self.counts = collections.Counter()
        self.taken = 0
        self.pending = 0        # requests queued or on a worker and not yet finished (this loop's own count)
        self.next_id = 0
        self.held = {}          # key -> _Conn whose request waits for a change
        self.fenced = {}        # key -> _Fenced waiting for syncer.fence_covered (outside HELD_MAX; cap FENCED_MAX)
        self.fence_timer = None
        self.last_fence_run = 0.0
        self.sending = {}       # key -> _Conn with reply bytes still to write
        self.after = {}         # key -> _Conn after its reply: a later packet is refused, an idle one dropped
        self.closing = False
        self.loop = self.done = self.watch_db = None
        self.data_version = None
        self.extra_paths, self.extra = list(config.get('watch') or []), {}  # item 69, 3: path -> (inode, db, version)
        self.watching = False
        self.wake = None          # the _Wake a worker holds now
        self.wake_wanted = False  # a change seen that no wake has looked at yet (never lost to a wake in flight)
        self.wake_due = False     # a wake to give the next idle query process, ahead of the queue
        self.last_wake = 0.0
        self.last_status = 0.0
        self.last_tick = None
        self.status_dirty = True
        self.stages = _Stages()
        self.stages_dirty, self.last_stages = False, 0.0
        # P1 §5.2: the Reader's answers per operation and per caller (health.reader.verbs_by_*), the core's own keys
        # and fields: the advertised Neon operations come from the core's Runtime at the spawn.
        advertised = list(config.get('operations') or ())
        self.verbs = metrics.VerbCounters(operations=lambda: advertised)
        self.trace = None         # a scratch host's per-request trace (TRACE_ENV)
        self.door_sock = None     # the door's channel (DECISION [ap:QEPPTB]): its hand-offs, as the core's
        self.door_taken = 0       # hand-offs taken off it, told back to the door (its own in-flight bound)

    async def main(self):
        self.loop = asyncio.get_running_loop()
        self.done = self.loop.create_future()
        directory = os.environ.get(TRACE_ENV)
        if directory:
            try:
                self.trace = _Trace(directory)
            except OSError:
                self.trace = None  # a trace is a scratch measurement: never a reason not to serve
        try:
            try:
                self.watch_db = _connect(self.root)
                self.watch_db.execute('PRAGMA data_version').fetchone()  # the watcher's store files open from start
            except Exception:
                _report('cannot open the store read-only')
                return
            self.loop.add_reader(self.sock.fileno(), self._from_core)
            self._status('ready')
            self.loop.call_later(STATUS_EVERY, self._tick)
            await self.done
        finally:
            self._close_resources()

    def _close_resources(self):
        self._disarm_fence_poll()
        if self.core_page is not None:
            self.core_page.close()
            self.core_page = None
        if self.watch_db is not None:
            try:
                self.watch_db.close()
            except Exception:
                pass
            self.watch_db = None
        for _, db, _ in list(self.extra.values()):
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass
        self.extra.clear()

    # the workers ---------------------------------------------------------------------------------------------------
    def _worker_channel(self, data, fds):
        """The core's broker: one worker's end of a fresh channel (a new worker, or this new front)."""
        try:
            told = json.loads(data[1:])
        except ValueError:
            told = None
        if not isinstance(told, dict) or not fds or told.get('role') not in ('query', 'bulk') or self.closing:
            for fd in fds:
                os.close(fd)
            return
        for fd in fds[1:]:
            os.close(fd)
        try:
            sock = socket.socket(fileno=fds[0])
        except OSError:
            os.close(fds[0])
            return
        sock.setblocking(False)
        old = self.workers.get((told['role'], told.get('slot')))
        if old is not None:
            self._detach(old)  # that slot's process restarted: what its old one held ended with it
        worker = _Worker(sock, told['role'], told.get('slot'), told.get('pid'))
        self.workers[(worker.role, worker.slot)] = worker
        self.loop.add_reader(worker.fd, self._from_worker, worker)
        self.status_dirty = True
        self._dispatch()

    def _detach(self, worker):
        """A worker's channel ended (its process exited, or its slot's next process replaced it): what it held is
        answered ReaderUnavailable (a wake is given again), never run again here."""
        if self.workers.get((worker.role, worker.slot)) is worker:
            del self.workers[(worker.role, worker.slot)]
        try:
            self.loop.remove_reader(worker.fd)
        except (ValueError, OSError):
            pass
        try:
            worker.sock.close()
        except OSError:
            pass
        job, worker.job = worker.job, None
        if job is not None:
            self._unanswered(job, 'lost', 'the read process answering this request ended')
        self.status_dirty = True

    def _unanswered(self, job, counter, message):
        """``job`` will get no answer from its worker: a wake is given again; a request is told ReaderUnavailable
        (nothing more of it runs here; a required caller asks again, as for any read the Reader could not take)."""
        if isinstance(job, _Wake):
            if self.wake is job:
                self.wake, self.wake_wanted = None, True
            return
        if job.abandoned:
            return
        job.abandoned = True
        self.pending -= 1
        self.counts[counter] += 1
        self._send(job.conn, reply_bytes(unavailable(message)))
        self._maybe_exit()

    def _dispatch(self):
        """Give each idle worker one request: a due wake first, ahead of the queue (with every caller held now), then
        the queue in order; the bulk process takes only the bulk queue."""
        for worker in list(self.workers.values()):
            while worker.job is None and not self.closing and self.workers.get((worker.role, worker.slot)) is worker:
                if worker.role == 'query' and self.wake_due:
                    self.wake_due = False
                    if not self.held:
                        continue
                    job = self.wake = _Wake([(key, conn.hold) for key, conn in self.held.items()])
                elif worker.role == 'query' and self.query_jobs:
                    job = self.query_jobs.popleft()
                elif worker.role == 'bulk' and self.bulk_jobs:
                    job = self.bulk_jobs.popleft()
                else:
                    break
                if not self._give(worker, job):
                    break

    def _give(self, worker, job):
        """One request to one idle worker, never waiting: a wake with its held callers, or a caller's request with
        the context for this look. A channel that cannot take it now leaves it first in line again."""
        self.next_id += 1
        job.id, fds, looked = self.next_id, [], None
        try:
            if isinstance(job, _Wake):
                data, fds = _pack({'op': 'wake', 'id': job.id, 'entries': job.entries})
            else:
                looked = job.conn.looked
                data, fds = _pack({'op': 'job', 'id': job.id, 'context': job.conn.context(),
                                   'expired': job.conn.expired, 'subscribe_rev': job.conn.subscribe_rev},
                                  job.conn.text)
            if fds:
                socket.send_fds(worker.sock, [data], fds, socket.MSG_DONTWAIT)
            else:
                worker.sock.send(data, socket.MSG_DONTWAIT)
        except OSError as error:
            if isinstance(job, _Wake):
                self.wake, self.wake_due = None, True
            else:
                job.conn.looked = looked
                (self.bulk_jobs if worker.role == 'bulk' else self.query_jobs).appendleft(job)
            if not isinstance(error, (BlockingIOError, InterruptedError)):
                self._detach(worker)  # its channel is broken: its process is gone, or going
            return False
        finally:
            for fd in fds:
                os.close(fd)
        worker.job, job.given = job, time.monotonic()
        if isinstance(job, _Job):
            job.conn.phase, job.conn.gave = 'running', job.given
        self.status_dirty = True
        return True

    def _from_worker(self, worker):
        while self.workers.get((worker.role, worker.slot)) is worker:
            try:
                data, fds, flags, _ = socket.recv_fds(worker.sock, INLINE_MAX + 64, 1, socket.MSG_DONTWAIT)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                data, fds, flags = b'', [], 0
            if not data and not fds:
                self._detach(worker)  # the worker exited: the core restarts it, and brokers its next channel
                self._dispatch()
                return
            job = worker.job
            try:
                if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
                    for fd in fds:
                        os.close(fd)
                    raise ValueError('a worker message was cut short')
                header, payload = _unpack(data, fds)  # closes every descriptor that came with it
            except (OSError, ValueError, struct.error):
                worker.job = None
                if job is not None:
                    self._unanswered(job, 'lost', 'the read process answering this request ended')
                self._dispatch()
                continue
            if job is None or header.get('id') not in (job.id, None):
                continue  # not the request it holds (never sent twice): nothing to answer; None: it could not read it
            worker.job, self.status_dirty = None, True
            kind = header.get('kind')
            if kind == 'reply' and isinstance(job, _Job):  # its stages' stamps: the query process's, then the front's
                conn = job.conn
                conn.began, conn.ended = (value if type(value) in (int, float) else None
                                          for value in (header.get('began'), header.get('ended')))
                conn.answered = time.monotonic()
                outcome = (kind, (payload, _unpack_fence(header.get('fence')), bool(header.get('needs_writer'))))
            else:
                outcome = (kind, header.get('value'))
            self._finished(job, outcome)
            self._dispatch()
            if self.fenced:
                self._check_fences()

    def _put(self, jobs, job):
        self.pending += 1
        jobs.append(job)
        self._dispatch()

    def _queued(self):
        return len(self.query_jobs) + len(self.bulk_jobs)

    # hand-offs ---------------------------------------------------------------------------------------------------
    def _from_core(self):
        taken = 0
        while not self.closing:
            try:
                data, fds, flags, _ = socket.recv_fds(self.sock, INLINE_MAX + 64, 2, socket.MSG_DONTWAIT)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                data, fds, flags = b'', [], 0
            if not data and not fds:
                self._core_gone()
                break
            if data[:1] == b'W':
                self._worker_channel(data, fds)  # the core's broker, never a hand-off
                continue
            if data[:1] == b'D':
                self._door_channel(fds)  # the core's broker of the door's channel
                continue
            taken += 1
            self.taken += 1
            self._admit(data, fds, flags, time.monotonic())
        if taken:
            self.status_dirty = True
            if time.monotonic() - self.last_status >= .02:
                self._status()
        if self.fenced:
            self._check_fences()

    def _door_channel(self, fds):
        """The core's broker: the door's end of a fresh channel (a new door, or this new front). Its hand-offs are
        admitted exactly as the core's are."""
        for fd in fds[1:]:
            os.close(fd)
        if not fds:
            return
        if self.closing:
            os.close(fds[0])
            return
        self._drop_door()  # a door restarted: its old channel ended with it
        try:
            sock = socket.socket(fileno=fds[0])
        except OSError:
            os.close(fds[0])
            return
        sock.setblocking(False)
        self.door_sock, self.door_taken = sock, 0
        self.loop.add_reader(sock.fileno(), self._from_door, sock)

    def _from_door(self, sock):
        """The door's hand-offs off its channel, each admitted as one of the core's; then how many were taken, told
        back without waiting (the door's in-flight bound, as the core's status gives the core its own)."""
        taken = 0
        while sock is self.door_sock and not self.closing:
            try:
                data, fds, flags, _ = socket.recv_fds(sock, INLINE_MAX + 64, 2, socket.MSG_DONTWAIT)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                data, fds, flags = b'', [], 0
            if not data and not fds:
                self._drop_door()  # the door ended: the core restarts it, and brokers its next channel
                return
            taken += 1
            self.door_taken += 1
            self._admit(data, fds, flags, time.monotonic())
        if taken and sock is self.door_sock:
            self.status_dirty = True
            try:
                sock.send(json.dumps({'op': 'taken', 'n': self.door_taken}).encode(), socket.MSG_DONTWAIT)
            except OSError:
                pass  # the door reads it when it can; a later one carries the count
        if self.fenced:
            self._check_fences()

    def _drop_door(self):
        sock, self.door_sock = self.door_sock, None
        if sock is not None:
            try:
                self.loop.remove_reader(sock.fileno())
            except (ValueError, OSError):
                pass
            sock.close()

    def _admit(self, data, fds, flags, received=None):
        """One hand-off off the front's socket (``received``: when, for its stages): a Reader verb is queued for a
        worker, the rest answered at once."""
        if not fds or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
            for fd in fds:
                os.close(fd)
            return
        conn_fd, extra = fds[0], fds[1:]
        try:
            if data[:1] == b'M' and extra:
                with os.fdopen(extra.pop(0), 'rb') as payload:
                    text = payload.read()
            else:
                text = data[1:]
            for fd in extra:
                os.close(fd)
            sock = socket.socket(fileno=conn_fd)
        except OSError:
            os.close(conn_fd)
            return
        sock.setblocking(False)
        try:
            request = json.loads(text)
            packet = request['packet']
            method, given, at = packet.get('method'), request.get('context'), request.get('at')
            took, flushed, via = request.get('took'), request.get('flushed'), request.get('via')
        except (ValueError, AttributeError, KeyError, TypeError):
            packet, method, given, at, took, flushed, via = None, None, None, None, None, None, None
        conn = _Conn(sock, text, method, given if isinstance(given, dict) else None, at)
        conn.took, conn.flushed = (value if type(value) in (int, float) else None for value in (took, flushed))
        conn.received, conn.via = received, via if via == 'door' else 'core'
        if self.trace is not None:  # a scratch host's trace names each caller, so its own probe can be matched
            try:
                conn.peer = struct.unpack('3i', sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]
            except OSError:
                conn.peer = None
        if packet is None or not reader_bound(packet):
            self._send(conn, reply_bytes({'ok': False, 'error': 'ValueError', 'message': 'not a Reader verb',
                                          'code': OPERATION_FAILED}))
            return
        conn.operation, conn.caller = self.verbs.operation_key(method, packet), metrics.caller_key(packet)
        jobs = self._jobs_for(conn)
        if jobs is self.bulk_jobs:  # the bulk process's export pages: never timed with the ordinary pages
            conn.kind = 'inventory_all' if method == 'inventory' else 'antigravity_from_0'
        if self._queued() >= QUEUE_MAX:
            self.counts['busy'] += 1
            self._send(conn, reply_bytes(unavailable('busy')))
            return
        self._put(jobs, _Job(conn))

    def _jobs_for(self, conn):
        """The bulk process takes the whole-inventory reads: ``inventory`` by all, and a Neon ``changes`` from 0
        (History's capture, part 1 R4); every other request a query process."""
        if conn.method in ('inventory', 'antigravity'):
            try:
                params = conn.packet().get('params') or {}
            except (ValueError, AttributeError, KeyError, TypeError):
                params = {}
            if isinstance(params, dict) and params.get('by') == 'all' and conn.method == 'inventory':
                return self.bulk_jobs
            since = params.get('since', 0) if isinstance(params, dict) else None
            if conn.method == 'antigravity' and params.get('operation') == 'changes' and type(since) is int \
                    and since == 0:
                return self.bulk_jobs
        return self.query_jobs

    def _finished(self, job, outcome):
        kind, value = outcome
        if isinstance(job, _Wake):
            if self.wake is job:
                self.wake = None
            if not job.abandoned and kind == 'woke':
                self._woke(value)
            return
        if job.abandoned:
            return  # already told ReaderUnavailable (its worker went silent): this late answer is not sent
        self.pending -= 1
        if kind == 'reply':
            if isinstance(value, tuple):
                payload, fence, needs_writer = value
            else:
                payload, fence, needs_writer = value, None, False
            if fence is not None:
                self._fence(job.conn, bytes(payload), fence, needs_writer)
            else:
                self._deliver(job.conn, payload)
        elif kind == 'hold':
            job.conn.was_held = True  # it waits on purpose: counted in the stages' held, never timed
            self._hold(job.conn, value)
        else:
            self._close(job.conn)
        self._maybe_exit()

    def _deliver(self, conn, data):
        """Send one completed reply (unfenced, or released from the fenced set)."""
        self.counts['answered'] += 1
        conn.ok = bytes(data[8:18]) == b'{"ok":true'  # its envelope, as wire.write_packet encodes it
        self._send(conn, data)

    # fenced replies (part 1 R8) ------------------------------------------------------------------------------------
    def _fence(self, conn, payload, fence, needs_writer):
        """Hold a fenced reply in the Reader front until the Syncer's published boundary covers it (or send at once
        if already covered). At ``FENCED_MAX``, drop and answer ``busy`` (never reporting an admission)."""
        from . import syncer
        if self.closing:
            self._close(conn)
            return
        if self.fenced:
            self._check_fences()
        boundary = syncer._boundary_read(self.root)
        shm = syncer._shm_position(self.root) if fence[1][0] is None else None
        if shm is not None:
            fence = (fence[0], shm)
        if syncer.fence_covered(self.root, fence, boundary=boundary, shm=shm, check_run=False):
            self._release_fenced(_Fenced(conn, payload, fence, needs_writer, time.monotonic()))
            return
        if len(self.fenced) >= FENCED_MAX:
            self.counts['busy'] += 1
            conn.answered = None
            self.status_dirty = True
            self._send(conn, reply_bytes(unavailable('busy')))
            self._push_status()
            return
        now = time.monotonic()
        conn.phase = 'fenced'
        self.fenced[conn.key] = _Fenced(conn, payload, fence, needs_writer, now)
        self.counts['fenced_peak'] = max(self.counts['fenced_peak'], len(self.fenced))
        self.loop.add_reader(conn.fd, self._fenced_input, conn)
        self.status_dirty = True
        self._push_status()
        self._arm_fence_poll()

    def _encode_fenced(self, entry):
        """Encode a released fenced reply, stamping fresh ``CorePage`` writer age right before send if needed."""
        if not entry.needs_writer:
            return entry.payload
        response = json.loads(entry.payload.decode('utf-8'))
        if isinstance(response, dict) and response.get('ok'):
            response['result'] = decorate_writer(self.core_page, entry.conn.packet(), response.get('result'))
        return reply_bytes(response)

    def _release_fenced(self, entry):
        """Encode (with post-fence writer age when needed) and send one released fenced reply."""
        try:
            data = self._encode_fenced(entry)
        except Exception:
            self._close(entry.conn)
            return
        self._deliver(entry.conn, data)

    def _push_status(self):
        if time.monotonic() - self.last_status >= .02:
            self._status()

    def _fenced_input(self, conn):
        try:
            data = conn.sock.recv(1, socket.MSG_PEEK)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b''
        self._unfence(conn)
        if not data:
            self.counts['dropped_gone'] += 1
            self._close(conn)  # caller hung up while fenced: drop answer and decrement fenced immediately
        else:
            self.counts['later_refused'] += 1
            conn.answered = None
            self._send(conn, reply_bytes(ONE_REQUEST), last=True)
        self._push_status()

    def _unfence(self, conn):
        if self.fenced.pop(conn.key, None) is not None:
            try:
                self.loop.remove_reader(conn.fd)
            except (ValueError, OSError):
                pass
            if not self.fenced:
                self._disarm_fence_poll()
            self.status_dirty = True

    def _arm_fence_poll(self):
        if self.fence_timer is None and self.fenced and not self.closing:
            from . import syncer
            self.fence_timer = self.loop.call_later(syncer.FENCE_POLL_SECONDS, self._fence_poll)

    def _disarm_fence_poll(self):
        if self.fence_timer is not None:
            self.fence_timer.cancel()
            self.fence_timer = None

    def _fence_poll(self):
        self.fence_timer = None
        if not self.fenced or self.closing:
            return
        self._check_fences()
        if self.fenced and not self.closing:
            self._arm_fence_poll()

    def _check_fences(self):
        """One shared boundary read (+ one -shm read only while some fence's position is unknown, + one
        zero-busy-timeout ``meta.sync_run`` read at most every 50 ms) serves every held fenced answer (part 1 R8)."""
        if not self.fenced or self.closing:
            return
        from . import syncer
        boundary = syncer._boundary_read(self.root)
        need_shm = any(entry.fence[1][0] is None for entry in self.fenced.values())
        shm = syncer._shm_position(self.root) if need_shm else None
        released, remaining = [], []
        for entry in list(self.fenced.values()):
            if entry.fence[1][0] is None and shm is not None:
                entry.fence = (entry.fence[0], shm)
            if syncer.fence_covered(self.root, entry.fence, boundary=boundary, shm=shm, check_run=False):
                released.append(entry)
            else:
                remaining.append(entry)
        if remaining:
            now = time.monotonic()
            if now - self.last_fence_run >= syncer.FENCE_RUN_SECONDS:
                self.last_fence_run = now
                run = syncer._sync_run_nowait(self.watch_db)
                if run is not syncer._RUN_UNKNOWN:
                    for entry in remaining:
                        if syncer.fence_covered(self.root, entry.fence, boundary=boundary, shm=shm,
                                                check_run=True, run=run):
                            released.append(entry)
        for entry in released:
            if self.fenced.get(entry.conn.key) is entry:
                self._unfence(entry.conn)
                self._release_fenced(entry)
        if released:
            self._push_status()

    # held callers --------------------------------------------------------------------------------------------------
    def _hold(self, conn, hold):
        if self.closing:
            self._close(conn)
            return
        if len(self.held) >= HELD_MAX:
            if hold[0] == 'subscribe':
                self.counts['busy'] += 1
                self._send(conn, reply_bytes(unavailable('busy')))  # ruling 32: never an empty page
            else:
                conn.expired = True  # §6: beyond 1,024 held, wait answers at once
                self._put(self.query_jobs, _Job(conn))
            return
        conn.hold, conn.phase = hold, 'held'
        if hold[0] == 'subscribe' and conn.subscribe_rev is None:
            conn.subscribe_rev = hold[3]
        if hold[0] == 'since':
            if conn.deadline is None:
                conn.deadline = conn.arrived + hold[4]
            conn.timer = self.loop.call_later(max(0.0, conn.deadline - time.monotonic()), self._expire, conn)
        self.held[conn.key] = conn
        self.counts['held_peak'] = max(self.counts['held_peak'], len(self.held))
        self.loop.add_reader(conn.fd, self._held_input, conn)
        self.status_dirty = True
        if hold[1] == 'antigravity':
            # §5.8, 1: one query on registration, so a commit between its look and this hold is never missed (the
            # watcher may have seen it already, for the callers held then).
            self.wake_wanted = True
        if not self.watching:
            self.watching = True
            self.data_version = None
            self.loop.call_later(WATCH_EVERY, self._watch)

    def _expire(self, conn):
        """A wait ran out: one last look, then the deadline answer (``{changed: false, version}``)."""
        conn.timer = None
        if self.held.get(conn.key) is conn:
            self._unhold(conn)
            conn.expired, conn.phase = True, 'queued'
            self._put(self.query_jobs, _Job(conn))

    def _held_input(self, conn):
        try:
            data = conn.sock.recv(1, socket.MSG_PEEK)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b''
        self._unhold(conn)
        if not data:
            self.counts['dropped_gone'] += 1
            self._close(conn)  # the caller hung up: dropped at once, not at its next wake
        else:
            self.counts['later_refused'] += 1
            self._send(conn, reply_bytes(ONE_REQUEST), last=True)

    def _unhold(self, conn):
        if conn.timer is not None:
            conn.timer.cancel()
            conn.timer = None
        if self.held.pop(conn.key, None) is not None:
            try:
                self.loop.remove_reader(conn.fd)
            except (ValueError, OSError):
                pass
            self.status_dirty = True

    def _watch(self):
        """The one watcher: ``PRAGMA data_version`` (and each extra database's) every 20 ms while anyone is held. A
        change is remembered until a wake looks at it, and at most 20 wakes a second go out, each to an idle query
        process ahead of the queue; a wake its process leaves unanswered for 1 s is given to another one."""
        if not self.held or self.closing:
            self.watching = False
            return
        try:
            version = self.watch_db.execute('PRAGMA data_version').fetchone()[0]
        except sqlite3.Error:
            version = None
        changed = version is None or version != self.data_version
        self.data_version = version
        if self._extra_moved() or changed:
            self.wake_wanted = True
        now = time.monotonic()
        if self.wake is not None and now - self.wake.given >= WAKE_STALE:
            self.wake.abandoned, self.wake, self.wake_wanted = True, None, True  # its process stopped or stuck
        if self.wake_wanted and self.wake is None and not self.wake_due and now - self.last_wake >= REASK_EVERY:
            self.wake_wanted, self.wake_due, self.last_wake = False, True, now
            self._dispatch()
        if self.fenced:
            self._check_fences()
        self.loop.call_later(WATCH_EVERY, self._watch)

    def _extra_moved(self):
        """Whether an extra database the core named (R1's rows file) committed, appeared or was replaced since the
        last look: its own ``data_version``, read on its own read-only connection."""
        moved = False
        for path in self.extra_paths:
            try:
                inode = os.stat(path).st_ino
            except OSError:
                inode = None
            known = self.extra.get(path)
            if known is None or known[0] != inode:
                if known is not None and known[1] is not None:
                    known[1].close()
                try:
                    db = _connect(self.root, path) if inode is not None else None
                except sqlite3.Error:
                    db = None
                known = self.extra[path] = (inode, db, None)
                moved = True
            if known[1] is not None:
                try:
                    version = known[1].execute('PRAGMA data_version').fetchone()[0]
                except sqlite3.Error:
                    version = None
                if version != known[2]:
                    self.extra[path] = (known[0], known[1], version)
                    moved = True
        return moved

    def _woke(self, keys):
        for key in keys:
            conn = self.held.get(key)
            if conn is not None:
                self._unhold(conn)
                conn.phase = 'queued'
                self._put(self.query_jobs, _Job(conn))  # admitted already: never refused busy here

    # replies -------------------------------------------------------------------------------------------------------
    def _send(self, conn, data, last=False):
        """Write ``data`` without blocking; what does not fit waits for the caller, who is dropped after 30 s of not
        reading. After the reply the connection stays the Reader's: a later packet is refused, an idle one dropped."""
        if data is None:
            self._close(conn)
            return
        conn.out, conn.progress, conn.phase = memoryview(data), time.monotonic(), 'last' if last else 'sending'
        conn.size = len(data)
        self._flush(conn)

    def _flush(self, conn):
        try:
            while conn.out:
                sent = conn.sock.send(conn.out)
                conn.out = conn.out[sent:]
                conn.progress = time.monotonic()
        except (BlockingIOError, InterruptedError):
            if conn.key not in self.sending:
                self.sending[conn.key] = conn
                self.loop.add_writer(conn.fd, self._flush, conn)
            return
        except OSError:
            self._stop_sending(conn)
            self.counts['dropped_gone'] += 1
            self._count(conn, lost=True)
            self._close(conn)
            return
        conn.out = None
        conn.written = time.monotonic()
        self._stop_sending(conn)
        self._count(conn)
        if conn.phase == 'last' or self.closing:
            self._close(conn)
            self._maybe_exit()
            return
        conn.phase, conn.progress = 'after', conn.written
        self.after[conn.key] = conn
        self.loop.add_reader(conn.fd, self._later, conn)

    def _stop_sending(self, conn):
        if self.sending.pop(conn.key, None) is not None:
            try:
                self.loop.remove_writer(conn.fd)
            except (ValueError, OSError):
                pass

    def _later(self, conn):
        try:
            data = conn.sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b''
        self._end_after(conn)
        if not data:
            self._record(conn, time.monotonic())
            self._close(conn)  # the ordinary end: the caller read its reply and closed
        else:
            self.counts['later_refused'] += 1
            self._send(conn, reply_bytes(ONE_REQUEST), last=True)

    def _count(self, conn, lost=False):
        """P1 §5.2: one answered request into the per-operation and per-caller maps (the core's fields and 64-key
        caps), from the front door's ``took`` to its reply written (a held request: from its last look's give, so the
        hold it waited on purpose is not its time). A refusal the front gave itself is no answer."""
        if conn.answered is None or conn.operation is None:
            return
        start = conn.gave if conn.was_held else (conn.took if conn.took is not None else conn.at)
        elapsed = max(0.0, time.monotonic() - start) if start is not None else 0.0
        size = None if lost else max(0, (conn.size or 0) - 8)
        for table, key in ((self.verbs.by_operation, conn.operation), (self.verbs.by_caller, conn.caller)):
            table[metrics.VerbCounters._slot(table, key)].add(elapsed, size, bool(conn.ok) and not lost)
        conn.operation = None  # counted once
        self.stages_dirty = True

    def _record(self, conn, closed):
        """An answered request's caller hung up after its reply (the ordinary end): its stages (``STAGES``) into the
        histograms of its kind, and on a scratch host its stamps into the trace. A refusal is no answer, and a held
        request waited on purpose (counted, never timed)."""
        if conn.answered is None:
            return

        def ms(begin, end):
            return None if begin is None or end is None else max(0.0, (end - begin) * 1000)
        if self.trace is not None:
            self.trace.write({'kind': conn.kind, 'via': conn.via, 'peer': conn.peer, 'held': conn.was_held,
                              'bytes': conn.size,
                              'took': conn.took, 'flushed': conn.flushed, 'at': conn.at, 'received': conn.received,
                              'gave': conn.gave, 'began': conn.began, 'ended': conn.ended,
                              'answered': conn.answered, 'written': conn.written, 'closed': closed})
        self.stages_dirty = True
        if conn.was_held:
            self.stages.held += 1
            return
        self.stages.add(conn.kind, {
            'door': ms(conn.took, conn.at), 'flush': ms(conn.took, conn.flushed), 'transit': ms(conn.at, conn.received),
            'queue': ms(conn.received, conn.gave), 'to_worker': ms(conn.gave, conn.began),
            'run': ms(conn.began, conn.ended), 'from_worker': ms(conn.ended, conn.answered),
            'send': ms(conn.answered, conn.written), 'drain': ms(conn.written, closed),
            'answer': ms(conn.took if conn.took is not None else conn.at, conn.written),
            'total': ms(conn.took if conn.took is not None else conn.at, closed)})

    def _stages_out(self):
        """The histograms to the core, at most once a second and only when they moved (never waiting on it)."""
        if not self.stages_dirty or time.monotonic() - self.last_stages < STAGES_EVERY:
            return
        try:
            self.sock.send(json.dumps({'op': 'stages', 'stages': self.stages.view()},
                                      separators=(',', ':')).encode(), socket.MSG_DONTWAIT)
            for by, table in (('operation', self.verbs.by_operation), ('caller', self.verbs.by_caller)):
                # each map its own message: at most 64 keys, well inside the core's 64 KiB read
                self.sock.send(json.dumps({'op': 'verbs', 'by': by, 'map': metrics.VerbCounters.view_map(table)},
                                          separators=(',', ':')).encode(), socket.MSG_DONTWAIT)
        except OSError:
            return  # the core takes them at the next second
        self.stages_dirty, self.last_stages = False, time.monotonic()

    def _end_after(self, conn):
        if self.after.pop(conn.key, None) is not None:
            try:
                self.loop.remove_reader(conn.fd)
            except (ValueError, OSError):
                pass

    def _close(self, conn):
        self._stop_sending(conn)
        self._end_after(conn)
        self._unhold(conn)
        self._unfence(conn)
        conn.phase, conn.out = 'closed', None
        try:
            conn.sock.close()
        except OSError:
            pass

    # the clock -----------------------------------------------------------------------------------------------------
    def _tick(self):
        now = time.monotonic()
        gap = now - (self.last_tick or now) - STATUS_EVERY
        self.last_tick = now
        if gap > 1.0:  # this loop itself was stopped (frozen, or the machine was): not its workers' or callers' time
            for worker in self.workers.values():
                if worker.job is not None:
                    worker.job.given += gap
            for conn in (*self.sending.values(), *self.after.values()):
                conn.progress += gap
        for conn in list(self.sending.values()):
            if now - conn.progress >= SLOW_CALLER:
                self.counts['dropped_slow'] += 1
                self._close(conn)
        for conn in list(self.after.values()):
            if now - conn.progress >= SLOW_CALLER:
                self.counts['dropped_idle'] += 1
                self._close(conn)
        for worker in list(self.workers.values()):  # a stopped or stuck worker keeps its request, never the caller
            job = worker.job
            if isinstance(job, _Job) and not job.abandoned and now - job.given >= SLOW_CALLER:
                self._unanswered(job, 'stuck', 'the read process answering this request is not answering')
        if self.fenced:
            self._check_fences()
            if self.fenced:
                self.status_dirty = True
        self._status()
        self._stages_out()
        if self.trace is not None:
            self.trace.flush()
        if not self.closing:
            self.loop.call_later(STATUS_EVERY, self._tick)

    def _status(self, op='status'):
        if op == 'status' and not self.status_dirty and time.monotonic() - self.last_status < 1.0:
            return
        queued = self._queued()
        now = time.monotonic()
        oldest = max((now - entry.since for entry in self.fenced.values()), default=None)
        message = {'op': op, 'pid': os.getpid(), 'taken': self.taken, 'queued': queued,
                   'running': max(0, self.pending - queued), 'held': len(self.held), 'sending': len(self.sending),
                   'fenced': len(self.fenced),
                   'fenced_oldest_age_s': None if oldest is None else round(oldest, 3),
                   'fenced_oldest_age_ms': None if oldest is None else round(oldest * 1000, 1),
                   'workers': len(self.workers),  # holding: the workers the front has given a request not answered yet
                   'holding': sorted(f'{w.role}-{w.slot}' for w in self.workers.values() if w.job is not None),
                   **_usage(), **self.counts}
        try:
            self.sock.send(json.dumps(message).encode(), socket.MSG_DONTWAIT)
        except OSError:
            return  # the core reads our numbers when it can; we never wait for it
        self.last_status, self.status_dirty = now, False

    # the core's exit -----------------------------------------------------------------------------------------------
    def _core_gone(self):
        """The core is gone (or turned us off): no more hand-offs, held and fenced callers dropped, requests still
        queued told ReaderUnavailable (no worker outlives the core to run them), in-flight answers get the grace (each
        statement is cut at 200 ms anyway), then the process ends."""
        if self.closing:
            return
        self.closing = True
        self._disarm_fence_poll()
        try:
            self.loop.remove_reader(self.sock.fileno())
        except (ValueError, OSError):
            pass
        self._drop_door()  # no more hand-offs from the door either
        for conn in list(self.held.values()):
            self._close(conn)
        for entry in list(self.fenced.values()):
            self._close(entry.conn)
        for conn in list(self.after.values()):
            self._close(conn)
        self.wake_due = False
        for jobs in (self.query_jobs, self.bulk_jobs):
            while jobs:
                self._unanswered(jobs.popleft(), 'lost', 'the read process is stopping')
        self.loop.call_later(EXIT_GRACE, self._exit)
        self._maybe_exit()

    def _maybe_exit(self):
        if self.closing and not self.pending and not self.sending:
            self._exit()  # nothing left in flight: no reason to wait out the grace

    def _exit(self):
        self._close_resources()
        if self.trace is not None:
            self.trace.flush()
        if not self.done.done():
            self.done.set_result(None)


class _Worker:
    """The front's record of one worker process's channel: at most one request on it at a time."""
    __slots__ = ('sock', 'fd', 'role', 'slot', 'pid', 'job')

    def __init__(self, sock, role, slot, pid):
        self.sock, self.fd, self.role, self.slot, self.pid, self.job = sock, sock.fileno(), role, slot, pid, None


# ------------------------------------------------------------------------------- a Reader worker process (one worker)

class _Request:
    """A request as a worker process gets it from the front: the hand-off's text, the context for this look (the
    core's Catalog context, its clocks advanced for a held request's later looks: the front computes it), and whether
    its wait has run out. :class:`_Job` runs it exactly as it would the front's own connection."""
    __slots__ = ('text', 'given', 'expired', 'subscribe_rev')

    def __init__(self, text, given, expired, subscribe_rev=None):
        self.text, self.given, self.expired = text, given if isinstance(given, dict) else None, bool(expired)
        self.subscribe_rev = subscribe_rev

    def packet(self):
        return json.loads(self.text)['packet']

    def context(self):
        return self.given


# @beacon[
#   id=opc@reader._worker_main,
#   slice_labels=opc-basic,opc-host-core,
#   kind=ast,
#   comment=Runs one query or bulk worker in its own inherited interpreter with a read-only connection and per-statement VM budget; shared host read code ends its snapshot and returns immediately with any durability fence on its reply frame (never waiting), stamping CorePage writer age via decorate_writer only when unfenced (part 1 R8).,
# ]
def _worker_main(sock, config):
    """A Reader worker process (called as ``_worker_main(sock, config)`` in a fresh fork of the fork parent, as any
    ``reader.child``): exactly one worker, alone in its interpreter. A store it cannot open ends it, and the core
    restarts it with its backoff."""
    try:
        reads = _Reads(Path(config.get('root') or '.'), config)
    except Exception:
        _report('a Reader worker cannot read the store')
        return
    _WorkerProcess(sock, reads).run()


class _WorkerProcess:
    """A worker process's one thread: a selector over the core's socket (its life: end-of-file ends it; a channel to
    each new front arrives on it) and its channel to the front (one request in, its reply out, never two at once)."""

    def __init__(self, core, reads):
        self.core, self.reads = core, reads
        self.core.setblocking(False)
        self.front = self.out = None
        self.writing = False
        self.answered, self.last_status = 0, 0.0
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.core, selectors.EVENT_READ, 'core')

    def run(self):
        self._tell('ready')
        while True:
            for key, mask in self.selector.select(WORKER_STATUS_EVERY):
                if key.data == 'core':
                    if not self._from_core():
                        return  # the core is gone: so is every Reader process
                elif key.fileobj is self.front:
                    if mask & selectors.EVENT_WRITE and self.out is not None:
                        self._flush()
                    if mask & selectors.EVENT_READ and self.front is not None and self.out is None:
                        self._request()
            if time.monotonic() - self.last_status >= WORKER_STATUS_EVERY:
                self._tell('status')

    def _from_core(self):
        while True:
            try:
                data, fds, _, _ = socket.recv_fds(self.core, 4096, 1, socket.MSG_DONTWAIT)
            except (BlockingIOError, InterruptedError):
                return True
            except OSError:
                return False
            if not data and not fds:
                return False
            try:
                message = json.loads(data)
            except ValueError:
                message = None
            if isinstance(message, dict) and message.get('op') == 'front' and fds:
                self._take_front(fds.pop(0))
            for fd in fds:
                os.close(fd)

    def _take_front(self, fd):
        self._drop_front()
        self.front = socket.socket(fileno=fd)
        self.front.setblocking(False)
        self.selector.register(self.front, selectors.EVENT_READ, 'front')

    def _drop_front(self):
        """The front is gone (or replaced): its callers went with it, so does the reply it never took."""
        if self.front is not None:
            try:
                self.selector.unregister(self.front)
            except (KeyError, ValueError):
                pass
            self.front.close()
            self.front = None
        if self.out is not None:
            for fd in self.out[1]:
                os.close(fd)
            self.out = None
        self.writing = False

    def _request(self):
        try:
            data, fds, flags, _ = socket.recv_fds(self.front, INLINE_MAX + 64, 1, socket.MSG_DONTWAIT)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data, fds, flags = b'', [], 0
        if not data and not fds:
            self._drop_front()  # the next front's channel comes from the core
            return
        began = time.monotonic()
        try:
            if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
                for fd in fds:
                    os.close(fd)
                raise ValueError('a request was cut short')
            header, payload = _unpack(data, fds)  # closes every descriptor that came with it
        except (OSError, ValueError, struct.error):
            header, payload = {}, b''  # unreadable: answered 'close' for whatever the front holds on this channel
        try:
            if header.get('op') == 'wake':
                kind, value = _Wake(header.get('entries') or []).run(self.reads)
            elif header.get('op') == 'job':
                kind, value = _Job(_Request(bytes(payload), header.get('context'), header.get('expired'),
                                            header.get('subscribe_rev'))).run(self.reads)
            else:
                kind, value = 'close', None
        except BaseException:
            kind, value = 'close', None  # one request never takes its worker down
        # began and ended: this run on the machine's monotonic clock, for the request's stages (the front's STAGES)
        reply = {'op': 'done', 'id': header.get('id'), 'kind': kind, 'began': began, 'ended': time.monotonic()}
        body = b''
        if kind in ('hold', 'woke'):
            reply['value'] = value
        elif kind == 'reply':
            body = value
        elif kind == 'fenced':
            body, fence, needs_writer = value
            reply['kind'] = 'reply'
            reply['fence'] = _pack_fence(fence)
            reply['needs_writer'] = bool(needs_writer)
        try:
            self.out = _pack(reply, body)
        except (OSError, ValueError, TypeError):
            self.out = _pack({'op': 'done', 'id': header.get('id'), 'kind': 'close'})
        self.answered += kind in ('reply', 'fenced')
        self._flush()

    def _flush(self):
        data, fds = self.out
        try:
            if fds:
                socket.send_fds(self.front, [data], fds, socket.MSG_DONTWAIT)
            else:
                self.front.send(data, socket.MSG_DONTWAIT)
        except (BlockingIOError, InterruptedError):
            if not self.writing:  # a frozen front: wait for it, still watching the core's end-of-file
                self.writing = True
                self.selector.modify(self.front, selectors.EVENT_READ | selectors.EVENT_WRITE, 'front')
            return
        except OSError:
            self._drop_front()
            return
        for fd in fds:
            os.close(fd)
        self.out = None
        if self.writing:
            self.writing = False
            self.selector.modify(self.front, selectors.EVENT_READ, 'front')

    def _tell(self, op):
        message = {'op': op, 'pid': os.getpid(), 'answered': self.answered, **_usage(),
                   'card_computes_on_read': agy_reads.READ_COUNTS['card_computes_on_read']}  # §7 T3
        try:
            self.core.send(json.dumps(message).encode(), socket.MSG_DONTWAIT)
        except OSError:
            pass  # the core reads our numbers when it can; it is never waited for
        self.last_status = time.monotonic()
