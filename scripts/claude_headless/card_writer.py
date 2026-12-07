"""The host's writers of ``card/1`` (part 2 [ap:DSXMTG] §3.1, §3.5): the only code that turns a host record into one.

``claude_card(record, *, live)`` builds a Claude session's ``card/1`` from its stored record and the Catalog's live
fields; ``neon_card(record, *, source, delivery=None)`` builds Neon's from its record and stored source. Both call
``session_card``'s constructors and decide nothing ``session_card`` decides: they map facts, the pure functions judge
them.

Pure: no I/O, no clock read, no host object. ``agy_reads.card_body`` calls ``neon_card`` in the publisher's worker
thread; the Catalog's card body gains ``card1`` from ``claude_card`` in H2.1-wire.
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
#   comment=The one Claude writer of card/1 from stored facts: map settlement holds and advisories, the current input's last_outcome and record-only attention faults; faults never add a work hold, and a proved-gone process keeps only what outlives it.,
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
    durability fault. A closed episode reads the matching ``last_outcome`` stored with receipt completion; older
    records or another input's outcome read ``unknown``. Record-only attention is a fault, never a new work hold.
    ``turn.boundary_at`` carries the record's ``last_activity_at``; its monotonic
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
    halt = record.get('quota_halt')
    if isinstance(halt, dict) and halt.get('generation') == generation:
        faults.append({'code': 'quota_halt', 'detail': {'generation': generation, 'status': halt.get('status')}})
    if state in ('launch_blocked', 'launch_failed'):
        faults.append({'code': state, 'detail': {'state': state}})
    if record.get('settings_mismatch') and not record.get('last_input_uuid'):
        faults.append({'code': 'settings_mismatch', 'detail': {'initial': True}})
    if record.get('pending_escalations'):
        faults.append({'code': 'escalations_pending', 'detail': {'count': _length(record['pending_escalations'])}})
    if record.get('recovery_attempt_failed'):
        faults.append({'code': 'recovery_failed', 'detail': {'failed': True}})
    if record.get('input_undelivered'):
        faults.append({'code': 'input_undelivered', 'detail': {'count': _length(record['input_undelivered'])}})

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
        last = record.get('last_outcome') or {}
        outcome = last.get('outcome') if last.get('input') == record['last_input_uuid'] else None
        episode = {'state': 'closed', 'input': record['last_input_uuid'],
                   'outcome': outcome if outcome in ('succeeded', 'failed', 'interrupted') else 'unknown'}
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
        account=None,
        process=process, turn=turn, episode=episode, work=work,
        schedule={'coverage': 'complete', 'calls': [], 'denied': 0},  # DISABLE_CRON=1, proved per generation
        settled_since=settled_since, close=record.get('close'), holds=record.get('holds') or (),
        items=record.get('items') or (), faults=faults, forgotten=_forgotten(record),
        unknown=['outcome'] if episode['outcome'] == 'unknown' else (),
        store={'kind': 'host_claude', 'identity': None})


def _neon_schedule(record, source):
    """Effective calls already retained by hooks, plus the unlatched per-generation transcript surplus (§4.5).
    H2.2 owns the scan and the denial facts; pre-H2.2 records have unknown coverage, never invented empty coverage.
    ``lost`` names generations whose committed captures are unavailable: a connected prefix alone cannot prove that
    every generation was scanned. An absent lost list reads empty until H2.2 publishes it."""
    calls = []
    for row in record.get('native_schedules') or ():
        kind = ('cron' if row.get('CronExpression') else 'timer' if row.get('DurationSeconds') is not None
                else 'unknown')
        calls.append({'key': 'hook:' + str(row.get('tool_call_id')), 'generation': row.get('generation'),
                      'kind': kind, 'source': 'hook'})
    denied = record.get('schedule_denied')
    denied = denied if isinstance(denied, list) else []
    scan = record.get('schedule_scan')
    scan = scan if isinstance(scan, dict) else {}
    requests_by_generation, denied_by_generation = {}, {}
    for generation in (scan.get('requests') or {}).values():
        requests_by_generation[generation] = requests_by_generation.get(generation, 0) + 1
    for row in denied:
        generation = row.get('generation')
        denied_by_generation[generation] = denied_by_generation.get(generation, 0) + 1
    for generation in sorted(requests_by_generation):
        surplus = max(0, requests_by_generation[generation] - denied_by_generation.get(generation, 0))
        calls.extend({'key': f'transcript:{generation}:{n}', 'generation': generation,
                      'kind': 'unknown', 'source': 'transcript'} for n in range(surplus))
    prefix, live_from = scan.get('prefix_through'), scan.get('live_from')
    last_step = source.get('last_step', -1 if not source.get('offset') else None)
    complete = (isinstance(record.get('schedule_denied'), list) and bool(scan) and not scan.get('lost') and
                type(prefix) is int and
                (prefix >= live_from - 1 if type(live_from) is int else
                 type(last_step) is int and prefix >= last_step))
    return {'coverage': 'complete' if complete else 'unknown', 'calls': calls, 'denied': len(denied)}


# @beacon[
#   id=opc@card_writer.neon_card,
#   slice_labels=opc-session-lifecycle,opc-neon-host,
#   kind=ast,
#   comment=The one writer of card/1 for Neon from the execution and stored source; maps stamped account, pending inputs to open episodes and inherited prior-generation inputs to unknown outcome, host terminal tasks to ended, work and schedule coverage, whole witness or census-proved absence, per-generation release and summarized delivery faults without a file or clock read.,
# ]
def neon_card(record, *, source, delivery=None):
    """Build Neon's ``card/1`` (§3.5), never observe, reconcile or decide a phase.

    ``source`` is the generation's stored row (``Transcript.source``'s one keyed read), not a transcript. An idle
    unfinished observation reads unknown work. A never-turned generation is natively idle by construction; after a
    turn, non-idleness with neither task nor wake leaves coverage unknown. The optional full stored delivery report
    contributes a current-turn delivery fault (the count, with details retained in the report); a close-gate build
    omits it and lists ``delivery`` in ``unknown``.
    Schedule coverage also reads the scan's lost-generation list; the prefix must cover the live boundary with no
    lost capture.
    Episodes use the execution's active response, pending input IDs and last input ID; a pending input reads open,
    as approved for this additive landing in [ap:IDO1IF]. Distinguishing an unanswered receipt from a responded but
    unconsumed receipt needs a later stored receipt summary, not an extra input or store read in this writer.
    Host terminal task states map to ended; all other host statuses map to running, as the host's task reader treats
    them. Existing ended entries, end reasons and coverage are preserved. The constructors own the shape, list caps
    and defaults; this writer only maps the host's facts."""
    from .antigravity import _TERMINAL_TASK_STATES, _is_current_turn_result, terminal_error

    source = source if isinstance(source, dict) else {}
    generation = record.get('generation')
    owner, state = record.get('owner'), record.get('state')
    witness = record.get('process_witness')
    evidence = record.get('owner_evidence')
    absent = (isinstance(evidence, dict) and bool(witness) and evidence.get('process_witness') == witness and
              evidence.get('generation') == generation and bool(record.get('run_dir')) and
              evidence.get('run_dir') == record['run_dir'] and evidence.get('process_checked') is True and
              evidence.get('process_absent') is True and evidence.get('lock_held') is False)
    if isinstance(evidence, dict) and evidence.get('census_checked') is True:
        same = evidence.get('generation') == generation and bool(record.get('run_dir')) and (
            evidence.get('run_dir') == record['run_dir'])
        no_frontend = (not witness and (record.get('close') or {}).get('finished_by') in ('no_process', 'abandoned'))
        witnessed_absent = (bool(witness) and evidence.get('process_witness') == witness and
                            evidence.get('process_absent') is True and evidence.get('lock_held') is not True)
        absent = absent or bool(same and evidence.get('binding_processes') == 0 and
                                (no_frontend or witnessed_absent))
    process_state = ('absent' if owner == 'gone' else
                     'starting' if owner == 'owned' and state in ('registered', 'starting', 'initializing') and
                     not record.get('start_failure') else 'alive' if owner == 'owned' else 'unknown')
    release = record.get('release')
    release = release if isinstance(release, dict) else {}
    process = {
        'state': process_state,
        'ready': bool(state == 'ready' and record.get('setup_complete') and (record.get('choices') or {}).get('verified')),
        'witness': witness, 'absence_proved': absent,
        'released': (release.get('released_at') is not None
                     if owner == 'gone' and release.get('generation') == generation else None),
        'unreleased_generations': int(bool(release.get('outstanding'))) + sum(
            bool(previous.get('outstanding')) for previous in release.get('previous') or ()),
        'transport': 'channels' if record.get('channels') is not None else 'pipe' if witness else None}
    turn_state = ('in_progress' if record.get('own_turn') == 'running' or record.get('active_response') else
                  'idle' if record.get('own_turn') == 'idle' else 'unknown')
    pending = list(dict.fromkeys([*(record.get('pending_inputs') or ()),
                                  *(record.get('pending_message_uuids') or ())]))
    error = terminal_error(record.get('terminal_error'))
    outcome = 'interrupted' if error and error['category'] == 'interrupted' else 'failed' if error else 'succeeded'
    current = record.get('last_input_uuid')
    history = record.get('generation_history')
    prior_input = (history[-1].get('last_input_uuid')
                   if isinstance(history, list) and history and isinstance(history[-1], dict) else None)
    inherited_input = bool(current and prior_input is not None and current == prior_input)
    if record.get('active_response') or pending:
        episode = {'state': 'open', 'input': current or (pending[0] if pending else None), 'outcome': None}
    elif current:
        episode = {'state': 'closed', 'input': current,
                   'outcome': 'unknown' if inherited_input else outcome}
    else:
        episode = {'state': 'none', 'input': None, 'outcome': None}

    tasks = record.get('tasks') or {}
    task_items = []
    for row in tasks.get('items') or ():
        task_state = str(row.get('state', 'running')).strip().lower()
        task_items.append({**row, 'state': 'ended' if task_state in _TERMINAL_TASK_STATES or task_state == 'ended'
                           else 'running'})
    native_idle = True if record.get('turned_generation') != generation else record.get('fully_idle')
    work = {'coverage': tasks.get('coverage', 'unknown'), 'tasks': task_items,
            'running': sum(row.get('state', 'running') == 'running' for row in task_items),
            'wake': 'pending' if record.get('wake_pending') is True else
                    'none' if record.get('wake_pending') is False else 'unknown',
            'pending_inputs': len(pending), 'retry': bool(record.get('native_retry_active')),
            'recovery': False, 'native_idle': native_idle, 'advisories': []}
    unknown = []
    if episode['outcome'] == 'unknown':
        unknown.append('outcome')
    if native_idle is not True and not task_items and record.get('wake_pending') is not True:
        work['coverage'] = 'unknown'
        unknown.append('native_idle')
    if turn_state == 'idle' and (source.get('pending') or source.get('prefix_ok') is False or
                                source.get('reconciled') is False or record.get('observation_unavailable') or
                                delivery is not None and delivery.get('observation_pending')):
        work['coverage'] = 'unknown'
        unknown.append('observation')
    faults = []
    if error:
        faults.append({'code': 'terminal_error', 'detail': error['message']})
    if record.get('native_model_mismatch'):
        faults.append({'code': 'model_mismatch', 'detail': record['native_model_mismatch']})
    if record.get('protocol_unknown_reason'):
        faults.append({'code': 'uncertain_input', 'detail': record['protocol_unknown_reason']})
    if delivery is None:
        unknown.append('delivery')
    else:
        bad = sum(bool(row.get('required')) and _is_current_turn_result(record, row) and
                  row.get('state') in ('incomplete', 'unknown', 'compacted')
                  for row in delivery.get('results') or ())
        if bad:
            faults.append({'code': 'delivery_incomplete', 'detail': {'count': bad}})
    raw_account = record.get('account')
    account = ({'identity': raw_account['identity'], 'label': raw_account['label']}
               if isinstance(raw_account, dict)
               and isinstance(raw_account.get('identity'), str) and raw_account['identity']
               and isinstance(raw_account.get('label'), str) and raw_account['label']
               else None)
    labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
    return card(
        id=record.get('execution_id'), runtime='neon', native_id=record.get('native_session_id'), generation=generation,
        lifetime_class=lifetime_class(labels, record.get('role')),
        identity={key: record.get(key) for key in ('program', 'socket', 'parent', 'role', 'agent')}, labels=labels,
        account=account,
        process=process, turn={'state': turn_state, 'started_by': record.get('turn_started_by'),
                              'boundary_at': record.get('boundary_at')},
        episode=episode, work=work, schedule=_neon_schedule(record, source),
        settled_since=record.get('settled_since'), close=record.get('close'), holds=record.get('holds') or (),
        items=record.get('items') or (), faults=faults, forgotten=record.get('forgotten'), unknown=unknown,
        store={'kind': 'host_neon', 'identity': None})
