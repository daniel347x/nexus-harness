"""Stored Neon reads: part 1 of the destination build, the host read path ([ap:NQ6Z23] §5.5, §5.7; N1–N3).

One card function (``card_body``, the only writer of ``agy_cards.body``, run by the card publisher off the loop), the
stored ``state`` (``stored_state``), the one answer for every stored operation (``answer``), and every Neon read SQL
statement (N3): ``Store``'s Neon read methods are one-line delegates to these. Nothing here writes, observes a
transcript, reconciles or computes a card or a delivery report for a read (N1). The caller's connection gives the one
read transaction: on the core nothing commits between these statements; a read-only connection wraps its call.
"""
import copy
import json
import re

from .catalog.rules import socket_core
from .errors import LIMIT_TOO_LARGE, UNFILTERED_LIST, coded

LIST_LIMIT = 200  # rows one filtered `list` answers (§5.3); more is refused, never cropped
ID_LIST_CAP = 200  # ids a stored delivery report keeps per list, its full length under <name>_count (§5.5)
CARD_PENDING, CARD_STALE = 'card_pending', 'card_stale'
CONTEXT_PENDING = {'ok': False, 'reason': 'card_pending: the context report is published with the card'}
OPERATIONS = ('state', 'list', 'changes', 'select', 'context', 'card', 'resolve', 'export_original')
EXPORT_LIMIT = 200       # rows an export_original page holds at most (§5.3)
EXPORT_BYTES = (1 << 20) - 4096  # §5.8's byte rule for its pages: under 1 MiB with its envelope, at least one row
PREFIX_AMBIGUOUS, PREFIX_NOT_FOUND = 'prefix_ambiguous', 'prefix_not_found'  # `resolve`'s codes (§5.3)
_PREFIX = re.compile(r'[0-9a-f]{8,32}')
_UUID_GROUPS = (8, 4, 4, 4, 12)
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


def versions_page(conn, since=0, limit=200):
    """One indexed page of changed executions, by (version, host_uuid): ``(entries, more)``, each entry
    ``{record, version, updated_at}``."""
    if type(since) is not int or since < 0:
        raise ValueError('since is a nonnegative Antigravity version')
    if type(limit) is not int or limit < 1:
        raise ValueError('limit is a positive integer')
    rows = conn.execute(
        "SELECT r.body, v.version, v.updated_at FROM agy_versions AS v INDEXED BY agy_versions_by_version "
        "CROSS JOIN agy_records AS r ON r.host_uuid=v.host_uuid AND r.kind='execution' AND r.record_key='' "
        'WHERE v.version>? ORDER BY v.version,v.host_uuid LIMIT ?', (since, limit + 1)).fetchall()
    entries = [{'record': json.loads(row[0]), 'version': row[1], 'updated_at': row[2]} for row in rows[:limit]]
    return entries, len(rows) > limit


def selected(conn, by, value):
    """Executions by indexed stored role or launch identity: program and parent verbatim, socket by Catalog
    normalization, execution_id by key. Entries ``{record, version, updated_at}`` in host_uuid order."""
    if by not in ('role', 'program', 'socket', 'parent', 'execution_id'):
        raise ValueError('select is by role, program, socket, parent or execution_id')
    if not isinstance(value, str):
        raise ValueError('select value is text')
    if by == 'role':
        rows = conn.execute(
            "SELECT r.body, v.version, v.updated_at FROM agy_records AS r INDEXED BY agy_records_by_role "
            "JOIN agy_versions AS v ON v.host_uuid=r.host_uuid "
            "WHERE r.kind='execution' AND r.record_key='' AND json_extract(r.body,'$.role')=? "
            'ORDER BY r.host_uuid', (value,)).fetchall()
        return [{'record': json.loads(row[0]), 'version': row[1], 'updated_at': row[2]} for row in rows]
    if by == 'execution_id':
        from .antigravity import host_id
        column, key = 'host_uuid', host_id(value)
    else:
        column, key = by, socket_core(value) if by == 'socket' else value
    index = '' if by == 'execution_id' else f' INDEXED BY agy_versions_by_{by}'
    rows = conn.execute(
        f"SELECT r.body, v.version, v.updated_at FROM agy_versions AS v{index} "
        "CROSS JOIN agy_records AS r ON r.host_uuid=v.host_uuid AND r.kind='execution' AND r.record_key='' "
        f'WHERE v.{column}=? ORDER BY v.host_uuid', (key,)).fetchall()
    return [{'record': json.loads(row[0]), 'version': row[1], 'updated_at': row[2]} for row in rows]


