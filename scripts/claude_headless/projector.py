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
  through a ``mode=ro`` attachment it cannot write, exits on its link's end-of-file and is restarted by the core. The
  core's start never waits on it (Audit 2's F1, WorkOrder [ap:P6XFH2] W1). It serves after a bounded open, whatever
  the file's size; its whole-file check runs beside the passes on a short-lived read-only thread, the projecting thread
  staying the only writer (clarification [ap:BQKQDF] 140). A rows file out of step with its store is put right in the
  background (W2): a new one is made whole again, conversation by conversation, and one ahead of its store (a restored
  ``host.sqlite3``) is set aside and made again.

Either way the four row verbs answer through :func:`answer`: the five ``Host`` row methods are one-line delegations, so
the Reader (which binds them unbound on its read-only stand-in store) answers through the same path as the core. In
file mode a reply's ``as_of`` is its set's ``built_through``: its rows are complete through it and none lies past it.
A rows file that is not this store's history is never read (:func:`_not_this_stores`).

Entry points, and nothing else is imported from this module: :func:`attach`, :func:`start_override`, :func:`current_override`
([ap:BQKQDF] 85), :func:`answer`, :func:`ready`, :func:`open_read`, :func:`main`.
"""
import asyncio
from bisect import bisect_left
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import select
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from urllib.parse import quote

import service_env

from . import catalog
from . import reader as _reader  # line B's seams (item 69): child, watch_file, StatementBudget
from .rows import ROW_PAGE_EVENTS, SqliteRows, backfill_rows_page, retirement_plan
from .store import (Store, _CANDIDATE_END_OF_SID, _CANDIDATE_SET_BATCH, _floor_compactable,
                    _is_end_of_sid_key, _origin_seq, _parse_candidate_after, _parse_parts_cursor,
                    _retired_lookup, _row_pins_floor, _seed_min_pending, _stream_limited)

MODES = ('inline', 'file')
META_KEY = 'rows_projection'                  # the next start's mode: written by rows_switch only
RUNNING_KEY = 'rows_projection_running'       # this start's mode: written by attach, read by every answer
ENV_KEY = 'CLAUDE_HOST_ROWS'                  # scratch hosts built with a test launch_builder or auth_check only
ROWS_FILE = 'rows.sqlite3'
ROWS_WAL_LIMIT = 64 * 1024 * 1024  # rows.sqlite3's PRAGMA journal_size_limit, as host.sqlite3's (store.HOST_WAL_LIMIT)
ROW_TABLES =('row_sets', 'rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents')
# A seed copies one conversation's legacy set table by table in primary-key order; row_sets comes last, so a reader
# never sees a set before all of it is there.
SEED_TABLES = (('row_parts', ('origin', 'part')), ('rows', ('scope', 'seq')), ('row_keys', ('kind', 'k')),
               ('row_diagnostics', ('scope', 'n')), ('row_incidents', ('n',)))
SCHEMA = '1'
LEGACY_DEBT_VERSION = '2'
LINK_PACKET_BUDGET = 61440
CANDIDATE_MAX_ITEMS = 250
CANDIDATE_SLICE_SECONDS = 0.020
CANDIDATE_WAIT = 10.0
PASS_EVENTS = 2000            # events read per pass
PASS_SECONDS = 0.050          # a pass's whole budget, its commit included
COMMIT_HEADROOM = 0.010
TRAIL_EVENTS = ROW_PAGE_EVENTS
TRAIL_SECONDS = 2.0           # a complete set trails once its oldest unprojected event is older than this
IDLE_SECONDS = 0.020          # PRAGMA data_version while idle
STATUS_SECONDS = 0.25
COPY_ROWS = 500               # rows a seed or a deletion moves per statement
DEBT_ROWS = 64                # legacy sets examined per statement
WALK_ROWS = 64                # rows-file sets the start walk reads per statement
CATCHING_UP = 64              # sets a rebuild or legacy debt keeps in flight at once; they start no more past it
BEHIND_PROBE = 1000           # events counted per set behind, for a status message: never a history walk
LAG_WINDOW = 60.0
BACKOFF_FIRST, BACKOFF_MAX, BACKOFF_RESET = 1.0, 30.0, 60.0
FORGET_WAIT = 30.0            # [ap:BQKQDF] 72, Q3
CHECK_JOIN = 5.0              # an ended whole-file check is joined within this; interrupted, it ends at once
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
#   slice_labels=opc-rows,opc-claude-restart,opc-host-store,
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

def _source_revision(db, sid, *, store_schema='main'):
    """Local per-sid working_store revision (0 if absent), reading archived tombstone fallback when forgotten."""
    try:
        srow = db.execute(
            f"SELECT COALESCE(json_extract(record, '$.working_store.revision'), "
            f"json_extract(record, '$.archived.working_store.revision')) "
            f"FROM {store_schema}.sessions WHERE sid=? AND json_extract(record, '$.archived') IS NOT NULL",
            (sid,)).fetchone()
        if srow is not None and srow[0] is not None:
            return int(srow[0])
    except (sqlite3.Error, ValueError, TypeError):
        pass
    try:
        row = db.execute(f'SELECT body FROM {store_schema}.working_store WHERE sid=?', (sid,)).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row is not None:
        try:
            return int(json.loads(row[0]).get('revision', 0))
        except (ValueError, TypeError):
            return 0
    return 0


def _row_state(src, now, execution_id, *, store_schema='main'):
    """``(sid, head)``: a set's epoch, status, built_through, counts, as_of, source_revision and source_complete."""
    from .host import native_id
    sid = native_id(execution_id)
    state = SqliteRows(src, sid).state()
    if isinstance(state, dict) and state.get('legacy_deleting'):
        state = None  # Half-deleted legacy set is never served.
    source_rev = _source_revision(src.db, sid, store_schema=store_schema)
    source_comp = SqliteRows.source_complete_for(src.db, sid, state) if state else True
    if now is None:
        newest = src.db.execute('SELECT COALESCE(MAX(seq),0) FROM events WHERE sid=?', (sid,)).fetchone()[0]
        built = state['built_through'] if state else 0
        return sid, {'epoch': state['epoch'] if state else None, 'status': state['status'] if state else 'queued',
                     'built_through': built, 'counts': state['counts'] if state else {},
                     'as_of': max(newest, built), 'source_revision': source_rev, 'source_complete': source_comp}
    built = state['built_through'] if state else 0
    status = state['status'] if state else 'queued'
    if status == 'complete' and _trailing(src.db, sid, built, now, store_schema=store_schema):
        status = 'queued'
    return sid, {'epoch': state['epoch'] if state else None, 'status': status, 'built_through': built,
                 'counts': state['counts'] if state else {}, 'as_of': built,
                 'source_revision': source_rev, 'source_complete': source_comp}


def _trailing(db, sid, built, now, *, store_schema='main'):
    """One indexed probe of at most 251 events: more than 250 past built_through, or the oldest older than 2.0 s."""
    found = db.execute(f'SELECT time FROM {store_schema}.events WHERE sid=? AND seq>? ORDER BY seq LIMIT ?',
                       (sid, built, TRAIL_EVENTS + 1)).fetchall()
    if len(found) > TRAIL_EVENTS:
        return True
    return bool(found) and (found[0][0] is None or now - found[0][0] > TRAIL_SECONDS)


def _rows(src, now, execution_id, scope=None, from_seq=None, by_origin=None, agent_window=None,
          incident_offset=0, limit=100, *, store_schema='main'):
    sid, result = _row_state(src, now, execution_id, store_schema=store_schema)
    limit = min(max(int(limit), 1), 500)
    if sum(value is not None for value in (from_seq, by_origin, agent_window)) > 1:
        raise ValueError('row selectors are mutually exclusive')
    if result['epoch'] is None:
        result.update(rows=[], incidents=[], incident_count=0, has_more=False, next_from_seq=None, agent_info=[])
        return result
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


def _rows_changed(src, now, execution_id, scope='main', since_changed=0, after_seq=-1, limit=100, *, store_schema='main'):
    sid, result = _row_state(src, now, execution_id, store_schema=store_schema)
    limit = min(max(int(limit), 1), 500)
    if result['epoch'] is None:
        result.update(rows=[], has_more=False)
        return result
    found = src.db.execute('SELECT body FROM rows WHERE sid=? AND scope=? AND '
        '(changed,seq)>(?,?) ORDER BY changed,seq LIMIT ?',
        (sid, scope, int(since_changed), int(after_seq), limit + 1)).fetchall()
    values = [SqliteRows.decode(r[0], src, sid) for r in found[:limit]]
    result.update(rows=values, has_more=len(found) > limit)
    if result['has_more']:
        result['next'] = [values[-1]['changed'], values[-1]['seq']]
    return result


def _row_witnesses(src, now, execution_id, *, store_schema='main'):
    sid, result = _row_state(src, now, execution_id, store_schema=store_schema)
    if result['epoch'] is None:
        result['witnesses'] = []
        return result
    result['witnesses'] = [json.loads(r[0]) for r in src.db.execute(
        "SELECT k FROM row_keys WHERE sid=? AND kind='witness' ORDER BY k", (sid,))]
    return result


def _row_diagnostics(src, now, execution_id, scope=None, offset=0, limit=100, *, store_schema='main'):
    sid, result = _row_state(src, now, execution_id, store_schema=store_schema)
    if result['epoch'] is None:
        result.update(diagnostics=[], has_more=False, next_offset=None)
        return result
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


