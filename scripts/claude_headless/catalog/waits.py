"""Holding a caller (contract rev 1 [ap:HHYXMF] §7; line B; rulings 31, 34, 48-50): ``since`` and ``wait`` taken out
of a request, and, from one read-only connection, whether a held request now has something to answer. Pure: no
awaits, no writes. Only the Reader holds a caller; with the Reader off both are refused.

- ``session``: ``since: V`` (an earlier answer's ``version``) answers once that session's card version exceeds V.
- ``changes``: ``since`` is the ordinary question's own parameter; with ``wait`` the caller is held until a card
  matching the request (its one stable key, if any) changed since V: the same indexed question, asked with limit 1.
- v1 ``rows_changed``: ``since`` is the rows' own ``changed`` stamp (what ``since_changed`` carries), so a held caller
  wakes exactly when the ordinary answer would return a row; ``since`` and ``since_changed`` disagreeing is refused.

``wait`` is seconds (default 0, at most 60): how long the Reader may hold the caller before answering
``{changed: false, version}``. Something found sooner gets exactly the ordinary answer, with no added key.
"""
import math

WAIT_MAX = 60
HOLDS = ('session', 'changes', 'rows_changed')
_rows_ready = None  # item 69, 2: R1's rows-readiness function, else today's read of ``rows``


def set_rows_ready(function):
    """Item 69, 2 and 72b: R1 installs ``projector.ready(store, params, since)`` (the Reader worker's Store stand-in)
    as the readiness of a held ``rows_changed``
    (None restores today's read). Install it when its module is imported: every host module is imported before the
    fork parent is forked, so the fork parent and every Reader inherit it."""
    global _rows_ready
    _rows_ready = function


def _refuse(message):
    from . import QuestionRefused
    raise QuestionRefused(message)


def _since(value, name='since'):
    if type(value) is not int or value < 0:
        _refuse(f'{name} is a version: an integer from an earlier answer, 0 at first')
    return value


def _sid(value):
    text = value.strip() if isinstance(value, str) else ''
    return text[3:] if text.startswith('cc-') else text


# @beacon[
#   id=opc@catalog.hold_terms,
#   slice_labels=opc-claude-restart,
#   kind=ast,
#   comment=Split section 7's hold out of a request: (params, since, wait) with wait 0..60 s; changes keeps its own since and holds only with wait; rows_changed's since is its since_changed stamp (disagreeing values refused); since is None when nothing is held. Raises QuestionRefused.,
# ]
def hold_terms(method, params):
    """``(params, since, wait)``: the request's parameters without the hold (``rows_changed``'s ``since`` becomes its
    ``since_changed``), V, and the seconds the caller may be held. ``since`` is None when the request holds nothing."""
    if method not in HOLDS or not isinstance(params, dict) or not {'since', 'wait'} & set(params):
        return params, None, 0
    params = dict(params)
    wait = params.pop('wait', 0)
    if type(wait) not in (int, float) or not math.isfinite(wait) or not 0 <= wait <= WAIT_MAX:
        _refuse(f'wait is seconds, 0 to {WAIT_MAX}')
    if method == 'changes':
        if not wait:
            return params, None, 0  # the ordinary question, answered at once (clarification 17)
        return params, _since(params.get('since')), wait
    if method == 'session':
        if 'since' not in params:
            _refuse('wait holds a session question only with since')
        return params, _since(params.pop('since')), wait
    stamp = params.get('since_changed')
    if 'since' in params:
        since = _since(params.pop('since'))
        if stamp is not None and stamp != since:
            _refuse('since and since_changed name the same stamp: give one')
    else:
        since = _since(0 if stamp is None else stamp, 'since_changed')
    params['since_changed'] = since
    return params, since, wait


# @beacon[
#   id=opc@catalog.hold_ready,
#   slice_labels=opc-claude-restart,opc-host-core,
#   kind=ast,
#   comment=From one read-only connection, whether a held request now has something to answer: the session's card version past V; for changes the same indexed question asked with limit 1; for rows_changed R1's installed readiness (set_rows_ready) or else a row past (since_changed, after_seq) in its scope.,
# ]
def hold_ready(db, method, params, since, *, store=None):
    """Whether the held request ``method(params)`` would now answer something past ``since``. ``store`` is the Reader
    worker's read-only Store stand-in (its ``db`` and ``root``): R1's rows readiness reads through it (item 72b)."""
    if method == 'session':
        row = db.execute('SELECT version FROM cards WHERE sid=?', (_sid(params.get('id')),)).fetchone()
        return row is not None and row[0] > since
    if method == 'changes':
        from . import changes
        return bool(changes(db, **{**params, 'limit': 1})['rows'])
    if method == 'rows_changed':
        if _rows_ready is not None and store is not None:
            return bool(_rows_ready(store, params, since))  # R1's projector.ready(store, params, since): item 72b
        return db.execute('SELECT 1 FROM rows WHERE sid=? AND scope=? AND (changed,seq)>(?,?) LIMIT 1',
                          (_sid(params.get('execution_id')), params.get('scope', 'main'), int(since),
                           int(params.get('after_seq', -1)))).fetchone() is not None
    return True
