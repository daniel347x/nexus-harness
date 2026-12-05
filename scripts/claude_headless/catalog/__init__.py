"""The Catalog (contract rev 1 [ap:HHYXMF] §3): one module, entry points only.

Callers and tests import only what this package exports; no test reads ``cards``. Importing this package never imports
the host (scripts and the Manager App import the rules). Line A writes the cards (``cards.py``), the six questions
(``questions.py``) and v1 from cards (``v1.py``); line B adds ``since``/``wait`` (``waits.py``) and line C1
``check_launch`` (``launch.py``), each replacing only its own stubs here.

- **For the core:** ``attach(host)``, ``stage(sid, record)``, ``touch(sid)``, ``rebuild(all=False)``,
  ``check_launch(host, params)``, ``reader_mode(host)`` and ``set_reader_mode(host, mode)`` (the rollout switch,
  [ap:BQKQDF] item 30). ``stage``, ``touch`` and ``rebuild`` act on the Catalog attached to this process's core (the
  host calls the same methods on ``host.catalog``).
- **For readers** (pure functions of one connection: no awaits, no writes): the six questions (§4) ``session``,
  ``live``, ``inventory``, ``changes``, ``quota``, ``seat_facts``, and ``list_v1``, ``state_v1``,
  ``program_activity_v1`` (§8).
"""
from . import rules  # noqa: F401  (catalog.rules: the one copy of every selection rule)

QUESTIONS = ('session', 'live', 'inventory', 'changes', 'quota', 'seat_facts')
"""The six question verbs (§4): with the Reader off, the core answers them itself from the cards (§6)."""
READER_MODES = ('off', 'on')

_attached = None  # the Catalog attached to this process's core (one core per process; a test may make several)


class QuestionRefused(ValueError):
    """§4's refusal: a parameter not listed, a missing required one, two keys where one is asked for, or a question
    no index answers (never scanned). A ValueError, so the wire answers it as one."""
    code = 'question_refused'

    def __init__(self, *args):
        super().__init__(*args)
        from ..errors import QUESTION_REFUSED, error_object
        self.code = QUESTION_REFUSED
        self.extra = {}
        self.error = error_object(QUESTION_REFUSED, str(self))


# For the core -----------------------------------------------------------------------------------------------------

# @beacon[
#   id=opc@catalog.attach,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Attach the Catalog to one core: create its tables, issue a new store token when the store's epoch moved (a machine crash), clear the live fields the last core left on its cards (a listed set, no scan), plan what this start owes (a first build, a repair after another writer, a rules restage: background steps only), install the store's record and commit hooks, the health part and the serve part; a stand-in host with no store attaches nothing.,
# ]
def attach(host):
    """Attach the Catalog to one core and answer it (``host.catalog``); a stand-in with no store answers None."""
    global _attached
    if getattr(host, 'store', None) is None or not hasattr(host, 'health_parts'):
        return None
    from .cards import Cards
    _attached = Cards(host)
    return _attached


def stage(sid, record):
    """Stage one record's card now (the store's ``record_hook`` stages every record write inside its transaction)."""
    if _attached is not None:
        _attached.stage(sid, record)


def touch(sid):
    """Restage one card whose live fields changed with no record write (attention, collecting, resident, settled)."""
    if _attached is not None:
        _attached.touch(sid)


def rebuild(all=False):
    """Repair the cards an older host's writes left missing or stale; ``all`` restages every card, with a new store
    token. Bounded background steps either way."""
    if _attached is not None:
        _attached.rebuild(all=all)


def check_launch(host, params):
    """§5's launch preconditions, judged under the launch lock before any admission or spawn (``catalog/launch.py``):
    no ``preconditions`` judges nothing (``launch`` behaves as today); a failed one raises ``LaunchRefused``."""
    from .launch import check_launch as judge
    return judge(host, params)


def reader_mode(host):
    """The rollout switch's position, ``'off'`` or ``'on'`` (``catalog_meta.reader``; ``'off'`` when unset)."""
    from . import schema
    db = host.store.db
    if not schema.exists(db):
        return 'off'
    mode = schema.meta_get(db, 'reader')
    return mode if mode in READER_MODES else 'off'


def set_reader_mode(host, mode):
    """Set the rollout switch (the operator's ``reader_switch``): ``'off'`` or ``'on'``, committed at once."""
    from . import schema
    if mode not in READER_MODES:
        raise ValueError("reader mode is 'off' or 'on'")
    db = host.store.db
    if host.store.depth or db.in_transaction:
        raise RuntimeError('the store has an open transaction; set the reader mode again shortly')
    schema.meta_set(db, 'reader', mode)
    host.store.commit()  # the operator's switch: a commit whose loss would matter, through the store (item 77)
    return mode


# For readers: the six questions (§4) and v1 (§8) ----------------------------------------------------------------

def session(db, **params):
    from .questions import session
    return session(db, **params)


def live(db, **params):
    from .questions import live
    return live(db, **params)


def inventory(db, **params):
    from .questions import inventory
    return inventory(db, **params)


def changes(db, **params):
    from .questions import changes
    return changes(db, **params)


def quota(db, **params):
    from .questions import quota
    return quota(db, **params)


def seat_facts(db, **params):
    from .questions import seat_facts
    return seat_facts(db, **params)


def list_v1(db, params, **context):
    from .v1 import list_v1
    return list_v1(db, params, **context)


def state_v1(db, params, **context):
    from .v1 import state_v1
    return state_v1(db, params, **context)


def program_activity_v1(db, params, **context):
    from .v1 import program_activity_v1
    return program_activity_v1(db, params, **context)


# Line B's holds (§7; ruling 34): pure functions of one read-only connection; only the Reader holds a caller.
from .waits import hold_ready, hold_terms, set_rows_ready  # noqa: E402,F401