def socket_members(conn, socket):
    """The host_uuids on one socket, by the agy_versions_by_socket index and Catalog normalization."""
    if not isinstance(socket, str):
        raise ValueError('select value is text')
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
    """``resolve`` (§5.3): the one execution whose host UUID starts with ``prefix`` (8 to 32 lowercase hex, dashes
    ignored), read by the ``agy_versions`` primary-key range ``[P, P_next)`` with P the prefix re-dashed to UUID form,
    ``LIMIT 2``: ``{execution_id}``, else ``prefix_ambiguous`` or ``prefix_not_found``. Never an inventory walk."""
    flat = prefix.replace('-', '') if isinstance(prefix, str) else None
    if flat is None or not _PREFIX.fullmatch(flat):
        raise ValueError('resolve takes a prefix of 8 to 32 lowercase hex digits (dashes ignored)')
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
    """Executions whose card is marked for publication (``agy_backfill.card = 0``), newest write first."""
    rows = conn.execute(
        'SELECT b.host_uuid FROM agy_backfill AS b JOIN agy_versions AS v ON v.host_uuid=b.host_uuid '
        'WHERE b.card=0 ORDER BY v.updated_at IS NULL, v.updated_at DESC, b.host_uuid LIMIT ?',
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

def _record_fields(record):
    """The card's fields that come from the execution record alone (cheap, no report)."""
    from oc_agy import socket_occupied
    tasks = record.get('tasks') or {}
    items = tasks.get('items')
    return {**{key: record.get(key) for key in _RECORD_KEYS},
            'id': record['execution_id'], 'backend': 'antigravity', 'created': record.get('first_launched_at'),
            'labels': copy.deepcopy(record.get('labels') or {}), 'archived': False,
            'occupied': socket_occupied(record),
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
#   comment=The one card function and the only writer of agy_cards.body, run by the publisher off the loop: record identity and occupancy, today's work_status and bounded delivery report, context at publication, and card1 from neon_card using the current generation's stored source and the same full report; never observes or runs for a read.,
# ]
def card_body(store_like, record):
    """One execution's card from its stored records (§5.5): today's card without ``version``, ``agy_version``,
    ``updated_at`` and ``recency`` (a read adds those from ``agy_versions``), plus ``delivery_report`` and
    ``context`` and ``card1``. The latter is ``card_writer.neon_card`` built from this record, its generation's
    stored source and the same full delivery report. A pure function of the stored records, with the context report
    stamped with the publication's clock; no observation or reconciliation.

    ``context`` is ``context_report`` computed here, off the loop, from the same stored records: the Conductor's
    ruling (DECISION [ap:MBACWL] item 1), a named deviation from §5.5/§5.6's "saved with the execution record", so
    the report never lags the boundary's own handling and its history-sized decode never runs on the loop."""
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
    status = work_status(record, report)
    return {**_record_fields(record), **status, 'busy': status['phase'] in ('starting', 'running'),
            'delivery': {**{key: report[key] for key in (
                'complete', 'required_incomplete', 'observation_pending', 'hook_coverage_known')},
                'incomplete_count': len(report['incomplete_result_ids']),
                'source': 'stored host delivery report'},
            'delivery_report': _bounded(report),
            'context': context_report(store_like, record, delivery),
            'card1': neon_card(record, source=source, delivery=report)}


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
    from .antigravity import work_status
    status = work_status(record, _NO_REPORT)
    status.update(phase='unknown', delivery_attention=None, reasons=[reason])
    summary = dict((card or {}).get('delivery') or {'required_incomplete': None, 'observation_pending': None,
                                                     'hook_coverage_known': None, 'incomplete_count': None,
                                                     'source': 'stored host delivery report'})
    summary['complete'] = None
    report = dict((card or {}).get('delivery_report') or {
        'required_incomplete': None, 'incomplete_result_ids': [], 'incomplete_result_ids_count': None,
        'observation_pending': None, 'observation_reason': None, 'hook_coverage_known': None,
        'reason': reason, 'total_results': None, 'states': {}, 'source': 'stored host delivery report'})
    report['complete'] = None
    return {**_record_fields(record), **status, 'busy': False, 'delivery': summary, 'delivery_report': report,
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


# ------------------------------------------------------------------------------------------ the stored original

def _export_rows(rows, build, limit):
    """At most ``limit`` rows and ``EXPORT_BYTES`` of their encoded bytes, at least one (a larger row is a page by
    itself, whole): the rows and whether more remain."""
    page, size = [], 0
    for row in rows[:limit]:
        built = build(row)
        size += len(json.dumps(built, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 1
        if page and size > EXPORT_BYTES:
            return page, True
        page.append(built)
    return page, len(rows) > len(page)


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
    limit = EXPORT_LIMIT if limit is None else limit
    if type(limit) is not int or limit < 1:
        raise ValueError('limit is a positive integer')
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
        page, more = _export_rows(rows, lambda row: {'kind': row[0], 'record_key': row[1],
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
    page, more = _export_rows(rows, lambda row: {'seq': row[0], 'generation': row[1], 'time': row[2],
                                                 'kind': row[3], 'body': json.loads(row[4])}, limit)
    answer.update(rows=page, has_more=more, next_after=page[-1]['seq'] if more else None, cut=cut)
    return answer


# -------------------------------------------------------------------------------------------------- the answer

def _listed(conn, execution_ids=None, socket=None, **_):
    """``list``: only by filter, never every execution (N7). Ids by key, socket by its index; at most LIST_LIMIT
    rows, each the stored ``state``; more is refused ``limit_too_large``, neither filter ``unfiltered_list``."""
    if execution_ids is None and socket is None:
        raise coded(ValueError('an unfiltered Antigravity list is refused: name execution_ids or a socket, '
                               'or page changes'), UNFILTERED_LIST)
    wanted = None
    if execution_ids is not None:
        from .antigravity import host_id
        if not isinstance(execution_ids, list):
            raise ValueError('execution_ids is a list of exact agy- execution ids')
        if len(execution_ids) > LIST_LIMIT:
            raise coded(ValueError(f'list names at most {LIST_LIMIT} execution_ids'), LIMIT_TOO_LARGE)
        wanted = set()
        for execution_id in execution_ids:
            try:
                wanted.add(host_id(execution_id))
            except ValueError:
                pass  # not an exact agy- id, so it names no execution
    if socket is not None:
        members = set(socket_members(conn, socket))
        wanted = members if wanted is None else wanted & members
        if len(wanted) > LIST_LIMIT:
            raise coded(ValueError(f'socket {socket!r} holds more than {LIST_LIMIT} executions'), LIMIT_TOO_LARGE)
    rows = []
    for sid in sorted(wanted):
        state = stored_state(conn, 'agy-' + sid)
        if state is not None:
            rows.append(state)
    return rows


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
#   comment=The one answer for every stored Neon operation (state, card, list, changes, select, resolve, unbound context), on the core until the Reader routes it: today's reply shapes from stored rows; never writes, never computes a card or report, refuses an unfiltered list; a stale or absent card answers phase unknown,
# ]
def answer(conn, operation, **params):
    """The one answer for a stored Neon operation (``state``, ``card``, ``list``, ``changes``, ``select``,
    ``resolve``, unbound ``context``) over ``conn``, today's reply shapes from stored rows: never a write, an observation, a card or a
    report computation."""
    if operation == 'state':
        return stored_state(conn, params['execution_id'])
    if operation == 'list':
        return _listed(conn, **params)
    if operation == 'changes':
        entries, more = versions_page(conn, params.get('since', 0), params.get('limit', 200))
        return {'store': identity(conn), 'version': entries[-1]['version'] if more else head(conn),
                'has_more': more, 'rows': [card_row(conn, **entry) for entry in entries]}
    if operation == 'select':
        return {'store': identity(conn),
                'rows': [card_row(conn, **entry) for entry in selected(conn, params['by'], params['value'])]}
    if operation == 'context':
        return _context(conn, **params)
    if operation == 'card':
        return stored_card_answer(conn, params['execution_id'])
    if operation == 'resolve':
        return resolve(conn, params['prefix'])
    if operation == 'export_original':
        if type(params.get('limit')) is int and params['limit'] > EXPORT_LIMIT:
            raise coded(ValueError(f'limit is at most {EXPORT_LIMIT}: page with next_after'), LIMIT_TOO_LARGE)
        return export_original_page(conn, **params)
    raise ValueError('not a stored Antigravity read')
