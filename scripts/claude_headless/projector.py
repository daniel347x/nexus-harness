"""Line R1 · the row projection off the real-time path (contract [ap:8QQOSQ]; clarification [ap:BQKQDF] 72).

Two modes, chosen once per start from ``meta.rows_projection`` (absent: ``inline``); the mode a start runs in is
written to ``meta.rows_projection_running`` before the public socket binds, in both modes, so a Reader started at any
moment reads the core's actual mode, never the next one a ``rows_switch`` stored:

- **inline**, today's host unchanged: ``Store.event`` projects each frame into the six legacy row tables of
  ``host.sqlite3`` inside the read's own transaction (``Host.append_rows``) and ``Host.backfill_rows`` catches up queued
  sets on the core's loop.
- **file**: the core installs no ``rows_writer``, starts no backfill task and its connection runs no row work. The
  **Projector**, a process of its own (``comm`` ``claude-projector``), projects the store's events into
  ``rows.sqlite3`` beside the store with the same code (``rows.py``, and ``Host.append_rows`` run unbound on a
  store-shaped stand-in), one bounded rows-file transaction per pass. It holds no session and no lock, reads the store
  through a ``mode=ro`` attachment it cannot write, exits on its link's end-of-file and is restarted by the core.

Either way the four row verbs answer through :func:`answer`: the five ``Host`` row methods are one-line delegations, so
the Reader (which binds them unbound on its read-only stand-in store) answers through the same path as the core. In
file mode a reply's ``as_of`` is its set's ``built_through``: its rows are complete through it and none lies past it.

Entry points, and nothing else is imported from this module: :func:`attach`, :func:`start_override`, :func:`current_override`
([ap:BQKQDF] 85), :func:`answer`, :func:`ready`, :func:`open_read`, :func:`main`.
"""
import asyncio
from collections import deque
import json
import os
from pathlib import Path
import select
import socket
import sqlite3
import subprocess
import sys
import time
from urllib.parse import quote

from . import catalog
from . import reader as _reader  # line B's seams (item 69): child, watch_file, StatementBudget
from .rows import ROW_PAGE_EVENTS, SqliteRows, backfill_rows_page
from .store import Store

MODES = ('inline', 'file')
META_KEY = 'rows_projection'                  # the next start's mode: written by rows_switch only
RUNNING_KEY = 'rows_projection_running'       # this start's mode: written by attach, read by every answer
ENV_KEY = 'CLAUDE_HOST_ROWS'                  # scratch hosts built with a test launch_builder or auth_check only
ROWS_FILE = 'rows.sqlite3'
ROW_TABLES = ('row_sets', 'rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents')
# A seed copies one conversation's legacy set table by table in primary-key order; row_sets comes last, so a reader
# never sees a set before all of it is there.
SEED_TABLES = (('row_parts', ('origin', 'part')), ('rows', ('scope', 'seq')), ('row_keys', ('kind', 'k')),
               ('row_diagnostics', ('scope', 'n')), ('row_incidents', ('n',)))
SCHEMA = '1'
PASS_EVENTS = 2000            # events read per pass
PASS_SECONDS = 0.050          # a pass's whole budget, its commit included
COMMIT_HEADROOM = 0.010
TRAIL_EVENTS = ROW_PAGE_EVENTS
TRAIL_SECONDS = 2.0           # a complete set trails once its oldest unprojected event is older than this
IDLE_SECONDS = 0.020          # PRAGMA data_version while idle
STATUS_SECONDS = 0.25
COPY_ROWS = 500               # rows a seed or a deletion moves per statement
DEBT_ROWS = 64                # legacy sets examined per pass
SWEEP_ROWS = 64               # rows-file sets checked per pass by the start sweep
LAG_WINDOW = 60.0
BACKOFF_FIRST, BACKOFF_MAX, BACKOFF_RESET = 1.0, 30.0, 60.0
START_BOUND = 5.0             # serve's start waits at most this long for a Projector that answers
FORGET_WAIT = 30.0            # [ap:BQKQDF] 72, Q3
READ_TIMEOUT = 0.05

_override = None


# ----------------------------------------------------------------------------------------------------- the mode

def start_override(mode):
    """Scratch hosts only: the rows mode of every ``Host`` built after this call in this process (``None`` goes back
    to the stored key). Never honoured on the live state root. Answers the previous override."""
    global _override
    if mode not in (None, *MODES):
        raise ValueError("the rows start override is 'inline', 'file' or None")
    previous, _override = _override, mode
    return previous


def current_override():
    """The scratch start override :func:`start_override` set (``None``, ``'inline'`` or ``'file'``): pure, so line E can
    read this start's mode inside ``Store.__init__`` before ``attach`` runs ([ap:BQKQDF] 85)."""
    return _override


def _key(db, key):
    row = db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
    return row[0] if row and row[0] in MODES else 'inline'


def _live_root(root):
    from .host import STATE_ROOT
    return os.path.realpath(root) == os.path.realpath(STATE_ROOT)


def _rows_path(root, rows_path=None):
    """The rows file: ``rows.sqlite3`` beside the store, or a scratch ``rows_path``, honoured only off the live state
    root (one inside it is refused, so a scratch option can never write there)."""
    if rows_path is None:
        return Path(root) / ROWS_FILE
    from .host import STATE_ROOT
    live, path = os.path.realpath(STATE_ROOT), os.path.realpath(rows_path)
    if path == live or path.startswith(live.rstrip(os.sep) + os.sep):
        raise ValueError('a rows_path is a scratch path, never inside the live state root')
    return Path(rows_path)


def _start_mode(host):
    """``(mode, next)``: the mode this start runs in, and the stored key (what the next start reads)."""
    stored = _key(host.store.db, META_KEY)
    if _live_root(host.root):
        return stored, stored
    if _override is not None:
        return _override, stored
    env = os.environ.get(ENV_KEY)
    if env in MODES and (getattr(host, 'launch_builder', None) is not None or getattr(host, 'auth_check', None) is not None):
        return env, stored
    return stored, stored


# @beacon[
#   id=opc@projector.attach,
#   slice_labels=opc-rows,opc-claude-restart,
#   kind=ast,
#   comment=Host.__init__'s seam, before reconstruction and the public socket: read this start's rows mode once (key, or a scratch host's override) and write it to meta.rows_projection_running in both modes; inline answers None and the host is today's; file mode registers the Projector's link in serve_parts and health_parts.,
# ]
def attach(host):
    """Write this start's mode where every reader finds it; answer the Projector's link in file mode, else None."""
    mode, stored = _start_mode(host)
    with host.store.batch():
        host.store.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (RUNNING_KEY, mode))
    host.store.rows_projection = mode
    if mode != 'file':
        return None
    link = _Link(host, stored)
    host.serve_parts.append(link)
    host.health_parts.append(link.health_part)
    return link


def _running(store):
    """The core's running mode: its own attach's, or (a Reader's stand-in) the key it wrote, read in this snapshot."""
    mode = getattr(store, 'rows_projection', None)
    return mode if mode in MODES else _key(store.db, RUNNING_KEY)


# ------------------------------------------------------------------------------------------- the four row verbs

