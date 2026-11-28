"""The Reader (contract rev 1 [ap:HHYXMF] §6, §7; line B): reads in a separate process, so a read can never stall an
agent. It is forked from the core's own code, holds no session, lock or write, and can die, freeze or drown without
the core noticing more than a refused hand-off.

Three processes share the host's command line, each with its own ``comm``:

- **the core** (``claude_host.py serve``), the only writer. Its front door (``frontdoor.py``) hands a Reader verb's
  connection here with one non-blocking ``send_fds`` and never waits on it (:class:`ReaderLink`);
- **the fork parent** (``claude-forker``), forked by :func:`fork_parent` in ``claude_host.py serve`` before
  ``Host(...)``, while the process is single-threaded and holds no store, session lock or FIFO. It keeps the modules
  imported by then, which are the core's code as it started (scripts on disk move ahead of a running host), and forks
  one Reader on request (:func:`_fork_parent_loop`);
- **the Reader** (``claude-reader``): 16 query workers and 1 bulk worker, each with its own read-only connection and a
  200 ms cut per statement; one loop for hand-offs, non-blocking senders, held callers and its status messages to the
  core (:class:`_Reader`). It answers every verb by the core's own functions (``Host.dispatch`` and the row pages,
  ``Store``'s reads, the Catalog's questions) on a read-only stand-in, never by a copy of them.

Both children exit on end-of-file from the core, never on a signal: a warm restart ends in ``os._exit`` and never runs
``serve``'s stops. A host built in-process with no fork parent (most of the test suite) attaches nothing: no front
door, no Reader, no ``health`` key; it behaves exactly as before.
"""
import asyncio
import collections
import importlib
import json
import os
from pathlib import Path
import pkgutil
import queue
import signal
import socket
import sqlite3
import sys
import threading
import time
import traceback
from urllib.parse import quote

from . import catalog
from . import host as _host  # host.py imports this module; Host is read at run time, never at import
from .store import Store
from .wire import write_packet

# The verb table, fixed by §6. Everything else (every verb that changes anything, health, context_status and
# get_context_usage, control_receipt, tool_snapshot, the observation family, watch_status, account_status) stays on
# the core.
QUESTIONS = frozenset(('session', 'live', 'inventory', 'changes', 'quota', 'seat_facts'))
READER_VERBS = QUESTIONS | frozenset((
    'list', 'state', 'program_activity', 'receipt', 'permission_receipt', 'replay', 'subscribe', 'raw', 'raw_frames',
    'rows', 'rows_changed', 'row_witnesses', 'row_diagnostics', 'incidents', 'incident', 'recoveries', 'quota_checks'))
# Answered from the Catalog's cards (§2: the live fields ride on them): handed off only once a Catalog is attached.
CATALOG_VERBS = QUESTIONS | frozenset(('list', 'state', 'program_activity'))

QUEUE_MAX = 256            # connections waiting for a worker; beyond it the Reader answers ReaderUnavailable: busy
QUERY_WORKERS, BULK_WORKERS = 16, 1
HELD_MAX = 1024            # callers held at once (subscribe beyond it: busy; wait beyond it: answered at once)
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
STATUS_EVERY = 0.25
READ_BUSY_TIMEOUT = 0.05   # SQLite busy wait inside a statement: never longer than its cut

ONE_REQUEST = {'ok': False, 'error': 'ValueError', 'message': 'one request per connection'}
OVERSIZE = {'ok': False, 'error': 'oversize_response', 'message': 'response exceeds 64 MiB; read raw records in slices'}


def unavailable(message):
    """The refusal a required client retries and an observer reports as a host gap. Its message never says "cursor"
    or "gap": the unchanged Manager App turns those words into its 409 gap."""
    return {'ok': False, 'error': 'ReaderUnavailable', 'message': message}


class StatementCut(RuntimeError):
    """One statement ran past its 200 ms cut; the reply says so, and nothing is retried for the caller."""


def envelope(error):
    """The core's error reply, exactly as ``Host.connection`` builds it: the exception's type name, its text only for a
    ValueError or RuntimeError."""
    return {'ok': False, 'error': type(error).__name__,
            'message': str(error) if isinstance(error, (ValueError, RuntimeError))
            else 'infrastructure failure; inspect state/private records'}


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
    """The core's handle on its fork parent: pid, the core's end of the control socket, the start override."""
    def __init__(self, pid, control, mode):
        self.pid, self.control, self.mode = pid, control, mode
        self.claimed = False