def _store_sequence(db):
    """The newest event seq the store ever handed out (``db`` has it attached as ``store``): ``events.seq`` is
    AUTOINCREMENT, so ``sqlite_sequence`` never goes back while the store lives, a forget's deletions included. Only a
    restored copy of ``host.sqlite3`` is behind what a rows file has seen."""
    row = db.execute("SELECT seq FROM store.sqlite_sequence WHERE name='events'").fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def _not_this_stores(db, meta, identity, epoch):
    """Why a rows file is not a projection of this store's history, or None. ``meta`` is its ``rows_meta``, read before
    the store, so a store read after it is never older; ``db`` has the store attached as ``store``. Not this store's:
    another store's identity, schema or ``store_epoch`` (line R2's crash epoch, [ap:BQKQDF] 77; absent reads as 0), or a
    file ahead of its store (Audit 2's F2 b, WorkOrder [ap:P6XFH2] W2 c): the newest event it holds rows of
    (``high_water``, at least ``events_through``) is past the store's newest, or the store holds another event at its
    mark's seq (``mark``: that event's seq, sid, generation, time and kind, as the store held it then). A mark whose event
    is gone (a forget deleted it) is accepted."""
    if meta.get('store') != identity or meta.get('schema') != SCHEMA or meta.get('store_epoch', '0') != epoch:
        return 'another store'
    try:
        high = max(int(meta.get('events_through') or 0), int(meta.get('high_water') or 0))
        mark = json.loads(meta['mark']) if meta.get('mark') else None
    except (ValueError, TypeError):
        return 'unreadable bookkeeping'
    if high > _store_sequence(db):
        return 'ahead of the store'
    if mark is not None:
        found = db.execute('SELECT sid, generation, time, kind FROM store.events WHERE seq=?', (mark[0],)).fetchone()
        if found is not None and list(found) != list(mark[1:]):
            return "ahead of the store: another event at its mark's seq"
    return None


def _store_epoch(db, schema='store'):
    row = db.execute(f"SELECT value FROM {schema}.meta WHERE key='store_epoch'").fetchone()
    return str(row[0]) if row is not None and row[0] is not None else '0'


def _file_reader(store):
    """This store's rows-file reader, opened lazily and kept on the store object (one per Reader worker; a connection
    belongs to its thread), reopened when the file is replaced; None while there is no usable rows file. A store
    carrying ``rows_path`` (the read-only live proof's stand-in) reads that scratch file instead. A file that is not
    this store's history (:func:`_not_this_stores`: before the Projector has set it aside, say) is never read: that
    verdict is kept for its inode, so legacy rows answer until the file is replaced."""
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
    reader, verdict = None, False
    if inode is not None:
        try:
            db = open_read(store.root, rows_path)
            try:
                meta = dict(db.execute('SELECT key, value FROM rows_meta').fetchall())
                verdict = _not_this_stores(db, meta, store.identity, _store_epoch(db)) is not None
            except BaseException:
                db.close()
                raise
            if verdict:
                db.close()
            else:
                reader = _stand_in(store.root, db, store.identity)
                reader.rows_cut = _reader.StatementBudget(db)  # §6's 200 ms cut on this connection too (item 69, 4)
        except (sqlite3.Error, OSError):
            reader = None
    # An open that worked is kept, and so is a verdict that the file is not this store's; a file that could not be
    # read is looked at again on the next call.
    store._rows_file_reader = (inode, reader) if reader is not None or verdict else None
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
#   comment=Answer row pages through one read-only path for the core and Reader, exposing local source_revision and explicit source_complete alongside status. Inline reads legacy tables; file mode uses the rows-file set when present and falls back to non-deleting legacy sets only until replacement commits.,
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
            return verb(reader, now, store_schema='store', **params)
        value = _snapshot(reader.db, from_file, getattr(reader, 'rows_cut', None))
        if value is not _ABSENT:
            return value
    legacy = _legacy_reader(store)
    # A Reader worker's own connection carries line B's cut already (armed by its snapshot): never a second one.
    return _snapshot(legacy.db, lambda: verb(legacy, now, store_schema='main', **params),
                     getattr(legacy, 'rows_cut', None))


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
    env = service_env.child_environment()[0]
    env['PYTHONPATH'] = scripts + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    fd = sock.fileno()
    return subprocess.Popen([sys.executable, '-m', 'claude_headless.projector', str(fd), json.dumps(config)],
                            cwd=scripts, env=env, pass_fds=(fd,), stdin=subprocess.DEVNULL, close_fds=True)


COMM = 'claude-projecto'  # the Projector's comm: the kernel keeps 15 bytes, so 'claude-projector' reads as this