def _row_state(src, now, execution_id):
    """``(sid, head)``: a set's epoch, status, built_through, counts and as_of. Inline (``now`` None) exactly today's:
    ``as_of`` is the conversation's newest event. File mode: ``as_of`` is ``built_through``, and a complete set that
    trails answers ``queued``."""
    from .host import native_id
    sid = native_id(execution_id)
    state = SqliteRows(src, sid).state()
    if now is None:
        newest = src.db.execute('SELECT COALESCE(MAX(seq),0) FROM events WHERE sid=?', (sid,)).fetchone()[0]
        return sid, {'epoch': state['epoch'] if state else None, 'status': state['status'] if state else 'queued',
                     'built_through': state['built_through'] if state else 0,
                     'counts': state['counts'] if state else {}, 'as_of': newest}
    built = state['built_through'] if state else 0
    status = state['status'] if state else 'queued'
    if status == 'complete' and _trailing(src.db, sid, built, now):
        status = 'queued'
    return sid, {'epoch': state['epoch'] if state else None, 'status': status, 'built_through': built,
                 'counts': state['counts'] if state else {}, 'as_of': built}


def _trailing(db, sid, built, now):
    """One indexed probe of at most 251 events: more than 250 past built_through, or the oldest older than 2.0 s."""
    found = db.execute('SELECT time FROM events WHERE sid=? AND seq>? ORDER BY seq LIMIT ?',
                       (sid, built, TRAIL_EVENTS + 1)).fetchall()
    if len(found) > TRAIL_EVENTS:
        return True
    return bool(found) and (found[0][0] is None or now - found[0][0] > TRAIL_SECONDS)


def _rows(src, now, execution_id, scope=None, from_seq=None, by_origin=None, agent_window=None,
          incident_offset=0, limit=100):
    sid, result = _row_state(src, now, execution_id)
    limit = min(max(int(limit), 1), 500)
    if sum(value is not None for value in (from_seq, by_origin, agent_window)) > 1:
        raise ValueError('row selectors are mutually exclusive')
    args, sql, order = [sid], 'SELECT body FROM rows WHERE sid=?', 'seq'
    if agent_window is not None:
        if scope is not None and (not isinstance(scope, str) or not scope.startswith('agent:')):
            raise ValueError('agent_window requires absent scope or one agent: scope, never main')
        if (not isinstance(agent_window, list) or len(agent_window) != 2 or
                type(agent_window[0]) is not int or agent_window[0] < -1 or
                (agent_window[1] is not None and
                 (type(agent_window[1]) is not int or agent_window[1] < agent_window[0]))):
            raise ValueError('agent_window must be exclusive [lo,hi], lo>=-1 and hi integer or null')
        sql += " AND scope LIKE 'agent:%' AND ordinal>?"
        args.append(agent_window[0])
        if agent_window[1] is not None:
            sql += ' AND ordinal<?'
            args.append(agent_window[1])
        if scope is not None:
            sql += ' AND scope=?'
            args.append(scope)
        order = 'ordinal'
    elif by_origin is not None:
        sql += ' AND origin=?'
        args.append(by_origin)
        if scope is not None:
            sql += ' AND scope=?'
            args.append(scope)
        order = 'ordinal'
    else:
        scope = scope or 'main'
        if from_seq is None:
            from_seq = max(0, result['counts'].get(scope, 0) - limit)
        if type(from_seq) is not int or from_seq < 0:
            raise ValueError('from_seq must be a nonnegative row position')
        sql += ' AND scope=? AND seq>=?'
        args.extend((scope, from_seq))
    found = src.db.execute(sql + f' ORDER BY {order} LIMIT ?', (*args, limit + 1)).fetchall()
    values = [SqliteRows.decode(row[0], src, sid) for row in found[:limit]]
    offset = max(0, int(incident_offset))
    incidents = [json.loads(r[0]) for r in src.db.execute(
        'SELECT body FROM row_incidents WHERE sid=? AND n>=? ORDER BY n LIMIT 100', (sid, offset))]
    count = src.db.execute('SELECT COUNT(*) FROM row_incidents WHERE sid=?', (sid,)).fetchone()[0]
    result.update(rows=values, incidents=incidents, incident_count=count, has_more=len(found) > limit,
                  next_from_seq=(values[-1]['seq'] + 1 if values and len(found) > limit and agent_window is None else None))
    state = SqliteRows(src, sid).state()
    result['agent_info'] = [{'generation': key[0], 'call': key[1], **info}
                            for key, info in (state['agent_info'] if state else [])]
    if agent_window is not None and result['has_more']:
        result['next_after_ordinal'] = values[-1]['ordinal']
    return result


def _rows_changed(src, now, execution_id, scope='main', since_changed=0, after_seq=-1, limit=100):
    sid, result = _row_state(src, now, execution_id)
    limit = min(max(int(limit), 1), 500)
    found = src.db.execute('SELECT body FROM rows WHERE sid=? AND scope=? AND '
        '(changed,seq)>(?,?) ORDER BY changed,seq LIMIT ?',
        (sid, scope, int(since_changed), int(after_seq), limit + 1)).fetchall()
    values = [SqliteRows.decode(r[0], src, sid) for r in found[:limit]]
    result.update(rows=values, has_more=len(found) > limit)
    if result['has_more']:
        result['next'] = [values[-1]['changed'], values[-1]['seq']]
    return result


def _row_witnesses(src, now, execution_id):
    sid, result = _row_state(src, now, execution_id)
    result['witnesses'] = [json.loads(r[0]) for r in src.db.execute(
        "SELECT k FROM row_keys WHERE sid=? AND kind='witness' ORDER BY k", (sid,))]
    return result


def _row_diagnostics(src, now, execution_id, scope=None, offset=0, limit=100):
    sid, result = _row_state(src, now, execution_id)
    offset, limit = max(0, int(offset)), min(max(int(limit), 1), 500)
    sql, args = 'SELECT body FROM row_diagnostics WHERE sid=?', [sid]
    if scope is not None:
        sql += ' AND scope=?'
        args.append(scope)
    found = src.db.execute(sql + " ORDER BY json_extract(body,'$.revision'),scope,n LIMIT ? OFFSET ?",
                           (*args, limit + 1, offset)).fetchall()
    result.update(diagnostics=[json.loads(r[0]) for r in found[:limit]], has_more=len(found) > limit,
                  next_offset=offset + limit if len(found) > limit else None)
    return result


_VERBS = {'row_state': _row_state, 'rows': _rows, 'rows_changed': _rows_changed,
          'row_witnesses': _row_witnesses, 'row_diagnostics': _row_diagnostics}


def _stand_in(root, db, identity):
    """The core's ``Store`` on one of this module's connections, built without ``Store.__init__`` (which writes:
    [ap:BQKQDF] 37). Its read methods and ``batch`` run unchanged."""
    store = Store.__new__(Store)
    store.root, store.db, store.identity = Path(root), db, identity
    store.depth, store.dirty, store.batch_high, store.seq_floor = 0, {}, 0, 0
    store.synced, store.rows_writer, store.record_hook, store.commit_hook = set(), None, None, None
    store._rows_counters, store.rows_changed, store.rows_deleted = None, set(), {}
    store.session_cache, store.unreadable_sessions, store.older_writer = None, {}, False
    return store


