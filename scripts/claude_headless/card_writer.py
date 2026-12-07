"""The host's writers of ``card/1`` (part 2 [ap:DSXMTG] §3.1, §3.5): the only code that turns a host record into one.

``claude_card(record, *, live)`` builds a Claude session's ``card/1`` from its stored record and the Catalog's live
fields; Neon's ``neon_card`` joins it here with part 1's stored card function (R2). Both call ``session_card``'s
constructors and decide nothing ``session_card`` decides: they map facts, the pure functions judge them.

Pure: no I/O, no clock read, no host object. Nothing calls these writers yet; the Catalog's card body gains ``card1``
from ``claude_card`` in a later leg (``catalog.cards.derive``, ``CARD_FORMAT`` 3).
"""
from session_card import card, decider, lifetime_class

from .settlement import _settlement_holds, owner_proved_gone

_PENDING = ('pending_message_uuids', 'native_queued_turns', 'pending_native_requests')
_STATED = ('native_wake_pending', 'protocol_attention')
"""Holds the operator waives today whose fact the card states in its own field, because ``phase`` reads it: a due wake
(``work.wake``) and protocol attention (``work.coverage``). They are never advisories, so card/1's operator close refuses
them where today's admits (the Conductor's ruling on §3.5, socket [ap:O6CGXH])."""


def _length(value):
    if isinstance(value, (list, tuple, dict, set)):
        return len(value)
    if type(value) is int:
        return max(value, 0)
    return 1 if value else 0


def _tasks(record):
    tasks = record.get('background_tasks')
    if not isinstance(tasks, dict):
        return []
    return [{'id': str(task), 'generation': record.get('generation'), 'state': 'running', 'end_reason': None}
            for task in tasks]


def _forgotten(record):
    archived = record.get('archived')
    if not archived:
        return None
    archived = archived if isinstance(archived, dict) else {}
    at = archived.get('at')
    at = at / 1000.0 if type(at) in (int, float) else None   # the tombstone's archive time is in milliseconds
    found = archived.get('decider')
    return {'at': at, 'decider': found if isinstance(found, dict) else decider('unknown')}