# @beacon[
#   id=opc@projector._Link,
#   slice_labels=opc-rows,opc-claude-restart,
#   kind=ast,
#   comment=The core's side of the Projector, never waited on at startup: handles forget requests with 30 s commit confirmation, 61,440-byte-bounded working_store_candidates requests over SOCK_SEQPACKET (using recvmsg(65536) to fail visibly on MSG_TRUNC or malformed packets without acknowledging deletion), status messages and lifecycle. Forked from the fork parent in live runs with Reader backoff and rows-file watch registration, or started from disk only in scratch in-process hosts.,
# ]
class _Link:
    """The core's side of the Projector. The core never waits on it, its start included; only the forget worker awaits
    a confirmation, at most 30 s.

    - **A core with a fork parent** (``claude_host.py serve``, the rig): the Projector is line B's second kind of
      child (``reader.child``, item 69, 1), forked from the core's own code with the Reader's descriptor hygiene,
      restarted with the Reader's backoff (1 s doubling to 30 s), listed in ``health.reader.children``; this link
      names the rows file to the Reader's watcher (item 69, 3) and reads the child's messages. Its ``wanted()`` holds
      it back until this link's ``start`` runs its child's start as a task beside serve, so no serve part awaits the
      Projector's ready (Audit 2's F1, WorkOrder [ap:P6XFH2] W1).
    - **A fork parent that could not fork**: no Projector this run; ``health`` says ``failed`` with its error, as the
      Reader's link does (item 73(3)), never an absent key; answers fall back to legacy rows and ``queued``.
    - **No fork parent** (an in-process scratch Host): started from disk and restarted here with the same backoff;
      the live root never starts one from disk (``unavailable``)."""

    def __init__(self, host, stored):
        self.host, self.next = host, stored
        # Events after this start's allocation high-water are file mode's: a new rows file discovers from here.
        self.events_from = host.store.event_head()
        self._state, self._pid, self._restarts, self.backoff = 'off', None, 0, BACKOFF_FIRST
        self.loop = self.sock = self.proc = self.restart_handle = self.serving_since = self.ready = None
        self.status, self.status_at = {}, None
        self.token, self.waiting = 0, {}
        self.stopped = self.started = False
        self.failed = None
        self.child_start = None
        # Held back (wanted) until start(): serve awaits each part's start, and the Projector's is never awaited.
        self.child = _reader.child(host, 'projector', f'{__name__}:main', comm=COMM, config=self._config,
                                   on_message=self._heard, wanted=lambda: self.started and not self.stopped)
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
        """Start the Projector and return at once: serve's start never waits on it (R1.4; Audit 2's F1). Its ready, which
        comes after a bounded open whatever the rows file's size, makes it ``serving`` whenever it comes; until then
        answers fall back to legacy rows and ``queued``, and a forget waits for it (at most 30 s)."""
        self.loop = asyncio.get_running_loop()
        self.ready = asyncio.Event()
        self.started = True
        if self.child is not None:
            # Line B's child: its own start (fork, then a bounded wait for ready) runs as a task beside serve.
            self.child_start = self.loop.create_task(self.child.start())
            return
        if self.failed is None:
            self._spawn()  # the disk start: its ready is read by _from_projector, never awaited here

    async def stop(self):
        self.stopped = True
        self._fail_waiting()
        if self.child_start is not None and not self.child_start.done():
            self.child_start.cancel()
            await asyncio.gather(self.child_start, return_exceptions=True)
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
        """One message from the Projector: status, forget/candidate replies, or why it failed."""
        op = message.get('op')
        if op == 'status':
            self.status, self.status_at = message, time.monotonic()
        elif op == 'forgot':
            future = self.waiting.get(message.get('token'))
            if future is not None and not future.done():
                future.set_result(True)
        elif op == 'working_store_candidates':
            future = self.waiting.get(message.get('token'))
            if future is not None and not future.done():
                future.set_result(message)
        elif op == 'failed':
            self.status = {**self.status, 'error': message.get('error')}
            self._fail_waiting(message.get('error') or 'the Projector link failed')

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

    def _fail_waiting(self, reason='the Projector stopped before confirming'):
        for future in self.waiting.values():
            if not future.done():
                future.set_exception(RuntimeError(reason))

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
                data, _anc, flags, _addr = sock.recvmsg(65536)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                data, flags = b'', 0
            if not data:
                self._gone()
                return
            if flags & socket.MSG_TRUNC:
                self.status = {**self.status, 'error': 'projector link packet truncated (MSG_TRUNC)'}
                self._gone()
                return
            try:
                message = json.loads(data)
            except ValueError:
                self.status = {**self.status, 'error': 'projector link packet malformed'}
                self._gone()
                return
            if not isinstance(message, dict):
                self.status = {**self.status, 'error': 'projector link packet malformed'}
                self._gone()
                return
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

    async def working_store_candidates(self, after=None, limit=CANDIDATE_MAX_ITEMS, timeout=CANDIDATE_WAIT):
        """Fetch one 61,440-byte-bounded page of committed closure candidates and legacy_ready proofs from Projector."""
        if self.state != 'serving' or self.stopped:
            raise RuntimeError('the Projector is not serving')
        self.token += 1
        token, pid = self.token, self.pid
        future = asyncio.get_running_loop().create_future()
        self.waiting[token] = future
        deadline = time.monotonic() + timeout
        payload = json.dumps({
            'op': 'working_store_candidates',
            'token': token,
            'after': list(after) if after is not None else None,
            'limit': min(max(int(limit), 1), CANDIDATE_MAX_ITEMS),
        }, separators=(',', ':'), ensure_ascii=True).encode('ascii')
        try:
            if len(payload) > LINK_PACKET_BUDGET or not self._send(payload):
                raise RuntimeError('the Projector link refused working_store_candidates request')
            while not future.done():
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError('the Projector did not answer working_store_candidates in time')
                if self.state != 'serving' or self.pid != pid:
                    raise RuntimeError('the Projector stopped before answering working_store_candidates')
                await asyncio.wait({future}, timeout=min(.05, left))
            return future.result()
        finally:
            self.waiting.pop(token, None)

    def health_part(self):
        """``health.rows_projection``: the mode, the next one, and the Projector's own account from its last status.
        Besides its life and lag: ``backfill`` (``running`` while any set is behind or a new rows file is still being
        made whole, Audit 2's F2), ``rebuild`` (that walk: running or done, conversations walked and found), ``check``
        (the whole-file check beside the passes: running, ok, failed with its error, or none for a file it made),
        ``open_ms`` (its last open, bounded whatever the file's size) and ``set_aside`` (files renamed aside this life)."""
        status = self.status
        part = {'state': self.state, 'pid': self.pid, 'restarts': self.restarts,
                'by': 'fork_parent' if self.child is not None else None if self.failed is not None else 'disk',
                'lag_ms': status.get('lag_ms'), 'lag_ms_max': status.get('lag_ms_max'),
                'behind_sets': status.get('behind_sets'), 'unreadable': status.get('unreadable'),
                'events_through': status.get('events_through'), 'passes': status.get('passes'),
                'max_pass_ms': status.get('max_pass_ms'), 'max_work_ms': status.get('max_work_ms'),
                'max_commit_ms': status.get('max_commit_ms'), 'left_complete': status.get('left_complete'),
                'backfill': status.get('backfill'), 'rebuild': status.get('rebuild'), 'check': status.get('check'),
                'open_ms': status.get('open_ms'), 'set_aside': status.get('set_aside'),
                'set_aside_why': status.get('set_aside_why'),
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


# @beacon[
#   id=opc@projector._Check,
#   slice_labels=opc-rows,
#   kind=ast,
#   comment=The rows file's whole-file check (R1.3's PRAGMA quick_check) beside the passes, never before them (Audit 2's F1; clarification 140): a short-lived thread on its own mode=ro connection to the WAL file, so projection and forget's commits go ahead while it reads; it writes and decides nothing (the projecting thread reads its verdict between passes) and is interrupted and joined before any stop, reset or set-aside.,
# ]
class _Check:
    """The rows file's whole-file check (R1.3's ``PRAGMA quick_check``), beside the passes and never before them (Audit
    2's F1, WorkOrder [ap:P6XFH2] W1; clarification [ap:BQKQDF] 140, R1.4's "one thread" read as one writer).

    A short-lived thread, its own ``mode=ro`` connection to the WAL file: the projecting thread's writes and forget's
    commits go ahead while it reads, and SQLite releases the interpreter lock while it checks. It writes nothing and
    decides nothing. Its ``state`` (``running``, then ``ok``, ``failed`` with the check's first lines, ``error`` when it
    could not read the file at all, or ``stopped``) is read by the projecting thread between passes, which alone sets a
    failed file aside. :meth:`end` interrupts and joins it, before any stop, reset or set-aside rename."""

    def __init__(self, path, inode):
        self.path, self.inode = path, inode
        self.state, self.error, self.seconds, self.applied = 'running', None, None, False
        self.started, self.ended, self.db = time.monotonic(), False, None
        self.thread = threading.Thread(target=self._run, name='claude-rows-check', daemon=True)
        self.thread.start()

    def _run(self):
        state, error = 'error', None
        try:
            db = sqlite3.connect(f'file:{quote(str(self.path))}?mode=ro', uri=True, timeout=1.0, check_same_thread=False)
            try:
                self.db = db
                if self.ended or os.stat(self.path).st_ino != self.inode:
                    state = 'stopped'  # ended before it began, or not the file it was asked to check
                else:
                    found = [row[0] for row in db.execute('PRAGMA main.quick_check')]
                    state, error = ('ok', None) if found == ['ok'] else ('failed', '; '.join(map(str, found))[:300])
            finally:
                self.db = None
                db.close()
        except sqlite3.Error as failure:
            if self.ended or getattr(failure, 'sqlite_errorname', None) == 'SQLITE_INTERRUPT':
                state = 'stopped'
            elif type(failure) is sqlite3.DatabaseError:  # SQLITE_CORRUPT, SQLITE_NOTADB: the file fails its check
                state, error = 'failed', f'{type(failure).__name__}: {failure}'[:300]
            else:
                error = f'{type(failure).__name__}: {failure}'[:300]  # busy, I/O: no verdict on the file
        except Exception as failure:  # noqa: BLE001 - a stat or open that failed: no verdict either
            error = f'{type(failure).__name__}: {failure}'[:300]
        self.seconds, self.error = round(time.monotonic() - self.started, 3), error
        self.state = state  # last: the projecting thread reads the state first

    def end(self):
        """Interrupt the check (if it still reads) and join its thread."""
        self.ended = True
        deadline = time.monotonic() + CHECK_JOIN
        while self.thread.is_alive() and time.monotonic() < deadline:
            db = self.db
            if db is not None:
                try:
                    db.interrupt()  # safe from another thread; repeated, in case its statement had not begun
                except sqlite3.Error:
                    pass
            self.thread.join(0.05)

    def report(self):
        return {'state': self.state, 'seconds': self.seconds if self.seconds is not None
                else round(time.monotonic() - self.started, 3), 'error': self.error}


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
        self.events_through = self.legacy_seen = self.high = 0
        self.mark = None         # the rows_meta mark: the newest event the file holds rows of, as the store held it
        self.queued = {}         # sid -> backend: rows-file sets queued or running
        self.recent = {}         # sid -> pass number it last had events (live first)
        self.seeding = {}        # sid -> [table index, last key] of a legacy copy in progress
        self.deleting = {}       # sid -> [forget tokens]: sets to delete (forget, or the start walk)
        self.forgotten = set()
        self.walk = None         # the start walk over the file's own sets: the last sid read, None when done
        self.rebuild = None      # the rebuild walk over the store's conversations: the last sid, None when done
        self.legacy_pending = False  # legacy row sets not yet examined as debt
        self.foreign = None      # why the start walk found the file not this store's (set aside between passes)
        self.check = None        # the whole-file check of this file (or the last one's verdict), beside the passes
        self.states = {}         # sid -> status of every rows-file set the start walk or a pass has seen
        self.lags = deque()
        self.passes = self.left_complete = self.set_aside_count = 0
        self.set_aside_why = None
        self.rebuild_walked = self.rebuild_found = 0
        self.max_pass_ms = self.max_work_ms = self.max_commit_ms = 0.0
        self.open_ms = None
        self.error = None
        self.stale = False       # a pass failed: the bookkeeping is read back from the file before the next
        self.data_version = None
        self.legacy_debt_version = LEGACY_DEBT_VERSION
        self.compaction_generation = '0'
        self.parts_cursor = None  # (sid, origin, after_part|None) bounded row_parts cursor persisted in rows_meta
        self.parts_dirty = False
        self.parts_deleted = 0
        self.parts_rewritten = 0
        self.floor_scan = None    # (sid, row_epoch, expected_after_tuple, min_pending) across multi-page sid discovery

    # the rows file ------------------------------------------------------------------------------------------------
    # @beacon[
    #   id=opc@projector._Projector.open,
    #   slice_labels=opc-rows,opc-claude-restart,
    #   kind=ast,
    #   comment=Open or rebuild rows.sqlite3 from bounded metadata reads, loading persisted parts_cursor and resetting legacy_seen once when legacy_debt_version or store working_store_compaction_generation changes. Foreign, damaged, non-WAL or ahead-of-store files are set aside, never deleted; a kept file is checked beside projection, and a new file schedules reconstruction from retained source events and raw bytes.,
    # ]
    def open(self):
        """Open the rows file, or make it, in bounded time whatever its size (Audit 2's F1, WorkOrder [ap:P6XFH2] W1):
        its connection, a few ``rows_meta`` keys and the store's sequence, never a read of the whole file. A file that
        is not this store's history (:func:`_not_this_stores`: another store, schema or ``meta.store_epoch``, or ahead of
        its store, W2 c), or not in WAL mode (not one a Projector made), is renamed aside (``rows.sqlite3.bad-<unix
        time>``), never deleted, and made again.

        A kept file's whole-file check (R1.3's quick_check) starts beside the passes (:class:`_Check`); its sets'
        statuses, the sets it continues and the ones it deletes come from the start walk, beside them too. A new file
        starts the rebuild walk (W2 a): every conversation with events and a set in neither file is made again.
        Forget requests not yet confirmed are kept, and so is a check of this same file (a reopen after a failed pass).
        Every open installs a fresh connection, and ``PRAGMA store.data_version`` is per-connection: the value carried
        from the closed one is dropped, so the idle wake runs one pass before it trusts the counter again — a store
        commit that landed while the file was replaced is never invisible."""
        started = time.monotonic()
        try:
            current = os.stat(self.path).st_ino
        except OSError:
            current = None
        if self.check is not None and self.check.inode != current:
            self.check.end()  # it read a file that is no longer this one (ended before _make renames any of its log)
        identity, epoch = self._store_identity()
        db = None
        if current is not None:
            try:
                db = self._connect()
                meta = dict(db.execute('SELECT key, value FROM rows_meta').fetchall())
                why = 'not in WAL mode' if self.journal != 'wal' else _not_this_stores(db, meta, identity, epoch)
            except sqlite3.Error as error:
                why = f'{type(error).__name__}: {error}'[:200]
            if why is not None:
                if db is not None:
                    db.close()
                db = None
                self.set_aside(why)
        made = db is None
        if made:
            db = self._make(identity, epoch)
        self.db, self.inode = db, os.stat(self.path).st_ino
        self.data_version = None  # a new connection every open: data_version is per-connection, so changed() wakes once
        self.store = _stand_in(self.root, db, identity)
        self.shim = _Shim(self.store)
        meta = dict(db.execute('SELECT key, value FROM rows_meta').fetchall())
        self.events_through, self.legacy_seen = int(meta['events_through']), int(meta['legacy_seen'])
        self.high, self.mark = max(self.events_through, int(meta.get('high_water') or 0)), meta.get('mark')
        cg_row = db.execute("SELECT value FROM store.meta WHERE key='working_store_compaction_generation'").fetchone()
        store_cg = str(cg_row[0]) if cg_row is not None and cg_row[0] is not None else '0'
        if meta.get('legacy_debt_version') != LEGACY_DEBT_VERSION or meta.get('compaction_generation', '0') != store_cg:
            # One-time activation reset for complete idle legacy sets, or post-VACUUM rowid renumbering reset.
            self.legacy_seen = 0
        self.legacy_debt_version = LEGACY_DEBT_VERSION
        self.compaction_generation = store_cg
        proof = self.only is not None  # the read-only proof's file has no history of its own to walk or rebuild
        self.parts_cursor = None if proof else _parse_parts_cursor(meta.get('parts_cursor'))
        self.parts_dirty = (not proof) and (self.parts_cursor is None)
        self.floor_scan = None
        self.queued, self.shim.sessions = {}, {}
        # A copy a stopped Projector left half done starts again from nothing (seed clears its leftovers first).
        self.seeding = {sid: None for sid in json.loads(meta.get('seeding') or '[]')}
        self.states, self.foreign = {}, None
        self.walk = None if proof else ''
        self.rebuild = None if proof else json.loads(meta.get('rebuild') or '""')  # a file made before W2: once
        self.legacy_pending = not proof
        if made and self.check is not None and self.check.state != 'failed':
            self.check = None  # a file it made needs no check; a failed one's verdict stays in health
        if not made and (self.check is None or self.check.inode != self.inode):
            self.check = _Check(self.path, self.inode)
        self.open_ms = round((time.monotonic() - started) * 1000, 3)

    def set_aside(self, why):
        """Rename the rows file and its log aside (``rows.sqlite3.bad-<unix time>``, ``-wal``, ``-shm`` beside it), never
        deleting one, not even an earlier set-aside copy. A whole-file check still reading it is interrupted and joined
        first, and this Projector's connection closed (clarification 140)."""
        if self.check is not None:
            self.check.end()
        if self.db is not None:
            try:
                self.db.close()
            except sqlite3.Error:
                pass
            self.db = None
        name, n = f'.bad-{int(time.time())}', 0
        while any(self._beside(name + suffix).exists() for suffix in ('', '-wal', '-shm')):
            n += 1
            name = f'.bad-{int(time.time())}-{n}'
        for suffix in ('', '-wal', '-shm'):
            aside = self._beside(suffix)
            if aside.exists():
                aside.rename(self._beside(name + suffix))
        self.set_aside_count += 1
        self.set_aside_why = str(why)[:200]

    def settle(self):
        """Between passes, on the projecting thread only: act on what was found beside them. A whole-file check of this
        file that failed, or a start walk that found a set built past the store's newest event, sets the file aside,
        never deleting it, and makes it again from the store's history. Answers True when it did."""
        check, why = self.check, self.foreign
        if why is None and check is not None and not check.applied and check.state == 'failed' \
                and check.inode == self.inode:
            check.applied = True
            why = f'failed its check: {check.error}'
        if why is None:
            return False
        self.set_aside(why)
        self.open()
        return True

    def reopen(self):
        """Read the bookkeeping back from the file (after a failed pass, Audit 2's F4: the in-memory state was ahead of
        a transaction that rolled back), or open the file that replaced this one. Forget requests not yet confirmed are
        kept and retried; a check of this same file goes on."""
        if self.db is not None:
            try:
                self.db.close()
            except sqlite3.Error:
                pass
            self.db = None
        self.stale = False
        self.open()

    def close(self):
        """Before this Projector exits: its whole-file check interrupted and joined, its connection closed."""
        if self.check is not None:
            self.check.end()
        if self.db is not None:
            try:
                self.db.close()
            except sqlite3.Error:
                pass
            self.db = None

    def checking(self):
        return self.check is not None and self.check.state == 'running'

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
        # Every file a Projector makes is WAL; the whole-file check's reader never holds up its writes only in WAL.
        self.journal = str(db.execute('PRAGMA journal_mode=WAL').fetchone()[0]).lower()
        # Stop-gap beside host.sqlite3's cap: once a checkpoint has copied the log back, the first commit of the
        # restarted log truncates the rows WAL file to this size, so a log that grew gives its disk back.
        db.execute(f'PRAGMA journal_size_limit={ROWS_WAL_LIMIT}')
        db.execute('PRAGMA synchronous=NORMAL')  # derived: a tail lost in a power cut is projected again
        db.execute('ATTACH DATABASE ? AS store', (f'file:{quote(str(self.root / "host.sqlite3"))}?mode=ro',))
        return db

    # @beacon[
    #   id=opc@projector._Projector._make,
    #   slice_labels=opc-rows,opc-host-store,
    #   kind=ast,
    #   comment=Make rows.sqlite3 (0600, auto_vacuum=INCREMENTAL, WAL with journal_size_limit 64 MiB, synchronous NORMAL), or a scratch rows_path, built beside it: copies the six row tables and their indexes from host.sqlite3's own sqlite_master, plus rows_meta (schema, store identity and store_epoch, events_through from this start's head, legacy_seen 0, high_water/mark, rebuild cursor, legacy_debt_version, compaction_generation and parts_cursor).,
    # ]
    def _make(self, identity, epoch='0'):
        # Built whole under a temporary name, then renamed into place: a reader sees no file or all of it. A stray
        # -wal or -shm of a removed file is set aside first, never applied to the new one. Every one of these files
        # lives beside the rows file, so a scratch rows_path leaves the store's own folder untouched.
        name, n = f'.bad-{int(time.time())}', 0
        while any(self._beside(name + suffix).exists() for suffix in ('-wal', '-shm')):
            n += 1
            name = f'.bad-{int(time.time())}-{n}'
        for suffix in ('-wal', '-shm'):
            stray = self._beside(suffix)
            if stray.exists():
                stray.rename(self._beside(name + suffix))
        temp = self._beside(f'.new-{os.getpid()}')
        for suffix in ('', '-wal', '-shm', '-journal'):
            Path(f'{temp}{suffix}').unlink(missing_ok=True)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        db = sqlite3.connect(f'file:{quote(str(temp))}', uri=True, timeout=1.0)
        if db.execute('PRAGMA page_count').fetchone()[0] == 0:
            db.execute('PRAGMA auto_vacuum=INCREMENTAL')
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('ATTACH DATABASE ? AS store', (f'file:{quote(str(self.root / "host.sqlite3"))}?mode=ro',))
        cg_row = db.execute("SELECT value FROM store.meta WHERE key='working_store_compaction_generation'").fetchone()
        store_cg = str(cg_row[0]) if cg_row is not None and cg_row[0] is not None else '0'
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
            ('legacy_seen', '0'), ('seeding', '[]'), ('store_epoch', epoch), ('high_water', str(self.events_from)),
            ('mark', ''), ('rebuild', '""'), ('legacy_debt_version', LEGACY_DEBT_VERSION),
            ('compaction_generation', store_cg), ('parts_cursor', '')])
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
    #   slice_labels=opc-rows,opc-host-store,
    #   kind=ast,
    #   comment=One bounded rows-file transaction: forget sets first, consume new event pages, continue queued conversations live first, advance legacy/rebuild walks, and collect obsolete file row_parts using a persisted within-origin cursor. Shared row interpretation isolates per-session failures; watermarks, in-memory consequences and forget confirmations become authoritative only after commit.,
    # ]
    def run_pass(self, now=time.monotonic):
        from .host import Host
        started = now()
        deadline = started + PASS_SECONDS - COMMIT_HEADROOM
        stop = lambda event: now() >= deadline  # noqa: E731 - every projection in the pass shares its budget
        self.passes += 1
        done_forgets, deleted, touched, handled = [], [], {}, set()
        with self.store.batch():
            self.db.execute('BEGIN IMMEDIATE')
            newest = _store_sequence(self.db)  # the pass's store snapshot starts here
            for sid in list(self.deleting):
                if now() >= deadline:
                    break
                if self.delete_set(sid, deadline):
                    deleted.append(sid)  # confirmed only after the commit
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
                taken = self._isolated(sid, lambda: self._take(Host, sid, deadline, stop))
                if taken == 'cut':
                    # Cut by the budget: the set stays complete a few events behind, and this conversation and the
                    # ones after it are read again next pass, each projected from its own built_through.
                    if seq is not None:
                        through = seq - 1
                    else:
                        self.only_pending.insert(0, sid)
                    break
                if taken == 'done':
                    handled.add(sid)
            for sid in list(self.seeding):
                if now() >= deadline:
                    break
                self._isolated(sid, lambda: self.seed(sid, deadline) and self.append(Host, sid, stop))
            order = sorted(self.queued, key=lambda sid: -self.recent.get(sid, 0))
            for sid in order:
                if now() >= deadline:
                    break
                if self.tombstone(sid):
                    self.queued.pop(sid, None)
                    continue
                backend = self._isolated(sid, lambda: backfill_rows_page(
                    self.store, sid, self.queued[sid] or self.backend(sid), stop=stop))
                if backend is not None and backend.data['status'] in ('queued', 'running') \
                        and backend.cache_tag is not None:
                    self.queued[sid] = backend
                else:
                    self.queued.pop(sid, None)
            if self.only is None:
                self.walk_sets(deadline, now, newest)
                self.legacy_debt(deadline, now, stop)
                self.rebuild_sets(deadline, now, stop)
                if self.store.rows_changed:
                    self.parts_dirty = True
                self._collect_file_parts(deadline, now)
            self.events_through = max(self.events_through, through)
            # The sets this pass changed, read in its own transaction: their status for after the commit, and the
            # newest event any of them now holds rows of, for the file's high-water mark (W2 c).
            post = {sid: self.db.execute("SELECT json_extract(body,'$.status'), json_extract(body,'$.built_through') "
                                         'FROM main.row_sets WHERE sid=?', (sid,)).fetchone()
                    for sid in self.store.rows_changed}
            built = max([self.events_through] + [row[1] or 0 for row in post.values() if row is not None])
            if built > self.high or not self.mark:
                self.high = max(self.high, built)
                found = self.db.execute('SELECT seq, sid, generation, time, kind FROM store.events WHERE seq<=? '
                                        'ORDER BY seq DESC LIMIT 1', (self.high,)).fetchone()
                self.mark = json.dumps(list(found)) if found is not None else ''
            parts_meta = (json.dumps(list(self.parts_cursor), separators=(',', ':'))
                          if self.parts_cursor is not None else '')
            self.db.executemany('INSERT OR REPLACE INTO main.rows_meta VALUES (?,?)', [
                ('events_through', str(self.events_through)), ('legacy_seen', str(self.legacy_seen)),
                ('seeding', json.dumps(sorted(self.seeding))), ('high_water', str(self.high)),
                ('mark', self.mark), ('rebuild', json.dumps(self.rebuild)),
                ('legacy_debt_version', self.legacy_debt_version),
                ('compaction_generation', self.compaction_generation),
                ('parts_cursor', parts_meta)])
            worked = now()
        committed, finished = time.time(), now()
        # The pass's own work, and beside it its commit (with any checkpoint the commit runs), as ruling 75 reports a
        # step's sync beside its work: the store snapshot is held for the work, never for the checkpoint.
        self.max_work_ms = max(self.max_work_ms, (worked - started) * 1000)
        self.max_commit_ms = max(self.max_commit_ms, (finished - worked) * 1000)
        # Committed: only now are forgets confirmed and the in-memory account brought up to the file (Audit 2's F4).
        for sid in deleted:
            self.forgotten.add(sid)
            done_forgets.extend((sid, token) for token in self.deleting.pop(sid, ()))
        for sid, row in post.items():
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
            or self.walk is not None or self.rebuild is not None or self.legacy_pending \
            or self.parts_cursor is not None or self.parts_dirty or bool(first)

    def _take(self, Host, sid, deadline, stop):
        """The first-event path for one conversation: seeded when the rows file lacks its set (``seeding`` while the
        copy goes on), then projected from its own built_through (``cut`` when the budget ended the page)."""
        if not self.has_set(sid) and not self.seed(sid, deadline):
            return 'seeding'
        return 'done' if self.append(Host, sid, stop, queue_cut=False) else 'cut'

    def _isolated(self, sid, work):
        """One conversation's work in the pass, under its own savepoint (Audit 2's F3; R1.4): a failure of its own (set
        metadata that will not decode, say) rolls back just its work and saves its set unreadable in the rows file with
        its reason, as a failed projection is, and no other set is affected. A storage failure (any SQLite error) still
        fails the whole pass. Answers what ``work`` answered, None after a failure."""
        self.db.execute('SAVEPOINT rows_conversation')
        try:
            value = work()
        except sqlite3.Error:
            raise
        except Exception as error:  # noqa: BLE001 - that conversation's own failure, never storage
            self.db.execute('ROLLBACK TO rows_conversation')
            self.db.execute('RELEASE rows_conversation')
            self._unreadable(sid, error)
            return None
        self.db.execute('RELEASE rows_conversation')
        return value

    def _unreadable(self, sid, error):
        """Save one conversation's set unreadable after its work was rolled back: ``SqliteRows.mark_unreadable`` on its
        set as it now stands (none: the empty set), so no row of it lies past its as_of. A set whose own metadata will not
        decode either (damage from outside) keeps none of its rows."""
        self.seeding.pop(sid, None)
        self.queued.pop(sid, None)
        self.shim.sessions.pop(sid, None)
        try:
            backend = SqliteRows(self.store, sid)
        except Exception:  # noqa: BLE001
            for table in ROW_TABLES:
                self.db.execute(f'DELETE FROM main.{table} WHERE sid=?', (sid,))
            backend = SqliteRows(self.store, sid)
        backend.mark_unreadable(error)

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
    #   slice_labels=opc-rows,opc-host-store,
    #   kind=ast,
    #   comment=Seed one conversation that has no set in the rows file: copy its readable non-deleting legacy set from host.sqlite3 (all six tables, same epoch and built_through) in primary-key order within the pass budget, committing row_sets last; lazily preserves source_complete and skips half-deleted legacy sets so core can collect obsolete copies once replacement commits.,
    # ]
    def seed(self, sid, deadline, now=time.monotonic):
        if self.only is not None:
            return True  # the read-only proof starts every set empty: legacy is what it is compared against
        progress = self.seeding.get(sid)
        if progress is None:
            legacy_row = self.db.execute('SELECT body FROM store.row_sets WHERE sid=?', (sid,)).fetchone()
            if legacy_row is None:
                # Nothing to copy: Host.append_rows starts an empty set. A copy a stopped Projector left half done
                # whose legacy set has since gone is no longer one in progress (Audit 2's F6).
                self.seeding.pop(sid, None)
                return True
            try:
                legacy_parsed = json.loads(legacy_row[0])
                if isinstance(legacy_parsed, dict) and legacy_parsed.get('legacy_deleting'):
                    # Half-deleted legacy set is never copied; rebuild from retained skeleton + raw instead.
                    self.seeding.pop(sid, None)
                    return True
            except ValueError:
                pass  # damaged legacy body still seeds so _isolated marks the file set unreadable as before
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
        # Re-verify legacy wasn't marked legacy_deleting while copying before committing row_sets last.
        final_legacy = self.db.execute('SELECT body FROM store.row_sets WHERE sid=?', (sid,)).fetchone()
        if final_legacy is None:
            for table in ROW_TABLES:
                self.db.execute(f'DELETE FROM main.{table} WHERE sid=?', (sid,))
            self.seeding.pop(sid, None)
            return True
        body_text = final_legacy[0]
        try:
            parsed = json.loads(body_text)
            if isinstance(parsed, dict) and parsed.get('legacy_deleting'):
                for table in ROW_TABLES:
                    self.db.execute(f'DELETE FROM main.{table} WHERE sid=?', (sid,))
                self.seeding.pop(sid, None)
                return True
            if isinstance(parsed, dict) and 'source_complete' not in parsed:
                parsed['source_complete'] = SqliteRows.source_complete_for(self.db, sid, parsed)
                body_text = json.dumps(parsed, ensure_ascii=False, separators=(',', ':'))
        except ValueError:
            pass
        self.db.execute('INSERT INTO main.row_sets VALUES (?,?)', (sid, body_text))
        self.seeding.pop(sid, None)
        self.shim.sessions.pop(sid, None)
        self.store.rows_changed.add(sid)
        return True

    def delete_set(self, sid, deadline, now=time.monotonic):
        """Delete one conversation's set, row_sets first so a half-deleted set is never answered; True when gone. The
        conversation counts as forgotten (never projected again this life) only once the pass has committed."""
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

    def catching_up(self):
        """Sets being caught up or copied now: a rebuild or legacy debt starts no more past CATCHING_UP, so a pass's own
        bookkeeping stays bounded however much debt a new rows file has (Audit 2's F2 and F11)."""
        return len(self.queued) + sum(sid not in self.queued for sid in self.seeding)

    def legacy_debt(self, deadline, now, stop=None):
        """Seed every readable non-tombstoned legacy set absent from rows.sqlite3 (including complete idle sets),
        walked by row_sets rowid above legacy_seen; persists legacy_seen only as rows are examined."""
        from .host import Host
        self.legacy_pending, first = True, True
        while (first or now() < deadline) and self.catching_up() < CATCHING_UP:
            found = self.db.execute('SELECT rowid, sid, body FROM store.row_sets WHERE rowid>? ORDER BY rowid LIMIT ?',
                                    (self.legacy_seen, DEBT_ROWS)).fetchall()
            if not found:
                self.legacy_pending = False
                return
            for rowid, sid, body in found:
                if not first and (now() >= deadline or self.catching_up() >= CATCHING_UP):
                    return  # this row is examined next pass
                first = False  # every pass examines at least one row: it always progresses
                self.legacy_seen = rowid
                if (not sid or sid in self.seeding or sid in self.deleting or self.has_set(sid)
                        or self.tombstone(sid)):
                    continue
                try:
                    data = json.loads(body)
                    status, built = data['status'], data['built_through']
                except (ValueError, TypeError, KeyError):
                    continue
                if data.get('legacy_deleting') or status not in ('queued', 'running', 'complete'):
                    continue
                if type(built) is not int or built < 0:
                    continue
                self._isolated(sid, lambda: self.seed(sid, deadline, now) and self.append(Host, sid, stop))

    def _collect_file_parts(self, deadline, now):
        """Bounded file-mode row_parts collection inside the existing pass budget, persisting within-origin cursors.
        Like the rest of a pass it always progresses: whatever budget is left, it takes at least one step that moves
        the cursor strictly forward (one origin slice, or the next origin found) or ends the walk. ``run_pass`` reports
        work while the cursor is set, so a walk that waited for budget could keep a pass with none left (a slow pass,
        or the zero-budget identity test) passing and committing without end."""
        if not self.parts_dirty and self.parts_cursor is None:
            return
        if self.parts_cursor is None:
            self.parts_cursor = ('', '', None)
            self.parts_dirty = False
        stepped = False
        while self.parts_cursor is not None and (not stepped or now() < deadline):
            sid_c, orig_c, part_after = self.parts_cursor
            if part_after is not None:
                stepped = True
                if sid_c in self.seeding or sid_c in self.deleting or self.tombstone(sid_c):
                    self.parts_cursor = (sid_c, orig_c, None)
                    continue
                res = SqliteRows(self.store, sid_c).collect_parts(orig_c, after=part_after, limit=250)
                self.parts_deleted += res['deleted']
                self.parts_rewritten += res['rewritten']
                if res['done']:
                    self.parts_cursor = (sid_c, orig_c, None)
                else:
                    self.parts_cursor = (sid_c, orig_c, int(res['next']))
                continue
            found = self.db.execute(
                "SELECT DISTINCT sid, origin FROM main.row_parts "
                "WHERE sid!='' AND (sid, origin) > (?, ?) ORDER BY sid, origin LIMIT 16",
                (sid_c, orig_c)).fetchall()
            if not found:
                self.parts_cursor = None
                return
            for p_sid, p_origin in found:
                if stepped and now() >= deadline:
                    return
                stepped = True
                if p_sid in self.seeding or p_sid in self.deleting or self.tombstone(p_sid):
                    self.parts_cursor = (p_sid, p_origin, None)
                    continue
                res = SqliteRows(self.store, p_sid).collect_parts(p_origin, after=-1, limit=250)
                self.parts_deleted += res['deleted']
                self.parts_rewritten += res['rewritten']
                if res['done']:
                    self.parts_cursor = (p_sid, p_origin, None)
                else:
                    self.parts_cursor = (p_sid, p_origin, int(res['next']))
                    break

    def reclaim_pages(self, pages=64):
        """Bounded PRAGMA incremental_vacuum(pages) on rows.sqlite3 outside a pass transaction."""
        if self.db is None or self.db.in_transaction:
            return {'reclaimed_pages': 0, 'skipped': 'unavailable_or_in_transaction'}
        pages = max(1, int(pages))
        auto_vacuum = self.db.execute('PRAGMA main.auto_vacuum').fetchone()[0]
        page_size = self.db.execute('PRAGMA main.page_size').fetchone()[0]
        page_count_before = self.db.execute('PRAGMA main.page_count').fetchone()[0]
        freelist_before = self.db.execute('PRAGMA main.freelist_count').fetchone()[0]
        if auto_vacuum == 2 and freelist_before > 0:
            self.db.execute(f'PRAGMA main.incremental_vacuum({pages})').fetchall()
        page_count_after = self.db.execute('PRAGMA main.page_count').fetchone()[0]
        freelist_after = self.db.execute('PRAGMA main.freelist_count').fetchone()[0]
        try:
            main_bytes = self.path.stat().st_size
        except OSError:
            main_bytes = None
        wal_path = self._beside('-wal')
        try:
            wal_bytes = wal_path.stat().st_size
        except FileNotFoundError:
            wal_bytes = 0
        except OSError:
            wal_bytes = None
        return {
            'auto_vacuum': auto_vacuum,
            'initial_compaction_pending': auto_vacuum != 2,
            'requested_pages': pages,
            'reclaimed_pages': max(0, page_count_before - page_count_after),
            'freelist_before': freelist_before,
            'freelist_after': freelist_after,
            'page_count_before': page_count_before,
            'page_count_after': page_count_after,
            'page_size': page_size,
            'main_bytes': main_bytes,
            'wal_bytes': wal_bytes,
            'checkpoint_pending': bool((wal_bytes is not None and wal_bytes > 0)
                                       or (main_bytes is not None and main_bytes > page_count_after * page_size)),
        }

    # @beacon[
    #   id=opc@projector._Projector.working_store_candidates,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=Build one 61,440-byte-bounded compact ASCII JSON page of unretired closed-stream retirement candidates (with parallel selection keys) and legacy_ready replacement proofs in deterministic (sid, changed, ordinal, origin) order over rows.sqlite3: bounds both inspected row_sets/rows and cooperative slice time (<=250 entries / 20 ms default), advances a resumable last-examined key through skipped/retired/ineligible rows so empty pages progress safely, tracks multi-page retirement floor safety without skipping unfinished or later-finalized origins, skips single oversize items with candidate_oversize and refuses unbounded keys with candidate_key_unavailable without advancing next.,
    # ]
    def working_store_candidates(self, after=None, limit=CANDIDATE_MAX_ITEMS, *,
                                 token=None, deadline=None, now=time.monotonic):
        """Return one bounded page of committed retirement plans and legacy_ready proofs from rows.sqlite3."""
        limit = min(max(int(limit), 1), CANDIDATE_MAX_ITEMS)
        inspect_budget = limit
        after_key = _parse_candidate_after(after)
        if deadline is None:
            deadline = now() + CANDIDATE_SLICE_SECONDS
        prev_floor_scan = self.floor_scan
        self.floor_scan = None
        identity = self.store.identity
        store_epoch = _store_epoch(self.db, 'store')
        envelope = {
            'op': 'working_store_candidates',
            'token': token,
            'store': identity,
            'store_epoch': store_epoch,
            'candidates': [],
            'candidate_keys': [],
            'legacy_ready': [],
            'errors': [],
            'next': list(after_key) if after_key is not None else None,
            'has_more': False,
        }
        # Reserve a small token margin when token is None so callers attaching a short string token stay <= budget.
        budget = LINK_PACKET_BUDGET - (32 if token is None else 0)

        def json_bytes(obj):
            return len(json.dumps(obj, separators=(',', ':'), ensure_ascii=True).encode('ascii'))

        cur_bytes = json_bytes(envelope)
        cur_next_bytes = json_bytes(envelope['next'])
        total_items = 0
        inspected = 0
        has_more = False
        stopped = False
        advanced = False
        key_unavailable = False

        def record_key_unavailable(item_list):
            nonlocal cur_bytes, has_more, stopped, key_unavailable
            key_hash = hashlib.sha256(
                json.dumps(item_list, separators=(',', ':'), ensure_ascii=True).encode('ascii')).hexdigest()
            envelope['errors'].append({'code': 'candidate_key_unavailable', 'key_sha256': key_hash})
            cur_bytes = json_bytes(envelope)
            has_more = False
            key_unavailable = True
            stopped = True

        def advance_examined(item_key):
            nonlocal cur_bytes, cur_next_bytes, has_more, stopped, advanced
            item_list = list(item_key)
            new_next_bytes = json_bytes(item_list)
            delta = new_next_bytes - cur_next_bytes
            if cur_bytes + delta <= budget:
                envelope['next'] = item_list
                cur_bytes += delta
                cur_next_bytes = new_next_bytes
                advanced = True
                return True
            if total_items > 0 or advanced:
                has_more = True
                stopped = True
                return False
            record_key_unavailable(item_list)
            return False

        def try_add(bucket, item, item_key, cand_key=None):
            nonlocal cur_bytes, cur_next_bytes, total_items, has_more, stopped, advanced
            if total_items >= limit:
                has_more = True
                stopped = True
                return False
            item_list = list(item_key)
            new_next_bytes = json_bytes(item_list)
            item_bytes = json_bytes(item)
            delta = item_bytes + (1 if envelope[bucket] else 0) + (new_next_bytes - cur_next_bytes)
            if cand_key is not None:
                delta += json_bytes(cand_key) + (1 if envelope['candidate_keys'] else 0)
            if cur_bytes + delta <= budget:
                envelope[bucket].append(item)
                if cand_key is not None:
                    envelope['candidate_keys'].append(cand_key)
                envelope['next'] = item_list
                cur_bytes += delta
                cur_next_bytes = new_next_bytes
                total_items += 1
                advanced = True
                return True
            if total_items > 0 or advanced:
                has_more = True
                stopped = True
                return False
            # Single item exceeds packet budget on an empty page.
            oversize = {'code': 'candidate_oversize', 'sid': item_key[0][:128],
                        'origin': item_key[3][:256], 'bytes': item_bytes}
            err_delta = (json_bytes(oversize) + (1 if envelope['errors'] else 0)
                         + (new_next_bytes - cur_next_bytes))
            if cur_bytes + err_delta <= budget:
                envelope['errors'].append(oversize)
                envelope['next'] = item_list
                cur_bytes += err_delta
                cur_next_bytes = new_next_bytes
                total_items += 1
                advanced = True
                return True
            # Even the key itself cannot fit safely: fixed-size hash error, do NOT advance next.
            record_key_unavailable(item_list)
            return False

        diag_cache = {}

        def has_scope_diagnostic(sid, scope, lo_seq, hi_seq):
            dkey = (sid, scope)
            seqs = diag_cache.get(dkey)
            if seqs is None:
                parsed = []
                unparseable = False
                for (dbody,) in self.db.execute(
                        'SELECT body FROM main.row_diagnostics WHERE sid=? AND scope=?', (sid, scope)):
                    try:
                        cur = json.loads(dbody).get('cursor')
                        if isinstance(cur, str) and ':' in cur:
                            parsed.append(int(cur.rsplit(':', 1)[1]))
                    except (ValueError, TypeError):
                        unparseable = True
                        break
                seqs = True if unparseable else tuple(sorted(parsed))
                diag_cache[dkey] = seqs
            if seqs is True:
                return True
            if not seqs:
                return False
            pos = bisect_left(seqs, lo_seq)
            return pos < len(seqs) and seqs[pos] <= hi_seq

        def load_ws(sid):
            try:
                wrow = self.db.execute('SELECT body FROM store.working_store WHERE sid=?', (sid,)).fetchone()
            except sqlite3.OperationalError:
                return None
            if wrow is None:
                return None
            try:
                parsed = json.loads(wrow[0])
                return parsed if isinstance(parsed, dict) else None
            except ValueError:
                return None

        def maybe_add_floor(sid, ws, min_pending):
            nonlocal cur_bytes
            floor = _floor_compactable(ws, min_pending)
            if floor is None:
                return
            floors = dict(envelope.get('stream_floors') or {})
            floors[sid] = floor
            prospective_bytes = json_bytes({**envelope, 'stream_floors': floors, 'has_more': False})
            if prospective_bytes <= budget:
                envelope['stream_floors'] = floors
                cur_bytes = prospective_bytes

        def fetch_sets(cursor, inclusive, count):
            op_sql = '>=' if inclusive else '>'
            fetched = self.db.execute(
                f"SELECT sid, body FROM main.row_sets WHERE sid!='' AND sid{op_sql}? ORDER BY sid LIMIT ?",
                (cursor, count + 1)).fetchall()
            return fetched[:count], len(fetched) > count

        if after_key is None:
            set_cursor, set_inclusive = '', True
        elif _is_end_of_sid_key(after_key):
            set_cursor, set_inclusive = after_key[0], False
        else:
            set_cursor, set_inclusive = after_key[0], True

        while not stopped:
            remaining = inspect_budget - inspected
            if remaining <= 0 or total_items >= limit:
                has_more = True
                stopped = True
                break
            batch_want = min(remaining, _CANDIDATE_SET_BATCH)
            set_rows, more_sets_after_batch = fetch_sets(set_cursor, set_inclusive, batch_want)
            if not set_rows:
                break
            for idx_set, (sid, sbody) in enumerate(set_rows):
                more_sets_after_this = (idx_set + 1 < len(set_rows)) or more_sets_after_batch
                if total_items >= limit or inspected >= inspect_budget:
                    has_more = True
                    stopped = True
                    break
                if inspected > 0 and now() >= deadline:
                    has_more = True
                    stopped = True
                    break
                if sid in self.seeding or sid in self.deleting or self.tombstone(sid):
                    inspected += 1
                    if more_sets_after_this and not advance_examined((sid, _CANDIDATE_END_OF_SID, _CANDIDATE_END_OF_SID, '')):
                        break
                    continue
                try:
                    file_state = json.loads(sbody)
                except ValueError:
                    inspected += 1
                    if more_sets_after_this and not advance_examined((sid, _CANDIDATE_END_OF_SID, _CANDIDATE_END_OF_SID, '')):
                        break
                    continue
                if not isinstance(file_state, dict):
                    inspected += 1
                    if more_sets_after_this and not advance_examined((sid, _CANDIDATE_END_OF_SID, _CANDIDATE_END_OF_SID, '')):
                        break
                    continue
                file_state = dict(file_state)
                file_state.setdefault('source_complete', SqliteRows.source_complete_for(self.db, sid, file_state))
                legacy_key = (sid, -1, -1, '')
                legacy_emitted = False
                if after_key is None or legacy_key > after_key:
                    proof = legacy_collectible(self.db, sid)
                    if proof is not None:
                        if not try_add('legacy_ready', proof, legacy_key):
                            break
                        inspected += 1
                        legacy_emitted = True
                        if total_items >= limit or inspected >= inspect_budget or now() >= deadline:
                            has_more = True
                            stopped = True
                            break
                if file_state.get('status') == 'unreadable' or file_state.get('source_complete') is not True:
                    if not legacy_emitted:
                        inspected += 1
                    if more_sets_after_this and not advance_examined((sid, _CANDIDATE_END_OF_SID, _CANDIDATE_END_OF_SID, '')):
                        break
                    continue
                ws = load_ws(sid)
                retired_through, retired_origins = _retired_lookup(ws)
                open_origins, min_pending = _seed_min_pending(file_state, ws)
                row_epoch = str(file_state.get('epoch') or '')
                if after_key is None or sid > after_key[0] or (sid == after_key[0] and after_key[1] < 0):
                    tracking_floor = True
                elif (prev_floor_scan is not None
                      and prev_floor_scan[0] == sid
                      and prev_floor_scan[1] == row_epoch
                      and prev_floor_scan[2] == after_key):
                    tracking_floor = True
                    if prev_floor_scan[3] is not None:
                        min_pending = prev_floor_scan[3] if min_pending is None else min(min_pending, prev_floor_scan[3])
                else:
                    tracking_floor = False
                row_budget = inspect_budget - inspected
                if row_budget <= 0:
                    has_more = True
                    stopped = True
                    break
                if after_key is not None and sid == after_key[0]:
                    rows_raw = self.db.execute(
                        "SELECT changed, ordinal, origin, body FROM main.rows "
                        "WHERE sid=? AND kind='assistant' AND (changed, ordinal, origin) > (?, ?, ?) "
                        'ORDER BY changed, ordinal, origin LIMIT ?',
                        (sid, after_key[1], after_key[2], after_key[3], row_budget + 1)).fetchall()
                else:
                    rows_raw = self.db.execute(
                        "SELECT changed, ordinal, origin, body FROM main.rows "
                        "WHERE sid=? AND kind='assistant' ORDER BY changed, ordinal, origin LIMIT ?",
                        (sid, row_budget + 1)).fetchall()
                more_rows_in_sid = len(rows_raw) > row_budget
                rows_slice = rows_raw[:row_budget]
                if not rows_slice:
                    if not legacy_emitted:
                        inspected += 1
                    if tracking_floor and file_state.get('status') == 'complete':
                        maybe_add_floor(sid, ws, min_pending)
                    if more_sets_after_this and not advance_examined((sid, _CANDIDATE_END_OF_SID, _CANDIDATE_END_OF_SID, '')):
                        break
                    continue
                for changed, ordinal, origin, rbody in rows_slice:
                    if total_items >= limit or inspected >= inspect_budget:
                        has_more = True
                        stopped = True
                        break
                    if inspected > 0 and now() >= deadline:
                        has_more = True
                        stopped = True
                        break
                    item_key = (sid, int(changed), int(ordinal), str(origin))
                    inspected += 1
                    origin_seq = _origin_seq(str(origin))
                    if (origin_seq is not None and origin_seq > 0
                            and (origin_seq <= retired_through or origin_seq in retired_origins)):
                        if not advance_examined(item_key):
                            break
                        continue
                    try:
                        raw_row = json.loads(rbody)
                    except ValueError:
                        if tracking_floor:
                            pin = origin_seq if origin_seq is not None else 0
                            min_pending = pin if min_pending is None else min(min_pending, pin)
                        if not advance_examined(item_key):
                            break
                        continue
                    if tracking_floor and _row_pins_floor(raw_row, origin, open_origins):
                        pin = origin_seq if origin_seq is not None else 0
                        min_pending = pin if min_pending is None else min(min_pending, pin)
                    plan = retirement_plan(raw_row, file_state,
                                           {'store': identity, 'store_epoch': store_epoch, 'sid': sid})
                    if plan is None:
                        if not advance_examined(item_key):
                            break
                        continue
                    if origin_seq is None:
                        origin_seq = _origin_seq(str(origin))
                    if _stream_limited(ws, str(origin), plan['row_epoch'], plan['scan_bound']):
                        if not advance_examined(item_key):
                            break
                        continue
                    if has_scope_diagnostic(sid, plan['scope'], origin_seq, plan['scan_bound']):
                        if not advance_examined(item_key):
                            break
                        continue
                    if not try_add('candidates', plan, item_key, [int(changed), int(ordinal)]):
                        break
                if stopped:
                    if (tracking_floor and not key_unavailable
                            and envelope['next'] is not None
                            and envelope['next'][0] == sid
                            and envelope['next'][1] < _CANDIDATE_END_OF_SID):
                        self.floor_scan = (sid, row_epoch, tuple(envelope['next']), min_pending)
                    break
                if more_rows_in_sid:
                    has_more = True
                    stopped = True
                    if (tracking_floor and envelope['next'] is not None
                            and envelope['next'][0] == sid
                            and envelope['next'][1] < _CANDIDATE_END_OF_SID):
                        self.floor_scan = (sid, row_epoch, tuple(envelope['next']), min_pending)
                    break
                if tracking_floor and file_state.get('status') == 'complete':
                    maybe_add_floor(sid, ws, min_pending)
                if more_sets_after_this and not advance_examined((sid, _CANDIDATE_END_OF_SID, _CANDIDATE_END_OF_SID, '')):
                    break
            if not stopped:
                if not more_sets_after_batch:
                    break
                set_cursor = set_rows[-1][0]
                set_inclusive = False

        envelope['has_more'] = has_more
        if not has_more and not envelope['errors']:
            envelope['next'] = None
        return envelope

    # @beacon[
    #   id=opc@projector._Projector.walk_sets,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=The start walk, in bounded slices beside the passes instead of a read of every set at open (Audit 2's F1): each set's status (health's counts), queued or running sets continued, and sets deleted whose session record is a tombstone or absent with no event left; a set built past the store's newest event makes the file foreign (W2 c), set aside between passes.,
    # ]
    def walk_sets(self, deadline, now, newest):
        """The start walk over the sets the rows file holds, in sid order and bounded slices, beside the passes and never
        before them (Audit 2's F1). Each set's status (health's counts: unreadable and remaining sets); a queued or
        running set is continued; a set is deleted whose session record is a tombstone (a forget made while inline), or
        is absent with no event of that conversation left (one that still has events is projected as inline projects
        it, record or not). A set built past the store's newest event means the file is ahead of its store (W2 c): the
        walk stops, and the file is set aside between passes."""
        first = True  # every pass reads at least one slice: it always progresses
        while self.walk is not None and (first or now() < deadline):
            first = False
            found = self.db.execute('SELECT sid, body FROM main.row_sets WHERE sid>? ORDER BY sid LIMIT ?',
                                    (self.walk, WALK_ROWS)).fetchall()
            if not found:
                self.walk = None
                return
            for sid, body in found:
                self.walk = sid
                try:
                    data = json.loads(body)
                    status, built = data['status'], int(data['built_through'])
                except (ValueError, TypeError, KeyError):
                    status, built = 'unreadable', 0  # a pass that touches it saves it unreadable (_isolated)
                if built > newest:
                    self.foreign = f'a set built past the store (conversation {sid} at {built} > {newest})'
                    self.walk = None
                    return
                self.states.setdefault(sid, status)
                if status in ('queued', 'running'):
                    self.queued.setdefault(sid, None)
                if self.tombstone(sid):
                    self.deleting.setdefault(sid, [])
                elif (self.db.execute('SELECT 1 FROM store.sessions WHERE sid=?', (sid,)).fetchone() is None and
                      self.db.execute('SELECT 1 FROM store.events WHERE sid=? LIMIT 1', (sid,)).fetchone() is None):
                    self.deleting.setdefault(sid, [])

    # @beacon[
    #   id=opc@projector._Projector.rebuild_sets,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=Rebuild a new rows file in the background: walks conversations with events in sid order (one index seek each) and queues every one lacking a file set and lacking a usable non-deleting legacy set (half-deleted legacy_deleting sets rebuild from retained events and raw), live conversations first, capped at 64 sets catching up; tombstones are never projected and the cursor persists in rows_meta.,
    # ]
    def rebuild_sets(self, deadline, now, stop):
        """A new rows file is made whole again in the background (Audit 2's F2 a, WorkOrder [ap:P6XFH2] W2): the
        store's conversations are walked in sid order (one index seek each, ``events_by_session``), and every one with
        events and a set in neither file (a conversation born in file mode) starts from an empty set and is caught up as
        any queued set, live conversations first: their events reach the first-event path ahead of this, and queued sets
        go on in recency order. One whose legacy set exists is legacy debt's (seeded if it is behind, else answered from
        legacy, as before the file was lost); a tombstone is never projected. No more is started while CATCHING_UP sets
        are in flight, so new events' projection keeps R1.4's bounds; the cursor persists in ``rows_meta`` (``rebuild``),
        so a later start goes on where this one stopped."""
        from .host import Host
        first = True  # every pass takes at least one step: it always progresses
        while self.rebuild is not None and (first or now() < deadline) and self.catching_up() < CATCHING_UP:
            first = False
            row = self.db.execute('SELECT sid FROM store.events WHERE sid>? ORDER BY sid LIMIT 1',
                                  (self.rebuild,)).fetchone()
            if row is None:
                self.rebuild = None
                return
            sid = self.rebuild = row[0]
            self.rebuild_walked += 1
            legacy_row = self.db.execute('SELECT body FROM store.row_sets WHERE sid=?', (sid,)).fetchone()
            has_usable_legacy = False
            if legacy_row is not None:
                try:
                    has_usable_legacy = not bool((json.loads(legacy_row[0]) or {}).get('legacy_deleting'))
                except ValueError:
                    has_usable_legacy = True
            if (sid in self.seeding or sid in self.queued or sid in self.deleting or self.has_set(sid)
                    or has_usable_legacy
                    # An event past events_through: the first-event path reaches this conversation, live first.
                    or self.db.execute('SELECT 1 FROM store.events WHERE sid=? AND seq>? LIMIT 1',
                                       (sid, self.events_through)).fetchone() is not None
                    or self.tombstone(sid)):
                continue
            self.rebuild_found += 1
            self._isolated(sid, lambda: self.append(Host, sid, stop))

    # numbers ------------------------------------------------------------------------------------------------------
    def numbers(self):
        """The status message, and what ``health.rows_projection`` and line E's rows facts read. ``backfill`` is
        ``running`` while any set is behind, being copied, or not yet found by the walks of a new rows file (Audit 2's
        F2 b: never ``complete`` while that debt remains); ``rebuild`` and ``check`` say how far the rebuild walk and the
        whole-file check are. ``behind_events`` counts at most BEHIND_PROBE events for each of at most 64 sets behind,
        so a status message never costs a history walk however long the conversations being rebuilt (F11)."""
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
                                             f'LIMIT {BEHIND_PROBE})',
                                             (sid, (built[0] if built else 0) or 0)).fetchone()[0]
        walking = self.walk is not None or self.rebuild is not None or self.legacy_pending
        check = self.check.report() if self.check is not None else {'state': 'none', 'seconds': None, 'error': None}
        return {'op': 'status', 'pid': os.getpid(), 'events_through': self.events_through,
                'lag_ms': round(p99, 3), 'lag_ms_max': round(lags[-1], 3) if lags else 0.0,
                'behind_sets': len(behind), 'behind_events': behind_events, 'unreadable': len(unreadable),
                'unreadable_ids': unreadable,
                'remaining_sessions': sum(status != 'complete' for status in self.states.values()),
                'backfill': 'running' if behind or walking else 'complete', 'error': self.error,
                'rebuild': {'state': 'running' if self.rebuild is not None else 'done',
                            'walked': self.rebuild_walked, 'found': self.rebuild_found},
                'check': check, 'open_ms': self.open_ms, 'set_aside': self.set_aside_count,
                'set_aside_why': self.set_aside_why,
                'passes': self.passes, 'max_pass_ms': round(self.max_pass_ms, 3),
                'max_work_ms': round(self.max_work_ms, 3), 'max_commit_ms': round(self.max_commit_ms, 3),
                'left_complete': self.left_complete}

    def changed(self):
        """Whether the store committed since the last look (one PRAGMA, no transaction held)."""
        version = self.db.execute('PRAGMA store.data_version').fetchone()[0]
        moved, self.data_version = version != self.data_version, version
        return moved