_REGISTERED = None


def registered():
    """Whether this process started a fork parent no Host has claimed yet (``claude_host.py serve`` and the rig)."""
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
#   slice_labels=opc-claude-restart,
#   kind=ast,
#   comment=Fork the Reader's single-threaded fork parent before Host(...): every host module imported first, stdio flushed, the inherited host-lock descriptor and every other one closed in the child (never unlocked). The parent registers it for reader.attach; an in-process Host without it attaches no Reader.,
# ]
def fork_parent(*, host_lock_fd=None, mode=None):
    """Fork the fork parent now, before ``Host(...)`` opens the store, adopts locks or starts any thread.

    ``host_lock_fd`` is the inherited host lock the child closes first; ``mode`` (``'on'``/``'off'``) is a scratch
    host's start override of the stored Reader switch. Answers the fork parent's pid."""
    global _REGISTERED
    if _REGISTERED is not None:
        raise RuntimeError('this process already started its fork parent')
    if mode not in (None, 'on', 'off'):
        raise ValueError("the Reader's start override is 'on' or 'off'")
    if threading.active_count() != 1:
        raise RuntimeError('the fork parent is forked only while the process is single-threaded')
    _preload()
    core_end, parent_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    sys.stdout.flush()
    sys.stderr.flush()  # never written twice
    pid = os.fork()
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
    _REGISTERED = _ForkParent(pid, core_end, mode)
    return pid


def _fork_parent_loop(control):
    """The fork parent's whole life: fork one Reader per request, and end on the core's end-of-file."""
    _set_comm('claude-forker')
    signal.signal(signal.SIGINT, signal.SIG_IGN)   # the core's operator stop is the core's; we follow its exit
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)  # Readers are reaped by the kernel: none outlives itself
    while True:
        try:
            data, fds, _, _ = socket.recv_fds(control, 65536, 4)
        except InterruptedError:
            continue
        except OSError:
            return
        if not data:
            for fd in fds:
                os.close(fd)
            return  # the core is gone, so is its fork parent
        try:
            request = json.loads(data)
        except ValueError:
            request = {}
        if not isinstance(request, dict) or request.get('op') != 'spawn' or len(fds) != 1:
            for fd in fds:
                os.close(fd)
            _tell(control, {'op': 'refused', 'error': 'not a spawn request'})
            continue
        try:
            pid = os.fork()
        except OSError as error:
            os.close(fds[0])
            _tell(control, {'op': 'spawn_failed', 'token': request.get('token'), 'error': type(error).__name__})
            continue
        if pid == 0:
            try:
                control.close()
                _keep_only({0, 1, 2, fds[0]})
                signal.signal(signal.SIGCHLD, signal.SIG_DFL)
                _reader_main(fds[0], request.get('config') or {})
            except BaseException:
                _report('Reader failed')
            finally:
                os._exit(0)
        os.close(fds[0])
        _tell(control, {'op': 'spawned', 'token': request.get('token'), 'pid': pid})


def _tell(sock, message):
    try:
        sock.send(json.dumps(message).encode())
    except OSError:
        pass


# ---------------------------------------------------------------------------------------- the core's side: the link

def _stored_mode(host):
    """``catalog.reader_mode(host)`` (line A's entry point, ruling 30), or ``off`` until it exists."""
    read = getattr(catalog, 'reader_mode', None)
    if read is None:
        return 'off'
    try:
        mode = read(host)
    except NotImplementedError:
        return 'off'
    return mode if mode in ('on', 'off') else 'off'


def _store_mode(host, mode):
    """``catalog.set_reader_mode(host, mode)``; until line A's entry point exists the switch lasts this run only."""
    write = getattr(catalog, 'set_reader_mode', None)
    if write is None:
        return False
    try:
        write(host, mode)
    except NotImplementedError:
        return False
    return True