def open_read(root, rows_path=None):
    """A read-only connection for rows-file answers: ``rows.sqlite3`` (or a scratch ``rows_path``) as ``main`` (so the
    row tables' names resolve there), the store attached ``mode=ro`` as ``store``, ``query_only``, autocommit. Raises
    when the file is absent."""
    root = Path(root)
    path = _rows_path(root, rows_path)
    if not path.exists():
        raise FileNotFoundError(str(path))
    db = sqlite3.connect(f'file:{quote(str(path))}?mode=ro', uri=True, timeout=READ_TIMEOUT,
                         isolation_level=None, check_same_thread=False)
    try:
        db.row_factory = sqlite3.Row
        db.execute('ATTACH DATABASE ? AS store', (f'file:{quote(str(root / "host.sqlite3"))}?mode=ro',))
        db.execute('PRAGMA query_only=1')
    except BaseException:
        db.close()
        raise
    return db


def _file_reader(store):
    """This store's rows-file reader, opened lazily and kept on the store object (one per Reader worker; a connection
    belongs to its thread), reopened when the file is replaced; None while there is no usable rows file. A store
    carrying ``rows_path`` (the read-only live proof's stand-in) reads that scratch file instead."""
    rows_path = getattr(store, 'rows_path', None)
    path = _rows_path(store.root, rows_path)
    cached = getattr(store, '_rows_file_reader', None)
    try:
        inode = os.stat(path).st_ino
    except OSError:
        inode = None
    if cached is not None and cached[0] == inode:
        return cached[1]
    if cached is not None and cached[1] is not None:
        try:
            cached[1].db.close()
        except sqlite3.Error:
            pass
    reader = None
    if inode is not None:
        try:
            db = open_read(store.root, rows_path)
            owner = db.execute("SELECT value FROM rows_meta WHERE key='store'").fetchone()
            if owner is not None and owner[0] == store.identity:
                reader = _stand_in(store.root, db, store.identity)
                reader.rows_cut = _reader.StatementBudget(db)  # §6's 200 ms cut on this connection too (item 69, 4)
            else:
                db.close()
        except (sqlite3.Error, OSError):
            reader = None
    # Only an open that worked is kept: a file that could not be read is looked at again on the next call.
    store._rows_file_reader = (inode, reader) if reader is not None else None
    return reader


def _legacy_reader(store):
    """Legacy rows in file mode, never on the core's own connection: the store itself when its connection is already
    read-only (a Reader's stand-in), else a read-only connection to ``host.sqlite3`` kept on the store object."""
    cached = getattr(store, '_rows_legacy_reader', None)
    if cached is not None:
        return cached
    if store.db.execute('PRAGMA query_only').fetchone()[0]:
        reader = store
    else:
        path = Path(store.root) / 'host.sqlite3'
        db = sqlite3.connect(f'file:{quote(str(path))}?mode=ro', uri=True, timeout=READ_TIMEOUT,
                             isolation_level=None, check_same_thread=False)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=1')
        reader = _stand_in(store.root, db, store.identity)
        reader.rows_cut = _reader.StatementBudget(db)
    store._rows_legacy_reader = reader
    return reader


def _snapshot(db, read, cut=None):
    """``read()`` in one explicit read transaction, ended before returning; inside the caller's when it holds one.
    ``cut`` (a ``reader.StatementBudget`` on ``db``) is armed first, and a statement it interrupted is StatementCut."""
    if cut is not None:
        cut.arm()
    try:
        if db.in_transaction:
            return read()
        db.execute('BEGIN')
        try:
            return read()
        finally:
            if db.in_transaction:
                db.execute('ROLLBACK')
    except sqlite3.OperationalError as error:
        if cut is not None:
            cut.check(error)
        raise


def _set_reader(store, sid):
    """File mode: the rows file's reader when it holds this conversation's set, else the legacy reader."""
    reader = _file_reader(store)
    if reader is not None:
        try:
            if reader.db.execute('SELECT 1 FROM row_sets WHERE sid=?', (sid,)).fetchone() is not None:
                return reader
        except sqlite3.Error:
            pass
    return _legacy_reader(store)


# @beacon[
#   id=opc@projector.answer,
#   slice_labels=opc-rows,
#   kind=ast,
#   comment=The one read path of the four row verbs (and row_state) for the core and the Reader: today's bodies and SQL, pure, no awaits or writes. Inline reads legacy rows exactly as before; file mode reads the rows file's set when it has one, else legacy, in one read-only snapshot, with as_of = built_through and a trailing complete set answered queued.,
# ]
def answer(store, method, params):
    """One row verb's answer on ``store`` (the core's ``Store`` or a Reader's read-only stand-in); ``params`` are the
    verb's keyword arguments. ``row_state`` answers ``(sid, head)``, the four verbs their reply."""
    verb = _VERBS.get(method)
    if verb is None:
        raise ValueError('unknown rows method')
    if _running(store) != 'file':
        return verb(store, None, **params)
    from .host import native_id
    sid = native_id(params.get('execution_id'))
    now = time.time()
    reader = _file_reader(store)
    if reader is not None:
        def from_file():
            if reader.db.execute('SELECT 1 FROM row_sets WHERE sid=?', (sid,)).fetchone() is None:
                return _ABSENT
            return verb(reader, now, **params)
        value = _snapshot(reader.db, from_file, getattr(reader, 'rows_cut', None))
        if value is not _ABSENT:
            return value
    legacy = _legacy_reader(store)
    # A Reader worker's own connection carries line B's cut already (armed by its snapshot): never a second one.
    return _snapshot(legacy.db, lambda: verb(legacy, now, **params), getattr(legacy, 'rows_cut', None))


_ABSENT = object()


def ready(store, params, since):
    """Whether a held ``rows_changed`` now has a row past ``(since, after_seq)`` in its scope: line B's
    ``catalog.hold_ready`` asks this ([ap:8QQOSQ] R1.5) with the Reader worker's store stand-in."""
    value = params.get('execution_id')
    text = value.strip() if isinstance(value, str) else ''
    sid = text[3:] if text.startswith('cc-') else text
    args = (sid, params.get('scope', 'main'), int(since), int(params.get('after_seq', -1)))
    sql = 'SELECT 1 FROM rows WHERE sid=? AND scope=? AND (changed,seq)>(?,?) LIMIT 1'
    if _running(store) != 'file':
        return store.db.execute(sql, args).fetchone() is not None
    reader = _set_reader(store, sid)
    return _snapshot(reader.db, lambda: reader.db.execute(sql, args).fetchone() is not None,
                     getattr(reader, 'rows_cut', None))


# Item 69, 2 and 72b: a held rows_changed asks ready() with the Reader worker's store stand-in. Installed when this
# module is imported, as line B asks: every host module is imported before the fork parent is forked, so the fork
# parent and every Reader inherit it. Inline, ready() is today's read.
catalog.set_rows_ready(ready)


# ------------------------------------------------------------------------------------------ the core's link

def _child_from_disk(sock, config):
    """A core with no fork parent only (an in-process scratch Host; never the live root): a fresh Python running this
    module from the scripts on disk, handed its end of the link. A core with a fork parent forks the Projector from
    its own code instead (line B's ``reader.child``)."""
    scripts = str(Path(__file__).resolve().parent.parent)
    env = dict(os.environ)
    env['PYTHONPATH'] = scripts + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    fd = sock.fileno()
    return subprocess.Popen([sys.executable, '-m', 'claude_headless.projector', str(fd), json.dumps(config)],
                            cwd=scripts, env=env, pass_fds=(fd,), stdin=subprocess.DEVNULL, close_fds=True)