# @beacon[
#   id=opc@legacy_collectible,
#   slice_labels=opc-rows,opc-host-store,
#   kind=ast,
#   comment=Projector-side proof that rows.sqlite3 holds a committed valid replacement for a non-tombstoned legacy set in host.sqlite3, authorizing core deletion of the six obsolete legacy tables.,
# ]
def legacy_collectible(db, sid):
    """Return {sid, row_epoch, built_through, legacy_built_through} when rows.sqlite3 validly supersedes legacy."""
    if not sid:
        return None
    legacy_row = db.execute('SELECT body FROM store.row_sets WHERE sid=?', (sid,)).fetchone()
    if legacy_row is None:
        return None
    file_row = db.execute('SELECT body FROM main.row_sets WHERE sid=?', (sid,)).fetchone()
    if file_row is None:
        return None
    try:
        legacy_state = json.loads(legacy_row[0])
        file_state = json.loads(file_row[0])
    except ValueError:
        return None
    if not isinstance(legacy_state, dict) or not isinstance(file_state, dict):
        return None
    if file_state.get('status') != 'complete' or not file_state.get('epoch'):
        return None
    file_built = file_state.get('built_through')
    legacy_built = legacy_state.get('built_through', 0)
    if type(file_built) is not int or type(legacy_built) is not int or file_built < legacy_built:
        return None
    try:
        arch = db.execute("SELECT json_extract(record,'$.archived') FROM store.sessions WHERE sid=?", (sid,)).fetchone()
        if arch is not None and arch[0] not in (None, 0):
            return None
    except sqlite3.Error:
        pass
    return {
        'sid': sid,
        'row_epoch': str(file_state['epoch']),
        'built_through': file_built,
        'legacy_built_through': legacy_built,
    }


