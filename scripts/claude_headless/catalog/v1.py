"""v1 ``list``, ``state`` and ``program_activity`` answered from the cards (contract rev 1 [ap:HHYXMF] §8).

Pure functions of one connection (the core's own, or the Reader's read-only one): no awaits, no writes. They keep
today's rows, order, paging, leniency and cursor guarantees exactly: a row is the stored record with its reconnect
policy and supervision attention, or, for a session the core holds live, ``Host.state``'s row, rebuilt from the
card's live fields; ``summary`` drops LIST_SUMMARY_OMITS; pages walk ids ascending inside the first page's upper
fence with its frozen window clock, byte-fit to ``wire.IPC_LIMIT``; cursor tokens have today's form, bound to the
host incarnation (``cursor_scope``, the core's ``Host.list_cursor_scope``, passed in) and the query; the unpaged call
answers the plain array in table order.

Access strategy (§8, [ap:BQKQDF] 107): a single key pages straight off its index (``all`` the primary key, ``role``,
``socket``, one program, ``live`` the kept rows, ``execution_ids`` by primary key). A window builds a walk plan on
its first page: the ids from four probes (``recency`` at or after the cutoff, ``kept``, a tombstone archived inside
the window, and ``recency`` NULL, never taken for old), each reading only its index, then the ids read once in rowid
order, sorted once and cached under the cursor's identity (64 plans, 120 s); each page is a slice, a missing plan is
rebuilt from the cursor alone, and every row is re-checked against its current card, so a record that left the
selection is skipped. A union of two or more keys (several programs, or programs, ``execution_ids`` and ``live``
together) walks a plan the same way, its ids gathered once from the keys' own indexes up to the fence: never one
stream per key reopened on every page, which re-read what remained of every key (W squared). Like a window's, its
plan is fixed at its first page, so a record that joins the selection mid-walk is not returned, while every
continuously present selected record is returned exactly once. A ``role`` or ``socket`` narrowing small enough
(at most 4,096 rows) drives the walk instead, so the Manager App's Manager list costs its Managers.
"""
import base64
import bisect
import collections
import hashlib
import json
import math
import threading
import time
import types
import uuid
from operator import itemgetter

from . import rules, schema
from .. import wire

CARD_COLUMNS = ('sid', 'phase', 'kept', 'role', 'socket', 'program', 'recency', 'archived_at', 'resident',
                'settled_at', 'collecting', 'attention', 'card', 'version', 'record_rowid', 'session_rowid')
# P1 [ap:NQ6Z23] §5.9, R4's session_rowid join: the session record's current rowid, joined by sid inside every query
# that reads cards (one primary-key lookup in the same statement), never a record read per row.
_JOINED = {'session_rowid': '(SELECT rowid FROM sessions WHERE sessions.sid=cards.sid)'}
_SELECT = f"SELECT {', '.join(_JOINED.get(column, column) for column in CARD_COLUMNS)} FROM cards"
CHUNK = 128
ROWID_CHUNK = 500      # rowids per read when a walk plan reads its cards' ids
NARROW = 4096          # a role or socket set at most this large drives a windowed walk
PLAN_LIMIT, PLAN_SECONDS = 64, 120.0
_plans, _plans_lock = collections.OrderedDict(), threading.Lock()


def card_rows(rows):
    return [dict(zip(CARD_COLUMNS, row)) for row in rows]


def card(db, sid):
    row = db.execute(_SELECT + ' WHERE sid=?', (sid,)).fetchone()
    return dict(zip(CARD_COLUMNS, row)) if row is not None else None


def decode_record(raw):
    """One session record from its stored bytes, strictly (``Store.decode_session``); the one decode a row costs."""
    from ..store import Store
    return Store.decode_session(raw)