def _handoff_message(packet):
    """The packet as the Reader reads it back: inline JSON, or a memfd beside the connection when it is large."""
    text = json.dumps(packet, ensure_ascii=True, separators=(',', ':')).encode('ascii')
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
#   id=opc@reader.ReaderLink,
#   slice_labels=opc-claude-restart,
#   kind=ast,
#   comment=The core's side of the Reader: started by serve before the public socket binds (bounded wait for a Reader that takes hand-offs), restarted with 1 s to 30 s backoff on its end-of-file, its numbers read from status messages without waiting; hand_off is one non-blocking send_fds, refused at once while it cannot take one. Never awaited, never an automatic fallback onto the core.,
# ]
class ReaderLink:
    """The core's side of the Reader: its life, its switch, its numbers and the one non-blocking hand-off."""

    def __init__(self, host, fork):
        self.host, self.fork = host, fork
        self.mode, self.state = 'off', 'off'
        self.loop = self.sock = self.reader_pid = self.ready = None
        self.restarts, self.backoff = 0, BACKOFF_FIRST
        self.serving_since = self.restart_handle = None
        self.parent_alive = True
        self.spawn_token = 0
        self.handed = self.taken = 0  # this Reader's hand-offs, and how many of them it has taken off its socket
        self.counts = collections.Counter()
        self.status = {}

    # serve_parts ---------------------------------------------------------------------------------------------------
    async def start(self):
        """Read the switch and, when on, return only once a Reader takes hand-offs (or the bound passed: the host still
        starts and ``health.reader.state`` says so). Runs before the public socket binds."""
        self.loop = asyncio.get_running_loop()
        self.ready = asyncio.Event()
        self.loop.add_reader(self.fork.control.fileno(), self._from_parent)
        self.mode = self.fork.mode or _stored_mode(self.host)
        if self.mode == 'on':
            self._spawn()
            try:
                await asyncio.wait_for(self.ready.wait(), START_BOUND)
            except asyncio.TimeoutError:
                pass

    async def stop(self):
        """An in-process host's ordinary end (a warm restart never runs this: both children follow the core's exit)."""
        self.mode = 'off'
        self._cancel_restart()
        self._close_reader('off')
        if self.loop is not None:
            try:
                self.loop.remove_reader(self.fork.control.fileno())
            except (ValueError, OSError):
                pass
        try:
            self.fork.control.close()  # the fork parent ends on this end-of-file
        except OSError:
            pass

    # the switch ----------------------------------------------------------------------------------------------------
    def switch(self, to):
        """``reader_switch``: ``status``, or ``on``/``off`` stored through the Catalog and applied at once."""
        if to == 'status':
            return self.describe()
        if to not in ('on', 'off'):
            raise ValueError("reader_switch takes to: on | off | status")
        stored = _store_mode(self.host, to)
        self.mode = to
        if to == 'off':
            self._cancel_restart()
            self._close_reader('off')
        elif self.sock is None and self.restart_handle is None:
            self.backoff = BACKOFF_FIRST
            self._spawn()
        return {**self.describe(), 'stored': stored}

    def handing_off(self):
        return self.mode == 'on'

    # the hand-off --------------------------------------------------------------------------------------------------
    def hand_off(self, packet, fd):
        """One non-blocking ``send_fds`` of the packet and a duplicate of the connection; answers None when sent, else
        the ``ReaderUnavailable`` message the front door writes at once. Never waits, never runs the verb."""
        if self.state != 'serving' or self.sock is None:
            self.counts['refused_not_running'] += 1
            return 'the read process is not running'
        if self.handed - self.taken >= IN_FLIGHT_MAX:
            self.counts['refused_not_answering'] += 1
            return 'the read process is not taking requests'
        try:
            data, extra = _handoff_message(packet)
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
        status = self.status if self.state == 'serving' else {}
        reader = {'mode': self.mode, 'state': self.state, 'pid': self.reader_pid, 'fork_parent_pid': self.fork.pid,
                  'fork_parent': 'alive' if self.parent_alive else 'gone', 'restarts': self.restarts,
                  'queued': status.get('queued', 0), 'held': status.get('held', 0),
                  'running': status.get('running', 0), 'sending': status.get('sending', 0),
                  'in_flight': self.handed - self.taken if self.state == 'serving' else 0,
                  'handed_off': self.counts['handed_off'],
                  'refused': {'not_running': self.counts['refused_not_running'],
                              'not_answering': self.counts['refused_not_answering'],
                              'one_request': self.counts['refused_one_request']},
                  'answered': status.get('answered', 0), 'busy': status.get('busy', 0), 'cut': status.get('cut', 0),
                  'dropped': {'slow': status.get('dropped_slow', 0), 'gone': status.get('dropped_gone', 0),
                              'idle': status.get('dropped_idle', 0)},
                  'later_refused': status.get('later_refused', 0), 'held_peak': status.get('held_peak', 0),
                  'spawn_failed': self.counts['spawn_failed']}
        return reader

    def health(self):
        answer = {'reader_handoff': 1, 'reader': self.describe()}
        if self.mode == 'on' and catalog_waits() is not None:
            answer['since_wait'] = 1
        return answer

    # the Reader's life ---------------------------------------------------------------------------------------------
    def _spawn(self):
        if self.mode != 'on' or not self.parent_alive or self.loop is None:
            return
        core_sock, reader_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.spawn_token += 1
        config = {'root': str(self.host.root), 'cursor_scope': getattr(self.host, 'list_cursor_scope', None),
                  'core_pid': os.getpid()}
        request = json.dumps({'op': 'spawn', 'token': self.spawn_token, 'config': config}).encode()
        try:
            socket.send_fds(self.fork.control, [request], [reader_sock.fileno()], socket.MSG_DONTWAIT)
        except OSError:
            core_sock.close()
            self.counts['spawn_failed'] += 1
            self.state = 'restarting'
            self._schedule_restart()
            return
        finally:
            reader_sock.close()  # only the Reader keeps its end: its exit is our end-of-file, ours is its
        core_sock.setblocking(False)
        self.sock, self.state, self.reader_pid = core_sock, 'starting', None
        self.handed = self.taken = 0
        self.status = {}
        self.loop.add_reader(core_sock.fileno(), self._from_reader)

    def _from_parent(self):
        while True:
            try:
                data = self.fork.control.recv(65536)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                data = b''
            if not data:
                self.parent_alive = False
                try:
                    self.loop.remove_reader(self.fork.control.fileno())
                except (ValueError, OSError):
                    pass
                if self.state in ('restarting', 'starting') and self.sock is None:
                    self.state = 'unavailable'
                return
            try:
                message = json.loads(data)
            except ValueError:
                continue
            if message.get('token') != self.spawn_token:
                continue
            if message.get('op') == 'spawned':
                self.reader_pid = self.reader_pid or message.get('pid')
            elif message.get('op') == 'spawn_failed':
                self.counts['spawn_failed'] += 1
                self._reader_gone()

    def _from_reader(self):
        sock = self.sock
        while sock is not None and sock is self.sock:
            try:
                data = sock.recv(65536)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                data = b''
            if not data:
                self._reader_gone()
                return
            try:
                message = json.loads(data)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            self.status = message
            self.taken = max(self.taken, int(message.get('taken') or 0))
            if message.get('op') == 'ready' and self.state == 'starting':
                self.state, self.reader_pid = 'serving', message.get('pid')
                self.serving_since = time.monotonic()
                self.ready.set()

    def _reader_gone(self):
        if self.serving_since is not None and time.monotonic() - self.serving_since >= BACKOFF_RESET:
            self.backoff = BACKOFF_FIRST
        self._close_reader('restarting')
        if self.mode == 'on' and self.parent_alive:
            self._schedule_restart()
        else:
            self.state = 'off' if self.mode == 'off' else 'unavailable'

    def _close_reader(self, state):
        sock, self.sock = self.sock, None
        self.serving_since = None
        if sock is not None:
            try:
                self.loop.remove_reader(sock.fileno())
            except (ValueError, OSError):
                pass
            sock.close()  # the Reader's end-of-file: it finishes what it holds and exits
        self.state = state

    def _schedule_restart(self):
        if self.restart_handle is not None:
            return
        delay, self.backoff = self.backoff, min(self.backoff * 2, BACKOFF_MAX)
        self.restart_handle = self.loop.call_later(delay, self._restart)

    def _restart(self):
        self.restart_handle = None
        if self.mode == 'on' and self.sock is None:
            self.restarts += 1
            self._spawn()

    def _cancel_restart(self):
        if self.restart_handle is not None:
            self.restart_handle.cancel()
            self.restart_handle = None