COMM = 'claude-projecto'  # the Projector's comm: the kernel keeps 15 bytes, so 'claude-projector' reads as this


# @beacon[
#   id=opc@projector._Link,
#   slice_labels=opc-rows,opc-claude-restart,
#   kind=ast,
#   comment=The core's side of the Projector, never waited on: forget's one request and its 30 s confirmation, the Projector's numbers from its status messages, and its life. With a fork parent it is line B's second kind of child (reader.child: forked from the core's own code, the Reader's backoff, health.reader.children) and the rows file is named to the Reader's watcher; a fork parent that could not fork says failed with its error; with none (an in-process scratch Host) it is started from disk, never on the live root.,
# ]
class _Link:
    """The core's side of the Projector. The core never waits on it; only the forget worker awaits a confirmation, at
    most 30 s.

    - **A core with a fork parent** (``claude_host.py serve``, the rig): the Projector is line B's second kind of
      child (``reader.child``, item 69, 1), forked from the core's own code with the Reader's descriptor hygiene,
      restarted with the Reader's backoff (1 s doubling to 30 s), listed in ``health.reader.children``; this link
      names the rows file to the Reader's watcher (item 69, 3) and reads the child's messages.
    - **A fork parent that could not fork**: no Projector this run; ``health`` says ``failed`` with its error, as the
      Reader's link does (item 73(3)), never an absent key; answers fall back to legacy rows and ``queued``.
    - **No fork parent** (an in-process scratch Host): started from disk and restarted here with the same backoff;
      the live root never starts one from disk (``unavailable``)."""

    def __init__(self, host, stored):
        self.host, self.next = host, stored
        # Events after this start's head are file mode's: a new rows file discovers from here.
        self.events_from = host.store.db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
        self._state, self._pid, self._restarts, self.backoff = 'off', None, 0, BACKOFF_FIRST
        self.loop = self.sock = self.proc = self.restart_handle = self.serving_since = self.ready = None
        self.status, self.status_at = {}, None
        self.token, self.waiting = 0, {}
        self.stopped = False
        self.failed = None
        self.child = _reader.child(host, 'projector', f'{__name__}:main', comm=COMM, config=self._config,
                                   on_message=self._heard)
        line_b = getattr(host, 'reader', None)
        if self.child is None and line_b is not None and callable(getattr(line_b, 'describe', None)):
            described = line_b.describe()
            if described.get('state') == 'failed':
                self.failed = described.get('error') or 'the fork parent could not be forked'
        watch = getattr(line_b, 'watch_file', None)
        if watch is not None:
            watch(str(_rows_path(host.root)))  # a rows-file commit re-asks the Reader's held callers

    # what the core reads of it: the child's own account when line B's fork parent keeps it
    @property
    def state(self):
        if self.child is not None:
            return self.child.describe()['state']
        return 'failed' if self.failed is not None else self._state

    @state.setter
    def state(self, value):
        self._state = value

    @property
    def pid(self):
        return self.child.describe()['pid'] if self.child is not None else self._pid

    @pid.setter
    def pid(self, value):
        self._pid = value

    @property
    def restarts(self):
        return self.child.describe()['restarts'] if self.child is not None else self._restarts

    @restarts.setter
    def restarts(self, value):
        self._restarts = value

    def _config(self):
        return {'root': str(self.host.root), 'events_from': self.events_from, 'core_pid': os.getpid()}

    async def start(self):
        self.loop = asyncio.get_running_loop()
        self.ready = asyncio.Event()
        if self.child is not None or self.failed is not None:
            return  # line B's child is a serve part of its own and starts itself; a failed fork parent starts nothing
        self._spawn()
        if self.sock is not None:
            try:
                await asyncio.wait_for(self.ready.wait(), START_BOUND)
            except asyncio.TimeoutError:
                pass

    async def stop(self):
        self.stopped = True
        self._fail_waiting()
        if self.child is not None:
            return  # stopped with the fork parent, by its own serve part
        if self.restart_handle is not None:
            self.restart_handle.cancel()
            self.restart_handle = None
        self._close('off')
        proc, self.proc = self.proc, None
        if proc is not None:
            try:
                await asyncio.wait_for(self.loop.run_in_executor(None, proc.wait), 5)
            except asyncio.TimeoutError:
                proc.kill()  # the one we started, by its own handle
                await self.loop.run_in_executor(None, proc.wait)

    def _heard(self, message):
        """One message from the Projector: status, a forget's confirmation, or why it could not open."""
        op = message.get('op')
        if op == 'status':
            self.status, self.status_at = message, time.monotonic()
        elif op == 'forgot':
            future = self.waiting.get(message.get('token'))
            if future is not None and not future.done():
                future.set_result(True)
        elif op == 'failed':
            self.status = {**self.status, 'error': message.get('error')}

    def _send(self, data):
        if self.child is not None:
            return self.child.send(data)
        if self.sock is None:
            return False
        try:
            self.sock.send(data)
        except OSError:
            return False
        return True

    def _fail_waiting(self):
        for future in self.waiting.values():
            if not future.done():
                future.set_exception(RuntimeError('the Projector stopped before confirming'))

    # the disk start, for a core with no fork parent ------------------------------------------------------------------
    def _spawn(self):
        if self.stopped:
            return
        if _live_root(self.host.root):
            self.state = 'unavailable'  # the live host forks it from the core's code (the fork parent), never from disk
            return
        core_sock, child_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            self.proc = _child_from_disk(child_sock, self._config())
        except OSError:
            core_sock.close()
            self.state = 'restarting'
            self._schedule_restart()
            return
        finally:
            child_sock.close()  # only the child keeps its end: its exit is our end-of-file
        core_sock.setblocking(False)
        self.sock, self.state, self.pid = core_sock, 'starting', self.proc.pid
        self.loop.add_reader(core_sock.fileno(), self._from_projector)

    def _from_projector(self):
        sock = self.sock
        while sock is not None and sock is self.sock:
            try:
                data = sock.recv(65536)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                data = b''
            if not data:
                self._gone()
                return
            try:
                message = json.loads(data)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            if message.get('op') == 'ready':
                self.state, self.serving_since = 'serving', time.monotonic()
                self.ready.set()
            self._heard(message)

    def _gone(self):
        if self.serving_since is not None and time.monotonic() - self.serving_since >= BACKOFF_RESET:
            self.backoff = BACKOFF_FIRST
        self._close('restarting')
        proc, self.proc = self.proc, None
        if proc is not None:
            self.loop.run_in_executor(None, proc.wait)  # reap ours, never anyone else's
        self._schedule_restart()

    def _close(self, state):
        sock, self.sock = self.sock, None
        self.serving_since = None
        if self.ready is not None:
            self.ready.clear()
        if sock is not None:
            try:
                self.loop.remove_reader(sock.fileno())
            except (ValueError, OSError):
                pass
            sock.close()  # the Projector's end-of-file: it exits
        self._fail_waiting()
        self.state = state

    def _schedule_restart(self):
        if self.stopped or self.restart_handle is not None:
            return
        delay, self.backoff = self.backoff, min(self.backoff * 2, BACKOFF_MAX)
        self.restart_handle = self.loop.call_later(delay, self._restart)

    def _restart(self):
        self.restart_handle = None
        if not self.stopped and self.sock is None:
            self.restarts += 1
            self._spawn()

    # @beacon[
    #   id=opc@projector._Link.forget,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=File mode's first forget step, from the forget worker only: ask the Projector to delete this conversation's set from the rows file and await its confirmation (sent after its commit) for at most 30 s; a Projector that stops or is replaced before confirming fails it at once, a frozen or silent one at the deadline (TimeoutError), so the marker stays for the next start.,
    # ]
    async def forget(self, sid):
        deadline = time.monotonic() + FORGET_WAIT
        while self.state != 'serving':
            if time.monotonic() >= deadline or self.stopped:
                raise RuntimeError('the Projector is not running; the forget stays pending')
            await asyncio.sleep(.05)
        self.token += 1
        token, pid = self.token, self.pid
        future = asyncio.get_running_loop().create_future()
        self.waiting[token] = future
        try:
            if not self._send(json.dumps({'op': 'forget', 'sid': sid, 'token': token}).encode()):
                raise RuntimeError('the Projector is not taking requests')
            while not future.done():
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError('the Projector did not confirm in time; the forget stays pending')
                if self.state != 'serving' or self.pid != pid:
                    raise RuntimeError('the Projector stopped before confirming')
                await asyncio.wait({future}, timeout=min(.05, left))
            future.result()
        finally:
            self.waiting.pop(token, None)

    def health_part(self):
        status = self.status
        part = {'state': self.state, 'pid': self.pid, 'restarts': self.restarts,
                'by': 'fork_parent' if self.child is not None else None if self.failed is not None else 'disk',
                'lag_ms': status.get('lag_ms'), 'lag_ms_max': status.get('lag_ms_max'),
                'behind_sets': status.get('behind_sets'), 'unreadable': status.get('unreadable'),
                'events_through': status.get('events_through'), 'passes': status.get('passes'),
                'max_pass_ms': status.get('max_pass_ms'), 'max_work_ms': status.get('max_work_ms'),
                'max_commit_ms': status.get('max_commit_ms'), 'left_complete': status.get('left_complete'),
                'status_age_s': round(time.monotonic() - self.status_at, 3) if self.status_at is not None else None}
        if self.failed is not None:
            part['error'] = self.failed
        return {'rows_projection': {'mode': 'file', 'next': self.next, 'projector': part}}

    def health(self):
        """The row facts line E's rows_health and load_health take in file mode ([ap:8QQOSQ] R1.10, line E 2),
        under today's key names, from the Projector's last status (unknown until its first)."""
        status = self.status
        return {'status': status.get('backfill', 'running' if self.state == 'serving' else self.state),
                'error': self.failed or status.get('error'), 'remaining_sessions': status.get('remaining_sessions'),
                'unreadable': status.get('unreadable_ids'), 'behind_sets': status.get('behind_sets'),
                'behind_events': status.get('behind_events')}


