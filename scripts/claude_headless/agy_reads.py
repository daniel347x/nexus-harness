"""Stored Neon reads: part 1 of the destination build, the host read path ([ap:NQ6Z23] §5.5, §5.7; N1–N3).

One card function (``card_body``, the only writer of ``agy_cards.body``, run by the card publisher off the loop), the
stored ``state`` (``stored_state``), the one answer for every stored operation (``answer``), and every Neon read SQL
statement (N3): ``Store``'s Neon read methods are one-line delegates to these. Nothing here writes, observes a
transcript, reconciles or computes a card or a delivery report for a read (N1). The caller's connection gives the one
read transaction: on the core nothing commits between these statements; a read-only connection wraps its call.
"""
import copy
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import threading
from typing import NamedTuple
import uuid

from oc_agy import socket_occupied  # at import: the Reader's processes read no module from disk (reader._NoDiskImport)
import session_ids  # the one runtime-session codec

from . import lexical
from .catalog.rules import socket_core
from .errors import EVENT_NOT_RETAINED, LIMIT_TOO_LARGE, ORDER_PENDING, UNFILTERED_LIST, coded

LIST_LIMIT = 200  # rows one filtered `list` answers (§5.3); more is refused, never cropped
DELIVERY_LIMIT = 100  # rows one `delivery` page answers (§5.8); more is refused, never cropped
ID_LIST_CAP = 200  # ids a stored delivery report keeps per list, its full length under <name>_count (§5.5)
ORDER_BATCH = 500  # kept-order rows one backfill batch writes, catches up or deletes (§6 R3)
ORDER_RETRY_MS = 1000  # order_pending's retry_after_ms (§5.3)
CARD_PENDING, CARD_STALE = 'card_pending', 'card_stale'
CONTEXT_PENDING = {'ok': False, 'reason': 'card_pending: the context report is published with the card'}
OPERATIONS = ('state', 'list', 'changes', 'select', 'context', 'card', 'resolve', 'delivery', 'export_original',
              'inputs', 'events', 'tool_step', 'turn_reply')