def catalog_waits():
    """Line B's two hold entry points (ruling 34), once ``catalog/waits.py`` exports them; None before."""
    terms, ready = getattr(catalog, 'hold_terms', None), getattr(catalog, 'hold_ready', None)
    return (terms, ready) if terms is not None and ready is not None else None


# @beacon[
#   id=opc@reader.attach,
#   slice_labels=opc-claude-restart,
#   kind=ast,
#   comment=Host.__init__'s seam: claim the fork parent this process started (claude_host.py serve, the rig) and register the ReaderLink in serve_parts and health_parts; without one answer None, so an in-process Host behaves exactly as before.,
# ]
def attach(host):
    """Answer the core's :class:`ReaderLink` when this process started a fork parent, else None (nothing attached)."""
    fork = _REGISTERED
    if fork is None or fork.claimed:
        return None
    fork.claimed = True
    link = ReaderLink(host, fork)
    host.serve_parts.append(link)
    host.health_parts.append(link.health)
    return link


# --------------------------------------------------------------------------------------------- the Reader process

class _NoDiskImport:
    """The Reader runs the core's code as it was at start: a module the fork parent did not already hold is refused,
    never read (possibly newer) from disk."""
    @staticmethod
    def find_spec(name, path=None, target=None):
        raise ImportError(f'the Reader reads no module from disk ({name})')


