"""Holding a caller (contract rev 1 [ap:HHYXMF] §7; line B; rulings 31, 34, 48-50): ``since`` and ``wait`` taken out
of a request, and, from one read-only connection, whether a held request now has something to answer. Pure: no
awaits, no writes. Only the Reader holds a caller; with the Reader off both are refused.

- ``session``: ``since: V`` (an earlier answer's ``version``) answers once that session's card version exceeds V.
- ``changes``: ``since`` is the ordinary question's own parameter; with ``wait`` the caller is held until a card
  matching the request (its one stable key, if any) changed since V: the same indexed question, asked with limit 1.

``wait`` is seconds (default 0, at most 60): how long the Reader may hold the caller before answering
``{changed: false, version}``. Something found sooner gets exactly the ordinary answer, with no added key.
"""
import math

WAIT_MAX = 60
HOLDS = ('session', 'changes')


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
#   comment=Split the existing hold from a request; ordinary changes delegates validation to its question owner, held changes validates since, and session holds only with since. Return params, since and wait with the existing 0..60 s bound; raise QuestionRefused for invalid holds.,
# ]
def hold_terms(method, params):
    """``(params, since, wait)``: the request's parameters without the hold, V, and the seconds the caller may be held.
    ``since`` is None when the request holds nothing; ordinary changes keeps its own canonical validation."""
    if method not in HOLDS or not isinstance(params, dict) or not {'since', 'wait'} & set(params):
        return params, None, 0
    params = dict(params)
    wait = params.pop('wait', 0)
    if type(wait) not in (int, float) or not math.isfinite(wait) or not 0 <= wait <= WAIT_MAX:
        _refuse(f'wait is seconds, 0 to {WAIT_MAX}')
    if method == 'changes':
        since = params.get('since')
        if not wait:
            return params, None, 0  # the ordinary question, answered at once (clarification 17)
        return params, _since(since), wait
    if 'since' not in params:
        _refuse('wait holds a session question only with since')
    return params, _since(params.pop('since')), wait


# @beacon[
#   id=opc@catalog.hold_ready,
#   slice_labels=opc-claude-restart,opc-host-core,
#   kind=ast,
#   comment=From one read-only connection, whether a held request now has something to answer: the session's card version past V, or for changes the same indexed question asked with limit 1.,
# ]
def hold_ready(db, method, params, since, *, store=None):
    """Whether the held request ``method(params)`` would now answer something past ``since``. ``store`` is the Reader
    worker's read-only Store stand-in, kept for the Reader's one look: the surviving holds read only ``db``."""
    if method == 'session':
        row = db.execute('SELECT version FROM cards WHERE sid=?', (_sid(params.get('id')),)).fetchone()
        return row is not None and row[0] > since
    if method == 'changes':
        from . import changes
        return bool(changes(db, **{**params, 'limit': 1})['rows'])
    return True