def _send(sock, message):
    try:
        payload = json.dumps(message, separators=(',', ':'), ensure_ascii=True).encode('ascii')
        if message.get('op') == 'working_store_candidates' and len(payload) > LINK_PACKET_BUDGET:
            return False
        sock.send(payload)
        return True
    except (BlockingIOError, InterruptedError):
        return False
    except OSError:
        return False


# @beacon[
#   id=opc@projector.main,
#   slice_labels=opc-rows,opc-claude-restart,
#   kind=ast,
#   comment=The Projector process entry point (claude-projector, forked by the fork parent or launched from disk in scratch hosts): opens or builds rows.sqlite3 in bounded time, sends initial status and ready, runs passes whenever store data_version moves or work remains, answers forget (confirmed after commit) and working_store_candidates link requests, runs bounded idle reclaim_pages(64) when freelist pages exist, acts on quick_check and foreign-file verdicts between passes, reports status every 250 ms, reloads bookkeeping after failed passes, and exits on core EOF after joining its check thread.,
# ]
def main(fd=None, config=None):
    """Run one Projector. ``fd`` is its end of the core's link: the socket line B's fork parent hands its child
    (``reader.child`` calls ``main(sock, config)``), or a descriptor from the disk start; ``None`` with
    ``config['until_idle']``. Config: ``root``, ``events_from``, ``core_pid``; scratch only ``until_idle``,
    ``rows_path`` and ``sessions`` (:class:`_Projector`).

    Its ready follows an open that is bounded whatever the rows file's size (Audit 2's F1), its first status just
    before it, so the core never reads ``serving`` without the Projector's own account: the whole-file check runs
    beside the passes, and its verdict, like a start walk's finding that the file is ahead of its store, is acted on
    only between passes, by this thread. A pass that fails leaves the in-memory bookkeeping ahead of the file, so it
    is read back from the file before the next one (F4); a forget not yet confirmed stays and is retried."""
    if fd is None and config is None:
        fd, config = int(sys.argv[1]), json.loads(sys.argv[2])
    config = config or {}
    projector = _Projector(config['root'], config)
    if config.get('until_idle'):
        try:
            projector.open()
            while True:
                settled = projector.settle()
                _, more = projector.run_pass()
                if more or settled:
                    continue
                if projector.checking():
                    time.sleep(IDLE_SECONDS)  # caught up: only the whole-file check still reads
                    continue
                if projector.settle():
                    continue  # its verdict came after the last pass: made again, so caught up again
                return projector.numbers()
        finally:
            projector.close()
    _set_comm('claude-projector')
    sock = fd if isinstance(fd, socket.socket) else socket.socket(fileno=fd)
    sock.setblocking(False)
    try:
        projector.open()
    except Exception as error:
        _send(sock, {'op': 'failed', 'error': f'{type(error).__name__}: {str(error)[:200]}'})
        projector.close()
        return None
    try:
        _send(sock, projector.numbers())  # its own account first: health never says serving without one
    except Exception:  # noqa: BLE001 - a status that could not be read is sent at the next one
        pass
    _send(sock, {'op': 'ready', 'pid': os.getpid(), 'open_ms': projector.open_ms})
    try:
        _serve(projector, sock)
    finally:
        projector.close()
    return None