def stored_record(db, sid, *, strict=True):
    """(rowid, record) of one session, or None. An undecodable record raises, as ``Store.get`` does (``state``);
    with ``strict=False`` it is None, as an inventory omits it (``Store.session_records``), even when its bytes were
    damaged in place after its card was written."""
    row = db.execute('SELECT rowid, CAST(record AS BLOB) FROM sessions WHERE sid=?', (sid,)).fetchone()
    if row is None:
        return None
    try:
        return row[0], decode_record(row[1])
    except (ValueError, TypeError, RecursionError):
        if strict:
            raise
        return None


class Context:
    """What a v1 answer needs beside its connection: the wall clock (window, ``as_of``), the settled-age clock
    (the core's monotonic clock as wall time, anchored once at attach: an age equals ``monotonic() -
    settled_since``), the collection threshold and the cursor scope."""

    def __init__(self, db, now=None, settled_now=None, cursor_scope='list-view', ipc_limit=None, bare=False,
                 **_ignored):
        self.db, self.cursor_scope, self.ipc_limit = db, cursor_scope, ipc_limit
        self.bare = bare  # a test seam, never a wire param: rows are the stored records alone (list_view, no answer)
        self.now = time.time() if now is None else now
        meta = dict(db.execute("SELECT key, value FROM catalog_meta WHERE key IN "
                               "('collection_threshold', 'clock_anchor', 'store')").fetchall())
        self.store = meta.get('store')
        self.threshold = json.loads(meta['collection_threshold']) if meta.get('collection_threshold') else None
        if settled_now is None:
            wall, mono = json.loads(meta['clock_anchor']) if meta.get('clock_anchor') else (self.now, time.monotonic())
            settled_now = wall + (time.monotonic() - mono)
        self.settled_now = settled_now


def render(context, entry, record):
    """One answered row from a card and its record: ``Host.state``'s row for a session the core holds live (its
    settled age, collection fields and reconnect policy), else the stored record with its reconnect policy; both
    with ``supervision_attention``. The one completion step every v1 row and question row passes through."""
    from ..settlement import RECONNECT_POLICY
    if context.bare:
        return record
    attention = json.loads(entry['attention']) if entry['attention'] else None
    if entry['resident']:
        from session_card import GRACE, lifetime_class
        refusal = rules.collection_refusal(record)
        refusal_text = refusal['text'] if isinstance(refusal, dict) else refusal
        settled_at = entry['settled_at']
        if isinstance(context.threshold, dict):
            cls = lifetime_class(record.get('labels'), record.get('role'))
            threshold = context.threshold.get(cls, GRACE['unknown'])
        else:
            threshold = context.threshold
        return {**record, 'settled_age_seconds': (max(0, context.settled_now - settled_at)
                                                  if settled_at is not None else None),
                'collection_threshold_seconds': threshold, 'collection_eligible': refusal is None,
                'collection_refusal': refusal_text, 'collection_check_in_progress': bool(entry['collecting']),
                'reconnect_policy': RECONNECT_POLICY, 'supervision_attention': attention}
    return {**record, 'reconnect_policy': RECONNECT_POLICY, 'supervision_attention': attention}


def native_id(value):
    """``host.native_id``'s identity check (a cc- id or the exact canonical UUID), for readers with no host import."""
    if value.startswith('cc-'):
        value = value[3:]
    canonical = str(uuid.UUID(value))
    if canonical != value:
        raise ValueError('use an exact canonical UUID or cc-UUID')
    return canonical


# ------------------------------------------------------------------------------------------------- the selection