def _reader_main(fd, config):
    _set_comm('claude-reader')
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    sys.meta_path.insert(0, _NoDiskImport())
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(_Reader(socket.socket(fileno=fd), config).main())


def _connect(root):
    """One read-only, autocommit, query-only connection: a write attempted through it fails loudly."""
    path = quote(str(Path(root) / 'host.sqlite3'))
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


def read_host(store, config):
    """The core's own read methods over the read-only store: ``Host.dispatch`` and the row pages, unbound, so every
    Reader verb runs exactly the core's code (its parameter handling and its errors included)."""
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
    return shim


def complete(work):
    """Drive one of the core's coroutines that never awaits on a Reader verb; one that does needs the live core."""
    try:
        work.send(None)
    except StopIteration as done:
        return done.value
    work.close()
    raise RuntimeError('this verb needs the live core')


class _Reads:
    """One worker's reads: its connection with the per-statement cut, the store stand-in and the core's methods."""

    def __init__(self, root, config):
        self.db = _connect(root)
        self.steps, self.cut = 0, False
        self.db.set_trace_callback(self._statement)
        self.db.set_progress_handler(self._progress, PROGRESS_STEPS)
        self.store = read_store(root, self.db)
        self.host = read_host(self.store, config)
        self.config = config

    # The cut counts the statement's own SQLite work (STATEMENT_STEPS, 200 ms of it), never a clock: under a storm,
    # sixteen workers hand the interpreter lock back and forth on every row, which inflated a 4 ms replay to 408 ms of
    # CPU and 3.5 s of wall time on this machine, while the scan the cut is for costs the same steps either way.
    def _statement(self, _sql):
        self.steps = 0  # each statement's own count: the cut is never per conversation

    def _progress(self):
        self.steps += PROGRESS_STEPS
        if self.steps > STATEMENT_STEPS:
            self.cut = True
            return 1
        return 0

    def snapshot(self, read):
        """Run ``read()`` in one short explicit read transaction (one snapshot), ended before anything is sent."""
        self.store.session_cache = None  # never a cache across verbs: each answer reads its own snapshot
        self.store._rows_counters = None
        self.cut = False
        self.db.execute('BEGIN')
        try:
            return read()
        except sqlite3.OperationalError as error:
            if self.cut:
                raise StatementCut('a read statement ran past its 200 ms cut; ask a narrower question') from error
            raise
        finally:
            if self.db.in_transaction:
                self.db.execute('ROLLBACK')

    def answer(self, packet):
        """The core's reply to ``packet``, as ``Host.connection`` would build it: result or error envelope."""
        try:
            return {'ok': True, 'result': self.snapshot(lambda: complete(self.host.dispatch(packet)))}
        except Exception as error:
            return envelope(error)


