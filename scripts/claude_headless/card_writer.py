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
#   comment=Publish Claude card/1 from stored settlement and consumed-input facts, preserving background waits, failed-launch provenance and the force-close latch. Carry exact generation release and previous checklists through Meta so Close reconciles without another host RPC.,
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
    read time. Launch failures carry additive ``has_run_dir`` evidence; launch blocks keep their existing detail.
    The stored generation release checklist, including previous generations, passes through unchanged.
    The optional stored force-close latch passes to the constructor so canonical lifecycle state reflects force closure."""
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
    work = {'coverage': 'complete', 'tasks': [], 'running': 0, 'wake': 'none', 'pending_inputs': 0,
            'unconsumed_inputs': 0, 'retry': False,
            'recovery': 'pending_recovery' in codes, 'native_idle': None, 'advisories': []}
    faults = ([{'code': 'infrastructure_error', 'detail': str(record['infrastructure_error'])}]
              if 'infrastructure_error' in codes else [])
    halt = record.get('quota_halt')
    if isinstance(halt, dict) and halt.get('generation') == generation:
        faults.append({'code': 'quota_halt', 'detail': {'generation': generation, 'status': halt.get('status')}})
    if state in ('launch_blocked', 'launch_failed'):
        detail = {'state': state}
        if state == 'launch_failed':
            detail['has_run_dir'] = bool(record.get('run_dir'))
        faults.append({'code': state, 'detail': detail})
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
        work['unconsumed_inputs'] = work['pending_inputs']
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
        work['unconsumed_inputs'] = work['pending_inputs']
        work['retry'] = 'native_retry_active' in mapped
        if 'background_tasks' in mapped:
            work['tasks'] = _tasks(record)
            work['running'] = len(work['tasks']) or 1
        if {'background_unsettled', 'background_level_unknown', 'protocol_attention'} & mapped:
            work['coverage'] = 'unknown'
        work['wake'] = 'pending' if 'native_wake_pending' in mapped else 'none'
        if 'native_turn_active' in mapped and record.get('primary_turn_open') is not False:
            turn['state'] = 'in_progress'
        elif 'native_not_idle' in mapped and 'native_turn_active' not in mapped:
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
        episode = {'state': 'open', 'input': record.get('last_input_uuid'), 'outcome': None,
                   'consumed': not bool(record.get('pending_message_uuids'))}
    elif record.get('last_input_uuid'):
        last = record.get('last_outcome') or {}
        outcome = last.get('outcome') if last.get('input') == record['last_input_uuid'] else None
        episode = {'state': 'closed', 'input': record['last_input_uuid'],
                   'outcome': outcome if outcome in ('succeeded', 'failed', 'interrupted') else 'unknown',
                   'consumed': None}
    else:
        episode = {'state': 'none', 'input': None, 'outcome': None, 'consumed': None}
    since = record.get('settled_since')
    settled_since = ({'mono': since, 'boot_id': boot_id, 'at': settled_at}
                     if type(since) in (int, float) and not isinstance(since, bool) else None)
    labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
    return card(
        id=record.get('execution_id'), runtime='claude', native_id=record.get('native_uuid'), generation=generation,
        lifetime_class=lifetime_class(labels, record.get('role')),
        identity={key: record.get(key) for key in ('program', 'socket', 'parent', 'role', 'agent')}, labels=labels,
        account=None, operator_force_closed=record.get('operator_force_closed') or None,
        process=process, turn=turn, episode=episode, work=work,
        schedule={'coverage': 'complete', 'calls': [], 'denied': 0},  # DISABLE_CRON=1, proved per generation
        settled_since=settled_since, close=record.get('close'), release=record.get('release'),
        holds=record.get('holds') or (),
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
#   comment=Publish Neon card/1 from stored execution source and delivery facts, preserving own-turn, consumed-input, force-close, observation and schedule evidence. Carry exact generation release and previous checklists through Meta without another host RPC.,
# ]
def neon_card(record, *, source, delivery=None):
    """Build Neon's ``card/1`` (§3.5, rev 2.6), never observe, reconcile or decide a phase.

    ``source`` is the generation's stored row (``Transcript.source``'s one keyed read), not a transcript. An idle
    unfinished observation reads unknown work, adding ``observation_pending`` when transient so an absent process
    waits for part 1's observer while permanent observation faults read attention. ``turn.state`` comes from
    ``own_turn`` alone; ``active_response`` opens ``episode``. Only a positively never-turned generation is natively
    idle by construction (an explicit ``fully_idle: False`` or any turn evidence is never overridden); after a turn,
    non-idleness with no running task and no due wake leaves coverage unknown. The optional full stored delivery report
    contributes current-turn or post-turn/absent delivery faults; a close-gate build omits it and lists ``delivery``
    in ``unknown``. Schedule coverage also reads the scan's lost-generation list; the prefix must cover the live
    boundary with no lost capture. Host terminal task states map to ended; all other host statuses map to running,
    preserving ended entries, end reasons and coverage. The constructors own the shape, list caps and defaults; this
    writer only maps facts, including the full optional force-close latch and consumed-input UUID mirror dedup.
    The stored generation release checklist, including previous generations, passes through unchanged."""
    from .antigravity import _TERMINAL_TASK_STATES, _is_current_turn_result, never_turned_record, terminal_error

    source = source if isinstance(source, dict) else {}
    generation = record.get('generation')
    owner, state = record.get('owner'), record.get('state')
    witness = record.get('process_witness')
    evidence = record.get('owner_evidence')
    error = terminal_error(record.get('terminal_error'))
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
                     not record.get('start_failure') and not record.get('protocol_unknown_reason') and not error
                     else 'alive' if owner == 'owned' else 'unknown')
    release = record.get('release')
    release = release if isinstance(release, dict) else {}
    choices = record.get('choices') if isinstance(record.get('choices'), dict) else {}
    process = {
        'state': process_state,
        'ready': bool(state == 'ready' and record.get('setup_complete') and choices.get('verified')),
        'witness': witness, 'absence_proved': absent,
        'released': (release.get('released_at') is not None
                     if owner == 'gone' and release.get('generation') == generation else None),
        'unreleased_generations': int(bool(release.get('outstanding'))) + sum(
            bool(previous.get('outstanding')) for previous in release.get('previous') or ()),
        'transport': 'channels' if record.get('channels') is not None else 'pipe' if witness else None}
    turn_state = ('in_progress' if record.get('own_turn') == 'running' else
                  'idle' if record.get('own_turn') == 'idle' else 'unknown')
    pending = list(dict.fromkeys([*(record.get('pending_inputs') or ()),
                                  *(record.get('pending_message_uuids') or ())]))
    raw_unconsumed = record.get('unconsumed_inputs')
    if isinstance(raw_unconsumed, list):
        pending_set = set(record.get('pending_inputs') or ())
        extra_pending = [mid for mid in (record.get('pending_message_uuids') or ()) if mid not in pending_set]
        unconsumed = list(dict.fromkeys([*raw_unconsumed, *extra_pending]))
        unconsumed_count = len(unconsumed)
        episode_consumed = (unconsumed_count == 0)
    else:
        unconsumed_count = len(pending)
        episode_consumed = False  # Fail closed on pre-H4 records lacking unconsumed_inputs (C2/C6).
    active_responses = record.get('active_responses')
    has_active_rpc = bool(isinstance(active_responses, dict) and active_responses) or bool(record.get('active_response'))
    final_response = record.get('final_response')
    positive_final = isinstance(final_response, dict) and final_response.get('stopReason') == 'end_turn'
    current = record.get('last_input_uuid')
    history = record.get('generation_history')
    prev_entry = history[-1] if isinstance(history, list) and history and isinstance(history[-1], dict) else None
    inherited_input = bool(current and prev_entry is not None and current == prev_entry.get('last_input_uuid'))
    outcome = ('interrupted' if error and error['category'] == 'interrupted' else
               'failed' if error or not positive_final else 'succeeded')
    if has_active_rpc or pending:
        episode = {'state': 'open', 'input': current or (pending[0] if pending else None),
                   'outcome': None, 'consumed': episode_consumed}
    elif current:
        episode = {'state': 'closed', 'input': current,
                   'outcome': 'unknown' if inherited_input else outcome, 'consumed': None}
    elif positive_final:
        episode = {'state': 'closed', 'input': None, 'outcome': outcome, 'consumed': None}
    else:
        episode = {'state': 'none', 'input': None, 'outcome': None, 'consumed': None}

    tasks = record.get('tasks') or {}
    task_items = []
    for row in tasks.get('items') or ():
        task_state = str(row.get('state', 'running')).strip().lower()
        task_items.append({**row, 'state': 'ended' if task_state in _TERMINAL_TASK_STATES or task_state == 'ended'
                           else 'running'})
    hook_coverage = record.get('hook_coverage') if isinstance(record.get('hook_coverage'), dict) else {}
    never_turned = never_turned_record(record)
    has_turned = not never_turned
    native_idle = True if never_turned else record.get('fully_idle')
    running_tasks = sum(row.get('state', 'running') == 'running' for row in task_items)
    work = {'coverage': tasks.get('coverage', 'unknown'), 'tasks': task_items,
            'running': running_tasks,
            'wake': 'pending' if record.get('wake_pending') is True else
                    'none' if record.get('wake_pending') is False else 'unknown',
            'pending_inputs': len(pending), 'unconsumed_inputs': unconsumed_count,
            'retry': bool(record.get('native_retry_active')),
            'recovery': False, 'native_idle': native_idle, 'advisories': []}
    unknown = []
    if episode['outcome'] == 'unknown':
        unknown.append('outcome')
    if native_idle is not True and running_tasks == 0 and record.get('wake_pending') is not True:
        work['coverage'] = 'unknown'
        unknown.append('native_idle')
    raw_unavailable = record.get('observation_unavailable')
    obs_unavailable = bool(
        raw_unavailable and (
            not isinstance(raw_unavailable, dict)
            or raw_unavailable.get('generation') in (None, generation)
        )
    )
    permanent_obs_failure = (
        obs_unavailable
        or source.get('prefix_ok') is False
        or bool(source.get('continuity_lost'))
    )
    transient_obs_pending = (
        source.get('reconciled') is False
        or bool(source.get('pending'))
        or (delivery is not None and bool(delivery.get('observation_pending')))
    )
    if turn_state == 'idle' and (permanent_obs_failure or transient_obs_pending):
        work['coverage'] = 'unknown'
        unknown.append('observation')
        if not permanent_obs_failure and transient_obs_pending:
            unknown.append('observation_pending')
    faults = []
    if error:
        faults.append({'code': 'terminal_error', 'detail': error['message']})
    if record.get('native_model_mismatch'):
        faults.append({'code': 'model_mismatch', 'detail': record['native_model_mismatch']})
    if record.get('setup_complete') and not choices.get('verified'):
        faults.append({'code': 'choices_unverified',
                       'detail': choices.get('reason') or 'model/effort choices are not verified'})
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
        elif 'observation_pending' not in unknown and (turn_state == 'idle' or process_state == 'absent'):
            if delivery.get('required_incomplete'):
                incomplete_ids = delivery.get('incomplete_result_ids')
                unconsumed = (len(incomplete_ids) if isinstance(incomplete_ids, list) and incomplete_ids else
                              sum(bool(row.get('required')) and _is_current_turn_result(record, row) and
                                  row.get('state') != 'delivered' for row in delivery.get('results') or ()))
                detail = ({'count': unconsumed} if unconsumed else
                          (delivery.get('reason') or 'required delivery is incomplete'))
                faults.append({'code': 'delivery_incomplete', 'detail': detail})
            elif delivery.get('complete') is False and (has_turned or hook_coverage.get('state') == 'incomplete'):
                faults.append({'code': 'delivery_incomplete',
                               'detail': delivery.get('reason') or 'delivery is incomplete'})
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
        account=account, operator_force_closed=record.get('operator_force_closed') or None,
        process=process, turn={'state': turn_state, 'started_by': record.get('turn_started_by'),
                              'boundary_at': record.get('boundary_at')},
        episode=episode, work=work, schedule=_neon_schedule(record, source),
        settled_since=record.get('settled_since'), close=record.get('close'), release=record.get('release'),
        holds=record.get('holds') or (),
        items=record.get('items') or (), faults=faults, forgotten=record.get('forgotten'), unknown=unknown,
        store={'kind': 'host_neon', 'identity': None})