class Selection:
    """``list``'s parameters as ``list_view`` reads them: malformed values take the default, unknown ones are
    ignored. Selectors (``execution_ids``, ``programs``, ``live``) are a union that replaces the window; ``all``
    widens it; ``role`` and ``socket`` narrow."""

    def __init__(self, params, now):
        role = params.get('role')
        self.role = role if isinstance(role, str) and role else None
        wanted = params.get('execution_ids')
        self.wanted = {w for w in wanted if isinstance(w, str)} if isinstance(wanted, list) else None
        programs = params.get('programs')
        self.programs = ({found.group(1) if (found := rules._PROGRAM_HANDLE.fullmatch(p.strip())) else p.strip()
                          for p in programs if isinstance(p, str)} if isinstance(programs, list) else None)
        self.live = params.get('live') is True
        self.selectors = self.wanted is not None or self.programs is not None or self.live
        self.windowed = not self.selectors and params.get('all') is not True
        days = params.get('window_days')
        if not (type(days) in (int, float) and math.isfinite(days) and days > 0):
            days = rules.LIST_WINDOW_DAYS
        self.cutoff = now - days * 86400
        socket = params.get('socket')
        self.socket = rules.socket_core(socket) if isinstance(socket, str) and socket.strip() else None

    def admits(self, entry):
        """The selection's exact rule on one current card (``list_view``'s, clause for clause)."""
        if self.role is not None and entry['role'] != self.role:
            return False
        if self.selectors:
            if not ((self.programs is not None and entry['program'] in self.programs) or (self.live and entry['kept'])
                    or (self.wanted is not None and json.loads(entry['card']).get('id') in self.wanted)):
                return False
        elif self.windowed and not rules.window_admits(entry['kept'], entry['recency'], entry['archived_at'],
                                                       self.cutoff):
            return False
        return self.socket is None or entry['socket'] == self.socket


def _keyset(db, index, where, args, after, upper):
    """Cards in sid order inside (after, upper] off one index (None: the primary key), fetched CHUNK at a time."""
    position = '' if after is None else after
    indexed = f' INDEXED BY {index}' if index else ''
    while True:
        rows = card_rows(db.execute(f'{_SELECT}{indexed} WHERE {where} sid > ? AND sid <= ? '
                                    f'ORDER BY sid LIMIT {CHUNK}', (*args, position, upper)).fetchall())
        yield from rows
        if len(rows) < CHUNK:
            return
        position = rows[-1]['sid']


def _primary(db, after, upper):
    position = '' if after is None else after
    while True:
        rows = card_rows(db.execute(f'{_SELECT} WHERE sid > ? AND sid <= ? ORDER BY sid LIMIT {CHUNK}',
                                    (position, upper)).fetchall())
        yield from rows
        if len(rows) < CHUNK:
            return
        position = rows[-1]['sid']


def _listed(db, sids, after, upper, start=0):
    """Cards of a sorted id list inside (after, upper], from index ``start`` (a page never copies the plan's tail)."""
    for index in range(start, len(sids)):
        sid = sids[index]
        if (after is None or sid > after) and sid <= upper:
            entry = card(db, sid)
            if entry is not None:
                yield entry


def _small(db, index, where, args):
    found = db.execute(f'SELECT count(*) FROM (SELECT 1 FROM cards INDEXED BY {index} WHERE {where} '
                       f'LIMIT {NARROW + 1})', args).fetchone()[0]
    return found <= NARROW


def ids_of(db, rowids, where='', args=()):
    """The sorted sids of the cards with these rowids (and ``where``), read in rowid order ROWID_CHUNK at a time:
    sequential reads of the cards, never one random seek per index entry."""
    ordered, found = sorted(rowids), []
    for start in range(0, len(ordered), ROWID_CHUNK):
        part = ordered[start:start + ROWID_CHUNK]
        found.extend(map(itemgetter(0), db.execute(
            f"SELECT sid FROM cards WHERE rowid IN ({','.join('?' * len(part))}){where}", (*part, *args))))
    found.sort()
    return found


def window_ids(db, cutoff, upper):
    """§8's walk plan: every id a window selects up to the fence, from the four index probes, sorted once. The probes
    read only their indexes (every entry carries its card's rowid), and the union's ids are then read in rowid order:
    a 50,010-row window's plan at 500,000 records takes about 60 ms, against 170 ms when each probe read its ids."""
    if upper is None:
        return []
    if cutoff * 1000 <= 0:  # every record without a tombstone time is inside such a window: walk them all
        return [sid for (sid,) in db.execute('SELECT sid FROM cards WHERE sid <= ? ORDER BY sid', (upper,))]
    rowids = set()
    for sql, args in (('SELECT rowid FROM cards INDEXED BY cards_by_recency WHERE recency >= ?', (cutoff,)),
                      ('SELECT rowid FROM cards INDEXED BY cards_kept WHERE kept=1', ()),
                      ('SELECT rowid FROM cards INDEXED BY cards_by_archived WHERE archived_at >= ?', (cutoff * 1000,)),
                      ('SELECT rowid FROM cards INDEXED BY cards_by_recency WHERE recency IS NULL', ())):
        rowids.update(map(itemgetter(0), db.execute(sql, args)))
    return ids_of(db, rowids, ' AND sid <= ?', (upper,))