def _serve(projector, sock):
    """The Projector's loop on its link, until the core's end-of-file."""
    poller = select.poll()
    poller.register(sock.fileno(), select.POLLIN)
    work, last_status = True, 0.0
    while True:
        timeout = 0 if work else IDLE_SECONDS * 1000
        for _, flags in poller.poll(timeout):
            while True:
                try:
                    data, _anc, rflags, _addr = sock.recvmsg(65536)
                except (BlockingIOError, InterruptedError):
                    break
                except OSError:
                    data, rflags = b'', 0
                if not data:
                    return  # the core is gone, so is its Projector
                if rflags & socket.MSG_TRUNC:
                    continue
                try:
                    message = json.loads(data)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                op = message.get('op')
                if op == 'forget' and isinstance(message.get('sid'), str):
                    projector.deleting.setdefault(message['sid'], []).append(message.get('token'))
                    work = True
                elif op == 'working_store_candidates':
                    try:
                        if projector.stale or projector.db is None or projector.replaced():
                            projector.reopen()
                        reply = projector.working_store_candidates(
                            after=message.get('after'),
                            limit=message.get('limit', CANDIDATE_MAX_ITEMS),
                            token=message.get('token'))
                        _send(sock, reply)
                    except Exception as error:
                        _send(sock, {'op': 'failed', 'token': message.get('token'),
                                     'error': f'{type(error).__name__}: {str(error)[:200]}'})
        try:
            if projector.stale or projector.db is None or projector.replaced():
                projector.reopen()
                work = True
            if projector.settle():
                work = True
            if work or projector.changed():
                confirmed, work = projector.run_pass()
                for sid, token in confirmed:
                    if token is not None:
                        _send(sock, {'op': 'forgot', 'sid': sid, 'token': token})
                if not work and projector.db is not None and not projector.db.in_transaction:
                    try:
                        if projector.db.execute('PRAGMA main.freelist_count').fetchone()[0] > 0:
                            projector.reclaim_pages(64)
                    except sqlite3.Error:
                        pass
                projector.error = None
        except Exception as error:
            projector.error = f'{type(error).__name__}: {str(error)[:200]}'
            projector.stale = True  # read the bookkeeping back from the file before the next pass (F4)
            work = True
            time.sleep(IDLE_SECONDS)
        if time.monotonic() - last_status >= STATUS_SECONDS:
            last_status = time.monotonic()
            try:
                _send(sock, projector.numbers())
            except Exception:  # noqa: BLE001 - a status that could not be read is sent at the next one
                pass


if __name__ == '__main__':
    main()