class _Conn:
    """One handed-off connection in the Reader: its request, its reply in flight, its hold."""
    __slots__ = ('sock', 'fd', 'text', 'method', 'out', 'progress', 'phase', 'hold', 'arrived', 'deadline', 'key',
                 'expired', 'timer')

    def __init__(self, sock, text, method):
        self.sock, self.fd, self.text, self.method = sock, sock.fileno(), text, method
        self.out, self.progress, self.phase = None, time.monotonic(), 'queued'
        self.hold = self.deadline = self.timer = None
        self.expired = False
        self.arrived = time.monotonic()
        self.key = id(self)


HOLD_METHODS = frozenset(('session', 'changes', 'rows_changed'))


class _Job:
    """A connection's request for a worker: answer it, or hold it while nothing is there yet (subscribe; §7's since
    and wait)."""
    __slots__ = ('conn',)

    def __init__(self, conn):
        self.conn = conn

    def run(self, reads):
        packet = json.loads(self.conn.text)  # a fresh copy each run: dispatch consumes its params
        method = packet.get('method')
        if method == 'subscribe':
            return _subscribe(reads, packet)
        if method in HOLD_METHODS and catalog_waits() is not None:
            return _since(reads, packet, self.conn)
        return 'reply', reply_bytes(reads.answer(packet))


def _since(reads, packet, conn):
    """§7: ``since`` and ``wait`` split out by ``catalog.hold_terms``; the ordinary answer once ``catalog.hold_ready``
    finds something past V, else a hold until the wait ends, then ``{changed: false, version}``."""
    terms, ready = catalog_waits()
    method, params = packet['method'], packet.get('params', {})
    try:
        params, since, wait = terms(method, params)
    except Exception as error:
        return 'reply', reply_bytes(envelope(error))
    ordinary = {**packet, 'params': params}
    if since is None:
        return 'reply', reply_bytes(reads.answer(ordinary))
    try:
        found = reads.snapshot(lambda: ready(reads.db, method, json.loads(json.dumps(params)), since))
    except Exception as error:
        return 'reply', reply_bytes(envelope(error))
    if found:
        return 'reply', reply_bytes(reads.answer(ordinary))
    if not wait or conn.expired:
        return 'reply', reply_bytes(_unchanged(reads, method, ordinary, since))
    return 'hold', ('since', method, params, since, wait)


def _unchanged(reads, method, ordinary, since):
    """The deadline answer ``{changed: false, version}``: for a question, the version its ordinary answer is complete
    through (the caller's next ``since``); for ``rows_changed``, the rows' stamp it waited past."""
    if method == 'rows_changed':
        return {'ok': True, 'result': {'changed': False, 'version': since}}
    answer = reads.answer(ordinary)
    if not answer['ok']:
        return answer
    return {'ok': True, 'result': {'changed': False, 'version': answer['result'].get('version')}}


def _subscribe(reads, packet):
    """``subscribe`` is ``replay`` that waits for an event: the page if it has one, else a hold on the log's head."""
    params = packet.get('params', {})
    sid = params.get('execution_id') if isinstance(params, dict) else None
    response = reads.answer({**packet, 'method': 'replay'})
    if not response['ok'] or response['result']['events']:
        return 'reply', reply_bytes(response)
    after = int(str(response['result']['cursor']).rpartition(':')[2])
    return 'hold', ('subscribe', _host.native_id(sid) if sid is not None else None, after)


class _Wake:
    """One re-ask of every held caller, in one snapshot: which of them now has something to answer."""
    __slots__ = ('entries',)

    def __init__(self, entries):
        self.entries = entries

    def run(self, reads):
        waits = catalog_waits()

        def ready():
            heads, asked, found = {}, {}, []
            for key, hold in self.entries:
                if hold[0] == 'subscribe':
                    _, sid, after = hold
                    if sid not in heads:
                        sql, args = 'SELECT COALESCE(MAX(seq),0) FROM events', ()
                        if sid is not None:
                            sql, args = sql + ' WHERE sid=?', (sid,)
                        heads[sid] = reads.db.execute(sql, args).fetchone()[0]
                    if heads[sid] > after:
                        found.append(key)
                elif waits is not None:
                    _, method, params, since, _ = hold
                    same = (method, json.dumps(params, sort_keys=True), since)  # one look per distinct question
                    if same not in asked:
                        try:
                            asked[same] = waits[1](reads.db, method, json.loads(same[1]), since)
                        except Exception:
                            asked[same] = True  # its own run answers its own error
                    if asked[same]:
                        found.append(key)
            return found
        try:
            return 'woke', reads.snapshot(ready)
        except Exception:
            return 'woke', [key for key, _ in self.entries]  # each re-runs its own question and answers its own error