def union_ids(db, selection, upper):
    """§8's walk plan for a union of keys ([ap:BQKQDF] 107): every id the union names up to the fence, gathered once
    from the keys' own indexes and sorted once. ``(program, sid)`` and the kept index carry each card's sid, so each
    probe reads only its index; a named id is its card's primary key, kept as named (a page skips one with no card)."""
    if upper is None:
        return []
    sids = {sid for sid in (wanted[3:] for wanted in selection.wanted or () if wanted.startswith('cc-'))
            if sid <= upper}
    for program in selection.programs or ():
        sids.update(map(itemgetter(0), db.execute(
            'SELECT sid FROM cards INDEXED BY cards_by_program WHERE program=? AND sid <= ?', (program, upper))))
    if selection.live:
        sids.update(map(itemgetter(0), db.execute(
            'SELECT sid FROM cards INDEXED BY cards_kept WHERE kept=1 AND sid <= ?', (upper,))))
    return sorted(sids)


def _plan(key, build):
    """A cached walk plan (64 plans, 120 s); a missing one is rebuilt from the cursor alone."""
    now = time.monotonic()
    with _plans_lock:
        found = _plans.get(key)
        if found is not None and now - found[0] <= PLAN_SECONDS:
            _plans.move_to_end(key)
            return found[1]
    plan = build()
    with _plans_lock:
        _plans[key] = (now, plan)
        _plans.move_to_end(key)
        while len(_plans) > PLAN_LIMIT:
            _plans.popitem(last=False)
    return plan


def _sliced(db, key, build, after, upper):
    """A walk plan's cards inside (after, upper]: the plan ``build()`` makes, cached under ``key`` (the cursor's
    identity; None builds it for this one call), each page a slice of it from the cursor on."""
    ids = _plan(key, build) if key is not None else build()
    return _listed(db, ids, after, upper, 0 if after is None else bisect.bisect_right(ids, after))


# @beacon[
#   id=opc@catalog.candidates,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=§8's access strategy for v1 list: one key pages straight off its index (role, socket, one program, live, execution_ids, all); a union of two or more keys and a window each slice one walk plan built on the first page and cached under the cursor's identity (64 plans, 120 s; a missing one rebuilt from the cursor alone); every card re-checked by Selection.admits.,
# ]
def candidates(context, selection, after, upper, plan_key=None):
    """The selection's cards in sid order inside (after, upper], each admitted by its current card. One key pages
    straight off its index. A union of two or more keys (``union_ids``: several programs, or programs, ids and
    ``live`` together) and a window (``window_ids``) each walk a plan built on the first page and cached under
    ``plan_key``, the cursor's identity, so every page is a slice of it and a missing plan is rebuilt from the cursor
    alone; with no ``plan_key`` (the unpaged answer) the plan is built for that one call."""
    db = context.db
    if upper is None:
        return iter(())
    if selection.selectors:
        keys = len(selection.programs or ()) + (selection.wanted is not None) + selection.live
        if keys > 1:
            stream = _sliced(db, None if plan_key is None else ('union',) + plan_key,
                             lambda: union_ids(db, selection, upper), after, upper)
        elif selection.wanted is not None:
            stream = _listed(db, sorted(w[3:] for w in selection.wanted if w.startswith('cc-')), after, upper)
        elif selection.programs:
            stream = _keyset(db, 'cards_by_program', 'program=? AND', tuple(selection.programs), after, upper)
        elif selection.live:
            stream = _keyset(db, 'cards_kept', 'kept=1 AND', (), after, upper)
        else:
            stream = iter(())  # an empty programs list names no card
    elif selection.role is not None and (not selection.windowed or _small(db, 'cards_by_role', 'role=?',
                                                                            (selection.role,))):
        stream = _keyset(db, 'cards_by_role', 'role=? AND', (selection.role,), after, upper)
    elif selection.socket is not None and (not selection.windowed or _small(db, 'cards_by_socket', 'socket=?',
                                                                              (selection.socket,))):
        stream = _keyset(db, 'cards_by_socket', 'socket=? AND', (selection.socket,), after, upper)
    elif not selection.windowed:
        stream = _primary(db, after, upper)
    else:
        stream = _sliced(db, plan_key, lambda: window_ids(db, selection.cutoff, upper), after, upper)
    return (entry for entry in stream if selection.admits(entry))