# @beacon[
#   id=opc@card_writer.claude_card,
#   slice_labels=opc-session-lifecycle,opc-claude-host-sessions,
#   kind=ast,
#   comment=The one writer of card/1 for this runtime, from the stored record: settlement's typed holds mapped by one fixed table, and work.advisories exactly the holds that bind the collector and not an operator; a proved-gone process keeps only what outlives it.,
# ]
def claude_card(record, *, live):
    """``card/1`` for one Claude session record. ``live`` is the Catalog's live fields, ``(resident, settled_at,
    collecting, attention)``.

    ``settlement._settlement_holds(record, require_native=True, automatic=True)`` gives the collector's holds; each maps
    to its card fact by one fixed table (§3.5). ``work.advisories`` is what §3.2 says it is, the codes that hold the
    collector and not an operator: the holds today's operator close (``automatic=False``, the record's own
    ``native_state_required``) does not hold, except a due wake and protocol attention, whose facts the card states
    itself. An advisory is mapped nowhere else, so for every record ``settled(card)`` equals
    ``settlement_blockers(record, require_native=True) == []`` and the operator close admits what today's admits but
    for those two. A process that is gone keeps only what outlives it: its pending inputs, a pending recovery and a
    durability fault. The record does not carry the last primary result's outcome (it is on the receipts), so a closed
    episode's outcome reads ``unknown``. ``turn.boundary_at`` carries the record's ``last_activity_at``; its monotonic
    stamp (the session's ``seen_at``, never stored) is not on the record. A process this card says is alive reads
    ``unknown`` when it is not resident; ``session_card.from_claude_row`` applies the same rule to the live column at
    read time."""
    resident, settled_at = live[0], live[1]
    holds = _settlement_holds(record, require_native=True, automatic=True)
    codes = [code for code, _text, _advisory in holds]
    owner, state = record.get('owner'), record.get('state')
    native = record.get('native_session_state')
    witness = record.get('process_witness') if isinstance(record.get('process_witness'), dict) else None
    boot_id = witness.get('boot_id') if witness else None
    generation = record.get('generation') if type(record.get('generation')) is int else None
    gone = owner_proved_gone(record) or owner == 'gone'

    process = {'state': 'unknown', 'ready': False, 'witness': witness, 'absence_proved': owner_proved_gone(record),
               'released': None, 'unreleased_generations': 0,
               'transport': 'channels' if record.get('channels') is not None else 'pipe' if witness else None}
    release = record.get('release')
    if gone and isinstance(release, dict):
        process['released'] = release.get('released_at') is not None  # the release checklist (H2.3); null while alive
    turn ={'state': 'idle', 'started_by': None,
            'boundary_at': {'mono': None, 'boot_id': None, 'at': record.get('last_activity_at')}}
    work = {'coverage': 'complete', 'tasks': [], 'running': 0, 'wake': 'none', 'pending_inputs': 0, 'retry': False,
            'recovery': 'pending_recovery' in codes, 'native_idle': None, 'advisories': []}
    faults = ([{'code': 'infrastructure_error', 'detail': str(record['infrastructure_error'])}]
              if 'infrastructure_error' in codes else [])

    if gone:
        process['state'] = 'absent'
        work['pending_inputs'] = _length(record.get('pending_message_uuids'))
    else:
        operator = {code for code, _text, _advisory in _settlement_holds(record, automatic=False)}
        advisories = [code for code in codes if code not in operator and code not in _STATED]
        mapped = set(codes) - set(advisories)
        if owner == 'host' and state in ('launching', 'initializing'):
            process['state'] = 'starting'
        elif 'ownership_uncertainty' in mapped or owner != 'host':
            process['state'] = 'unknown'
        elif 'stdout_eof' in mapped:
            process['state'] = 'draining'
        else:
            process['state'] = 'alive'
        process['ready'] = not ({'transport_not_ready', 'infrastructure_error'} & mapped)
        work['pending_inputs'] = sum(_length(record.get(code)) for code in _PENDING if code in mapped)
        work['retry'] = 'native_retry_active' in mapped
        if 'background_tasks' in mapped:
            work['tasks'] = _tasks(record)
            work['running'] = len(work['tasks']) or 1
        if {'background_unsettled', 'background_level_unknown', 'protocol_attention'} & mapped:
            work['coverage'] = 'unknown'
        work['wake'] = 'pending' if 'native_wake_pending' in mapped else 'none'
        if 'native_turn_active' in mapped:
            turn['state'] = 'in_progress'
        elif 'native_not_idle' in mapped:
            turn['state'] = 'unknown'
        if native == 'idle':
            work['native_idle'] = True
        elif native in ('running', 'requires_action'):
            work['native_idle'] = False
        elif 'native_not_idle' in advisories:
            work['native_idle'] = True  # a generation that pushes no native state: its idleness is the turn evidence
        work['advisories'] = advisories
        if not resident and process['state'] == 'alive':
            process['state'] = 'unknown'

    if record.get('primary_turn_open') is True:
        episode = {'state': 'open', 'input': record.get('last_input_uuid'), 'outcome': None}
    elif record.get('last_input_uuid'):
        episode = {'state': 'closed', 'input': record.get('last_input_uuid'), 'outcome': 'unknown'}
    else:
        episode = {'state': 'none', 'input': None, 'outcome': None}
    since = record.get('settled_since')
    settled_since = ({'mono': since, 'boot_id': boot_id, 'at': settled_at}
                     if type(since) in (int, float) and not isinstance(since, bool) else None)
    labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
    return card(
        id=record.get('execution_id'), runtime='claude', native_id=record.get('native_uuid'), generation=generation,
        lifetime_class=lifetime_class(labels, record.get('role')),
        identity={key: record.get(key) for key in ('program', 'socket', 'parent', 'role', 'agent')}, labels=labels,
        process=process, turn=turn, episode=episode, work=work,
        schedule={'coverage': 'complete', 'calls': [], 'denied': 0},  # DISABLE_CRON=1, proved per generation
        settled_since=settled_since, close=record.get('close'), holds=record.get('holds') or (),
        items=record.get('items') or (), faults=faults, forgotten=_forgotten(record),
        unknown=['outcome'] if episode['outcome'] == 'unknown' else (),
        store={'kind': 'host_claude', 'identity': None})