# @beacon[
#   id=opc@reader._Reader,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The read process's loop: takes hand-offs off its socket (overflow past 256 answered ReaderUnavailable busy), runs each on a query or the bulk worker in one snapshot, writes replies with a non-blocking sender (a caller that stops reading is dropped after 30 s), holds subscribe callers on one data_version watcher and drops a hung-up one at once; on the core's end-of-file finishes within the cut and exits.,
# ]
class _Reader:
    """The read process: one loop for hand-offs, senders, holds and status; workers in threads."""

    def __init__(self, sock, config):
        self.sock = sock
        self.sock.setblocking(False)
        self.config, self.root = config, Path(config.get('root') or '.')
        self.query_jobs, self.bulk_jobs = queue.Queue(), queue.Queue()
        self.counts = collections.Counter()
        self.taken = 0
        self.pending = 0        # jobs given to a worker and not yet finished (this loop's own count)
        self.held = {}          # key -> _Conn whose request waits for a change
        self.sending = {}       # key -> _Conn with reply bytes still to write
        self.after = {}         # key -> _Conn after its reply: a later packet is refused, an idle one dropped
        self.closing = False
        self.loop = self.done = self.watch_db = None
        self.data_version = None
        self.watching = self.waking = False
        self.last_wake = 0.0
        self.last_status = 0.0
        self.status_dirty = True
        self.workers_ready = 0
        self.failed = None

    async def main(self):
        self.loop = asyncio.get_running_loop()
        self.done = self.loop.create_future()
        workers = [(self.query_jobs, f'query-{n}') for n in range(QUERY_WORKERS)]
        workers += [(self.bulk_jobs, f'bulk-{n}') for n in range(BULK_WORKERS)]
        for jobs, name in workers:
            threading.Thread(target=self._worker, args=(jobs,), name=name, daemon=True).start()
        try:
            self.watch_db = _connect(self.root)
        except Exception:
            _report('cannot open the store read-only')
            return
        while self.workers_ready < len(workers) and self.failed is None:
            await asyncio.sleep(.005)
        if self.failed is not None:
            _report(f'a worker cannot read the store: {self.failed}')
            return
        self.loop.add_reader(self.sock.fileno(), self._from_core)
        self._status('ready')
        self.loop.call_later(STATUS_EVERY, self._tick)
        await self.done

    # workers (threads) -------------------------------------------------------------------------------------------
    def _worker(self, jobs):
        try:
            reads = _Reads(self.root, self.config)
        except Exception as error:
            self.loop.call_soon_threadsafe(self._worker_failed, f'{type(error).__name__}: {error}')
            return
        self.loop.call_soon_threadsafe(self._worker_started)
        while True:
            job = jobs.get()
            try:
                outcome = job.run(reads)
            except BaseException:
                outcome = ('close', None)  # one request never takes its worker down
            self.loop.call_soon_threadsafe(self._finished, job, outcome)

    def _worker_started(self):
        self.workers_ready += 1

    def _worker_failed(self, why):
        self.failed = self.failed or why

    def _put(self, jobs, job):
        self.pending += 1
        jobs.put(job)

    def _queued(self):
        return self.query_jobs.qsize() + self.bulk_jobs.qsize()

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
            taken += 1
            self.taken += 1
            self._admit(data, fds, flags)
        if taken:
            self.status_dirty = True
            if time.monotonic() - self.last_status >= .02:
                self._status()

    def _admit(self, data, fds, flags):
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
            method = json.loads(text).get('method')
        except (ValueError, AttributeError):
            method = None
        conn = _Conn(sock, text, method)
        if method not in READER_VERBS:
            self._send(conn, reply_bytes({'ok': False, 'error': 'ValueError', 'message': 'not a Reader verb'}))
            return
        jobs = self._jobs_for(conn)
        if self._queued() >= QUEUE_MAX:
            self.counts['busy'] += 1
            self._send(conn, reply_bytes(unavailable('busy')))
            return
        self._put(jobs, _Job(conn))

    def _jobs_for(self, conn):
        if conn.method == 'inventory':
            try:
                params = json.loads(conn.text).get('params') or {}
            except (ValueError, AttributeError):
                params = {}
            if isinstance(params, dict) and params.get('by') == 'all':
                return self.bulk_jobs
        return self.query_jobs

    def _finished(self, job, outcome):
        self.pending -= 1
        kind, value = outcome
        if kind == 'woke':
            self._woke(value)
        elif kind == 'reply':
            self.counts['answered'] += 1
            self._send(job.conn, value)
        elif kind == 'hold':
            self._hold(job.conn, value)
        else:
            self._close(job.conn)
        self._maybe_exit()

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
        if hold[0] == 'since':
            if conn.deadline is None:
                conn.deadline = conn.arrived + hold[4]
            conn.timer = self.loop.call_later(max(0.0, conn.deadline - time.monotonic()), self._expire, conn)
        self.held[conn.key] = conn
        self.counts['held_peak'] = max(self.counts['held_peak'], len(self.held))
        self.loop.add_reader(conn.fd, self._held_input, conn)
        self.status_dirty = True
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
        if not self.held or self.closing:
            self.watching = False
            return
        try:
            version = self.watch_db.execute('PRAGMA data_version').fetchone()[0]
        except sqlite3.Error:
            version = None
        changed = version is None or version != self.data_version
        self.data_version = version
        if changed and not self.waking and time.monotonic() - self.last_wake >= REASK_EVERY:
            self.waking, self.last_wake = True, time.monotonic()
            self._put(self.query_jobs, _Wake([(key, conn.hold) for key, conn in self.held.items()]))
        self.loop.call_later(WATCH_EVERY, self._watch)

    def _woke(self, keys):
        self.waking = False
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
            self._close(conn)
            return
        self._stop_sending(conn)
        if conn.phase == 'last' or self.closing:
            self._close(conn)
            self._maybe_exit()
            return
        conn.phase, conn.progress = 'after', time.monotonic()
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
            self._close(conn)  # the ordinary end: the caller read its reply and closed
        else:
            self.counts['later_refused'] += 1
            self._send(conn, reply_bytes(ONE_REQUEST), last=True)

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
        conn.phase = 'closed'
        try:
            conn.sock.close()
        except OSError:
            pass

    # the clock -----------------------------------------------------------------------------------------------------
    def _tick(self):
        now = time.monotonic()
        for conn in list(self.sending.values()):
            if now - conn.progress >= SLOW_CALLER:
                self.counts['dropped_slow'] += 1
                self._close(conn)
        for conn in list(self.after.values()):
            if now - conn.progress >= SLOW_CALLER:
                self.counts['dropped_idle'] += 1
                self._close(conn)
        self._status()
        if not self.closing:
            self.loop.call_later(STATUS_EVERY, self._tick)

    def _status(self, op='status'):
        if op == 'status' and not self.status_dirty and time.monotonic() - self.last_status < 1.0:
            return
        queued = self._queued()
        message = {'op': op, 'pid': os.getpid(), 'taken': self.taken, 'queued': queued,
                   'running': max(0, self.pending - queued), 'held': len(self.held), 'sending': len(self.sending),
                   **self.counts}
        try:
            self.sock.send(json.dumps(message).encode(), socket.MSG_DONTWAIT)
        except OSError:
            return  # the core reads our numbers when it can; we never wait for it
        self.last_status, self.status_dirty = time.monotonic(), False

    # the core's exit -----------------------------------------------------------------------------------------------
    def _core_gone(self):
        """The core is gone (or turned us off): no more hand-offs, held callers dropped, in-flight answers get the
        grace (each statement is cut at 200 ms anyway), then the process ends."""
        if self.closing:
            return
        self.closing = True
        try:
            self.loop.remove_reader(self.sock.fileno())
        except (ValueError, OSError):
            pass
        for conn in list(self.held.values()):
            self._close(conn)
        for conn in list(self.after.values()):
            self._close(conn)
        self.loop.call_later(EXIT_GRACE, self._exit)
        self._maybe_exit()

    def _maybe_exit(self):
        if self.closing and not self.pending and not self.sending:
            self._exit()  # nothing left in flight: no reason to wait out the grace

    def _exit(self):
        if not self.done.done():
            self.done.set_result(None)