# ----------------------------------------------------------------------------------------------------- list

def _row(context, params, entry):
    found = stored_record(context.db, entry['sid'], strict=False)
    if found is None:
        return None
    value = render(context, entry, found[1])
    return rules.summary_of(value) if params.get('summary') is True else value


def _encode(cursor):
    return base64.urlsafe_b64encode(json.dumps(cursor, separators=(',', ':')).encode()).decode()


# @beacon[
#   id=opc@catalog.list_v1,
#   slice_labels=opc-basic,opc-claude-restart,opc-host-core,
#   kind=ast,
#   comment=v1 list from the cards: list_view's rows, union selectors, window, role and socket narrowing, unpaged table order, byte-fit pages inside the first page's fence with today's cursor form (bound to the host incarnation passed in context); a window walks a cached plan from four index probes, and a union of two or more keys one from the keys' own indexes (candidates).,
# ]
def list_v1(db, params, **context):
    """v1 ``list`` from the cards: the same answer ``host.list_view`` gives over every record, at indexed cost.
    ``context``: ``now`` (the host's wall clock), ``settled_now``, ``cursor_scope`` (``Host.list_cursor_scope``),
    ``ipc_limit`` (a test seam)."""
    params = params if isinstance(params, dict) else {}
    context = Context(db, **context)
    paged = params.get('paged') is True
    selection_now = context.now
    if not paged:
        selection = Selection(params, selection_now)
        upper = db.execute('SELECT max(sid) FROM cards').fetchone()[0]
        found = []
        for entry in candidates(context, selection, None, upper):
            stored = stored_record(db, entry['sid'], strict=False)
            if stored is not None:
                found.append((stored[0], entry, stored[1]))
        found.sort(key=lambda item: item[0])  # the table's order, as the record cache holds it
        rows = [render(context, entry, record) for _, entry, record in found]
        return [rules.summary_of(row) for row in rows] if params.get('summary') is True else rows
    query = hashlib.sha256(json.dumps({k: v for k, v in params.items() if k not in ('paged', 'cursor', 'limit')},
        sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    cursor = params.get('cursor')
    after, upper = None, db.execute('SELECT max(sid) FROM cards').fetchone()[0]
    if cursor is not None:
        try:
            version, scope, selected, selection_now, after, upper = json.loads(base64.urlsafe_b64decode(cursor.encode()))
            if (version != 2 or scope != context.cursor_scope or selected != query
                    or type(selection_now) not in (int, float) or not math.isfinite(selection_now)
                    or not isinstance(after, str) or not isinstance(upper, str) or after >= upper
                    or card(db, after) is None or card(db, upper) is None):
                raise ValueError
        except (ValueError, TypeError, AttributeError, UnicodeError) as error:
            from ..errors import INVALID_LIST_CURSOR, coded
            raise coded(ValueError('invalid or stale list cursor'), INVALID_LIST_CURSOR) from error
    selection = Selection(params, selection_now)
    limit = params.get('limit', 100)
    if type(limit) is not int or limit < 1:
        limit = 100
    budget = wire.IPC_LIMIT if context.ipc_limit is None else context.ipc_limit
    stream = candidates(context, selection, after, upper,
                        plan_key=(context.store, context.cursor_scope, query, selection_now, upper))
    page, row_bytes = [], 0
    result = {'records': page, 'cursor': None, 'has_more': False}
    current = next(stream, None)
    while current is not None:
        following = next(stream, None)
        more = following is not None
        value = _row(context, params, current)
        if value is None:  # the record vanished between card and row: never answered, as an undecodable one
            current = following
            continue
        size = len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
        token = _encode([2, context.cursor_scope, query, selection_now, current['sid'], upper]) if more else None
        candidate = {'records': [], 'cursor': token, 'has_more': more}
        # This is write_packet's exact JSON spelling, including its success envelope, UTF-8 and commas.
        overhead = len(json.dumps({'ok': True, 'result': candidate}, ensure_ascii=False,
            separators=(',', ':')).encode('utf-8'))
        if overhead + row_bytes + size + len(page) > budget:
            if not page:
                raise ValueError('one list record exceeds the IPC response limit')
            break  # At most one lookahead row is completed but not returned.
        page.append(value)
        row_bytes += size
        result.update(cursor=token, has_more=more)
        if len(page) >= limit:
            break
        current = following
    return result


# @beacon[
#   id=opc@catalog.state_v1,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=v1 state from the card and its record: Host.state's row (live fields from the card for a session the core holds) plus the newest background result; the same refusals, unknown exact execution ID included.,
# ]
def state_v1(db, params, **context):
    """v1 ``state``: one session's row as ``Host.state`` answers it, plus ``last_synthetic_result``."""
    if not isinstance(params, dict) or set(params) != {'execution_id'}:
        raise TypeError('state takes exactly execution_id')
    context = Context(db, **context)
    sid = native_id(params['execution_id'])
    found = stored_record(db, sid)
    if found is None:
        from ..errors import EXECUTION_NOT_FOUND, coded
        raise coded(ValueError('unknown exact execution ID'), EXECUTION_NOT_FOUND)
    entry = card(db, sid) or {'resident': 0, 'attention': None}
    row = render(context, entry, found[1])
    row['last_synthetic_result'] = last_background_result(db, row['native_uuid'])
    return row


def last_background_result(db, sid):
    """``Store.last_background_result`` on this connection (the one query, never a copy of it)."""
    from ..store import Store
    return Store.last_background_result(types.SimpleNamespace(db=db), sid)


# @beacon[
#   id=opc@catalog.program_activity_v1,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=v1 program_activity from the cards: the cards active since since (the recency index) name the programs; each program's newest moment is its newest card's and its count comes off the (program, sid) index; no record is decoded.,
# ]
def program_activity_v1(db, params, **context):
    """v1 ``program_activity``: programs active at or after ``since`` (ms), newest first, each with every member
    counted. Cost: the cards active since ``since`` plus one index count per program answered (``since`` absent or 0
    is every card with a moment)."""
    context = Context(db, **context)
    params = params if isinstance(params, dict) else {}
    since = params.get('since')
    if not (type(since) in (int, float) and math.isfinite(since)):
        since = 0
    newest = {}
    for core, stamp in db.execute('SELECT program, recency FROM cards INDEXED BY cards_by_recency '
                                  'WHERE recency >= ? AND program IS NOT NULL', (since / 1000 - 1.0,)):
        last_at = int(stamp * 1000)
        if last_at > newest.get(core, -math.inf):
            newest[core] = last_at
    kept = [{'core': core, 'last_at': last_at, 'sessions': db.execute(
                'SELECT count(*) FROM cards INDEXED BY cards_by_program WHERE program=?', (core,)).fetchone()[0]}
            for core, last_at in newest.items() if last_at >= since]
    kept.sort(key=lambda row: (-row['last_at'], row['core']))
    return {'programs': kept, 'as_of': int(context.now * 1000)}