# ------------------------------------------------------------------------------------------ the Projector

class _Wake:
    @staticmethod
    def set():
        return None  # the Projector's own pass loop is its wake


class _Shim:
    """What ``Host.append_rows`` reads of a host, for running it unbound in the Projector: its stand-in store, cached
    backends by conversation and a wake that the pass loop replaces."""
    def __init__(self, store):
        self.store, self.sessions, self.rows_backfill_wake = store, {}, _Wake()


class _Holder:
    __slots__ = ('rows',)

    def __init__(self, rows):
        self.rows = rows


def _set_comm(name):
    try:
        with open('/proc/self/comm', 'w') as comm:
            comm.write(name)
    except OSError:
        pass


class _Projector:
    """One Projector: the rows file, its connection (rows file as ``main``, the store attached read-only as ``store``),
    the stand-in store the projection code writes through, and the pass loop's bookkeeping.

    ``config['rows_path']`` (scratch only, refused inside the live state root) puts the rows file and everything made
    or set aside beside it elsewhere, so a Projector can run on a store it must never write. ``config['sessions']``
    (the read-only live proof only, with ``until_idle`` and a ``rows_path``) projects just those conversations, each
    from an empty set through its newest event, by the same first-event and queued paths as a pass; nothing is
    discovered, seeded from legacy (the set the proof compares against), swept or counted as debt."""

    def __init__(self, root, config):
        self.root = Path(root)
        self.path = _rows_path(self.root, config.get('rows_path'))
        self.only = None
        if config.get('sessions') is not None:
            if not config.get('until_idle') or config.get('rows_path') is None:
                raise ValueError('sessions is the read-only proof: it needs until_idle and a scratch rows_path')
            self.only = [str(sid) for sid in config['sessions'] if sid]
        self.only_pending = list(self.only or ())
        self.events_from = int(config.get('events_from') or 0)
        self.db = self.store = self.shim = self.inode = None
        self.events_through = self.legacy_seen = 0
        self.queued = {}         # sid -> backend: rows-file sets queued or running
        self.recent = {}         # sid -> pass number it last had events (live first)
        self.seeding = {}        # sid -> [table index, last key] of a legacy copy in progress
        self.deleting = {}       # sid -> [forget tokens]: sets to delete (forget, or the start sweep)
        self.forgotten = set()
        self.sweep = None        # the start sweep: the rows-file sets found at open, still to check
        self.states = {}         # sid -> status of every rows-file set
        self.lags = deque()
        self.passes = self.left_complete = 0
        self.max_pass_ms = self.max_work_ms = self.max_commit_ms = 0.0
        self.error = None
        self.data_version = None

    # the rows file ------------------------------------------------------------------------------------------------
    def open(self):
        """Open the rows file, or make it: a file that fails quick_check, names another store, or recorded another
        ``meta.store_epoch`` (line R2's crash epoch, [ap:BQKQDF] 77: absent reads as 0) is renamed aside
        (``rows.sqlite3.bad-<unix time>``), never deleted."""
        identity, epoch = self._store_identity()
        db = None
        if self.path.exists():
            try:
                db = self._connect()
                ok = db.execute('PRAGMA main.quick_check').fetchone()[0] == 'ok'
                meta = dict(db.execute('SELECT key, value FROM rows_meta').fetchall())
                if (not ok or meta.get('store') != identity or meta.get('schema') != SCHEMA
                        or meta.get('store_epoch', '0') != epoch):
                    raise sqlite3.DatabaseError('rows file is not this store\'s')
            except sqlite3.Error:
                if db is not None:
                    db.close()
                db = None
                stamp = int(time.time())
                for suffix in ('', '-wal', '-shm'):
                    aside = self._beside(suffix)
                    if aside.exists():
                        aside.rename(self._beside(f'.bad-{stamp}{suffix}'))
        if db is None:
            db = self._make(identity, epoch)
        self.db, self.inode = db, os.stat(self.path).st_ino
        self.store = _stand_in(self.root, db, identity)
        self.shim = _Shim(self.store)
        meta = dict(db.execute('SELECT key, value FROM rows_meta').fetchall())
        self.events_through, self.legacy_seen = int(meta['events_through']), int(meta['legacy_seen'])
        self.queued, self.shim.sessions = {}, {}
        # A copy a stopped Projector left half done starts again from nothing (seed clears its leftovers first).
        self.seeding = {sid: None for sid in json.loads(meta.get('seeding') or '[]')}
        self.states = {sid: status for sid, status in db.execute(
            "SELECT sid, json_extract(body,'$.status') FROM main.row_sets")}
        for sid, status in self.states.items():
            if status in ('queued', 'running'):
                self.queued[sid] = None
        self.sweep = sorted(self.states) if self.only is None else None

    def _beside(self, suffix):
        """A file beside the rows file (its log, a temporary build, a set-aside copy): never elsewhere."""
        return self.path.with_name(self.path.name + suffix)

    def _store_identity(self):
        """The store's identity and its store_epoch (absent: '0')."""
        db = sqlite3.connect(f'file:{quote(str(self.root / "host.sqlite3"))}?mode=ro', uri=True, timeout=1.0)
        try:
            db.execute('PRAGMA query_only=1')
            identity = db.execute("SELECT value FROM meta WHERE key='identity'").fetchone()[0]
            epoch = db.execute("SELECT value FROM meta WHERE key='store_epoch'").fetchone()
            return identity, str(epoch[0]) if epoch is not None and epoch[0] is not None else '0'
        finally:
            db.close()

    def _connect(self):
        db = sqlite3.connect(f'file:{quote(str(self.path))}', uri=True, timeout=1.0, check_same_thread=False)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=NORMAL')  # derived: a tail lost in a power cut is projected again
        db.execute('ATTACH DATABASE ? AS store', (f'file:{quote(str(self.root / "host.sqlite3"))}?mode=ro',))
        return db

    # @beacon[
    #   id=opc@projector._Projector._make,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=Make rows.sqlite3 (0600, WAL, synchronous NORMAL), or a scratch rows_path, built beside it: the six row tables and their indexes from the CREATE statements in host.sqlite3's own sqlite_master, never a second copy of the schema in code, plus rows_meta (schema, store identity and store_epoch, events_through from this start's head, legacy_seen 0).,
    # ]
    def _make(self, identity, epoch='0'):
        # Built whole under a temporary name, then renamed into place: a reader sees no file or all of it. A stray
        # -wal or -shm of a removed file is set aside first, never applied to the new one. Every one of these files
        # lives beside the rows file, so a scratch rows_path leaves the store's own folder untouched.
        stamp = int(time.time())
        for suffix in ('-wal', '-shm'):
            stray = self._beside(suffix)
            if stray.exists():
                stray.rename(self._beside(f'.bad-{stamp}{suffix}'))
        temp = self._beside(f'.new-{os.getpid()}')
        for suffix in ('', '-wal', '-shm', '-journal'):
            Path(f'{temp}{suffix}').unlink(missing_ok=True)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        db = sqlite3.connect(f'file:{quote(str(temp))}', uri=True, timeout=1.0)
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('ATTACH DATABASE ? AS store', (f'file:{quote(str(self.root / "host.sqlite3"))}?mode=ro',))
        statements = db.execute(
            "SELECT sql FROM store.sqlite_master WHERE tbl_name IN (%s) AND sql IS NOT NULL "
            "ORDER BY CASE type WHEN 'table' THEN 0 ELSE 1 END, name" % ','.join('?' * len(ROW_TABLES)),
            ROW_TABLES).fetchall()
        db.execute('BEGIN IMMEDIATE')
        for (sql,) in statements:
            db.execute(sql)
        db.execute('CREATE TABLE rows_meta(key TEXT PRIMARY KEY, value TEXT)')
        db.executemany('INSERT INTO rows_meta VALUES (?,?)', [
            ('schema', SCHEMA), ('store', identity), ('events_through', str(self.events_from)),
            ('legacy_seen', '0'), ('seeding', '[]'), ('store_epoch', epoch)])
        db.commit()
        db.close()  # the last connection: its write-ahead log is checkpointed into the file and removed
        os.rename(temp, self.path)
        return self._connect()

    def replaced(self):
        try:
            return os.stat(self.path).st_ino != self.inode
        except OSError:
            return True

    # one pass -----------------------------------------------------------------------------------------------------
    def tombstone(self, sid):
        """A forgotten conversation (its record archived): never projected or seeded again."""
        if sid in self.forgotten:
            return True
        try:
            row = self.db.execute("SELECT json_extract(record,'$.archived') FROM store.sessions WHERE sid=?",
                                  (sid,)).fetchone()
        except sqlite3.Error:
            return False  # an undecodable record is reconstruction's concern; inline would still project it
        return row is not None and row[0] not in (None, 0)

    def backend(self, sid):
        holder = self.shim.sessions.get(sid)
        if holder is None:
            holder = self.shim.sessions[sid] = _Holder(SqliteRows(self.store, sid))
        return holder.rows

    def has_set(self, sid):
        return self.db.execute('SELECT 1 FROM main.row_sets WHERE sid=?', (sid,)).fetchone() is not None

    # @beacon[
    #   id=opc@projector._Projector.run_pass,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=One pass = one rows-file transaction within 50 ms, every projection under its stop: forget deletions first; then at most 2,000 new store events grouped by conversation, each seeded if the rows file lacks its set and projected by Host.append_rows run unbound (at most 250 events, else queued; a page the budget cuts stays complete and its conversation is read again next pass); queued sets continued live first by backfill_rows_page; legacy debt and the start sweep; events_through and legacy_seen written; confirmations only after the commit. The read-only live proof's pass takes its named conversations instead, each from an empty set, with no debt or sweep.,
    # ]
    def run_pass(self, now=time.monotonic):
        from .host import Host
        started = now()
        deadline = started + PASS_SECONDS - COMMIT_HEADROOM
        stop = lambda event: now() >= deadline  # noqa: E731 - every projection in the pass shares its budget
        self.passes += 1
        done_forgets, touched, handled = [], {}, set()
        with self.store.batch():
            self.db.execute('BEGIN IMMEDIATE')
            for sid in list(self.deleting):
                if now() >= deadline:
                    break
                if self.delete_set(sid, deadline):
                    done_forgets.extend((sid, token) for token in self.deleting.pop(sid))
            events = [] if self.only is not None else self.db.execute(
                'SELECT seq, sid, time FROM store.events WHERE seq>? ORDER BY seq LIMIT ?',
                (self.events_through, PASS_EVENTS)).fetchall()
            first, last_seq = {}, self.events_through
            for seq, sid, at in events:
                if sid:
                    first.setdefault(sid, seq)
                    touched.setdefault(sid, []).append((seq, at))
                last_seq = seq
            if self.only is not None:
                first = dict.fromkeys(self.only_pending)  # the read-only proof's named conversations, not yet started
            through = last_seq
            attempted = False
            for sid, seq in first.items():
                if now() >= deadline and attempted:  # every pass takes at least one conversation: it always progresses
                    if seq is not None:
                        through = seq - 1  # this conversation and the ones after it are read again next pass
                    break
                attempted = True
                if self.only is not None:
                    self.only_pending.remove(sid)
                self.recent[sid] = self.passes
                if self.tombstone(sid) or sid in self.deleting:
                    continue
                if sid in self.seeding or sid in self.queued:
                    continue  # continued below, from its own built_through
                if not self.has_set(sid) and not self.seed(sid, deadline):
                    continue  # its copy continues next pass; projected from its own built_through when whole
                if not self.append(Host, sid, stop, queue_cut=False):
                    # Cut by the budget: the set stays complete a few events behind, and this conversation and the
                    # ones after it are read again next pass, each projected from its own built_through.
                    if seq is not None:
                        through = seq - 1
                    else:
                        self.only_pending.insert(0, sid)
                    break
                handled.add(sid)
            for sid in list(self.seeding):
                if now() >= deadline:
                    break
                if self.seed(sid, deadline):
                    self.append(Host, sid, stop)
            order = sorted(self.queued, key=lambda sid: -self.recent.get(sid, 0))
            for sid in order:
                if now() >= deadline:
                    break
                if self.tombstone(sid):
                    self.queued.pop(sid, None)
                    continue
                backend = backfill_rows_page(self.store, sid, self.queued[sid] or self.backend(sid), stop=stop)
                if backend.data['status'] in ('queued', 'running') and backend.cache_tag is not None:
                    self.queued[sid] = backend
                else:
                    self.queued.pop(sid, None)
            if self.only is None:
                self.legacy_debt(deadline, now, stop)
                self.sweep_sets(deadline, now)
            self.events_through = max(self.events_through, through)
            self.db.executemany('INSERT OR REPLACE INTO main.rows_meta VALUES (?,?)', [
                ('events_through', str(self.events_through)), ('legacy_seen', str(self.legacy_seen)),
                ('seeding', json.dumps(sorted(self.seeding)))])
            changed = set(self.store.rows_changed)
            worked = now()
        committed, finished = time.time(), now()
        # The pass's own work, and beside it its commit (with any checkpoint the commit runs), as ruling 75 reports a
        # step's sync beside its work: the store snapshot is held for the work, never for the checkpoint.
        self.max_work_ms = max(self.max_work_ms, (worked - started) * 1000)
        self.max_commit_ms = max(self.max_commit_ms, (finished - worked) * 1000)
        for sid in changed:
            row = self.db.execute("SELECT json_extract(body,'$.status') FROM main.row_sets WHERE sid=?", (sid,)).fetchone()
            previous = self.states.get(sid)
            if row is None:
                self.states.pop(sid, None)
            else:
                self.states[sid] = row[0]
                if previous == 'complete' and row[0] in ('queued', 'running'):
                    self.left_complete += 1
                if row[0] in ('queued', 'running'):
                    self.queued.setdefault(sid, None)
        # The lag: an event committed to its rows committed, for the events this pass projected into a complete set.
        for sid in handled:
            if self.states.get(sid) == 'complete':
                for seq, at in touched.get(sid, ()):
                    if at is not None and seq <= self.events_through:
                        self.lags.append((time.monotonic(), (committed - at) * 1000))
        self.max_pass_ms = max(self.max_pass_ms, (now() - started) * 1000)
        return done_forgets, bool(events) or bool(self.queued) or bool(self.seeding) or bool(self.deleting) \
            or self.sweep is not None or bool(first)

    def append(self, Host, sid, stop=None, queue_cut=True):
        """``Host.append_rows`` itself, unbound on the stand-in: at most one 250-event page, else the set is queued. The
        pass's ``stop`` cuts a long page at an event boundary, so no pass outgrows its budget; answers False for a cut
        page. A cut set stays ``complete``, a few events behind, for the caller to read again (the first-event path),
        or with ``queue_cut`` is queued for the catch-up (seeding and legacy debt, whose events are not read again)."""
        finished = Host.append_rows(self.shim, sid, None, stop=stop)
        backend = self.backend(sid)
        if finished is False and queue_cut and backend.data['status'] == 'complete':
            backend.data['status'] = 'queued'
            backend.save()
        if backend.data['status'] in ('queued', 'running'):
            self.queued[sid] = backend
        return finished is not False

    # @beacon[
    #   id=opc@projector._Projector.seed,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=Seed one conversation that has no set in the rows file: copy its legacy set whole (all six tables, same epoch and built_through) in primary-key order within the pass budget, row_sets last so the set appears at once; no legacy set means an empty set (append_rows creates it). Answers True when the set is whole.,
    # ]
    def seed(self, sid, deadline, now=time.monotonic):
        if self.only is not None:
            return True  # the read-only proof starts every set empty: legacy is what it is compared against
        progress = self.seeding.get(sid)
        if progress is None:
            if self.db.execute('SELECT 1 FROM store.row_sets WHERE sid=?', (sid,)).fetchone() is None:
                return True  # nothing to copy: Host.append_rows starts an empty set
            for table in ROW_TABLES:  # leftovers of a copy or deletion a stopped Projector left behind
                self.db.execute(f'DELETE FROM main.{table} WHERE sid=?', (sid,))
            progress = self.seeding[sid] = [0, None]
        while progress[0] < len(SEED_TABLES):
            if now() >= deadline:
                return False
            table, key = SEED_TABLES[progress[0]]
            columns = ','.join(key)
            if progress[1] is None:
                where, args = 'sid=?', (sid,)
            else:
                where = f'sid=? AND ({columns})>({",".join("?" * len(key))})'
                args = (sid, *progress[1])
            found = self.db.execute(f'SELECT {columns} FROM store.{table} WHERE {where} ORDER BY {columns} LIMIT 1 '
                                    f'OFFSET {COPY_ROWS - 1}', args).fetchone()
            if found is None:
                self.db.execute(f'INSERT INTO main.{table} SELECT * FROM store.{table} WHERE {where}', args)
                progress[:] = [progress[0] + 1, None]
            else:
                upto = f' AND ({columns})<=({",".join("?" * len(key))})'
                self.db.execute(f'INSERT INTO main.{table} SELECT * FROM store.{table} WHERE {where}{upto}',
                                (*args, *tuple(found)))
                progress[1] = tuple(found)
        self.db.execute('INSERT INTO main.row_sets SELECT * FROM store.row_sets WHERE sid=?', (sid,))
        self.seeding.pop(sid, None)
        self.shim.sessions.pop(sid, None)
        self.store.rows_changed.add(sid)
        return True

    def delete_set(self, sid, deadline, now=time.monotonic):
        """Delete one conversation's set, row_sets first so a half-deleted set is never answered; True when gone."""
        self.forgotten.add(sid)
        self.seeding.pop(sid, None)
        self.queued.pop(sid, None)
        self.shim.sessions.pop(sid, None)
        for table in ROW_TABLES:
            while True:
                if now() >= deadline:
                    return False
                gone = self.db.execute(f'DELETE FROM main.{table} WHERE rowid IN '
                                       f'(SELECT rowid FROM main.{table} WHERE sid=? LIMIT {COPY_ROWS})', (sid,)).rowcount
                if gone < COPY_ROWS:
                    break
        self.store.rows_changed.add(sid)
        return True

    def legacy_debt(self, deadline, now, stop=None):
        """A legacy set an inline writer left queued, running or behind its events is seeded and finished here; found
        by row_sets rowid above legacy_seen (INSERT OR REPLACE always takes a new rowid), so nothing rescans history."""
        while now() < deadline:
            found = self.db.execute('SELECT rowid, sid, body FROM store.row_sets WHERE rowid>? ORDER BY rowid LIMIT ?',
                                    (self.legacy_seen, DEBT_ROWS)).fetchall()
            if not found:
                return
            for rowid, sid, body in found:
                self.legacy_seen = rowid
                if not sid or sid in self.seeding or self.has_set(sid) or self.tombstone(sid):
                    continue
                try:
                    data = json.loads(body)
                    status, built = data['status'], data['built_through']
                except (ValueError, TypeError, KeyError):
                    continue
                if status not in ('queued', 'running'):
                    newest = self.db.execute('SELECT COALESCE(MAX(seq),0) FROM store.events WHERE sid=?',
                                             (sid,)).fetchone()[0]
                    if status != 'complete' or built >= newest:
                        continue
                if self.seed(sid, deadline, now):
                    from .host import Host
                    self.append(Host, sid, stop)
                if now() >= deadline:
                    return

    def sweep_sets(self, deadline, now):
        """At each start, over the sets the rows file held at open: delete a set whose session record is a tombstone
        (a forget made while inline), or is absent with no event of that conversation left. A conversation that still
        has events is projected as inline projects it, record or not."""
        while self.sweep and now() < deadline:
            for sid in self.sweep[:SWEEP_ROWS]:
                if self.tombstone(sid):
                    self.deleting.setdefault(sid, [])
                elif (self.db.execute('SELECT 1 FROM store.sessions WHERE sid=?', (sid,)).fetchone() is None and
                      self.db.execute('SELECT 1 FROM store.events WHERE sid=? LIMIT 1', (sid,)).fetchone() is None):
                    self.deleting.setdefault(sid, [])
            del self.sweep[:SWEEP_ROWS]
        if self.sweep == []:
            self.sweep = None

    # numbers ------------------------------------------------------------------------------------------------------
    def numbers(self):
        horizon = time.monotonic() - LAG_WINDOW
        while self.lags and self.lags[0][0] < horizon:
            self.lags.popleft()
        lags = sorted(lag for _, lag in self.lags)
        p99 = lags[min(len(lags) - 1, int(len(lags) * 0.99))] if lags else 0.0
        unreadable = sorted('cc-' + sid for sid, status in self.states.items() if status == 'unreadable')
        behind = [sid for sid in self.queued] + [sid for sid in self.seeding if sid not in self.queued]
        behind_events = 0
        for sid in behind[:64]:  # bounded: a status message never costs a history walk
            built = self.db.execute("SELECT json_extract(body,'$.built_through') FROM main.row_sets WHERE sid=?",
                                    (sid,)).fetchone()
            behind_events += self.db.execute('SELECT COUNT(*) FROM (SELECT 1 FROM store.events WHERE sid=? AND seq>? '
                                             'LIMIT 100000)', (sid, (built[0] if built else 0) or 0)).fetchone()[0]
        return {'op': 'status', 'pid': os.getpid(), 'events_through': self.events_through,
                'lag_ms': round(p99, 3), 'lag_ms_max': round(lags[-1], 3) if lags else 0.0,
                'behind_sets': len(behind), 'behind_events': behind_events, 'unreadable': len(unreadable),
                'unreadable_ids': unreadable,
                'remaining_sessions': sum(status != 'complete' for status in self.states.values()),
                'backfill': 'running' if behind else 'complete', 'error': self.error,
                'passes': self.passes, 'max_pass_ms': round(self.max_pass_ms, 3),
                'max_work_ms': round(self.max_work_ms, 3), 'max_commit_ms': round(self.max_commit_ms, 3),
                'left_complete': self.left_complete}

    def changed(self):
        """Whether the store committed since the last look (one PRAGMA, no transaction held)."""
        version = self.db.execute('PRAGMA store.data_version').fetchone()[0]
        moved, self.data_version = version != self.data_version, version
        return moved


