"""The six questions (contract rev 1 [ap:HHYXMF] §4), each answered from its named index, never by a scan.

Pure functions of one connection (no awaits, no writes). Every answer carries ``version`` (the store's card change
number) and ``store`` (the Catalog's opaque token: a dropped or rebuilt Catalog has a new one, so a follower resyncs,
[ap:BQKQDF] item 42). Rows come as ``card`` (the body, default), ``summary`` (today's ``list summary`` row) or
``record`` (today's row: ``state``'s for ``session``, ``list``'s elsewhere); pages are ordered by sid with an opaque
cursor, at most 100 rows (500 cards). A parameter not listed, a missing required one, a malformed value, or two keys
where one is asked for is refused (``QuestionRefused``); so is a question no index answers.
"""
import base64
import hashlib
import json
import math

from . import rules, v1

QUESTIONS = ('session', 'live', 'inventory', 'changes', 'quota', 'seat_facts')
FIELDS = ('card', 'summary', 'record')
INVENTORY_KEYS = ('role', 'program', 'socket', 'parent', 'launched_by', 'title', 'ids', 'prefix', 'window', 'all',
                  'fault')
CHANGE_KEYS = ('role', 'program', 'socket', 'parent', 'ids')
SESSION_INCLUDES = ('recovery', 'last_receipt', 'synthetic')
PAGE = {'card': 500, 'summary': 100, 'record': 100}
QUOTA_FIELDS = ('execution_id', 'native_uuid', 'generation', 'state', 'archived', 'account', 'credential_binding',
                'last_rate_limit_info', 'last_rate_limit_at', 'last_rate_limit_cursor', 'last_rate_limit_account',
                'last_rate_limit_generation')
"""Every field oc_backend.quota_snapshot, _annual_quota_snapshot, annual_meter_binding and _annual_failure read."""
_INDEX = {'role': 'cards_by_role', 'program': 'cards_by_program', 'socket': 'cards_by_socket',
          'parent': 'cards_by_parent', 'launched_by': 'cards_by_launched_by'}


def _refuse(message):
    from . import QuestionRefused
    raise QuestionRefused(message)


def _context(db):
    return db if isinstance(db, v1.Context) else v1.Context(db)


def _only(params, allowed, required=()):
    unknown = set(params) - set(allowed)
    if unknown:
        _refuse(f"unlisted parameter(s): {', '.join(sorted(map(str, unknown)))}")
    missing = [name for name in required if name not in params]
    if missing:
        _refuse(f"missing required parameter(s): {', '.join(missing)}")


def _fields(value):
    if value not in FIELDS:
        _refuse(f"fields must be one of {', '.join(FIELDS)}")
    return value


def _limit(value, fields):
    if value is not None and (type(value) is not int or value < 1):
        _refuse('limit is a positive integer')
    return min(value or PAGE[fields], PAGE[fields])


def _eid(value):
    if not isinstance(value, str) or not value.strip():
        _refuse('a session id (cc-… or the exact uuid) is required')
    value = value.strip()
    return value if value.startswith('cc-') else 'cc-' + value


def _text(by, value):
    if not isinstance(value, str) or not value:
        _refuse(f'{by} needs a text value')
    return value


def _ids(value):
    if not (isinstance(value, list) and 0 < len(value) <= 500 and all(isinstance(v, str) for v in value)):
        _refuse('ids takes a list of 1..500 ids')
    return {_eid(v) for v in value}


def _program(value):
    found = rules._PROGRAM_HANDLE.fullmatch(value.strip())
    return found.group(1) if found else value.strip()


def _head(context):
    meta = dict(context.db.execute("SELECT key, value FROM catalog_meta WHERE key IN ('version', 'store')"))
    return {'version': int(meta.get('version') or 0), 'store': meta.get('store')}