PREFIX_AMBIGUOUS, PREFIX_NOT_FOUND = 'prefix_ambiguous', 'prefix_not_found'  # `resolve`'s codes (§5.3)
# §5.8's byte rule, in this module only: a multi-row page stops before 1 MiB (its envelope's keys inside it), with at
# least one row; a single record (state, card, receipt, an event row) is answered whole, at the size its writer gave it.
PAGE_BYTES = (1 << 20) - 4096
# Worst-case bytes reader.decorate_writer appends after agy_reads.answer: one `,"writer":{...}` from
# CorePage.writer() on the top-level `changes` reply, and two (outer `row['writer']` and nested
# `row['card1']['writer']`) on every row carrying a dict `card1` (`changes`, `select`, `list`).
_WRITER_BYTES = len(json.dumps(
    {'writer': {'tick_age_ms': 1.7976931348623157e+308, 'stalled': False}},
    ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
_CARD1_WRITER_BYTES = 2 * _WRITER_BYTES
# §7 T3: card computations made under a read, in this process (health.antigravity.card_computes_on_read, the core's and
# its Reader workers'). A read never computes a card, so it stays 0; card_body counts one made inside `answer`.
READ_COUNTS = {'card_computes_on_read': 0}
_reading = threading.local()
HOLD_MS_MAX = 30_000  # a held `changes` (§5.8): the Reader front holds it at most this long
_UUID_GROUPS = (8, 4, 4, 4, 12)
NO_TYPED_TOOL_NAME = {'complete': False, 'reason': 'no typed tool name'}
_ACCEPTANCE = "COALESCE(json_extract(body,'$.accepted_at'),0)"  # the pin's receipt key: row.get('accepted_at', 0)
_RECORD_KEYS = ('execution_id', 'host_uuid', 'native_session_id', 'generation', 'role', 'agent', 'model', 'effort',
                'program', 'socket', 'parent', 'last_input_uuid', 'last_input_at', 'owner', 'durability',
                'state', 'own_turn', 'fully_idle', 'wake_pending')
_NO_REPORT = {'results': [], 'complete': None, 'required_incomplete': False, 'observation_pending': False,
              'incomplete_result_ids': []}


# ---------------------------------------------------------------------------------------------- the read SQL (N3)

def record_text(conn, kind, host_uuid, key=''):
    """One stored Neon record's JSON text, by its primary key; None when absent."""
    row = conn.execute('SELECT body FROM agy_records WHERE kind=? AND host_uuid=? AND record_key=?',
                       (kind, host_uuid, str(key))).fetchone()
    return row[0] if row else None


def get(conn, kind, host_uuid, key=''):
    text = record_text(conn, kind, host_uuid, key)
    return json.loads(text) if text is not None else None


def records(conn, kind, host_uuid=None):
    """Complete matching records in rowid order, or an explicit decode error; never a cropped inventory. Without a
    host_uuid this walks the whole kind: no Neon reply is built that way (N4)."""
    sql, args = 'SELECT body FROM agy_records WHERE kind=?', (kind,)
    if host_uuid is not None:
        sql += ' AND host_uuid=?'
        args += (host_uuid,)
    return [json.loads(row[0]) for row in conn.execute(sql + ' ORDER BY rowid', args)]


def head(conn):
    """The Antigravity store's complete-through version."""
    return int(conn.execute("SELECT value FROM agy_meta WHERE key='version'").fetchone()[0])


def identity(conn):
    return conn.execute("SELECT value FROM meta WHERE key='identity'").fetchone()[0]


def _entries(rows):
    """Page entries ``(record JSON text, version, updated_at)``: a record is decoded only when a page takes it, so a
    page that stops at its byte bound decodes no further (:func:`_page`)."""
    return [tuple(row) for row in rows]


def versions_page(conn, since=0, limit=LIST_LIMIT, hosts=None):
    """One indexed page of changed executions, by (version, host_uuid): ``(entries, more)``, each entry
    ``(record text, version, updated_at)``. ``hosts`` (host_uuids) restricts it to those executions."""
    if type(since) is not int or since < 0:
        raise ValueError('since is a nonnegative Antigravity version')
    if type(limit) is not int or limit < 1:
        raise ValueError('limit is a positive integer')
    if hosts is None:
        rows = conn.execute(
            "SELECT r.body, v.version, v.updated_at FROM agy_versions AS v INDEXED BY agy_versions_by_version "
            "CROSS JOIN agy_records AS r ON r.host_uuid=v.host_uuid AND r.kind='execution' AND r.record_key='' "
            'WHERE v.version>? ORDER BY v.version,v.host_uuid LIMIT ?', (since, limit + 1)).fetchall()
    elif not hosts:
        rows = []
    else:
        rows = conn.execute(
            "SELECT r.body, v.version, v.updated_at FROM agy_versions AS v "
            "CROSS JOIN agy_records AS r ON r.host_uuid=v.host_uuid AND r.kind='execution' AND r.record_key='' "
            f"WHERE v.host_uuid IN ({','.join('?' * len(hosts))}) AND v.version>? "
            'ORDER BY v.version,v.host_uuid LIMIT ?', (*hosts, since, limit + 1)).fetchall()
    return _entries(rows[:limit]), len(rows) > limit


def changed_since(conn, since, ids=None):
    """Whether any execution (of the execution ids ``ids``, when given) has a version above ``since``: a held
    ``changes``'s wake check in the Reader (§5.8), one indexed row at most."""
    hosts = None if ids is None else _hosts(ids, 'ids')
    if hosts is None:
        return conn.execute('SELECT 1 FROM agy_versions INDEXED BY agy_versions_by_version WHERE version>? LIMIT 1',
                            (since,)).fetchone() is not None
    return bool(hosts) and conn.execute(
        f"SELECT 1 FROM agy_versions WHERE host_uuid IN ({','.join('?' * len(hosts))}) AND version>? LIMIT 1",
        (*hosts, since)).fetchone() is not None


def selected(conn, by, value, after=None, limit=None):
    """Executions by indexed stored role or launch identity: program and parent verbatim, socket by Catalog
    normalization, execution_id by key. Entries ``(record text, version, updated_at)`` in host_uuid order, after the
    host_uuid ``after``; with ``limit``, at most ``limit + 1`` of them (the caller's page and whether more follow)."""
    if by not in ('role', 'program', 'socket', 'parent', 'execution_id'):
        raise ValueError('select is by role, program, socket, parent or execution_id')
    if not isinstance(value, str):
        raise ValueError('select value is text')
    if after is not None and not isinstance(after, str):
        raise ValueError('after is the next_after of the previous page')
    tail = (' LIMIT ?', (limit + 1,)) if limit is not None else ('', ())
    if by == 'role':
        rows = conn.execute(
            "SELECT r.body, v.version, v.updated_at FROM agy_records AS r INDEXED BY agy_records_by_role "
            "JOIN agy_versions AS v ON v.host_uuid=r.host_uuid "
            "WHERE r.kind='execution' AND r.record_key='' AND json_extract(r.body,'$.role')=? AND r.host_uuid>? "
            'ORDER BY r.host_uuid' + tail[0], (value, after or '', *tail[1])).fetchall()
        return _entries(rows)
    if by == 'execution_id':
        from .antigravity import host_id
        column, key = 'host_uuid', host_id(value)
    else:
        column, key = by, socket_core(value) if by == 'socket' else value
    index = '' if by == 'execution_id' else f' INDEXED BY agy_versions_by_{by}'
    rows = conn.execute(
        f"SELECT r.body, v.version, v.updated_at FROM agy_versions AS v{index} "
        "CROSS JOIN agy_records AS r ON r.host_uuid=v.host_uuid AND r.kind='execution' AND r.record_key='' "
        f'WHERE v.{column}=? AND v.host_uuid>? ORDER BY v.host_uuid' + tail[0],
        (key, after or '', *tail[1])).fetchall()
    return _entries(rows)


def socket_members(conn, socket):
    """The host_uuids on one socket, by the agy_versions_by_socket index and Catalog normalization."""
    if not isinstance(socket, str):
        raise ValueError('list socket is text')
    return [row[0] for row in conn.execute(
        'SELECT host_uuid FROM agy_versions INDEXED BY agy_versions_by_socket WHERE socket=? ORDER BY host_uuid',
        (socket_core(socket),))]


def version_of(conn, host_uuid):
    """``(version, updated_at)`` of one execution, or ``(None, None)``."""
    row = conn.execute('SELECT version, updated_at FROM agy_versions WHERE host_uuid=?', (host_uuid,)).fetchone()
    return (row[0], row[1]) if row else (None, None)


def stored_card(conn, host_uuid):
    """``(card_version, body)`` of one execution's stored card, or ``(None, None)``."""
    row = conn.execute('SELECT version, body FROM agy_cards WHERE host_uuid=?', (host_uuid,)).fetchone()
    return (row[0], json.loads(row[1])) if row else (None, None)


def _dashed(flat):
    """A run of hex digits laid out as the leading part of a canonical UUID (``8-4-4-4-12``)."""
    parts, at = [], 0
    for size in _UUID_GROUPS:
        if at >= len(flat):
            break
        parts.append(flat[at:at + size])
        at += size
    return '-'.join(parts)


# @beacon[
#   id=opc-neon-host@agy_reads.resolve,
#   slice_labels=opc-neon-host,opc-host-callers,
#   kind=ast,
#   comment=an id prefix by primary-key range, at most two rows,
# ]
def resolve(conn, prefix):
    """``resolve`` (§5.3): the one execution whose host UUID starts with ``prefix`` (8 to 32 hex, an optional
    ``agy-`` prefix and dashes ignored, case-folded), read by the ``agy_versions`` primary-key range ``[P, P_next)``
    with P the prefix re-dashed to UUID form, ``LIMIT 2``: ``{execution_id}``, else ``prefix_ambiguous`` or
    ``prefix_not_found``. Never an inventory walk."""
    flat = prefix if isinstance(prefix, str) else None
    if flat is not None:
        try:
            flat = session_ids.parse_agy_prefix(flat)
        except ValueError as error:
            raise ValueError('resolve takes a prefix of 8 to 32 hex digits (an optional agy- prefix and dashes '
                             'are ignored)') from error
    if flat is None:
        raise ValueError('resolve takes a prefix of 8 to 32 hex digits (dashes ignored)')
    low, following = _dashed(flat), int(flat, 16) + 1
    if following < 16 ** len(flat):
        high = _dashed(format(following, f'0{len(flat)}x'))
        rows = conn.execute('SELECT host_uuid FROM agy_versions WHERE host_uuid>=? AND host_uuid<? '
                            'ORDER BY host_uuid LIMIT 2', (low, high)).fetchall()
    else:  # all f: every id at or above it starts with it
        rows = conn.execute('SELECT host_uuid FROM agy_versions WHERE host_uuid>=? ORDER BY host_uuid LIMIT 2',
                            (low,)).fetchall()
    if not rows:
        raise coded(ValueError(f'no Antigravity execution matches the prefix {prefix!r}'), PREFIX_NOT_FOUND)
    if len(rows) > 1:
        raise coded(ValueError(f'the prefix {prefix!r} matches more than one Antigravity execution (at least '
                               f'agy-{rows[0][0]} and agy-{rows[1][0]}): give more digits'), PREFIX_AMBIGUOUS)
    return {'execution_id': 'agy-' + rows[0][0]}


def marked(conn, limit, skip=()):
    """Executions whose card is marked for publication (``agy_backfill.card = 0``), newest write first; a forgotten
    execution (``agy_backfill.forgotten``, P4 N1.2) is never one: its tombstone card is published by its forget."""
    rows = conn.execute(
        'SELECT b.host_uuid FROM agy_backfill AS b JOIN agy_versions AS v ON v.host_uuid=b.host_uuid '
        'WHERE b.card=0 AND b.forgotten=0 ORDER BY v.updated_at IS NULL, v.updated_at DESC, b.host_uuid LIMIT ?',
        (limit + len(skip),)).fetchall()
    return [row[0] for row in rows if row[0] not in skip][:limit]


def card_owed(conn, host_uuid):
    """Whether this execution's card is marked for publication."""
    row = conn.execute('SELECT card FROM agy_backfill WHERE host_uuid=?', (host_uuid,)).fetchone()
    return row is not None and row[0] == 0


def newest_first(conn, host_uuids):
    """The given executions ordered newest record write first (``agy_versions.updated_at``)."""
    host_uuids = list(host_uuids)
    if not host_uuids:
        return []
    marks = ','.join('?' * len(host_uuids))
    return [row[0] for row in conn.execute(
        f'SELECT host_uuid FROM agy_versions WHERE host_uuid IN ({marks}) '
        'ORDER BY updated_at IS NULL, updated_at DESC, host_uuid', host_uuids)]


def pending_counts(conn):
    """``{cards_pending, order_pending}`` for ``health.antigravity.backfill``."""
    row = conn.execute('SELECT COALESCE(SUM(card=0),0), COALESCE(SUM(ordered=0),0) FROM agy_backfill').fetchone()
    return {'cards_pending': row[0], 'order_pending': row[1]}


# ------------------------------------------------------------------------- the kept order's read SQL (§5.4, §6 R3)

class Fact(NamedTuple):
    """One native row's order facts, read from its stored body by SQL (``native_facts``), with its tool facts."""
    rowid: int
    key: str
    generation: int
    native: str
    step: int
    cursor: str
    kind: str
    source: str
    tools: str  # normalized.tool_calls as JSON text, or None: the row carries no typed tool name

    @property
    def canonical(self):
        """The pin's sort key: (generation, step_index, cursor); the first source generation wins an identity."""
        return (self.generation, self.step, self.cursor)


def order_state(conn, host_uuid):
    """``(ordered, order_epoch, building_epoch)`` of one execution; ``(None, 0, None)`` without a backfill row.
    ``order_epoch`` 0: no kept order yet (its first build is owed)."""
    row = conn.execute('SELECT ordered, order_epoch, building_epoch FROM agy_backfill WHERE host_uuid=?',
                       (host_uuid,)).fetchone()
    return tuple(row) if row else (None, 0, None)


def order_last(conn, host_uuid, epoch):
    """An epoch's last row ``(ord, conversation, native_session_id, step_index, generation)``, or None."""
    return conn.execute('SELECT ord, conversation, native_session_id, step_index, generation FROM agy_event_order '
                        'WHERE host_uuid=? AND epoch=? ORDER BY ord DESC LIMIT 1', (host_uuid, epoch)).fetchone()


def order_identity(conn, host_uuid, epoch, native, step):
    """``(generation, cursor)`` of the row holding one native identity in an epoch, or None."""
    return conn.execute('SELECT generation, cursor FROM agy_event_order WHERE host_uuid=? AND epoch=? '
                        'AND native_session_id=? AND step_index=?', (host_uuid, epoch, native, step)).fetchone()


def order_conversation(conn, host_uuid, epoch, native):
    """A native session's conversation index in an epoch, or None when it has no row there."""
    row = conn.execute('SELECT conversation FROM agy_event_order WHERE host_uuid=? AND epoch=? AND native_session_id=? '
                       'LIMIT 1', (host_uuid, epoch, native)).fetchone()
    return row[0] if row else None


def order_next_conversation(conn, host_uuid, epoch):
    """The next conversation index of an epoch (one past its largest): read only when a new native session appears."""
    return conn.execute('SELECT COALESCE(MAX(conversation),-1)+1 FROM agy_event_order WHERE host_uuid=? AND epoch=?',
                        (host_uuid, epoch)).fetchone()[0]


def order_epochs(conn, host_uuid):
    """Every epoch an execution holds rows under, ascending, each found by one indexed step."""
    epochs, row = [], conn.execute('SELECT MIN(epoch) FROM agy_event_order WHERE host_uuid=?', (host_uuid,)).fetchone()
    while row[0] is not None:
        epochs.append(row[0])
        row = conn.execute('SELECT MIN(epoch) FROM agy_event_order WHERE host_uuid=? AND epoch>?',
                           (host_uuid, row[0])).fetchone()
    return epochs


def order_natives(conn, host_uuid, epoch):
    """Every native session an epoch holds rows of, each found by one step of its identity index."""
    natives, row = [], conn.execute('SELECT MIN(native_session_id) FROM agy_event_order WHERE host_uuid=? AND epoch=?',
                                    (host_uuid, epoch)).fetchone()
    while row[0] is not None:
        natives.append(row[0])
        row = conn.execute('SELECT MIN(native_session_id) FROM agy_event_order WHERE host_uuid=? AND epoch=? '
                           'AND native_session_id>?', (host_uuid, epoch, row[0])).fetchone()
    return natives


def order_epoch_rows(conn, host_uuid, epoch, limit):
    """Up to ``limit`` rowids of one epoch's rows: a sweep's batch."""
    return [row[0] for row in conn.execute('SELECT rowid FROM agy_event_order WHERE host_uuid=? AND epoch=? LIMIT ?',
                                           (host_uuid, epoch, limit))]


def order_backfill_rows(conn):
    """``(host_uuid, order_epoch, building_epoch)`` of every execution: the start's stray-epoch scan."""
    return conn.execute('SELECT host_uuid, order_epoch, building_epoch FROM agy_backfill ORDER BY host_uuid').fetchall()


def unordered(conn, limit, skip=()):
    """Executions whose kept order is owed (``agy_backfill.ordered = 0``), newest write first; never a forgotten one
    (P4 N1.2: nothing rebuilds a tombstone's order)."""
    rows = conn.execute(
        'SELECT b.host_uuid FROM agy_backfill AS b JOIN agy_versions AS v ON v.host_uuid=b.host_uuid '
        'WHERE b.ordered=0 AND b.forgotten=0 ORDER BY v.updated_at IS NULL, v.updated_at DESC, b.host_uuid LIMIT ?',
        (limit + len(skip),)).fetchall()
    return [row[0] for row in rows if row[0] not in skip][:limit]


def native_mark(conn, host_uuid):
    """An execution's native-row high-water mark: its largest ``agy_records`` rowid of kind native (0 for none)."""
    row = conn.execute("SELECT MAX(rowid) FROM agy_records WHERE host_uuid=? AND kind='native'",
                       (host_uuid,)).fetchone()
    return row[0] or 0


def native_facts(conn, host_uuid, after=0, through=None, limit=None):
    """The order facts of an execution's native rows with ``after < rowid <= through``, in rowid order: SQL reads
    them from the stored bodies, so no Python decode."""
    sql = ("SELECT rowid, record_key, json_extract(body,'$.generation'), json_extract(body,'$.native_session_id'), "
           "json_extract(body,'$.normalized.step_index'), json_extract(body,'$.normalized.cursor'), "
           "json_extract(body,'$.normalized.type'), json_extract(body,'$.normalized.source'), "
           "json_extract(body,'$.normalized.tool_calls') FROM agy_records INDEXED BY agy_records_by_owner "
           "WHERE host_uuid=? AND kind='native' AND rowid>?")
    args = [host_uuid, after]
    if through is not None:
        sql += ' AND rowid<=?'
        args.append(through)
    sql += ' ORDER BY rowid'
    if limit is not None:
        sql += ' LIMIT ?'
        args.append(limit)
    return [Fact(*row) for row in conn.execute(sql, args) if orderable(*row[2:6])]


def orderable(generation, native, step, cursor):
    """Whether a native row carries its order facts: an integer generation and step, a native session and a cursor.
    A row without them is no conversation row (the pin could not sort it); the kept order skips it."""
    return type(generation) is int and type(step) is int and isinstance(native, str) and isinstance(cursor, str)


def canonical_order(facts):
    """The pin's order (``Runtime.events`` at ``f352a022``) of a set of native rows: sorted by (generation,
    step_index, cursor), the first source generation keeps each (native_session_id, step_index), conversations
    numbered by first appearance; answers ``(rows, conversations)``, the rows in (conversation, step) order and
    ``conversations`` mapping each native session to ``(index, its first canonical key)``."""
    conversations, winners = {}, {}
    for fact in sorted(facts, key=lambda fact: fact.canonical):
        if fact.native not in conversations:
            conversations[fact.native] = (len(conversations), fact.canonical)
        winners.setdefault((fact.native, fact.step), fact)
    return sorted(winners.values(), key=lambda fact: (conversations[fact.native][0], fact.step)), conversations


def schedule_scan(note, facts):
    """Fold native rows into an execution's schedule note ``{complete, calls}`` (§6 R3): every native ``schedule``
    tool call a row names by its typed tool name (``normalized.tool_calls[].name``) is noted by its id; a planner row
    that carries no typed tool name makes the note incomplete. Answers the note."""
    for fact in facts:
        if (fact.kind, fact.source) != ('PLANNER_RESPONSE', 'MODEL'):
            continue
        calls = json.loads(fact.tools) if isinstance(fact.tools, str) else None
        if not isinstance(calls, list):
            note['complete'] = False
            continue
        for call in calls:
            if isinstance(call, dict) and call.get('name') == 'schedule' and call.get('id') not in note['calls']:
                note['calls'].append(call.get('id'))
    return note


def schedule_text(note):
    """``agy_backfill.schedule``: ``{"complete": true, "calls": [...]}`` or ``{"complete": false, "reason": "no typed
    tool name"}``."""
    value = {'complete': True, 'calls': list(note['calls'])} if note['complete'] else NO_TYPED_TOOL_NAME
    return json.dumps(value, ensure_ascii=False)


# @beacon[
#   id=opc-neon-host@agy_reads.order_plan,
#   slice_labels=opc-neon-host,opc-host-store,
#   kind=ast,
#   comment=The kept order of one execution at one snapshot, computed off the loop (the backfill's worker thread, one read transaction of a read-only connection): the native-row high-water mark, every row's order facts by SQL, the pin's canonical order and the schedule note; a tombstone answers None. Store.agy_order_rebuild writes it in batches.,
# ]
def order_plan(conn, host_uuid):
    """One snapshot's kept order (run off the loop, inside the caller's read transaction): ``None`` for a forgotten
    execution (P4's tombstone: nothing resurrects), else ``{mark, rows, conversations, schedule}``."""
    forgotten = conn.execute("SELECT json_extract(body,'$.forgotten') IS NOT NULL FROM agy_records "
                             "WHERE kind='execution' AND host_uuid=? AND record_key=''", (host_uuid,)).fetchone()
    if forgotten and forgotten[0]:
        return None
    mark = native_mark(conn, host_uuid)
    rows, conversations = canonical_order(native_facts(conn, host_uuid, through=mark))
    return {'mark': mark, 'rows': rows, 'conversations': conversations,
            'schedule': schedule_scan({'complete': True, 'calls': []}, rows)}


def order_delta(conn, host_uuid, mark):
    """A catch-up too large for the flip's own transaction, computed off the loop: the native rows after ``mark`` in
    canonical order, and the new mark ``(facts, mark)``."""
    facts = native_facts(conn, host_uuid, after=mark)
    return sorted(facts, key=lambda fact: fact.canonical), max((fact.rowid for fact in facts), default=mark)


def _execution_fields(conn, sid):
    """``(execution_id, generation, last_input_uuid)`` of one stored execution by SQL, or None: a range read decodes
    no execution record."""
    return conn.execute("SELECT json_extract(body,'$.execution_id'), json_extract(body,'$.generation'), "
                        "json_extract(body,'$.last_input_uuid') FROM agy_records "
                        "WHERE kind='execution' AND host_uuid=? AND record_key=''", (sid,)).fetchone()


def refuse_forgotten(conn, sid):
    """A forgotten execution's stored conversation rows are deleted (P4 rev 2.7 §6.1 N1.2): a range read of it answers
    the typed ``event_not_retained`` with ``reason: conversation_forgotten``, never an empty page or a crash. Its
    tombstone record and card stay readable (``state``, ``card``)."""
    row = conn.execute("SELECT json_extract(body,'$.forgotten.pending') FROM agy_records WHERE kind='execution' "
                       "AND host_uuid=? AND record_key='' AND json_type(body,'$.forgotten')='object'", (sid,)).fetchone()
    if row is not None:
        raise coded(ValueError(f'agy-{sid} was forgotten: its stored conversation rows are deleted; its tombstone '
                               'and card remain'), EVENT_NOT_RETAINED,
                    {'reason': 'conversation_forgotten', 'execution_id': 'agy-' + sid, 'forget_pending': bool(row[0])})


def _kept_epoch(conn, sid):
    """The execution's current order epoch, or ``order_pending`` while its first build is owed."""
    epoch = order_state(conn, sid)[1]
    if not epoch:
        raise coded(ValueError('this Antigravity execution is not ordered yet: its kept order is being built; retry'),
                    ORDER_PENDING, {'retry_after_ms': ORDER_RETRY_MS})
    return epoch


def _receipt_position(conn, sid, mid):
    """A receipt's place in acceptance order, ``(acceptance key, message_uuid)``, or None when it is not stored."""
    row = conn.execute(f"SELECT {_ACCEPTANCE}, record_key FROM agy_records WHERE kind='receipt' AND host_uuid=? "
                       'AND record_key=?', (sid, str(mid))).fetchone()
    return (row[0], row[1]) if row else None


def _receipts_after(conn, sid, low=None, high=None, generation=None, limit=None):
    """Receipt bodies in acceptance order by ``agy_receipts_by_acceptance``: after ``low`` and through ``high`` (each a
    position), of one generation when given."""
    sql = (f'SELECT body FROM agy_records INDEXED BY agy_receipts_by_acceptance '
           f"WHERE kind='receipt' AND host_uuid=?")
    args = [sid]
    if low is not None:
        sql += f' AND ({_ACCEPTANCE}, record_key) > (?, ?)'
        args += list(low)
    if high is not None:
        sql += f' AND ({_ACCEPTANCE}, record_key) <= (?, ?)'
        args += list(high)
    if generation is not None:
        sql += " AND json_extract(body,'$.generation')=?"
        args.append(generation)
    sql += f' ORDER BY {_ACCEPTANCE}, record_key'
    if limit is not None:
        sql += ' LIMIT ?'
        args.append(limit)
    return [json.loads(row[0]) for row in conn.execute(sql, args)]


_TOOL_STATUS = {'DONE': 'stored', 'RUNNING': 'stored', 'ERROR': 'error', 'INVALID': 'error', 'CANCELED': 'error'}
_INPUT_PROVENANCE = ('original tool arguments from the retained PreToolUse callback, canonical JSON '
                     '(not native bytes or key order)')
_ORIGINAL_PROVENANCE = ('retained original tool result; SHA-256 and size verified against its retention record; '
                        'model receipt is not asserted')


_TOOL_HOOKS = ('PreToolUse', 'PostToolUse')


class _HookEvidence(dict):
    """``_step_evidence``'s tool hooks by ``(native, step, generation)``, with ``unretained``: ``{generation: reason}``
    for a generation whose hook rows are retired and whose ``hooks.bin`` could not be read whole (P4 N1.1)."""
    unretained = {}


def _hooks_bin(path):
    """Every hook payload in one generation's ``hooks.bin``, in write order (``Runtime.hook`` appends each raw payload
    and a newline): ``(payloads, complete)``; ``(None, False)`` when the file cannot be read. Reading stops at the first
    bytes that are not a whole JSON object (a torn tail)."""
    try:
        text = path.read_bytes().decode('utf-8', errors='replace')
    except OSError:
        return None, False
    decoder, payloads, at, end = json.JSONDecoder(), [], 0, len(text)
    while True:
        while at < end and text[at] in ' \t\r\n':
            at += 1
        if at >= end:
            return payloads, True
        try:
            value, at = decoder.raw_decode(text, at)
        except (ValueError, RecursionError):
            return payloads, False
        if not isinstance(value, dict):
            return payloads, False
        payloads.append(value)


def _hook_at(conn, sid, generation, cursor, path):
    """The PostToolUse payload a ``native hook`` event (by its cursor) points at in ``path``: ``('ok', payload)``,
    ``('none', None)`` when the cursor names no PostToolUse hook of this generation (no link, as with rows), or
    ``('unreadable', None)`` when it does and its bytes cannot be read."""
    row = conn.execute('SELECT generation, kind, body FROM agy_events WHERE seq=? AND host_uuid=?',
                       (cursor, sid)).fetchone()
    if row is None or row[0] != generation or row[1] != 'native hook':
        return 'none', None
    try:
        pointer = json.loads(row[2])
        offset, size = pointer['offset'], pointer['bytes']
        if pointer.get('event') != 'PostToolUse':
            return 'none', None
        if type(offset) is not int or type(size) is not int or offset < 0 or size <= 0:
            raise ValueError('invalid native hook pointer')
        with path.open('rb') as stream:
            stream.seek(offset)
            raw = stream.read(size)
        payload = json.loads(raw) if len(raw) == size else None
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return 'unreadable', None
    if not isinstance(payload, dict) or payload.get('hookEventName') != 'PostToolUse':
        return 'unreadable', None
    return 'ok', payload


def _step_evidence(conn, sid):
    """Map retained tool hooks and results once per operation, never mutable execution observations.

    A generation the closure point retired (P4 rev 2.8 §6.1 N1.1: ``retired`` lists it, its ``hook`` rows go), and an
    ended generation with no tool hook row left, read their tool hooks from their own ``hooks.bin`` (kept until the
    forget; the file telemetry reads): the same payloads, and the PostToolUse each typed result names by its completion
    cursor, read at that ``native hook`` event's offset, so a page and a snapshot read the same evidence after the
    closure as before it. A retired generation whose file cannot be read whole is named in ``unretained``: its tool
    steps then say ``event_not_retained``, never silently ``unknown tool``."""
    hooks_by_step, results_by_step = _HookEvidence(), {}
    hooks_by_step.unretained = {}
    row_generations = set()
    for row in conn.execute(
            "SELECT body FROM agy_records WHERE kind='hook' AND host_uuid=? "
            "AND json_extract(body,'$.event') IN ('PreToolUse','PostToolUse') ORDER BY rowid", (sid,)):
        hook = json.loads(row[0])
        payload = hook.get('payload')
        if hook.get('event') not in _TOOL_HOOKS or not isinstance(payload, dict):
            continue
        native, step, generation = payload.get('conversationId'), payload.get('stepIdx'), hook.get('generation')
        if isinstance(native, str) and type(step) is int and type(generation) is int:
            hooks_by_step.setdefault((native, step, generation), []).append(hook)
            row_generations.add(generation)
    for result in records(conn, 'result', sid):
        native, step, generation = (
            result.get('native_session_id'), result.get('native_step_index'), result.get('generation'))
        if isinstance(native, str) and type(step) is int and type(generation) is int:
            results_by_step.setdefault((native, step, generation), []).append(result)
    fields = conn.execute("SELECT json_extract(body,'$.run_dir'), json_extract(body,'$.retired'), "
                          "json_extract(body,'$.generation') FROM agy_records "
                          "WHERE kind='execution' AND host_uuid=? AND record_key=''", (sid,)).fetchone()
    run_dir, retired, current = fields if fields else (None, None, None)
    try:
        retired = json.loads(retired) if isinstance(retired, str) else None
    except ValueError:
        retired = None
    listed = set()
    if isinstance(retired, dict) and 'hook' in (retired.get('kinds') or ()):
        listed = {g for g in retired.get('generations') or () if type(g) is int}
    ended = set(range(1, current)) if type(current) is int else set()
    root = Path(run_dir).parent if isinstance(run_dir, str) and run_dir else None
    for generation in sorted(listed | (ended - row_generations)):
        path = root / f'generation-{generation}' / 'hooks.bin' if root is not None else None
        if generation not in listed and (path is None or not path.exists()):
            continue  # an ended generation that never had a tool hook: nothing to read, as before
        for key in [key for key in hooks_by_step if key[2] == generation]:
            del hooks_by_step[key]  # the file is the whole evidence of a retired generation
        payloads, complete = _hooks_bin(path) if path is not None else (None, False)
        if not complete:
            hooks_by_step.unretained[generation] = (
                'its hook rows are retired and its hooks.bin is missing or unreadable' if payloads is None else
                'its hook rows are retired and its hooks.bin is readable only in part')
        for payload in payloads or ():
            event = payload.get('hookEventName')
            native, step = payload.get('conversationId'), payload.get('stepIdx')
            if event in _TOOL_HOOKS and isinstance(native, str) and type(step) is int:
                hooks_by_step.setdefault((native, step, generation), []).append(
                    {'event': event, 'payload': payload, 'generation': generation})
        for (native, step, result_generation), results in results_by_step.items():
            if result_generation != generation or path is None:
                continue
            for result in results:
                cursor = result.get('completion_cursor')
                if result.get('route') != 'injected' or type(cursor) is not int:
                    continue
                state, payload = _hook_at(conn, sid, generation, cursor, path)
                if state == 'unreadable':
                    hooks_by_step.unretained.setdefault(
                        generation, 'its hook rows are retired and a result\'s PostToolUse bytes are unreadable')
                elif state == 'ok' and payload.get('conversationId') == native and payload.get('stepIdx') == step:
                    hooks_by_step.setdefault((native, step, generation), []).append(
                        {'event': 'PostToolUse', 'payload': payload, 'generation': generation, 'cursor': cursor})
    return hooks_by_step, results_by_step


def _step_call(entry, hooks_by_step, results_by_step, *, bodies=False):
    """Derive one step call for pages or snapshots from the same retained evidence.

    Step identity, status and committed output are fixed. First-source-generation hooks may prove
    a name and canonical original PreToolUse arguments; typed PostToolUse cursor links may select
    an original without asserting receipt. Only a selected snapshot opens and verifies its
    artifact. No observation, persistent cache, planner correspondence or mutable delivery fact is read.
    A step of a generation ``_step_evidence`` names unretained carries ``hookEvidence`` with
    ``code: event_not_retained`` (P4 N1.1), so a missing name is typed, never silent.
    """
    from .agy_delivery import canonical, sha
    row = entry['normalized']
    key = (entry['native_session_id'], row['step_index'], entry['generation'])
    hooks = hooks_by_step.get(key, [])
    members = [hook.get('payload', {}).get('toolCall') for hook in hooks]
    proved = bool(members) and all(
        isinstance(call, dict) and isinstance(call.get('id'), str) and call['id']
        and isinstance(call.get('name'), str) and call['name'] for call in members)
    if proved:
        proved = (len({call['id'] for call in members}) == 1
                  and len({call['name'] for call in members}) == 1)
    native_call_id = members[0]['id'] if proved else None
    name = members[0]['name'] if proved else 'unknown tool'
    input_text, input_bytes, preview = None, None, None
    pre = [hook['payload']['toolCall'] for hook in hooks if hook['event'] == 'PreToolUse'] if proved else []
    if pre and all('args' in call for call in pre):
        try:
            arguments = [canonical(call['args']) for call in pre]
            if all(value == arguments[0] for value in arguments):
                encoded = arguments[0].encode('utf-8')
                input_text, input_bytes = arguments[0], len(encoded)
        except (ValueError, TypeError, UnicodeError, RecursionError):
            pass
        if input_bytes is not None and input_bytes <= 64 * 1024:
            try:
                preview = lexical.preview_data(*lexical.parse_record(encoded))
            except (ValueError, UnicodeError, RecursionError):
                pass
    committed = '\n'.join(row.get('content_texts') or [])
    call = {
        'block': 0, 'id': 'agy-step-' + str(row['step_index']), 'name': name,
        'nativeCallId': native_call_id, 'inputBytes': input_bytes, 'previewData': preview,
        'status': _TOOL_STATUS.get(entry['status'], 'pending-or-missing'),
        'outputBytes': len(committed.encode('utf-8')), 'outputSource': 'committed-step',
    }
    post_cursors = {hook['cursor'] for hook in hooks
                    if hook['event'] == 'PostToolUse' and 'cursor' in hook}
    candidates = [result for result in results_by_step.get(key, []) if proved
                  and result.get('route') == 'injected' and result.get('tool_call_id') == native_call_id
                  and result.get('completion_cursor') in post_cursors]
    # Retention keys are UUID5(native, call id, digest); the typed filter fixes
    # native and call id, so distinct typed records necessarily disagree on digest.
    original = candidates[0] if len(candidates) == 1 else None
    if original is not None:
        call.update(outputBytes=original['source_bytes'], outputSource='retained-original')
    unretained = (getattr(hooks_by_step, 'unretained', None) or {}).get(entry['generation'])
    if unretained is not None:
        call['hookEvidence'] = {'code': EVENT_NOT_RETAINED, 'generation': entry['generation'], 'reason': unretained}
    if not bodies:
        return call
    output, provenance, failure = committed, 'committed native tool step', None
    if original is not None:
        try:
            raw = Path(original['artifact_path']).read_bytes()
            if len(raw) != original['source_bytes']:
                raise ValueError('retained original size mismatch')
            if sha(raw) != original['source_sha256']:
                raise ValueError('retained original SHA-256 mismatch')
            output = raw.decode('utf-8')
            provenance = _ORIGINAL_PROVENANCE
        except (OSError, ValueError, TypeError) as error:
            failure = ('retained original is not UTF-8' if isinstance(error, UnicodeError) else
                       str(error) if isinstance(error, ValueError) else
                       'retained original unavailable: ' + type(error).__name__)
            call.update(outputBytes=len(committed.encode('utf-8')), outputSource='committed-step')
    body_limit = (input_bytes or 0) + call['outputBytes'] > 8 * 1024 * 1024
    return {
        'call': call, 'bodyLimit': body_limit,
        'input': None if body_limit else input_text,
        'inputProvenance': _INPUT_PROVENANCE,
        'output': None if body_limit else output,
        'outputProvenance': provenance, 'outputFailure': failure,
    }


def _entry_stamp(entry):
    stamp = entry.get('created_at')
    if not isinstance(stamp, str) or not stamp:
        arrival = entry.get('arrival_at')
        stamp = (datetime.fromtimestamp(arrival, timezone.utc).isoformat().replace('+00:00', 'Z')
                 if type(arrival) in (int, float) and math.isfinite(arrival) else None)
    return stamp


def _event_row(sid, seq, entry, hooks=None, results=None):
    """One conversation row from a stored native entry: v2 projection with one call per GENERIC tool step."""
    from .agy_delivery import canonical
    native, step = entry['native_session_id'], entry['normalized']['step_index']
    row = entry['normalized']
    tool_step = (row['type'], row['source']) == ('GENERIC', 'MODEL')
    kind = ('user' if (row['type'], row['source']) == ('USER_INPUT', 'USER_EXPLICIT') else
            'assistant' if tool_step or (row['type'], row['source']) == ('PLANNER_RESPONSE', 'MODEL') else 'meta')
    texts = row.get('payload_texts') if kind == 'user' else None
    if texts is None:
        texts = row.get('content_texts') or []
        if kind == 'user':
            # The existing native 1.5.25 wrapper can be followed by runtime
            # metadata. Keep the request, not that appended metadata.
            unwrapped = []
            for text in texts:
                end = text.rfind('\n</USER_REQUEST>')
                if text.startswith('<USER_REQUEST>\n') and end >= len('<USER_REQUEST>\n'):
                    text = text[len('<USER_REQUEST>\n'):end]
                unwrapped.append(text)
            texts = unwrapped
    text = '' if tool_step else '\n'.join(texts)
    out = {
        'seq': seq, 'uuid': str(uuid.uuid5(uuid.UUID(sid), canonical([native, step]))),
        'kind': kind, 'scope': 'main', 'status': 'ok', 'text': text,
        'textBytes': len(text.encode('utf-8')), 'time': _entry_stamp(entry),
        'generation': entry['generation'], 'native_session_id': native, 'step_index': step,
        'native_type': row['type'], 'native_source': row['source'],
        'native_status': entry['status'], 'model': row.get('model'),
        'isMeta': kind == 'meta', 'partial': False,
        # Not ``hooks or {}``: an empty evidence map can still name an unretained generation.
        'calls': [_step_call(entry, {} if hooks is None else hooks, {} if results is None else results)]
        if tool_step else [],
    }
    if (row['type'], row['source']) == ('PLANNER_RESPONSE', 'MODEL') and entry.get('status') == 'DONE':
        inp, cache_read = entry.get('input_tokens'), entry.get('cache_read_tokens')
        if type(inp) is int and inp >= 0 and type(cache_read) is int and cache_read >= 0:
            out_tok = entry.get('output_tokens')
            out['usage'] = {
                'input_tokens': inp, 'cache_read_tokens': cache_read,
                'output_tokens': out_tok if type(out_tok) is int and out_tok >= 0 else None,
            }
    return out


def _kept_rows(conn, sql, args):
    """Native entries the kept order names, each read by its key; a named row that is not stored is an error."""
    entries = []
    for *head, body in conn.execute(sql, args):
        if body is None:
            raise RuntimeError('the kept order names a native row the store does not hold')
        entries.append((*head, json.loads(body)))
    return entries


# @beacon[
#   id=opc-neon-host@native_rows_range,
#   slice_labels=opc-neon-host,opc-host-store,opc-session-lifecycle,
#   kind=ast,
#   comment=Normalized rows from one call's native step onward by the kept order and view-store keyed reads, overlaid with a shadow observation's buffered increment; preserve current-generation replay cursors and the legacy full-row fallback while order is pending.,
# ]
def native_rows_range(store, record, *, start_step=0):
    """The missing-hook verifier's native range, including a shadow view's newly observed rows.

    Only the selected range is decoded. Before H3.3 removes replay copies, prefer the current generation's copy of
    a kept identity, so its proof cursor remains the one Transcript.rows returned. A pending order retains that
    function's full-row behavior until backfill completes; no boundary is refused."""
    sid, generation = record['host_uuid'], record['generation']
    ordered, epoch, _ = order_state(store.db, sid)
    if ordered != 1 or not epoch:
        return sorted((entry['normalized'] for entry in store.agy_records('native', sid)
                       if entry['generation'] == generation and entry['normalized']['step_index'] >= start_step),
                      key=lambda row: row['step_index'])
    keys = store.db.execute(
        'SELECT record_key FROM agy_event_order WHERE host_uuid=? AND epoch=? AND native_session_id=? '
        'AND step_index>=? ORDER BY step_index', (sid, epoch, record.get('native_session_id'), start_step))
    rows = {}
    for key, in keys:
        _, separator, suffix = key.partition(':')
        current_key = str(generation) + separator + suffix if separator else key
        entry = store.agy_get('native', sid, current_key)
        if entry is None and current_key != key:
            entry = store.agy_get('native', sid, key)
        if entry is not None:
            row = entry['normalized']
            rows[row['step_index']] = row
    # ShadowStore's snapshot has no order rows for this job's buffered native puts yet. That overlay is only the
    # observation's increment, never the retained history; keyed snapshot reads above already see replacements.
    for (kind, owner, key), (position, text) in sorted(
            getattr(store, 'overlay', {}).items(), key=lambda item: item[1][0]):
        if kind == 'native' and owner == sid:
            entry = json.loads(text)
            row = entry['normalized']
            if entry['generation'] == generation and row['step_index'] >= start_step:
                rows[row['step_index']] = row
    return [rows[step] for step in sorted(rows)]


# @beacon[
#   id=opc-manager@Runtime.events,
#   slice_labels=opc-manager,opc-claude-seats,opc-neon-host,
#   kind=ast,
#   comment=A conversation page by agy_event_order range under schema_version 2 and epoch agy-rows/2: explicit user and planner prose stay unchanged, with optional stored usage ({input_tokens, cache_read_tokens, output_tokens}) attached on committed DONE PLANNER_RESPONSE/MODEL rows when integer counts exist; each GENERIC/MODEL tool step is an empty-text assistant carrier with one agy-step-N call enriched from first-source-generation retained hooks (a generation N1.1 retired: its hooks.bin, else hookEvidence event_not_retained) and typed retained originals; other rows keep metadata text. order_pending until the first build; never observes, sorts history, reads mutable observations or writes.,
# ]
def events_page(conn, execution_id, offset=0, limit=100):
    """One stored conversation page by range (§5.8, §6 R3; schema_version 2): read through the kept order
    instead of sorting history. Each GENERIC/MODEL tool step projects as an empty-text assistant carrier with
    one call derived from first-source-generation retained evidence; identity, status and committed output are
    fixed while name, input and original output enrichment may differ on a later read."""
    if type(offset) is not int or offset < 0:
        raise ValueError('events offset must be a nonnegative integer')
    if type(limit) is not int or limit < 1:
        raise ValueError('events limit must be a positive integer')
    from .antigravity import host_id
    sid = host_id(execution_id)
    fields = _execution_fields(conn, sid)
    if fields is None:
        return None
    refuse_forgotten(conn, sid)
    epoch = _kept_epoch(conn, sid)
    last = order_last(conn, sid, epoch)
    total = last[0] + 1 if last else 0
    entries = _kept_rows(conn, (
        'SELECT o.ord, r.body FROM agy_event_order AS o LEFT JOIN agy_records AS r '
        "ON r.kind='native' AND r.host_uuid=o.host_uuid AND r.record_key=o.record_key "
        'WHERE o.host_uuid=? AND o.epoch=? AND o.ord>=? AND o.ord<? ORDER BY o.ord'), (sid, epoch, offset, offset + limit))
    hooks, results = (_step_evidence(conn, sid) if any(
        (entry['normalized']['type'], entry['normalized']['source']) == ('GENERIC', 'MODEL')
        for _, entry in entries) else ({}, {}))
    rows = [_event_row(sid, seq, entry, hooks, results) for seq, entry in entries]
    more = offset + len(rows) < total
    store = identity(conn)
    return {'schema_version': 2, 'store': store, 'execution_id': fields[0], 'host_uuid': sid, 'generation': fields[1],
            'epoch': f'agy-rows/2:{store}:{sid}:{epoch}', 'offset': offset, 'total': total, 'has_more': more,
            'next_offset': offset + len(rows) if more else None, 'rows': rows}


# @beacon[
#   id=opc-manager@agy_reads.tool_step_read,
#   slice_labels=opc-manager,opc-rows,opc-neon-host,
#   kind=ast,
#   comment=Read one committed tool step by agy_event_order identity index with its stored identity and bodies for the App snapshot seam: canonical original PreToolUse arguments when proved (a generation N1.1 retired reads them from its hooks.bin, else carries hookEvidence event_not_retained) and committed step output or its typed SHA-256-verified retained original without asserting model receipt. Combined 8 MiB body limit; synchronous stored evidence only on core or Reader.,
# ]
def tool_step_read(conn, execution_id, native_session_id, step_index, block):
    """Read one stored step's identity and bodies through the page's shared derivation, using the kept order's
    identity index. Returns None for an unknown execution; a forgotten execution raises event_not_retained;
    a missing step, non-tool step or nonzero block raises ValueError. Bodies above 8 MiB are omitted with
    bodyLimit=True, never cropped."""
    from .agy_delivery import canonical
    from .antigravity import host_id
    sid = host_id(execution_id)
    fields = _execution_fields(conn, sid)
    if fields is None:
        return None
    refuse_forgotten(conn, sid)
    if type(block) is not int or block != 0:
        raise ValueError('tool_step block must be zero')
    if not isinstance(native_session_id, str) or type(step_index) is not int:
        raise ValueError('tool_step names no committed native step')
    epoch = _kept_epoch(conn, sid)
    matched = _kept_rows(conn, (
        'SELECT o.ord, r.body FROM agy_event_order AS o LEFT JOIN agy_records AS r '
        "ON r.kind='native' AND r.host_uuid=o.host_uuid AND r.record_key=o.record_key "
        'WHERE o.host_uuid=? AND o.epoch=? AND o.native_session_id=? AND o.step_index=?'),
        (sid, epoch, native_session_id, step_index))
    if not matched:
        raise ValueError('tool_step names no committed native step')
    entry = matched[0][1]
    from .agy_delivery import canonical, sha
    row = entry['normalized']
    if (row['type'], row['source']) != ('GENERIC', 'MODEL'):
        raise ValueError('tool_step names a non-tool native step')
    native_session_id, step_index = entry['native_session_id'], row['step_index']
    hooks, results = _step_evidence(conn, sid)
    selected = _step_call(entry, hooks, results, bodies=True)
    store = identity(conn)
    return {
        'schema_version': 2, 'epoch': f'agy-rows/2:{store}:{sid}:{epoch}',
        'execution_id': fields[0], 'host_uuid': sid, 'execution_generation': fields[1],
        'uuid': str(uuid.uuid5(uuid.UUID(sid), canonical([native_session_id, step_index]))),
        'generation': entry['generation'], 'native_session_id': native_session_id,
        'step_index': step_index, 'time': _entry_stamp(entry),
        'recordSha256': row['cursor'].rsplit(':', 1)[-1],
        **selected,
    }


# @beacon[
#   id=opc@agy_inputs,
#   slice_labels=opc-claude-seats,opc-neon-host,
#   kind=ast,
#   comment=The accepted-input interval after seen through newest by the agy_receipts_by_acceptance index range, paged (after, limit): the pin's rows and complete flag; a missing or reversed boundary is incomplete. Needs no kept order (Conductor's ruling YBGCZ7); neither reconciles nor returns input text.,
# ]
def inputs_page(conn, execution_id, seen=None, newest=None, after=None, limit=LIST_LIMIT):
    """``inputs`` (§5.8): the interval after ``seen`` through ``newest`` in acceptance order, read by the receipt
    index range, ``{complete, inputs, has_more, next_after, version}``; the caller continues with ``after =
    next_after``. An unknown boundary, or ``newest`` before ``seen``, is incomplete, as the pin answers."""
    from .antigravity import host_id
    if type(limit) is not int or limit < 1:
        raise ValueError('inputs limit must be a positive integer')
    sid = host_id(execution_id)
    answer = {'complete': False, 'inputs': [], 'has_more': False, 'next_after': None, 'version': head(conn)}
    if _execution_fields(conn, sid) is None:
        return answer
    refuse_forgotten(conn, sid)
    low = _receipt_position(conn, sid, seen) if seen is not None else None
    high = _receipt_position(conn, sid, newest) if newest is not None else None
    if (seen is not None and low is None) or (newest is not None and high is None):
        return answer
    if low is not None and high is not None and high < low:
        return answer
    if after is not None:
        low = _receipt_position(conn, sid, after)
        if low is None:
            raise ValueError('inputs after names no receipt of this execution')
    receipts = _receipts_after(conn, sid, low, high, limit=limit + 1)
    more = len(receipts) > limit
    receipts = receipts[:limit]
    answer.update(complete=True, has_more=more, next_after=receipts[-1]['message_uuid'] if more else None, inputs=[
        {'id': row['message_uuid'], 'generation': row.get('generation'), 'accepted_at': row.get('accepted_at'),
         'status': row.get('status'), 'consumed': bool(row.get('consumed')), 'completed': bool(row.get('completed')),
         'stamp': copy.deepcopy(row.get('stamp')), 'read': bool(row.get('consumed'))}
        for row in receipts])
    return answer


# @beacon[
#   id=opc@agy_turn_reply,
#   slice_labels=opc-claude-seats,opc-manager,opc-neon-host,
#   kind=ast,
#   comment=A turn's assistant text from the kept order's range between its receipt's consumption step and min(next same-generation receipt's step, own_turn_stop_step + 1) (CF-32), serving both wire-completed turns and positively consumed own_turn_stopped Stop(fullyIdle=False) turns while keeping wire completed truthful and bounding replies even after a later wake turn; committed DONE planner rows of the receipt's generation only; order_pending until the first build; never observes, mutates a receipt or replays.,
# ]
def turn_reply_page(conn, execution_id, message_uuid=None):
    """One turn's assistant text (the pin's ``Runtime.turn_reply``), read by range: the next receipt of the
    same generation by the receipt index (bounded by ``own_turn_stop_step + 1`` when CF-32 stamped), then the
    order's identity range of that generation's native session from the consumption step to that bound, each row
    read by its key. Serves both wire-completed receipts and positively consumed ``own_turn_stopped`` receipts at
    ``Stop(fullyIdle=False)`` while keeping wire ``completed`` truthful."""
    from .antigravity import host_id
    sid = host_id(execution_id)
    fields = _execution_fields(conn, sid)
    if fields is None:
        return None
    refuse_forgotten(conn, sid)
    mid = message_uuid if message_uuid is not None else fields[2]
    if mid is None:
        return None
    if not isinstance(mid, str) or str(uuid.UUID(mid)) != mid:
        raise ValueError('message_uuid must be a canonical UUID')
    receipt = get(conn, 'receipt', sid, mid)
    if receipt is None:
        return None
    generation = receipt['generation']
    start_step = receipt.get('consumption_step')
    stop_reason = ((receipt.get('response') or {}).get('stopReason')
                   if isinstance(receipt.get('response'), dict) else None)
    wire_completed = bool(receipt.get('completed') and receipt.get('consumed') and receipt.get('responded'))
    own_stop_step = receipt.get('own_turn_stop_step')
    has_own_stop_step = (type(own_stop_step) is int and type(start_step) is int
                         and own_stop_step >= start_step)
    own_stopped = bool(receipt.get('own_turn_stopped') and receipt.get('consumed') and has_own_stop_step)
    if (not wire_completed and not own_stopped) or type(start_step) is not int:
        return {
            'execution_id': fields[0], 'generation': generation, 'message_uuid': mid,
            'completed': False, 'status': receipt.get('status'), 'stop_reason': stop_reason,
            'consumption_step': start_step if type(start_step) is int else None,
            'end_step': None, 'text': None, 'texts': [], 'steps': [],
            'source': 'committed native PLANNER_RESPONSE rows',
        }
    epoch = _kept_epoch(conn, sid)
    end_step = None
    following = _receipts_after(conn, sid, _receipt_position(conn, sid, mid), generation=generation, limit=1)
    if following:
        nxt = following[0]
        if type(nxt.get('consumption_step')) is int:
            end_step = nxt['consumption_step']
        elif type(nxt.get('native_before_step')) is int and nxt['native_before_step'] >= start_step:
            end_step = nxt['native_before_step'] + 1
    if has_own_stop_step:
        stop_bound = own_stop_step + 1
        end_step = stop_bound if end_step is None else min(end_step, stop_bound)
    # The receipt's generation's rows in the step range: one identity-index range per native session (a generation
    # observes one), the generation filtered before any body is read.
    sql = ('SELECT o.step_index, r.body FROM agy_event_order AS o LEFT JOIN agy_records AS r '
           "ON r.kind='native' AND r.host_uuid=o.host_uuid AND r.record_key=o.record_key "
           'WHERE o.host_uuid=? AND o.epoch=? AND o.native_session_id=? AND o.step_index>?'
           + (' AND o.step_index<?' if end_step is not None else '') + ' AND o.generation=? ORDER BY o.step_index')
    held = []
    for native in order_natives(conn, sid, epoch):
        held += _kept_rows(conn, sql, [sid, epoch, native, start_step,
                                       *([end_step] if end_step is not None else []), generation])
    planner_rows = [
        entry['normalized'] for _, entry in sorted(held, key=lambda item: item[0])
        if entry['normalized']['type'] == 'PLANNER_RESPONSE'
        and entry['normalized']['source'] == 'MODEL' and entry['normalized'].get('status') == 'DONE']
    steps = []
    for row in planner_rows:
        texts = [text for text in row.get('content_texts', []) if isinstance(text, str) and text]
        if texts:
            steps.append({'step_index': row['step_index'], 'cursor': row['cursor'],
                          'model': row.get('model'), 'texts': texts})
    result = {
        'execution_id': fields[0], 'generation': generation, 'message_uuid': mid,
        'completed': wire_completed, 'status': receipt.get('status'), 'stop_reason': stop_reason,
        'consumption_step': start_step,
        'end_step': steps[-1]['step_index'] if steps else None,
        'text': '\n'.join(steps[-1]['texts']) if steps else '',
        'texts': [text for step in steps for text in step['texts']], 'steps': steps,
        'source': 'committed native PLANNER_RESPONSE rows',
    }
    if own_stopped:
        result['own_turn_stopped'] = True
    if has_own_stop_step:
        result['own_turn_stop_step'] = own_stop_step
    return result


class StoredRecords:
    """The Neon records of one connection, shaped as the store a card computation reads (``agy_get``,
    ``agy_records``): the publisher's worker thread runs ``card_body`` over its own read-only connection with it."""

    def __init__(self, conn):
        self.db = conn

    def agy_get(self, kind, host_uuid, key=''):
        return get(self.db, kind, host_uuid, key)

    def agy_records(self, kind, host_uuid=None):
        return records(self.db, kind, host_uuid)


# ------------------------------------------------------------------------------------------------ the card

def _record_fields(record, *, occupied=None):
    """The card's fields that come from the execution record alone (cheap, no report)."""
    tasks = record.get('tasks') or {}
    items = tasks.get('items')
    return {**{key: record.get(key) for key in _RECORD_KEYS},
            'id': record['execution_id'], 'backend': 'antigravity', 'created': record.get('first_launched_at'),
            'labels': copy.deepcopy(record.get('labels') or {}), 'archived': False,
            'occupied': socket_occupied(record) if occupied is None else bool(occupied),
            'tasks': {'coverage': tasks.get('coverage', 'unknown'),
                      'count': len(items) if isinstance(items, list) else None},
            'pending_inputs': list(record.get('pending_inputs') or [])}


def _bounded(report):
    """A delivery report's scalar fields and id lists, each list capped at ID_LIST_CAP ids with its full length
    under ``<name>_count``; no per-result rows and no nested proof (§5.5)."""
    bounded = {}
    for key, value in report.items():
        if key == 'results':
            continue
        if isinstance(value, list):
            bounded[key], bounded[key + '_count'] = copy.deepcopy(value[:ID_LIST_CAP]), len(value)
        else:
            bounded[key] = copy.deepcopy(value)
    return bounded


# @beacon[
#   id=opc@agy_card,
#   slice_labels=opc-neon-host,opc-seat-lifecycle,
#   kind=ast,
#   comment=The one card function and the only writer of agy_cards.body, run by the publisher off the loop: record identity and occupancy, work_status and card1 from the same current-generation source and full delivery report, bounded delivery and context at publication, with card1.context the bounded public context record while the fat context report stays host-internal; never observes or runs for a read.,
# ]
def card_body(store_like, record):
    """One execution's card from its stored records (§5.5): today's card without ``version``, ``agy_version``,
    ``updated_at`` and ``recency`` (a read adds those from ``agy_versions``), plus ``delivery_report`` and
    ``context`` and ``card1``. The latter is ``card_writer.neon_card`` built from this record, its generation's
    stored source, the same full delivery report and the same context report as ``card1.context``. A pure function of
    the stored records, with the context report stamped with the publication's clock; no observation or
    reconciliation.

    ``context`` is ``context_report`` computed once here, off the loop, from the same stored records: the Conductor's
    ruling (DECISION [ap:MBACWL] item 1), a named deviation from §5.5/§5.6's "saved with the execution record", so
    the report never lags the boundary's own handling and its history-sized decode never runs on the loop. The fat
    report stays host-internal; only its bounded ``card1.context`` projection is public."""
    if getattr(_reading, 'depth', 0):
        READ_COUNTS['card_computes_on_read'] += 1  # §7 T3: computed under a read (never, by N1)
    if record.get('forgotten'):
        return tombstone_card(record)  # P4 N1.2: a tombstone's card reads no row its forget deletes
    from .agy_context import context_report
    from .agy_delivery import Delivery
    from .antigravity import work_status
    from .card_writer import neon_card
    delivery = Delivery(store_like, record, create=False)
    report = delivery.report()
    source = store_like.agy_get('source', record['host_uuid'], record['generation']) or {}
    if source.get('reconciled') is False:
        # A partial observation never reads settled (§5.6): the observer has not finished applying it.
        report.update(observation_pending=True, complete=False,
                      observation_reason=report.get('observation_reason') or 'native observation is not reconciled yet')
    status = work_status(record, report, source=source)
    ctx = context_report(store_like, record, delivery)
    return {**_record_fields(record), **status, 'busy': status['phase'] in ('starting', 'running'),
            'delivery': {**{key: report[key] for key in (
                'complete', 'required_incomplete', 'observation_pending', 'hook_coverage_known')},
                'incomplete_count': len(report['incomplete_result_ids']),
                'source': 'stored host delivery report'},
            'delivery_report': _bounded(report),
            'context': ctx,
            'card1': neon_card(record, source=source, delivery=report, context=ctx)}


# @beacon[
#   id=opc-neon-host@agy_reads.tombstone_card,
#   slice_labels=opc-neon-host,opc-stores,
#   kind=ast,
#   comment=Build a forgotten Neon execution's card from its tombstone record alone: record fields, archived, top-level forgotten {at, decider, pending} and forget_pending (History's prune completes on forgotten without pending), an unknown delivery report and context, and card1 with forgotten and the same honest unknown context; reads no row the forget deletes.,
# ]
def tombstone_card(record):
    """The card of a forgotten execution (P4 rev 2.7 §6.1 N1.2), from the tombstone record only, cheap enough for the
    forget's own transaction: today's fields with ``archived``, the tombstone's ``forgotten`` (with ``pending`` while
    the deleter runs) and ``forget_pending``, no delivery or context report, and ``card1`` with ``forgotten`` and an
    unknown context built from the same tombstone reason."""
    from .antigravity import work_status
    from .card_writer import neon_card
    forgotten = copy.deepcopy(record['forgotten'])
    reason = 'forgotten: this execution was forgotten; its stored rows are deleted and its tombstone remains'
    status = work_status(record, _NO_REPORT)
    status.update(delivery_attention=None, reasons=[reason])
    tomb_ctx = {'ok': False, 'reason': reason, 'generation': record.get('generation')}
    return {**_record_fields(record), **status, 'archived': True, 'busy': False,
            'delivery': {'complete': None, 'required_incomplete': None, 'observation_pending': None,
                         'hook_coverage_known': None, 'incomplete_count': None, 'source': 'stored host delivery report'},
            'delivery_report': {'complete': None, 'required_incomplete': None, 'incomplete_result_ids': [],
                                'incomplete_result_ids_count': 0, 'observation_pending': None,
                                'observation_reason': None, 'hook_coverage_known': None, 'reason': reason,
                                'total_results': None, 'states': {}, 'source': 'stored host delivery report'},
            'context': tomb_ctx,
            'forgotten': forgotten, 'forget_pending': bool(forgotten.get('pending')),
            'card1': neon_card(record, source={}, delivery=None, context=tomb_ctx)}


def _current_card1(conn, host_uuid):
    """``(card/1, record)`` when the execution's stored card is current (published, not ``writer.behind`` or stalled)
    and names the record's generation; else None. Read from the stored card only."""
    from session_card import from_neon_body
    answer = stored_card_answer(conn, 'agy-' + host_uuid)
    record = get(conn, 'execution', host_uuid)
    if answer is None or record is None or not isinstance(answer.get('card'), dict) or answer.get('card_pending'):
        return None  # no card published yet: nothing reads closed
    try:
        c1 = from_neon_body(answer['card'], version=answer['version'], card_version=answer['card_version'],
                            card_pending=False, store_identity=answer['store'])
    except ValueError:
        return None  # a card body card/1 cannot read is not proof
    if not isinstance(c1, dict) or c1.get('format') != 'card/1':
        return None
    writer = c1.get('writer') if isinstance(c1.get('writer'), dict) else {}
    if writer.get('behind') is True or writer.get('stalled') is True:
        return None
    if type(c1.get('generation')) is not int or c1['generation'] != record.get('generation'):
        return None
    return c1, record


def _absence_proved(c1):
    process = c1.get('process') if isinstance(c1.get('process'), dict) else {}
    close = c1.get('close') if isinstance(c1.get('close'), dict) else {}
    return (process.get('state') == 'absent' and process.get('absence_proved') is True
            and close.get('state') != 'closing')


def closed_with_proof(conn, host_uuid):
    """Seam 7 [binding] (P4 rev 2.7 §6.1): the execution's current ``card/1`` (not ``writer.behind`` or stalled) names
    its current generation, ``process.state == 'absent'`` with ``absence_proved``, and ``close.state`` is not
    ``closing``. Read from the stored card only, as History's ``_neon_closed_with_proof`` reads it."""
    current = _current_card1(conn, host_uuid)
    return current is not None and _absence_proved(current[0])


# ------------------------------------------------------------------- the closure point's read SQL (P4 §6.1 N1.1)

CLOSURE_KINDS = ('hook', 'hook_sha', 'batch', 'control')  # the kinds a generation closed with proof gives up
SETTLED_BATCH = ('delivered',)  # a batch Delivery.reconcile has nothing left to settle; every other state stays
SETTLED_CONTROL = ('responded',)  # an answered ACP request; a request with no response stays until the forget


# @beacon[
#   id=opc-neon-host@agy_reads.closure_bound,
#   slice_labels=opc-neon-host,opc-rows,opc-stores,
#   kind=ast,
#   comment=Compute a Neon execution's generation closure bound from its stored card only: a current card (published, not owed, not writer.behind or stalled) of generation G returns G when closed_with_proof holds and G-1 otherwise; a tombstone or non-current card returns None. Monotone as generations grow.,
# ]
def closure_bound(conn, host_uuid):
    """The closure point of one execution (P4 rev 2.8 §6.1 N1.1; seam 7 [binding]): ``(bound, record)``, where every
    generation at or below ``bound`` is closed with proof, or None. Read from the stored card only, and only while it
    is current and not owed: an owed card is never proof. The card's generation G is closed with proof when
    ``closed_with_proof`` reads it; a generation below G is closed with proof too. A tombstone answers None (its forget
    owns its rows)."""
    if card_owed(conn, host_uuid):
        return None
    current = _current_card1(conn, host_uuid)
    if current is None:
        return None
    c1, record = current
    if record.get('forgotten'):
        return None
    return (c1['generation'] if _absence_proved(c1) else c1['generation'] - 1), record


def closure_owner_after(conn, after):
    """The next execution (host_uuid above ``after``) holding a row of a kind the closure point retires, or None past
    the last: one primary-key seek per kind (``agy_records``' key is ``(kind, host_uuid, record_key)``)."""
    row = conn.execute('SELECT MIN(h) FROM (' + ' UNION ALL '.join(
        ['SELECT (SELECT host_uuid FROM agy_records WHERE kind=? AND host_uuid>? ORDER BY host_uuid LIMIT 1) AS h']
        * len(CLOSURE_KINDS)) + ')', [value for kind in CLOSURE_KINDS for value in (kind, after)]).fetchone()
    return row[0] if row else None


def closure_facts(conn, host_uuid):
    """What a quiet closure visit of one execution read: its record and records versions, its card's version and its
    owed mark. Equal facts, equal answer: none of them moves, no row of it became eligible."""
    row = conn.execute('SELECT v.version, v.records_version, c.version, b.card FROM agy_versions AS v '
                       'LEFT JOIN agy_cards AS c ON c.host_uuid=v.host_uuid '
                       'LEFT JOIN agy_backfill AS b ON b.host_uuid=v.host_uuid WHERE v.host_uuid=?',
                       (host_uuid,)).fetchone()
    return tuple(row) if row else None


def closure_head(conn):
    """``(head, owed cards)``: a record write moves the head and a card publication the owed count, so a whole quiet
    walk stays quiet while both hold."""
    return head(conn), conn.execute('SELECT COUNT(*) FROM agy_backfill WHERE card=0').fetchone()[0]


def closure_window(conn, kind, host_uuid, after, limit):
    """One bounded window of an execution's rows of one retired kind, in key order after ``after``: ``(record_key,
    generation, settled, callback_id)``, at most ``limit`` rows examined. The generation is the body's, a
    ``hook_sha`` row's from its key ``‹generation›:‹sha256›``; None when it has none (a permission control row).
    ``settled``: a batch in a settled state, a control row answered; hooks and their index rows always."""
    if kind not in CLOSURE_KINDS:
        raise ValueError('the closure point retires hook, hook_sha, batch and control rows only')
    if kind == 'hook_sha':
        columns = ("CASE WHEN instr(record_key, ':') > 1 THEN substr(record_key, 1, instr(record_key, ':') - 1) END, "
                   "1, json_extract(body,'$.callback_id')")
        args = ()
    elif kind == 'hook':
        columns, args = "json_extract(body,'$.generation'), 1, NULL", ()
    else:
        field, settled = ('$.state', SETTLED_BATCH) if kind == 'batch' else ('$.status', SETTLED_CONTROL)
        columns = (f"json_extract(body,'$.generation'), json_extract(body,'{field}') IN "
                   f"({','.join('?' * len(settled))}), NULL")
        args = settled
    rows = conn.execute(f'SELECT record_key, {columns} FROM agy_records WHERE kind=? AND host_uuid=? '
                        'AND record_key>? ORDER BY record_key LIMIT ?', (*args, kind, host_uuid, after, limit))
    window = []
    for key, generation, settled, callback_id in rows:
        if isinstance(generation, str):
            generation = int(generation) if generation.isdigit() else None
        window.append((key, generation if type(generation) is int else None, bool(settled), callback_id))
    return window


def record_generation(conn, kind, host_uuid, key):
    """One stored row's ``generation`` by its key, or None (absent, or no integer generation)."""
    row = conn.execute("SELECT json_extract(body,'$.generation') FROM agy_records WHERE kind=? AND host_uuid=? "
                       'AND record_key=?', (kind, host_uuid, str(key))).fetchone()
    return row[0] if row and type(row[0]) is int else None


def _card_context(record, card):
    """The context report a read answers: the stored card's, when it is this generation's; else ``card_pending``.
    A stale card's report is the last one published, stamped with its own ``as_of``."""
    context = (card or {}).get('context')
    if isinstance(context, dict) and context.get('generation') == record.get('generation'):
        return copy.deepcopy(context)
    return copy.deepcopy(CONTEXT_PENDING)


def _unsettled(record, card, reason):
    """The card a read answers while the stored one is stale or absent (§5.7): phase unknown, delivery.complete null,
    and the record-derived fields from the record. Never a computed card or report."""
    from .antigravity import terminal_error
    # A stale read has no phase to compute. Keep the legacy metadata without building a card on a read (P1 T3).
    error = terminal_error(record.get('terminal_error'))
    status = {'phase': 'unknown', 'delivery_attention': None, 'terminal_error': error, 'reasons': [reason],
              'ready': bool(record.get('setup_complete') and record.get('choices', {}).get('verified') and
                            record.get('owner') == 'owned' and record.get('durability') == 'verified' and not error)}
    summary = dict((card or {}).get('delivery') or {'required_incomplete': None, 'observation_pending': None,
                                                     'hook_coverage_known': None, 'incomplete_count': None,
                                                     'source': 'stored host delivery report'})
    summary['complete'] = None
    report = dict((card or {}).get('delivery_report') or {
        'required_incomplete': None, 'incomplete_result_ids': [], 'incomplete_result_ids_count': None,
        'observation_pending': None, 'observation_reason': None, 'hook_coverage_known': None,
        'reason': reason, 'total_results': None, 'states': {}, 'source': 'stored host delivery report'})
    report['complete'] = None
    return {**_record_fields(record, occupied=True), **status, 'busy': False, 'delivery': summary, 'delivery_report': report,
            'context': _card_context(record, card), 'card_pending': card is None}


def card_row(conn, record, version, updated_at):
    """One changes/select/list row: the stored card at the record's version, or the unsettled card, with the four
    version fields and ``card_version``."""
    card_version, card = stored_card(conn, record['host_uuid'])
    if card is not None and card_version == version:
        row = card
    else:
        row = _unsettled(record, card, CARD_STALE if card is not None else CARD_PENDING)
    moments = [value for value in (record.get('first_launched_at'), record.get('last_input_at'), updated_at)
               if type(value) in (int, float)]
    row.update(version=version, agy_version=version, updated_at=updated_at,
               recency=max(moments) if moments else None, card_version=card_version)
    return row


# ------------------------------------------------------------------------------------------ the stored state

# @beacon[
#   id=opc-neon-host@agy_reads.stored_state,
#   slice_labels=opc-neon-host,opc-seat-lifecycle,
#   kind=ast,
#   comment=state from the stored record, card and one receipt; no observation,
# ]
def stored_state(conn, execution_id):
    """``state`` from stored data alone (§5.5): the record without ``system_prompt``, the last input's result
    boundary from that one receipt, ``delivery`` from the stored card's delivery report, the card's ``work_status``
    fields (computed when the card was written), ``pending_message_uuids``, the stored ``context`` report, ``work``
    and ``usage``; plus ``version`` and ``card_version``. A stale or absent card answers ``phase: unknown`` with
    ``card_stale`` or ``card_pending`` and ``delivery.complete: null`` (§5.7). None for an unknown execution."""
    from .antigravity import host_id
    sid = host_id(execution_id)
    record = get(conn, 'execution', sid)
    if record is None:
        return None
    version, _ = version_of(conn, sid)
    card_version, card = stored_card(conn, sid)
    last_mid = record.get('last_input_uuid')
    last_receipt = get(conn, 'receipt', sid, last_mid) if last_mid else None
    if card is None or card_version != version:
        card = _unsettled(record, card, CARD_STALE if card is not None else CARD_PENDING)
    answer = copy.deepcopy(record)
    answer.pop('system_prompt', None)
    if last_receipt and isinstance(last_receipt.get('result_boundary'), dict):
        answer['last_input_result_boundary'] = copy.deepcopy(last_receipt['result_boundary'])
    answer['delivery'] = card['delivery_report']
    projected = {key: card[key] for key in ('phase', 'delivery_attention', 'terminal_error', 'reasons', 'ready')}
    # terminal_error's accepted additive correction is the only new state field shape.
    answer.update({key: value for key, value in projected.items()
                   if key != 'terminal_error' or 'terminal_error' in record})
    answer['pending_message_uuids'] = list(record.get('pending_inputs') or [])
    answer['context'] = card['context']
    answer['work'] = {key: record.get(key) for key in (
        'own_turn', 'tasks', 'wake_pending', 'fully_idle', 'active_response', 'owner', 'terminal_error')}
    answer['work']['pending_message_uuids'] = answer['pending_message_uuids']
    answer['work']['terminal_error'] = projected['terminal_error']
    answer['usage'] = {key: answer['context'].get(key) for key in (
        'input_tokens', 'cache_read_tokens', 'output_tokens', 'invocation', 'as_of', 'age_seconds')}
    answer['usage'].update(scope='one previous completed native invocation; not a sum or bill',
                           qualified=answer['context']['ok'],
                           native_prompt_aggregate=record.get('native_prompt_usage'))
    answer.update(version=version, card_version=card_version)
    if card.get('card_pending'):
        answer['card_pending'] = True
    return answer


def stored_card_answer(conn, execution_id):
    """``card`` (§5.3; seam 2's ``card(session)``): the execution's ``agy_cards.body`` exactly as the publisher wrote
    it, with the record's ``version`` and ``updated_at``, the card's ``card_version`` (equal means current, §5.7) and
    the store's identity; before its first publication ``card: None`` with ``card_pending: True``; None for an
    execution the host does not hold. The caller judges currency (``session_card.from_neon_body``); nothing here is
    computed."""
    from .antigravity import host_id
    sid = host_id(execution_id)
    version, updated_at = version_of(conn, sid)
    if version is None:
        return None
    card_version, body = stored_card(conn, sid)
    answer = {'card': body, 'version': version, 'card_version': card_version, 'updated_at': updated_at,
              'store': identity(conn)}
    if body is None:
        answer['card_pending'] = True
    return answer


# ------------------------------------------------------------------------------------------ the stored delivery

# @beacon[
#   id=opc-neon-host@agy_reads.delivery_page,
#   slice_labels=opc-neon-host,
#   kind=ast,
#   comment=One execution's stored delivery results by primary-key range in result_id order ({result_id, required, state, proof} as stored), paged at most 100 rows and 1 MiB with at least one row; None for an unknown execution; refuses limit > 100 with limit_too_large; never observes or computes a report.,
# ]
def delivery_page(conn, execution_id, after=None, limit=None):
    """``delivery`` (§5.8, rev 13): one page of one execution's stored ``result`` records in ``result_id``
    (``record_key``) order, each ``{result_id, required, state, proof}`` as stored. One primary-key range over
    ``agy_records``; at most ``limit`` (100, else ``limit_too_large``) rows and 1 MiB, at least one row;
    ``{results, has_more, next_after, version}``; None for an execution the host does not hold. Never runs
    ``Delivery.report``, computes a card or observes (N1, §5.7)."""
    from .antigravity import host_id
    if after is not None and not isinstance(after, str):
        raise ValueError('after is the next_after result_id of the previous delivery page')
    if limit is None:
        limit = DELIVERY_LIMIT
    elif type(limit) is not int or limit < 1:
        raise ValueError('limit is a positive integer')
    elif limit > DELIVERY_LIMIT:
        raise coded(ValueError(f'delivery limit is at most {DELIVERY_LIMIT}: page with the cursor'), LIMIT_TOO_LARGE)
    sid = host_id(execution_id)
    if version_of(conn, sid)[0] is None:
        return None
    past, args = ('', ()) if after is None else (' AND record_key>?', (after,))
    rows = conn.execute(f"SELECT record_key, body FROM agy_records WHERE kind='result' AND host_uuid=?{past} "
                        'ORDER BY record_key LIMIT ?', (sid, *args, limit + 1)).fetchall()

    def project(row):
        key, text = row
        body = json.loads(text)
        return {'result_id': body.get('result_id', key), 'required': body.get('required'),
                'state': body.get('state'), 'proof': body.get('proof')}

    page, more = _page(rows, project, limit)
    return {'results': page, 'has_more': more,
            'next_after': page[-1]['result_id'] if more else None, 'version': head(conn)}


# ------------------------------------------------------------------------------------------ the stored original

# @beacon[
#   id=opc-neon-host@agy_reads.export_original_page,
#   slice_labels=opc-neon-host,
#   kind=ast,
#   comment=One execution's stored original, paged: agy_records by key and agy_events by seq under one cut, nothing derived; History's full original reads it,
# ]
def export_original_page(conn, execution_id, part, after=None, limit=None):
    """``export_original`` (§5.3, rev 13): one page of one execution's stored rows, read-only, nothing derived.
    ``part`` ``records``: its ``agy_records`` rows in ``(kind, record_key)`` order, each ``{kind, record_key, body}``
    with the body as stored, ``next_after`` ``[kind, record_key]``, and on the first page ``record``, the execution
    record whole. ``part`` ``events``: its ``agy_events`` rows in ``seq`` order, each ``{seq, generation, time, kind,
    body}``, ``next_after`` the last ``seq``. Every page carries ``cut`` (``records_version`` and the largest event
    ``seq``, read in this page's read transaction): the pages are one original only when every cut is equal. At most
    ``limit`` (200) rows and 1 MiB, at least one row. None for an execution the host does not hold."""
    from .antigravity import host_id
    sid = host_id(execution_id)
    if part not in ('records', 'events'):
        raise ValueError("export_original part is 'records' or 'events'")
    limit = _limit(limit)
    held = conn.execute('SELECT records_version FROM agy_versions WHERE host_uuid=?', (sid,)).fetchone()
    if held is None:
        return None
    cut = {'records_version': held[0], 'events_through': conn.execute(
        'SELECT COALESCE(MAX(seq), 0) FROM agy_events WHERE host_uuid=?', (sid,)).fetchone()[0]}
    answer = {'execution_id': 'agy-' + sid, 'part': part}
    if part == 'records':
        if after is not None and not (isinstance(after, list) and len(after) == 2
                                      and all(isinstance(value, str) for value in after)):
            raise ValueError('after is the next_after [kind, record_key] of the previous records page')
        past, args = ('', ()) if after is None else (' AND (kind, record_key) > (?, ?)', tuple(after))
        rows = conn.execute(f'SELECT kind, record_key, body FROM agy_records WHERE host_uuid=?{past} '
                            'ORDER BY kind, record_key LIMIT ?', (sid, *args, limit + 1)).fetchall()
        page, more = _page(rows, lambda row: {'kind': row[0], 'record_key': row[1],
                                                     'body': json.loads(row[2])}, limit)
        answer.update(rows=page, has_more=more,
                      next_after=[page[-1]['kind'], page[-1]['record_key']] if more else None, cut=cut)
        if after is None:
            answer['record'] = get(conn, 'execution', sid)
        return answer
    if after is not None and type(after) is not int:
        raise ValueError('after is the next_after seq of the previous events page')
    rows = conn.execute('SELECT seq, generation, time, kind, body FROM agy_events WHERE host_uuid=? AND seq>? '
                        'ORDER BY seq LIMIT ?', (sid, after or 0, limit + 1)).fetchall()
    page, more = _page(rows, lambda row: {'seq': row[0], 'generation': row[1], 'time': row[2],
                                                 'kind': row[3], 'body': json.loads(row[4])}, limit)
    answer.update(rows=page, has_more=more, next_after=page[-1]['seq'] if more else None, cut=cut)
    return answer


# -------------------------------------------------------------------------------------------------- the answer

def _encoded(row):
    """A row's bytes in the reply, encoded as ``wire.write_packet`` encodes the whole reply."""
    return len(json.dumps(row, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))


def _writer_bytes(row):
    """Worst-case bytes ``reader.decorate_writer`` adds to one row carrying a dict ``card1``."""
    return _CARD1_WRITER_BYTES if isinstance(row, dict) and isinstance(row.get('card1'), dict) else 0


def _page(entries, build, limit, *, budget=PAGE_BYTES, writer_rows=False):
    """§5.8's bound on a multi-row page: rows built from ``entries`` in order (``build`` answers None for an entry that
    names no row), at most ``limit`` of them and ``budget`` of encoded rows (reserving ``reader.decorate_writer``
    per-row overhead when ``writer_rows`` is true), at least one (a row larger than the bound is a page by itself,
    whole). Answers the rows and whether entries remain after them."""
    rows, size = [], 0
    for entry in entries:
        if len(rows) >= limit:
            return rows, True
        row = build(entry)
        if row is None:
            continue
        size += _encoded(row) + (_writer_bytes(row) if writer_rows else 0) + 1
        if rows and size > budget:
            return rows, True
        rows.append(row)
    return rows, False


def _hosts(ids, name):
    """The host_uuids an ``execution_ids`` (or ``ids``) list names, in host_uuid order; an entry that is not an exact
    agy- id names no execution."""
    from .antigravity import host_id
    if not isinstance(ids, list):
        raise ValueError(f'{name} is a list of exact agy- execution ids')
    wanted = set()
    for execution_id in ids:
        try:
            wanted.add(host_id(execution_id))
        except ValueError:
            pass  # not an exact agy- id, so it names no execution
    return sorted(wanted)


def _bounds(params):
    """§5.3's limits, for every stored operation: ``limit`` at most 200 and at most 200 ``execution_ids`` (or
    ``ids``), else ``limit_too_large``. Never a cap on what a single record holds."""
    limit = params.get('limit')
    if type(limit) is int and limit > LIST_LIMIT:
        raise coded(ValueError(f'limit is at most {LIST_LIMIT}: page with the cursor'), LIMIT_TOO_LARGE)
    for name in ('execution_ids', 'ids'):
        ids = params.get(name)
        if isinstance(ids, list) and len(ids) > LIST_LIMIT:
            raise coded(ValueError(f'name at most {LIST_LIMIT} {name}'), LIMIT_TOO_LARGE)


def _limit(limit):
    if limit is None:
        return LIST_LIMIT
    if type(limit) is not int or limit < 1:
        raise ValueError('limit is a positive integer')
    return limit


def hold_term(hold_ms):
    """A ``changes`` request's ``hold_ms`` (§5.8): 0 to 30,000 ms; the Reader front holds it, every other path answers
    at once."""
    if hold_ms is None:
        return 0
    if type(hold_ms) is not int or not 0 <= hold_ms <= HOLD_MS_MAX:
        raise ValueError(f'hold_ms is 0 to {HOLD_MS_MAX} milliseconds')
    return hold_ms


def _changes(conn, since=0, limit=None, ids=None, hold_ms=None):
    """``changes``: cards in (version, host_uuid) order after ``since``, at most ``limit`` and 1 MiB; ``has_more`` with
    the last row's version, else complete through the store's version in this read (§5.8). ``ids`` restricts it."""
    hold_term(hold_ms)
    entries, more = versions_page(conn, since, _limit(limit), None if ids is None else _hosts(ids, 'ids'))
    rows, cut = _page(entries, lambda entry: card_row(conn, json.loads(entry[0]), entry[1], entry[2]),
                      len(entries), budget=PAGE_BYTES - _WRITER_BYTES, writer_rows=True)
    more = more or cut  # the row bound, or the byte bound before it
    return {'store': identity(conn), 'version': rows[-1]['version'] if more else head(conn), 'has_more': more,
            'rows': rows}


def _select(conn, by, value, after=None, limit=None):
    """``select``: matching cards in host_uuid order after ``after``, at most ``limit`` (200) and 1 MiB, with
    ``has_more`` and ``next_after`` (§5.8); there is no unpaged form."""
    limit = _limit(limit)
    entries = selected(conn, by, value, after, limit)
    rows, more = _page(entries, lambda entry: card_row(conn, json.loads(entry[0]), entry[1], entry[2]),
                       limit, writer_rows=True)
    return {'store': identity(conn), 'rows': rows, 'has_more': more,
            'next_after': rows[-1]['host_uuid'] if more else None, 'version': head(conn)}


def _listed(conn, execution_ids=None, socket=None, after=None, limit=None):
    """``list``: only by filter, never every execution (N7). Ids by key, socket by its index; each row the stored
    ``state``, in host_uuid order after ``after``, at most ``limit`` (200) and 1 MiB, with ``has_more`` and
    ``next_after`` (§5.8); neither filter is refused ``unfiltered_list``."""
    if execution_ids is None and socket is None:
        raise coded(ValueError('an unfiltered Antigravity list is refused: name execution_ids or a socket, '
                               'or page changes'), UNFILTERED_LIST)
    if after is not None and not isinstance(after, str):
        raise ValueError('after is the next_after of the previous page')
    limit = _limit(limit)
    wanted = None if execution_ids is None else _hosts(execution_ids, 'execution_ids')
    if socket is not None:
        members = socket_members(conn, socket)
        wanted = members if wanted is None else sorted(set(wanted) & set(members))
    rows, more = _page([sid for sid in wanted if after is None or sid > after],
                       lambda sid: stored_state(conn, 'agy-' + sid), limit, writer_rows=True)
    return {'rows': rows, 'has_more': more, 'next_after': rows[-1]['host_uuid'] if more else None,
            'version': head(conn)}


def _context(conn, execution_id, generation, **_):
    """``context`` from any caller but the generation's own helper: the stored card's report, never an observation
    or a computed report; ``card_pending`` until this generation's card is published."""
    from .antigravity import host_id
    sid = host_id(execution_id)
    record = get(conn, 'execution', sid)
    if record is None or type(generation) is not int or generation != record['generation']:
        raise ValueError('Antigravity context names no current generation')
    return _card_context(record, stored_card(conn, sid)[1])


# @beacon[
#   id=opc-neon-host@agy_reads.answer,
#   slice_labels=opc-neon-host,opc-host-core,
#   kind=ast,
#   comment=The one answer for every stored Neon operation (including v2 events, tool_step and delivery), on the Reader or the core: never writes, never computes a card or delivery report, refuses an unfiltered list, bounds pages by rows and bytes (limit and id lists at most 200, delivery limit at most 100, else limit_too_large; multi-row pages under 1 MiB after Reader writer decoration with at least one row; one record whole); a stale or absent card answers phase unknown,
# ]
def answer(conn, operation, **params):
    """The one answer for a stored Neon operation over ``conn`` (the core's connection, or a Reader worker's
    read-only one, in its one read transaction): ``state``, ``card``, ``list``, ``changes``, ``select``,
    ``receipt``, ``resolve``, ``delivery``, ``export_original``, unbound ``context`` and the kept-order reads
    ``inputs``, ``events``, ``tool_step`` and ``turn_reply``, from stored rows: never a write, an observation, a
    card or a report computation, or a sort of an execution's history. ``limit`` and the id lists are bounded
    (§5.3, §5.8); multi-row pages by rows and bytes (§5.8)."""
    _reading.depth = getattr(_reading, 'depth', 0) + 1  # card_body counts a card computed under it (§7 T3)
    try:
        _bounds(params)
        if operation == 'events':
            page = events_page(conn, **params)
            if page is not None:  # §5.8's byte rule: an events page stops before 1 MiB, with at least one row
                rows, cut = _page(page['rows'], lambda row: row, len(page['rows']))
                if cut:
                    page.update(rows=rows, has_more=True, next_offset=page['offset'] + len(rows))
            return page
        if operation == 'tool_step':
            return tool_step_read(conn, **params)
        if operation == 'inputs':
            return inputs_page(conn, **params)
        if operation == 'turn_reply':
            return turn_reply_page(conn, **params)
        if operation == 'state':
            return stored_state(conn, params['execution_id'])
        if operation == 'list':
            return _listed(conn, **params)
        if operation == 'changes':
            return _changes(conn, **params)
        if operation == 'select':
            return _select(conn, **params)
        if operation == 'context':
            return _context(conn, **params)
        if operation == 'card':
            return stored_card_answer(conn, params['execution_id'])
        if operation == 'resolve':
            return resolve(conn, params['prefix'])
        if operation == 'delivery':
            return delivery_page(conn, **params)
        if operation == 'export_original':
            return export_original_page(conn, **params)
        if operation == 'receipt':
            from .antigravity import host_id
            return get(conn, 'receipt', host_id(params['execution_id']), params['message_uuid'])
        raise ValueError('not a stored Antigravity read')
    finally:
        _reading.depth -= 1