def _send(sock, message):
    try:
        sock.send(json.dumps(message).encode())
        return True
    except (BlockingIOError, InterruptedError):
        return False
    except OSError:
        return False


# @beacon[
#   id=opc@projector.main,
#   slice_labels=opc-rows,opc-claude-restart,
#   kind=ast,
#   comment=The Projector's whole life on its link (line B's child entry, called as main(sock, config) in a fork of the fork parent, or from disk with a descriptor): comm claude-projector, open or make the rows file, then passes whenever the store's data_version moves or work remains, status every 250 ms, forget requests deleted and confirmed after their commit; exits on the core's end-of-file. With until_idle (tests, scratch) it runs passes until caught up and returns its numbers; a scratch rows_path (refused inside the live root) and the proof's sessions list let it run read-only on a store it must never write.,
# ]
def main(fd=None, config=None):
    """Run one Projector. ``fd`` is its end of the core's link: the socket line B's fork parent hands its child
    (``reader.child`` calls ``main(sock, config)``), or a descriptor from the disk start; ``None`` with
    ``config['until_idle']``. Config: ``root``, ``events_from``, ``core_pid``; scratch only ``until_idle``,
    ``rows_path`` and ``sessions`` (:class:`_Projector`)."""
    if fd is None and config is None:
        fd, config = int(sys.argv[1]), json.loads(sys.argv[2])
    config = config or {}
    projector = _Projector(config['root'], config)
    if config.get('until_idle'):
        projector.open()
        while True:
            _, more = projector.run_pass()
            if not more:
                return projector.numbers()
    _set_comm('claude-projector')
    sock = fd if isinstance(fd, socket.socket) else socket.socket(fileno=fd)
    sock.setblocking(False)
    try:
        projector.open()
    except Exception as error:
        _send(sock, {'op': 'failed', 'error': f'{type(error).__name__}: {str(error)[:200]}'})
        return None
    _send(sock, {'op': 'ready', 'pid': os.getpid()})
    poller = select.poll()
    poller.register(sock.fileno(), select.POLLIN)
    work, last_status = True, 0.0
    while True:
        timeout = 0 if work else IDLE_SECONDS * 1000
        for _, flags in poller.poll(timeout):
            while True:
                try:
                    data = sock.recv(65536)
                except (BlockingIOError, InterruptedError):
                    break
                except OSError:
                    data = b''
                if not data:
                    return None  # the core is gone, so is its Projector
                try:
                    message = json.loads(data)
                except ValueError:
                    continue
                if isinstance(message, dict) and message.get('op') == 'forget' and isinstance(message.get('sid'), str):
                    projector.deleting.setdefault(message['sid'], []).append(message.get('token'))
                    work = True
        try:
            if projector.replaced():
                projector.db.close()
                projector.open()
                work = True
            if work or projector.changed():
                confirmed, work = projector.run_pass()
                for sid, token in confirmed:
                    if token is not None:
                        _send(sock, {'op': 'forgot', 'sid': sid, 'token': token})
                projector.error = None
        except Exception as error:
            projector.error = f'{type(error).__name__}: {str(error)[:200]}'
            work = True
            time.sleep(IDLE_SECONDS)
        if time.monotonic() - last_status >= STATUS_SECONDS:
            last_status = time.monotonic()
            try:
                _send(sock, projector.numbers())
            except sqlite3.Error:
                pass


if __name__ == '__main__':
    main()
