"""The Catalog (contract rev 1 [ap:HHYXMF] §3): one module, entry points only.

Callers and tests import only what this package exports; no test reads ``cards``. K0 (the seams commit) holds every
entry point as a stub, so lines A–E build against one fixed surface: ``attach`` answers None (the host then runs as
before), ``check_launch`` judges nothing, and every other entry point raises until line A writes it. The pure rules
are ``catalog.rules``. Importing this package never imports the host (scripts and the Manager App import the rules).

- **For the core:** ``attach(host)``, ``stage(sid, record)``, ``touch(sid)``, ``rebuild(all=False)``,
  ``check_launch(host, params)``.
- **For readers** (pure functions of one read-only connection: no awaits, no writes): the six questions (§4)
  ``session``, ``live``, ``inventory``, ``changes``, ``quota``, ``seat_facts``, and ``list_v1``, ``state_v1``,
  ``program_activity_v1`` (§8).
"""
from . import rules  # noqa: F401  (catalog.rules: the one copy of every selection rule)


class QuestionRefused(ValueError):
    """§4's refusal: a parameter not listed, a missing required one, two keys where one is asked for, or a question
    no index answers (never scanned). A ValueError, so the wire answers it as one."""


def _owed(name):
    raise NotImplementedError(f'catalog.{name} is a K0 stub; line A writes it (contract rev 1 §3)')


# For the core -----------------------------------------------------------------------------------------------------

def attach(host):
    """Attach the Catalog to one core: K0 attaches nothing and answers None, so no card is staged."""
    return None


def stage(sid, record):
    """Stage one record's card inside the record's own transaction (§2), through the store's ``record_hook``."""
    _owed('stage')


def touch(sid):
    """Restage one card whose live fields changed with no record write (attention, collecting, resident)."""
    _owed('touch')


def rebuild(all=False):
    """Repair the cards an older host's writes left missing or stale; ``all`` rebuilds every card."""
    _owed('rebuild')


def check_launch(host, params):
    """§5's launch preconditions, judged under the launch lock before any admission or spawn. K0 judges nothing and
    answers None (``launch`` behaves as today); line C1 writes the judgement in ``catalog/launch.py``."""
    return None


# For readers: the six questions (§4) and v1 (§8) ----------------------------------------------------------------

def session(db, **params):
    _owed('session')


def live(db, **params):
    _owed('live')


def inventory(db, **params):
    _owed('inventory')


def changes(db, **params):
    _owed('changes')


def quota(db, **params):
    _owed('quota')


def seat_facts(db, **params):
    _owed('seat_facts')


def list_v1(db, params, **context):
    _owed('list_v1')


def state_v1(db, params, **context):
    _owed('state_v1')


def program_activity_v1(db, params, **context):
    _owed('program_activity_v1')