def _query(kind, params):
    return hashlib.sha256(json.dumps([kind, {k: v for k, v in params.items() if k not in ('cursor', 'limit')}],
                                     sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _cursor(kind, params, last, extra=None):
    return base64.urlsafe_b64encode(json.dumps([1, kind, _query(kind, params), last, extra],
                                               separators=(',', ':')).encode()).decode()


def _resume(kind, params):
    """(the last sid answered, extra) of a continuing page, or (None, None) for the first."""
    cursor = params.get('cursor')
    if cursor is None:
        return None, None
    try:
        version, found, query, last, extra = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        if version != 1 or found != kind or query != _query(kind, params) or not isinstance(last, str):
            raise ValueError
    except (ValueError, TypeError, AttributeError, UnicodeError):
        _refuse(f'not a {kind} page token of this question')
    return last, extra


# P1 [ap:NQ6Z23] §5.9: the card row's currency, added flat into each stored card body a card answer carries (never
# nested under a key: an old client reads the row as the body). A card whose record_rowid differs from session_rowid
# is behind its record.
CURRENCY = ('version', 'record_rowid', 'session_rowid', 'resident', 'settled_at')


def _card_row(entry, session_rowid):
    """The stored card body with §5.9's five keys added flat: its ``cards`` columns and the record's rowid."""
    return {**json.loads(entry['card']), 'version': entry['version'], 'record_rowid': entry['record_rowid'],
            'session_rowid': session_rowid, 'resident': entry['resident'], 'settled_at': entry['settled_at']}


def _rows(context, entries, fields):
    """Cards rendered as the asked fields (one record read and completion per row, never more); a card row is the
    stored body with §5.9's five keys, all from the paging query itself."""
    rows = []
    for entry in entries:
        if fields == 'card':
            rows.append(_card_row(entry, entry['session_rowid']))
            continue
        found = v1.stored_record(context.db, entry['sid'], strict=False)
        if found is None:
            continue
        row = v1.render(context, entry, found[1])
        rows.append(rules.summary_of(row) if fields == 'summary' else row)
    return rows


def _page(context, kind, params, stream, fields, size, extra=None):
    """One sid-ordered page of a stream of cards: ``rows``, ``cursor``, ``has_more`` and the head."""
    entries = []
    for entry in stream:
        entries.append(entry)
        if len(entries) > size:
            break
    more = len(entries) > size
    entries = entries[:size]
    return {'rows': _rows(context, entries, fields),
            'cursor': _cursor(kind, params, entries[-1]['sid'], extra) if more else None,
            'has_more': more, **_head(context)}


# --------------------------------------------------------------------------------------------------- session

def _moment(stamp):
    return -math.inf if stamp is None else stamp


def _window_for(context, model, record):
    """``oc_claude.known_window``'s answer from the session's own windows, else the newest card holding a window
    under a model key ``compare_model`` matches (the distinct keys are hops on ``(model, recency)``)."""
    from ..controls import compare_model
    for name, window in ((record or {}).get('context_windows') or {}).items():
        if type(window) is int and window > 0 and compare_model(model, name) == 'match':
            return window
    best, key = None, None
    while True:
        row = context.db.execute(
            'SELECT model FROM cards INDEXED BY cards_by_model WHERE window IS NOT NULL AND model > ? '
            'ORDER BY model LIMIT 1', ('' if key is None else key,)).fetchone()
        if row is None:
            break
        key = row[0]
        if compare_model(model, key) == 'match':
            newest = context.db.execute(
                'SELECT recency, window FROM cards INDEXED BY cards_by_model WHERE model=? AND window IS NOT NULL '
                'ORDER BY recency DESC LIMIT 1', (key,)).fetchone()
            if newest is not None and (best is None or _moment(newest[0]) > _moment(best[0])):
                best = newest
    return best[1] if best is not None else None


# @beacon[
#   id=opc-host-core@catalog.questions.session,
#   slice_labels=opc-host-core,opc-host-store,
#   kind=ast,
#   comment=Read one indexed Catalog session and its requested small includes without writes; last_receipt selects the stored hash and shares Store._receipt_read with exact receipt IPC so compacted submissions rehydrate byte for byte on core and Reader routes.,
# ]
def session(db, **params):
    """One session: ``row`` (None for an unknown id), the included items, and ``window`` when ``window_for`` names
    a model. Primary key; ``(model, recency)`` for the window; at most three small rows for ``include``.
    The last receipt uses the Store's sole exact-text and status rehydration boundary."""
    _only(params, ('id', 'fields', 'include', 'window_for'), ('id',))
    context = _context(db)
    eid, fields = _eid(params['id']), _fields(params.get('fields', 'card'))
    include = tuple(params.get('include') or ())
    if set(include) - set(SESSION_INCLUDES):
        _refuse(f"include takes only {', '.join(SESSION_INCLUDES)}")
    window_for = params.get('window_for')
    if window_for is not None and (not isinstance(window_for, str) or not window_for.strip()):
        _refuse('window_for names a model')
    sid = v1.native_id(eid)
    found = v1.stored_record(context.db, sid)
    entry = v1.card(context.db, sid) if found is not None else None
    record = None
    if found is not None:
        record = v1.render(context, entry or {'resident': 0, 'attention': None}, found[1])
        record['last_synthetic_result'] = v1.last_background_result(context.db, sid)
    answer = {'row': None, **_head(context)}
    if record is not None:
        answer['row'] = (record if fields == 'record' else
                         rules.summary_of(v1.render(context, entry, found[1])) if fields == 'summary' else
                         _card_row(entry, found[0]) if entry is not None else rules.card_of(found[1]))
    if 'recovery' in include:
        rid = (record or {}).get('pending_recovery')
        answer['recovery'] = next((body for body in (json.loads(text) for (text,) in context.db.execute(
            'SELECT body FROM recoveries WHERE sid=?', (sid,))) if body.get('recovery_id') == rid), None) if rid else None
    if 'last_receipt' in include:
        from ..store import Store
        mid = (record or {}).get('last_input_uuid')
        receipt = context.db.execute('SELECT body, body_sha256 FROM receipts WHERE sid=? AND mid=?',
                                     (sid, v1.native_id(mid))).fetchone() if mid else None
        answer['last_receipt'] = Store._receipt_read(
            {'body': receipt[0], 'body_sha256': receipt[1]}) if receipt else None
    if 'synthetic' in include:
        answer['synthetic'] = (record or {}).get('last_synthetic_result')
    if window_for is not None:
        answer['window'] = _window_for(context, window_for, record)
    return answer


# ------------------------------------------------------------------------------------------------------ live

def live(db, **params):
    """Every live session (``phase='live'``: not a tombstone, not ended or kept), ``role`` filtering inside."""
    _only(params, ('fields', 'role', 'cursor', 'limit'))
    context = _context(db)
    fields = _fields(params.get('fields', 'card'))
    role = params.get('role')
    if role is not None and (not isinstance(role, str) or not role):
        _refuse('role is a launch role name')
    size = _limit(params.get('limit'), fields)
    last, _ = _resume('live', params)
    stream = v1.card_rows(context.db.execute(
        f"{v1._SELECT} INDEXED BY cards_live WHERE phase='live' {'AND role=? ' if role else ''}AND sid > ? "
        f"ORDER BY sid LIMIT ?", (*((role,) if role else ()), last or '', size + 1)).fetchall())
    return _page(context, 'live', params, stream, fields, size)


# ------------------------------------------------------------------------------------------------- inventory

_END = '￿'  # above every session id: the open upper end of an inventory walk


def _selected(context, by, value, after):
    """The cards one inventory key selects, in sid order after ``after`` (None: from the start), each off that key's
    own index: never a scan."""
    db = context.db
    if by in _INDEX:
        key = (_program(value) if by == 'program' else rules.socket_core(value) if by == 'socket' else value)
        return v1._keyset(db, _INDEX[by], f'{by}=? AND', (key,), after, _END)
    if by == 'title':
        return iter(v1.card_rows(db.execute(f'{v1._SELECT} INDEXED BY cards_by_title WHERE title=? AND sid > ? '
                                            'ORDER BY sid', (value, after or '')).fetchall()))
    if by == 'fault':
        return v1._keyset(db, 'cards_fault', 'fault=1 AND', (), after, _END)
    if by == 'ids':
        return (entry for entry in v1._listed(db, sorted(i[3:] for i in value), after, _END)
                if json.loads(entry['card']).get('id') in value)
    if by == 'prefix':
        return v1._keyset(db, None, 'sid >= ? AND sid < ? AND', (value, value + '~'), after, _END)
    return v1._primary(db, after, _END)  # all


# @beacon[
#   id=opc@inventory,
#   slice_labels=opc-host-core,
#   kind=ast,
#   comment=Answers indexed Claude inventory by one declared selector with paged complete-through identity; explicit maintenance by all uses the Reader bulk lane, not every ordinary list request.,
# ]
def inventory(db, **params):
    """The sessions one key selects, at any age (``window``: recency inside it, no tombstone), paged by sid;
    ``newest: N`` answers the N most recently active in one page."""
    _only(params, ('by', 'value', 'fields', 'cursor', 'limit', 'newest', 'purpose'), ('by',))
    context = _context(db)
    by, value, fields = params['by'], params.get('value'), _fields(params.get('fields', 'card'))
    if by not in INVENTORY_KEYS:
        _refuse(f"inventory is by exactly one of {', '.join(INVENTORY_KEYS)}")
    size = _limit(params.get('limit'), fields)
    newest = params.get('newest')
    if newest is not None and (type(newest) is not int or not 1 <= newest <= 500):
        _refuse('newest is an integer 1..500')
    if newest is not None and params.get('cursor') is not None:
        _refuse('newest answers one page: no cursor')
    purpose = params.get('purpose')
    if by == 'all':
        if purpose != 'maintenance' or value is not None:
            _refuse("inventory by all is the maintenance export: purpose 'maintenance', no value")
    elif purpose is not None:
        _refuse('purpose belongs to inventory by all')
    if by == 'fault' and value is not None:
        _refuse('inventory by fault takes no value')
    if by in ('role', 'program', 'socket', 'parent', 'launched_by', 'title'):
        _text(f'inventory by {by}', value)
    if by == 'ids':
        value = _ids(value)
    if by == 'prefix':
        if not (isinstance(value, str) and len(value) >= 8 and all(c in '0123456789abcdef' for c in value.lower())):
            _refuse('inventory by prefix takes 8 or more hex digits')
        value = value.lower()
    if by == 'window':
        if not (type(value) in (int, float) and math.isfinite(value) and value > 0):
            _refuse('inventory by window takes seconds back, above 0')
    last, extra = _resume('inventory', params)
    if by == 'window':
        since = extra if isinstance(extra, (int, float)) else context.now - value
        ids = v1._plan((context.store, 'inventory-window', since), lambda: v1.ids_of(context.db, (
            rowid for (rowid,) in context.db.execute('SELECT rowid FROM cards INDEXED BY cards_by_recency '
                                                     'WHERE recency >= ?', (since,))), " AND phase != 'tombstone'"))
        stream = (entry for entry in v1._listed(context.db, ids, last, _END, _after(ids, last))
                  if entry['recency'] is not None and entry['recency'] >= since and entry['phase'] != 'tombstone')
        extra = since
    else:
        stream = _selected(context, by, value, last)
    if newest is not None:
        entries = sorted(stream, key=lambda entry: (-(entry['recency'] or 0), entry['sid']))[:newest]
        return {'rows': _rows(context, entries, fields), 'cursor': None, 'has_more': False, **_head(context)}
    return _page(context, 'inventory', params, stream, fields, size, extra)


def _after(ids, last):
    import bisect
    return 0 if last is None else bisect.bisect_right(ids, last)


# --------------------------------------------------------------------------------------------------- changes

# @beacon[
#   id=opc@changes,
#   slice_labels=opc-host-core,
#   kind=ast,
#   comment=Pages committed Claude card changes in version order for an optional stable key; its version is complete through the returned prefix, and callers carry it into their next follow.,
# ]
def changes(db, **params):
    """The cards changed since ``since`` (a version from an earlier answer, 0 at first), in version order, optionally
    of one stable key. ``version`` is the version this answer is complete through: the last row's while
    ``has_more``, else the store's; pass it as the next ``since`` ([ap:BQKQDF] item 43)."""
    _only(params, ('since', 'fields', 'limit', *CHANGE_KEYS), ('since',))
    context = _context(db)
    since, fields = params['since'], _fields(params.get('fields', 'card'))
    if type(since) is not int or since < 0:
        _refuse('since is a card version (an integer from an earlier answer, 0 at first)')
    keys = [key for key in CHANGE_KEYS if key in params]
    if len(keys) > 1:
        _refuse(f"changes takes at most one of {', '.join(CHANGE_KEYS)}")
    size = _limit(params.get('limit'), fields)
    where, args = '', ()
    if keys:
        key = keys[0]
        value = params[key]
        if key == 'ids':
            wanted = _ids(value)
            sids = sorted(w[3:] for w in wanted)
            where, args = f" AND sid IN ({', '.join('?' * len(sids))})", tuple(sids)
        else:
            value = _text(f'changes by {key}', value)
            value = _program(value) if key == 'program' else rules.socket_core(value) if key == 'socket' else value
            where, args = f' AND {key}=?', (value,)
    rows = v1.card_rows(context.db.execute(f'{v1._SELECT} INDEXED BY cards_by_version '
                                           f'WHERE version > ?{where} ORDER BY version LIMIT ?',
                                           (since, *args, size + 1)).fetchall())
    entries = rows
    if keys and keys[0] == 'ids':
        entries = [entry for entry in entries if json.loads(entry['card']).get('id') in wanted]
    more = len(rows) > size
    entries = entries[:size] if not more else [e for e in entries if e['version'] <= rows[size - 1]['version']]
    head = _head(context)
    return {'rows': _rows(context, entries, fields), 'has_more': more,
            'version': rows[size - 1]['version'] if more else head['version'], 'store': head['store']}


# ----------------------------------------------------------------------------------------------------- quota

def _groups(db):
    """The distinct quota groups, by index hops (logins and their epochs, never sessions)."""
    found, key = [], ''
    while True:
        row = db.execute('SELECT quota_group FROM cards INDEXED BY cards_by_quota WHERE quota_at IS NOT NULL '
                         'AND quota_group > ? ORDER BY quota_group LIMIT 1', (key,)).fetchone()
        if row is None:
            break
        key = row[0]
        found.append((key, json.loads(key)))
    return found


def _newest(db, group, ok, finite=False):
    """The 4 newest rows of one group and ``quota_ok`` value, off the quota index (``finite``: frames only)."""
    floor = 'quota_at > ?' if finite else 'quota_at >= ?'
    return db.execute(f'SELECT sid, quota_at, quota_seq FROM cards INDEXED BY cards_by_quota WHERE quota_group=? '
                      f'AND quota_ok=? AND {floor} ORDER BY quota_at DESC, quota_seq DESC LIMIT 4',
                      (group, ok, -math.inf)).fetchall()


def _top4(rows):
    return sorted(rows, key=lambda row: (row[1], row[2]), reverse=True)[:4]


def _quota_rows(context, sids):
    """Record-shaped rows, in sid order: every field the quota choosing rule reads, as the record holds it."""
    rows = []
    for sid in sorted(set(sids)):
        found = v1.stored_record(context.db, sid, strict=False)
        if found is not None:
            rows.append({key: found[1][key] for key in QUOTA_FIELDS if key in found[1]})
    return rows


# @beacon[
#   id=opc@quota,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Host-side indexed quota candidate query behind oc_backend.quota_rows (ask_quota): hops distinct cards_by_quota groups to return the top 4 newest timed frame rows per stored login identity and unattributed legacy group, plus top 4 own-generation frames and binding/readiness witnesses per requested annual {label, revision}.,
# ]
def quota(db, **params):
    """Quota candidates (§4, [ap:BQKQDF] item 78): ``stored``, by login: for each login identity the 4 newest frame
    rows across all its epochs' groups, and for each identity-less group, and the legacy unattributed one, its own
    4 newest (only that identity's, and the legacy group, when ``identity`` is given). That is exactly the set
    ``oc_backend.quota_snapshot`` can choose from for any account (``_frame_belongs_to``: an identity decides by itself,
    at any epoch), so the answer is bounded by logins, never by epochs, and never refused for group count. ``annual``
    for ``{label, revision}``: the distinct whole bindings of that revision's candidates, whether any is ready or
    carries its own frame, and the 4 newest such frames. The choosing rule stays where it is."""
    _only(params, ('identity', 'annual'))
    context = _context(db)
    identity, annual = params.get('identity'), params.get('annual')
    if identity is not None and not isinstance(identity, str):
        _refuse('identity is an account identity')
    if annual is not None and not (isinstance(annual, dict) and set(annual) == {'label', 'revision'}):
        _refuse('annual is {label, revision}')
    groups = _groups(context.db)
    logins = {}
    for key, group in groups:
        account = group['account']
        if group['annual'] is not None or (identity is not None and account is not None
                                           and account.get('identity') != identity):
            continue
        login = ('identity', account['identity']) if account and account.get('identity') else ('group', key)
        # Timed frames only: a frame with no time is never a candidate ([ap:BQKQDF] item 58).
        logins.setdefault(login, []).extend(_newest(context.db, key, 0, finite=True)
                                            + _newest(context.db, key, 1, finite=True))
    stored = [row for rows in logins.values() for row in _top4(rows)]
    answer = {'stored': _quota_rows(context, [row[0] for row in stored]), 'annual': None, **_head(context)}
    if annual is not None:
        mine = [(key, group) for key, group in groups if group['annual'] is not None
                and group['annual'].get('label') == annual['label']
                and group['annual'].get('revision') == annual['revision']
                and (group['account'] or {}).get('label') == annual['label']]
        bindings = sorted({json.dumps(group['annual'], sort_keys=True) for _, group in mine})
        frames = _top4([row for key, _ in mine for row in _newest(context.db, key, 1, finite=True)])
        ready = bool(frames) or any(context.db.execute(
            'SELECT 1 FROM cards INDEXED BY cards_by_quota WHERE quota_group=? AND quota_ok=1 AND quota_at IS NOT NULL '
            'LIMIT 1', (key,)).fetchone() for key, _ in mine) or bool(mine and context.db.execute(
                f"SELECT 1 FROM cards INDEXED BY cards_live WHERE phase='live' AND state='ready' AND quota_group IN "
                f"({', '.join('?' * len(mine))}) LIMIT 1", [key for key, _ in mine]).fetchone())
        answer['annual'] = {'bindings': [json.loads(binding) for binding in bindings], 'any_ready': ready,
                            'frames': _quota_rows(context, [row[0] for row in frames])}
    return answer


# ------------------------------------------------------------------------------------------------- seat_facts

def seat_facts(db, **params):
    """What a seat start asks (§4, §5): the busy non-Manager cards on the socket, the busy seat count, at most 4
    cards already holding the title, and the quota candidates."""
    _only(params, ('socket', 'title'), ('socket',))
    context = _context(db)
    socket, title = params['socket'], params.get('title')
    if not isinstance(socket, str) or not socket.strip():
        _refuse('seat_facts needs a socket')
    if title is not None and (not isinstance(title, str) or not title):
        _refuse('title is text')
    busy = v1.card_rows(context.db.execute(f'{v1._SELECT} INDEXED BY cards_busy_socket WHERE busy=1 AND socket=? '
                                           'ORDER BY sid', (rules.socket_core(socket),)).fetchall())
    seats = context.db.execute("SELECT count(*) FROM cards INDEXED BY cards_busy_socket WHERE busy=1 "
                               "AND role IN ('worker', 'helper', 'base')").fetchone()[0]
    taken = [json.loads(text) for (text,) in context.db.execute(
        'SELECT card FROM cards INDEXED BY cards_by_title WHERE title=? ORDER BY sid LIMIT 4', (title,))] \
        if title is not None else []
    return {'busy_on_socket': [json.loads(entry['card']) for entry in busy if entry['role'] != 'Manager'],
            'seats_busy': seats, 'title_taken': taken, 'quota': quota(context), **_head(context)}


ASK = {'session': session, 'live': live, 'inventory': inventory, 'changes': changes, 'quota': quota,
       'seat_facts': seat_facts}
