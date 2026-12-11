"""The host owns a close after admission. A caller owns only its shielded wait.

One terminal path for Neon and Claude: the runtime's own close act, bounded
escalation, witnessed exit, census, then an idempotent generation release.
"""
import asyncio
import contextlib
import copy
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

from session_card import add_item, decider, end_item, item
from . import census

RPC_S = 30
TERM_S = 10
KILL_S = 10
RELEASE_STUCK_S = 300
ENTRIES = ('registry', 'tasks', 'readers', 'syncer_watch', 'owner_lock')
CLOSE_MODES = frozenset(('automatic', 'handover', 'operator', 'force', 'final', 'setup_cleanup'))
READMISSION_MODES = frozenset(('automatic', 'operator', 'handover', 'force'))  # every retry still takes the fresh gate


def validate_request(execution_id, generation, close_id, mode, decided):
    """Validate the frozen actuator identity, not another close policy."""
    from .collector import validate_decider
    if not isinstance(execution_id, str) or not execution_id.startswith(('cc-', 'agy-')):
        raise ValueError('close_session requires an exact execution_id')
    if type(generation) is not int or generation < 0:
        raise ValueError('generation must be a non-negative integer')
    if close_id != f'close:{execution_id}:{generation}':
        raise ValueError('close_id must name the exact execution and generation')
    if mode not in CLOSE_MODES:
        raise ValueError('invalid close mode')
    return validate_decider(decided, default_kind=None, allow_attested=True)


# @beacon[
#   id=opc@close_task.receipt,
#   slice_labels=opc-session-lifecycle,opc-host-core,
#   kind=ast,
#   comment=Read exact generation actuator receipts and retained release evidence without issuing another effect; missing history or absence evidence never becomes a successful release.,
# ]
def receipt(record, generation, close_id, *, status=None, code=None, card=None):
    """Read the current or historical generation's actual receipt; missing evidence proves nothing."""
    current = record
    if record.get('generation') != generation:
        current = next((row for row in record.get('generation_history') or ()
                        if row.get('generation') == generation), None)
        if current is None:
            raise ValueError('generation does not match a retained execution')
    closing = current.get('close') or {}
    if closing.get('close_id') not in (None, close_id):
        raise ValueError('close identity does not match the durable generation')
    release = current.get('release')
    if not isinstance(release, dict) or release.get('generation') != generation:
        all_release = record.get('release') or {}
        release = next((row for row in [all_release, *(all_release.get('previous') or [])]
                        if row.get('generation') == generation), None)
    absent = ((card or {}).get('process') or {}).get('absence_proved') is True
    absent = absent or (isinstance(release, dict) and release.get('released_at') is not None)
    if current is not record:
        absent = absent or current.get('exited_at') is not None
    if status is None:
        if absent:
            status = 'already_absent'
        elif closing.get('preempted'):
            status, code = 'preempted', closing['preempted']
        elif closing.get('state') == 'closing':
            status = 'already_closing'
        else:
            return None
    return {'ok': status != 'preempted', 'status': status, 'code': code,
            'close_id': close_id, 'generation': generation, 'absence_proved': bool(absent),
            'finished_by': 'already_absent' if absent else closing.get('finished_by'),
            'exited_at': current.get('exited_at'),
            'release': ({key: copy.deepcopy(release.get(key))
                         for key in ('generation', 'outstanding', 'released_at')}
                         if isinstance(release, dict) else None)}


def retire_collection_items(record, generation, *, at):
    """After witnessed absence, end only this generation's obsolete private-collector causes."""
    from .collector import end_items_on_record
    return end_items_on_record(
        record, lambda row: (row.get('key') or [])[:2] == [record['execution_id'], generation]
        and _item_reason_code(row) == 'stalled', at=at)


def close_gate(session, mode, *, admitted=False):
    """Call the R1 pure oracle lazily; F1-based hosts do not import an unavailable engine seam at startup."""
    from engine.meta.closes import card_close_mode
    from session_card import may_close
    from .collector import BOOT_ID
    from .card_writer import claude_card, neon_card
    record = copy.deepcopy(session.record)
    closing = record.get('close') or {}
    if admitted:
        record['close'] = {'state': 'none', 'generation': record['generation']}
        record['state'] = closing.get('prior_state', 'ready')
        own_control = getattr(session, '_close_control_id', None)
        if own_control:
            record['pending_control_requests'] = [
                rid for rid in record.get('pending_control_requests') or () if rid != own_control]
        # Only neutralize this act's clock invalidation, never a new native boundary.
        boundary = record.get('boundary_at') if _neon(session) else record.get('last_activity_at')
        if boundary == closing.get('boundary_at'):
            record['settled_since'] = copy.deepcopy(closing.get('settled_since'))
    card = (neon_card(record, source=session.transcript.source()) if _neon(session) else
            claude_card(record, live=(session.process is not None, None, False, None)))
    host = getattr(session, 'host', None)
    now = getattr(host, 'monotonic', time.monotonic)()
    return may_close(card, mode=card_close_mode(mode), now_mono=now, boot_id=BOOT_ID)


# @beacon[
#   id=opc@close_task.preflight,
#   slice_labels=opc-session-lifecycle,opc-host-core,
#   kind=ast,
#   comment=Before the first native effect recheck the fresh card with the canonical mode mapping and pure oracle. An effect, retained signal intent or Claude EOF makes escalation irrevocable; a pre-effect refusal rolls back the unwritten channel control before returning typed preemption.,
# ]
def preflight(session):
    """Gate the first effect under command_lock and roll back unwritten controls; irreversible work escalates."""
    closing = session.record.get('close') or {}
    if not closing.get('close_id'):
        return True
    if (closing.get('effect_started') or closing.get('signal_intents')
            or (not _neon(session) and getattr(session, 'input_ended', None) is not None
                and session.input_ended.is_set())):
        return True
    gate = close_gate(session, closing['mode'], admitted=True)
    if gate['ok'] or closing['mode'] in ('force', 'final', 'setup_cleanup'):
        return True
    preempt(session, 'close_preempted:' + gate['code'])
    return False


# @beacon[
#   id=opc@close_task.preempt,
#   slice_labels=opc-session-lifecycle,opc-host-core,
#   kind=ast,
#   comment=Roll back one pre-effect close under command_lock: retire only its unwritten Claude end-session control and cache, restore readiness or the storage-release target, and resolve typed preemption before persisting the control and session together. Never used after a native effect.,
# ]
def preempt(session, code, *, closing=None, state=None):
    """One rollback for preflight refusal and non-force writer failure, never an irreversible close."""
    record = session.record
    closing = closing if closing is not None else record['close']
    closing.update(state='none', step=None, preempted=code)
    record.update(close=closing, close_reason=None)
    state = state if state is not None else closing.get('prior_state', 'ready')
    if getattr(session, 'infrastructure_error', None):
        record['state_before_infrastructure_error'] = state
    else:
        record['state'] = state
    request_id = None
    if not _neon(session):
        process = session.process
        end = getattr(process, 'end_request', None) or {}
        request_id = getattr(session, '_close_control_id', None) or end.get('request_id')
        if process is not None and hasattr(process, 'end_request'):
            process.end_request = None
        session._close_control_id = None
        record['pending_control_requests'] = [
            rid for rid in record.get('pending_control_requests') or () if rid != request_id]
    future = getattr(session, '_close_effect', None)
    if future is not None and not future.done():
        future.set_result('preempted')
    store = _store_of(session)
    with _batch(store):
        if request_id is not None and store is not None:
            control = store.get('controls', session.sid, request_id)
            if control is not None and control.get('status') == 'pending':
                control.update(status='withheld', reason=code)
                store.put('controls', session.sid, control, request_id)
        _save(session)


def effect_started(session, *, acknowledge=True):
    """Latch an irreversible effect; Claude's writer acknowledges only after its completion or failure."""
    closing = session.record.get('close') or {}
    if closing.get('close_id'):
        closing['effect_started'] = True
        future = getattr(session, '_close_effect', None)
        if acknowledge and future is not None and not future.done():
            future.set_result('admitted')


# @beacon[
#   id=opc@close_task.admit,
#   slice_labels=opc-session-lifecycle,opc-host-core,
#   kind=ast,
#   comment=Admit one engine request under the session command lock after the existing durability fence and exact pure oracle; stamp identity and forced compatibility, cancel handover recoveries only after admission, and retain one close task without awaiting exit.,
# ]
async def admit(owner, session, *, close_id, mode, decided):
    """Shared Claude/Neon actuator admission; the engine owns selection and termination slots."""
    if hasattr(session, 'durable'):
        await session.durable()
    gate = close_gate(session, mode)
    if not gate['ok'] and mode not in ('force', 'final', 'setup_cleanup'):
        return receipt(session.record, session.record['generation'], close_id,
                       status='preempted', code='close_preempted:' + gate['code'])
    record = session.record
    requested = time.time()
    closing = {'state': 'closing', 'step': 'rpc' if session.process is not None else 'terminate',
               'generation': record['generation'], 'close_id': close_id, 'mode': mode,
               'decider': copy.deepcopy(decided), 'requested_at': requested,
               'closed_at': None, 'finished_by': None, 'timed_out': False,
               'prior_state': record.get('state'), 'settled_since': copy.deepcopy(record.get('settled_since')),
               'boundary_at': copy.deepcopy(record.get('boundary_at') if _neon(session)
                                             else record.get('last_activity_at'))}
    if mode == 'force':
        record['operator_force_closed'] = {'generation': record['generation'], 'mode': 'forced',
                                           'decider': copy.deepcopy(decided), 'at': requested}
    record.update(close=closing, state='closing' if _neon(session) else 'input_closing')
    if mode == 'handover':
        supervisor = getattr(getattr(session, 'host', owner), 'supervisor', None)
        if supervisor is not None and hasattr(supervisor, 'cancel_recovery'):
            supervisor.cancel_recovery(session, 'retired Conductor handover')
            for key, task in list(getattr(supervisor, 'actions', {}).items()):
                if isinstance(key, tuple) and key[0] in (session.sid, record['execution_id']) and not task.done():
                    task.cancel()
            rid = record.get('pending_recovery')
            recovery = session.store.get('recoveries', session.sid, rid) if rid else None
            if recovery is not None and recovery.get('status') in ('scheduled', 'blocked'):
                recovery.update(status='cancelled', operator_disposition='retired Conductor handover')
                session.store.put('recoveries', session.sid, recovery, rid)
                record['pending_recovery'] = None
        for task in getattr(session, 'prompt_tasks', {}).values():
            if not task.done():
                task.cancel()
        for name in ('recovery_task', 'background_wait_task'):
            task = getattr(session, name, None)
            if task is not None and not task.done():
                task.cancel()
    _save(session)
    session._close_effect = asyncio.get_running_loop().create_future()
    if not _neon(session) and session.process is not None:
        session.record['close_reason'] = mode
        session.writes.put_nowait('close_input')
    start(owner, session, first_step=closing['step'])
    return receipt(record, record['generation'], close_id, status='admitted')


async def _close_rpc(session):
    """Use Neon's existing five-field writer seam, not a second native writer or a pre-barrier policy check."""
    identity = str(uuid.uuid4())
    frame = {'jsonrpc': '2.0', 'id': identity, 'method': 'session/close',
             'params': {'sessionId': session.record.get('native_session_id')}}
    raw = (json.dumps(frame, separators=(',', ':')) + '\n').encode()
    response = session.pending[identity] = asyncio.get_running_loop().create_future()
    done = asyncio.get_running_loop().create_future()
    async with session.command_lock:
        offset = session.store.append_raw(Path(session.record['run_dir']) / 'stdin.bin', 'stdin', raw)
        session.store.agy_put('control', session.sid, {
            'rpc_id': identity, 'method': 'session/close', 'request': frame, 'status': 'write intent',
            'generation': session.record['generation'], 'offset': offset, 'bytes': len(raw)}, identity)
        await session.durable()

        def gate():
            return None if preflight(session) else ('close_preempted', 'fresh work or hold preempted close')

        session.writes.put_nowait((identity, raw, gate, lambda: effect_started(session), done))
        try:
            await done
        except Exception:
            if (session.record.get('close') or {}).get('preempted'):
                session.pending.pop(identity, None)
                response.cancel()
                return 'preempted'
            raise
    return await asyncio.shield(response)


def served(host):
    """The listener has bound: release pending lifecycle work, with no pass or store read."""
    event = getattr(host, '_lifecycle_served', None)
    if event is not None:
        event.set()


async def _after_serve(owner, session):
    host = getattr(session, 'host', getattr(owner, 'host', owner))
    if ((getattr(session, 'adopted', False) or session.record.get('close_pending'))
            and hasattr(host, 'server') and host.server is None):
        event = getattr(host, '_lifecycle_served', None)
        if event is None:
            event = host._lifecycle_served = asyncio.Event()
        await event.wait()


def _neon(session):
    return 'host_uuid' in session.record


def _item_reason_code(entry):
    """An item's code, from a structured reason or a legacy string."""
    reason = entry.get('reason') if isinstance(entry, dict) else None
    return reason.get('code') if isinstance(reason, dict) else reason


def _item_identity(row):
    """One hashable identity for an item: subject, generation, reason code/subtype, raised_at."""
    key = row.get('key') if isinstance(row, dict) else None
    key = key if isinstance(key, list) else []
    slot = key[2] if len(key) > 2 else None
    if isinstance(slot, dict):
        slot = (slot.get('code'), slot.get('subtype'))
    return (key[0] if key else None, key[1] if len(key) > 1 else None, slot, row.get('raised_at'))


def _merge_items(current, record):
    """A late release changes its own items without losing a later hook or collector item."""
    rows = copy.deepcopy(current.get('items') or [])
    index = {_item_identity(row): row for row in rows}
    for row in record.get('items') or ():
        key = _item_identity(row)
        if key not in index:
            rows.append(copy.deepcopy(row))
        elif row.get('disposed') is not None:
            index[key]['disposed'] = copy.deepcopy(row['disposed'])
    current['items'] = rows


def _store_of(session):
    store = getattr(session, 'store', None)
    if store is not None:
        return store
    owner = getattr(session, 'host', None) or getattr(session, 'runtime', None)
    return getattr(owner, 'store', None) if owner is not None else None


@contextlib.contextmanager
def _deferred(store):
    if store is not None and hasattr(store, 'deferred'):
        with store.deferred():
            yield
    else:
        yield


@contextlib.contextmanager
def _batch(store):
    if store is not None and hasattr(store, 'batch'):
        with _deferred(store), store.batch(defer_sync=True):
            yield
    else:
        with _deferred(store):
            yield


def _save(session):
    record = session.record
    store = _store_of(session)
    with _deferred(store):
        if store is not None:
            current = (store.agy_get('execution', session.sid) if _neon(session)
                       else store.get('sessions', session.sid))
            if current and current.get('generation') != record['generation']:
                # A resumed generation owns the record now. Its predecessor may finish releasing,
                # but must never overwrite the new process, binding, inputs or close.
                owner = getattr(session, 'runtime', None) if _neon(session) else getattr(session, 'host', None)
                active = getattr(owner, 'sessions', {}).get(session.sid)
                if active is not None and active.record.get('generation') == current['generation']:
                    current = active.record
                release = current.get('release') or {}
                previous = [row for row in release.get('previous') or ()
                            if row['generation'] != record['generation']]
                if release.get('generation') != current['generation']:
                    if release.get('generation') is not None and release.get('generation') != record['generation']:
                        previous.append({key: copy.deepcopy(value) for key, value in release.items() if key != 'previous'})
                    release = current['release'] = {'generation': current['generation'],
                        'outstanding': [], 'released_at': None}
                if record.get('release'):
                    previous.append({key: copy.deepcopy(value) for key, value in record['release'].items()
                                     if key != 'previous'})
                release['previous'] = previous
                _merge_items(current, record)
                for generation in current.get('generation_history') or ():
                    if generation.get('generation') == record['generation']:
                        generation['close'] = copy.deepcopy(record.get('close'))
                        generation['release'] = copy.deepcopy(record.get('release'))
                if _neon(session):
                    store.agy_put('execution', session.sid, current)
                else:
                    store.put('sessions', session.sid, current)
                return
            if current and getattr(session, '_release_detached', False):
                # The registry was released; later owner reconciliation owns state/owner.
                # Finishing local descriptors must not roll that newer evidence back.
                current.update(close=copy.deepcopy(record.get('close')), release=copy.deepcopy(record.get('release')))
                if (current.get('state'), current.get('owner')) == getattr(session, '_release_saved_state', None):
                    current.update(state=record.get('state'), owner=record.get('owner'))
                    session._release_saved_state = (current.get('state'), current.get('owner'))
                if record.get('start_failure'):
                    current['start_failure'] = copy.deepcopy(record['start_failure'])
                for key in ('own_turn', 'own_turn_end_source', 'stop_omission_due_at'):
                    if key in record:
                        current[key] = record[key]
                for key in ('turn_interrupted_by_exit', 'turn_interrupted_by_exit_generation'):
                    if key in record:
                        current[key] = record[key]
                    else:
                        current.pop(key, None)
                _merge_items(current, record)
                if _neon(session):
                    store.agy_put('execution', session.sid, current)
                else:
                    store.put('sessions', session.sid, current)
                return
        if _neon(session):
            session.save()
        else:
            session.update()


def _state(owner):
    for name in ('close_tasks', 'release_tasks', 'releasing'):
        if not hasattr(owner, name):
            setattr(owner, name, {})


def _clear_neon_own_turn(record, *, finished_by=None, prior_close_state=None):
    """A closed or lost Neon process owns no turn: clear it, stop any omission and keep the crash witness.

    ``prior_close_state`` is the close row read strictly before the caller mutates it. A natural exit that cut
    through a running turn whose close was not already admitted is the one interruption recorded as
    ``process_absent``; every other clearing records ``close_admitted``. The witness is generation-scoped: only the
    same generation keeps ``process_absent`` through a later close, and a resumed generation drops a previous
    generation's crash fault instead of inheriting it.
    """
    gen = record.get('generation')
    was_closing_or_closed = prior_close_state in ('closing', 'closed')
    interrupted = (record.get('own_turn') == 'running' and finished_by == 'natural_exit'
                   and not was_closing_or_closed and not record.get('operator_force_closed'))
    record['own_turn'] = 'idle'
    record['stop_omission_due_at'] = None
    if interrupted:
        record['own_turn_end_source'] = 'process_absent'
        record['turn_interrupted_by_exit'] = True
        record['turn_interrupted_by_exit_generation'] = gen
    elif (record.get('own_turn_end_source') == 'process_absent'
          and record.get('turn_interrupted_by_exit_generation') == gen):
        pass
    else:
        record['own_turn_end_source'] = 'close_admitted'
        if record.get('turn_interrupted_by_exit_generation') != gen:
            record.pop('turn_interrupted_by_exit', None)
            record.pop('turn_interrupted_by_exit_generation', None)


def _close(session, **changes):
    record = session.record
    prior_close = record.get('close') if isinstance(record.get('close'), dict) else {}
    prior_close_state = prior_close.get('state')
    value = {'state': 'closing', 'step': 'rpc', 'generation': record['generation'],
             'timed_out': False, 'finished_by': None, 'decider': decider('unknown'),
             'requested_at': time.time(), 'closed_at': None, **(record.get('close') or {})}
    if value['state'] == 'none':
        value.update(state='closing', step='rpc', requested_at=time.time())
    if value.get('decider') is None:
        value['decider'] = decider('unknown')
    value.update(changes)
    record['close'] = value
    if _neon(session) and (value.get('state') == 'closed' or record.get('owner') == 'gone'):
        _clear_neon_own_turn(record, finished_by=value.get('finished_by'), prior_close_state=prior_close_state)
    _save(session)
    return value


def raise_item(session, reason, detail, *, subtype=None):
    record = session.record
    record['items'] = add_item(record.get('items'), item(
        record['execution_id'], record['generation'], reason, subtype=subtype, raised_at=time.time(), detail=detail))
    _save(session)


def _end_items(session, reasons):
    session.record['items'] = [
        end_item(entry, at=time.time()) if entry.get('disposed') is None and _item_reason_code(entry) in reasons
        else entry
        for entry in session.record.get('items') or ()]


def _alive(record):
    return census.frontend_alive(record)


def _signal(proof, sig):
    """Confirm pid, start ticks and boot at the signal's instant; never signal a reused pid."""
    from .host import witness
    if not proof or witness(proof['pid']) != proof:
        return False
    try:
        os.kill(proof['pid'], sig)
        return True
    except ProcessLookupError:
        return False


def _witness_targets_alive(session):
    if _alive(session.record):
        return True
    binding_hash, env_name = census.binding_of(session.record)
    return any(census._remaining([row]) and census._bound(row['pid'], binding_hash, env_name)
               for row in getattr(session, '_close_bound_targets', ()))


async def _wait_exit(owner, session, seconds):
    """A process wait is shielded too: a step bound never cancels the exit observer."""
    process = session.process
    if process is not None:
        if process.returncode is not None:
            return True
        task = asyncio.create_task(process.wait())
        try:
            await asyncio.wait_for(asyncio.shield(task), seconds)
            return True
        except TimeoutError:
            return False
        finally:
            if not task.done():
                # Only our wrapper is retired, never process.wait's underlying pidfd/exit observer.
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    until = time.monotonic() + seconds
    while await asyncio.to_thread(_witness_targets_alive, session):
        if time.monotonic() >= until:
            return False
        await asyncio.sleep(min(.05, max(0, until - time.monotonic())))
    return True


# @beacon[
#   id=opc@close_task.start,
#   slice_labels=opc-session-lifecycle,opc-neon-host,opc-claude-host-sessions,
#   kind=ast,
#   comment=Retain one engine close task per exact generation and preserve legacy operator task lookup; duplicates return the existing task and never start a second act or block a successor generation behind old release work.,
# ]
def start(owner, session, *, first_step='rpc'):
    """Admission's task constructor; H2.4 awaits this returned task with shield, never cancels it."""
    _state(owner)
    key = ((session.sid, session.record['generation'])
           if (session.record.get('close') or {}).get('close_id') else session.sid)
    existing = owner.close_tasks.get(key)
    if existing is not None and not existing.done():
        return existing
    task = asyncio.create_task(run(owner, session, first_step=first_step),
                               name=f"close {session.record['execution_id']} generation {session.record['generation']}")
    owner.close_tasks[key] = task

    def finished(done):
        if owner.close_tasks.get(key) is done:
            owner.close_tasks.pop(key, None)
        if not done.cancelled() and done.exception() is not None:
            effect = getattr(session, '_close_effect', None)
            if effect is not None and not effect.done():
                effect.set_exception(done.exception())
            with _deferred(_store_of(session)):
                session.event('close_task_failed', {'error': type(done.exception()).__name__})
    task.add_done_callback(finished)
    return task


_CENSUS_ERRORS = (subprocess.SubprocessError, OSError, ValueError)


def _pid_of(value):
    """A positive integer pid from a link, a process or a bare number; ``None`` for anything else."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value if value > 0 else None
    return None


def _process_pid(process):
    """A still-running asyncio/subprocess handle's pid; a finished process contributes nothing."""
    if process is None or getattr(process, 'returncode', 0) is not None:
        return None
    return _pid_of(getattr(process, 'pid', None))


# @beacon[
#   id=opc@close_task._host_infra_pids,
#   slice_labels=opc-session-lifecycle,opc-claude-host-sessions,opc-neon-host,
#   kind=ast,
#   comment=The pids a close census must never collect: this host process and every live pid of its own service children (Reader fork parent, front, query and bulk workers, door, Projector, Neon observer worker), each read through getattr so a host that has none of them costs nothing.,
# ]
def _host_infra_pids(host):
    """This process plus its own service children; never a session's native process or another user of the binding.

    The host itself may legitimately carry the generation's binding (it was started from the same shell), and so do
    all of its service children. A census that matched the binding alone would end the host that is running it.
    """
    pids = {os.getpid()}
    reader = getattr(host, 'reader', None)
    if reader is not None:
        fork = getattr(reader, 'fork', None)
        pids.add(_pid_of(getattr(fork, 'pid', None)))
        pids.add(_pid_of(getattr(reader, 'pid', None)))
        for worker in getattr(reader, 'workers', ()) or ():
            pids.add(_pid_of(getattr(worker, 'pid', None)))
        door = getattr(reader, 'door', None)
        if door is not None:
            pids.add(_pid_of(getattr(door, 'pid', None)))
            pids.add(_process_pid(getattr(door, 'proc', None)))
    projector = getattr(host, 'projector', None)
    if projector is not None:
        try:
            pids.add(_pid_of(projector.pid))
        except Exception:
            pass
        pids.add(_process_pid(getattr(projector, 'proc', None)))
    antigravity = getattr(host, 'antigravity', None)
    observer = getattr(antigravity, 'observer', None) if antigravity is not None else None
    link = getattr(observer, 'link', None) if observer is not None else None
    if link is not None:
        pids.add(_process_pid(getattr(link, 'process', None)))
        pids.add(_pid_of(getattr(link, 'pid', None)))
    pids.discard(None)
    return pids


def _census_error(step, exc):
    """Structured public failure record for a census child timeout, non-zero exit, OSError or bad JSON."""
    detail = {'step': step, 'error': type(exc).__name__, 'message': str(exc)[:300]}
    if isinstance(exc, subprocess.TimeoutExpired):
        detail['timeout'] = exc.timeout
    elif isinstance(exc, subprocess.CalledProcessError):
        detail['returncode'] = exc.returncode
        stderr = (exc.stderr or '').strip() if isinstance(exc.stderr, str) else ''
        if stderr:
            detail['stderr'] = stderr[:300]
    return detail


def _infra_host(session, owner):
    """The Host carrying this start's service children, from a Native session, a Runtime or the Host itself."""
    for candidate in (getattr(session, 'host', None), getattr(owner, 'host', None), owner):
        if candidate is not None and any(hasattr(candidate, name) for name in ('reader', 'projector', 'antigravity')):
            return candidate
    return None


def _record_census_failure(session, detail):
    with _deferred(_store_of(session)):
        session.event('census_failed', detail)
    try:
        print(
            f"close_task._census failed ({session.record.get('execution_id', session.sid)} "
            f"gen {session.record.get('generation')}): {detail['step']} {detail['error']}: {detail['message']}",
            file=sys.stderr, flush=True,
        )
    except OSError:
        pass


async def _census(owner, session):
    record = copy.deepcopy(session.record)
    if not _neon(session) and getattr(owner, 'root', None):
        record['owner_lock_path'] = str(owner.root / session.sid / 'owner.lock')
    census_error = None
    try:
        found = await asyncio.to_thread(census.snapshot, record)
    except _CENSUS_ERRORS as exc:
        census_error = _census_error('snapshot', exc)
        _record_census_failure(session, census_error)
        found = {'processes': [], 'defunct_children': [], 'lock_holders': [], 'error': census_error}
        if _neon(session):
            from .antigravity import owner_evidence
            evidence = await asyncio.to_thread(owner_evidence, session.record)
            evidence.update(
                census_checked=False,
                census_error=census_error,
                binding_processes=None,
                frontend='absent' if evidence.get('process_absent') else 'alive',
                lock_holders=[],
            )
            session.record['owner_evidence'] = evidence
        _save(session)
        return found
    raw_processes = list(found['processes'])
    infra_pids = _host_infra_pids(_infra_host(session, owner))
    found['processes'] = [row for row in raw_processes if row['pid'] not in infra_pids]
    bound_pids = {row['pid'] for row in raw_processes} | {record.get('pid')}
    own_defunct = [row for row in found['defunct_children'] if row['pid'] in bound_pids]
    if found['processes'] or own_defunct:
        with _batch(_store_of(session)):
            if found['processes']:
                raise_item(session, 'orphan_descendant', {'processes': found['processes'][:8],
                                                        'count': len(found['processes'])})
            if own_defunct:
                raise_item(session, 'defunct_child', {'processes': own_defunct[:8], 'count': len(own_defunct)})
    other_lock_holders = [row for row in found['lock_holders'] if row['pid'] != os.getpid()]
    outcomes = []
    if found['processes'] or other_lock_holders:
        try:
            outcomes = await asyncio.to_thread(census.end_orphans, record, exclude_pids=infra_pids)
        except _CENSUS_ERRORS as exc:
            census_error = _census_error('end_orphans', exc)
            _record_census_failure(session, census_error)
    if outcomes:
        with _batch(_store_of(session)):
            session.event('orphans_ended', {'processes': outcomes,
                'decider': decider('collector', 'census:orphans', attested=True)})
            stuck = [row for row in outcomes if row['outcome'] == 'close_stuck']
            if stuck:
                raise_item(session, 'close_stuck', {'processes': stuck[:20], 'step': 'kill'})
    host = getattr(session, 'host', owner)
    live_sessions = [*getattr(host, 'sessions', {}).values(),
                     *getattr(getattr(host, 'antigravity', None), 'sessions', {}).values()]
    live_sessions += list(owner.sessions.values())
    all_live = [getattr(s.process, 'pid', None) for s in live_sessions
                if s.process is not None and getattr(s.process, 'returncode', None) is None]
    reaped = await asyncio.to_thread(census.reap_defunct, found['defunct_children'], live_pids=all_live)
    if census_error is None and (found['processes'] or other_lock_holders or outcomes or reaped):
        try:
            found = await asyncio.to_thread(census.snapshot, record)
            found['processes'] = [row for row in found['processes'] if row['pid'] not in infra_pids]
        except _CENSUS_ERRORS as exc:
            census_error = _census_error('resnapshot', exc)
            _record_census_failure(session, census_error)
    owner.defunct_children = [row for row in found['defunct_children'] if row['pid'] not in reaped]
    if census_error is None:
        if not found['processes']:
            _end_items(session, {'orphan_descendant'})
        if not found['defunct_children']:
            _end_items(session, {'defunct_child'})
    else:
        found = {**found, 'error': census_error}
    if _neon(session):
        from .antigravity import owner_evidence
        evidence = await asyncio.to_thread(owner_evidence, session.record)
        evidence.update(
            census_checked=census_error is None,
            binding_processes=len(found['processes']) if census_error is None else None,
            frontend='absent' if evidence.get('process_absent') else 'alive',
            lock_holders=[{'pid': row['pid'], 'binding': row['binding']} for row in found['lock_holders']],
        )
        if census_error is not None:
            evidence['census_error'] = census_error
        session.record['owner_evidence'] = evidence
    _save(session)
    return found


async def census_once(owner, session):
    """One census owner, shared by the normal exit path and the close task."""
    await _after_serve(owner, session)
    task = getattr(session, '_exit_census_task', None)
    if task is None:
        task = session._exit_census_task = asyncio.create_task(_census(owner, session))
    return await asyncio.shield(task)


def begin_release(owner, session):
    """The exit witness starts its checklist before any drain can wait on an inherited pipe."""
    _state(owner)
    key = (session.sid, session.record['generation'])
    if key not in owner.releasing:
        prior = session.record.get('release') or {}
        previous = [copy.deepcopy(row) for row in prior.get('previous') or ()]
        if prior.get('generation') is not None and prior.get('generation') != session.record['generation']:
            previous.append({key: copy.deepcopy(value) for key, value in prior.items() if key != 'previous'})
        session.record['release'] = {'generation': session.record['generation'],
                                    'outstanding': list(ENTRIES), 'released_at': None, 'previous': previous}
        if _neon(session):
            session.record['state'] = 'closing'  # reconstruct must finish an interrupted natural-exit release too
        session._release_drained = False
        owner.releasing[key] = session
        _close(session, state='closing', step='release')

# @beacon[
#   id=opc@close_task.reconstruct_releases,
#   slice_labels=opc-session-lifecycle,opc-host-core,
#   kind=ast,
#   comment=Rebuild local release checklists only from retained generation exit witnesses, including previous generations; preserve incomplete or missing evidence rather than inventing released state at host restart.,
# ]
def reconstruct_releases(owner, record):
    """Restore local resource obligations only for generations with a retained exit witness."""
    from types import SimpleNamespace
    _state(owner)
    release = record.get('release') or {}
    histories = {row['generation']: row for row in record.get('generation_history') or ()}
    for row in [release, *(release.get('previous') or ())]:
        generation = row.get('generation')
        if generation is None or not row.get('outstanding'):
            continue
        history = record if generation == record.get('generation') else histories.get(generation) or {}
        if history.get('exited_at') is None:
            continue  # missing or silent witnesses never certify release
        sid = record.get('host_uuid') or record.get('native_uuid')
        key = (sid, generation)
        if key in owner.releasing:
            continue
        old = copy.deepcopy(record)
        old.update(copy.deepcopy(history))
        old.update(generation=generation, release=copy.deepcopy(row))
        store = owner.store
        def update(old=old, sid=sid, **changes):
            old.update(changes)
            if 'host_uuid' in old:
                store.agy_put('execution', sid, old)
            else:
                store.put('sessions', sid, old)
        session = SimpleNamespace(sid=sid, record=old, process=None, tasks=[], lock_fd=None,
            host=getattr(owner, 'host', owner), runtime=owner, store=store,
            update=update, save=update, _release_drained=True, _release_detached=True,
            _release_saved_state=(old.get('state'), old.get('owner')))
        owner.releasing[key] = session


# @beacon[
#   id=opc@close_task.release_tick,
#   slice_labels=opc-session-lifecycle,opc-host-core,
#   kind=ast,
#   comment=Drive generation release independently of the Syncer tick and unrelated checkpoint failures: retire exact watches within 50 ms, keep failed progress owed for retry, preserve history, and report release_stuck after five minutes without holding termination slots.,
# ]
def release_tick(owner):
    """One synchronous checklist pass; Host.lifecycle_tick calls it each second without native traffic."""
    _state(owner)
    for key, session in list(owner.releasing.items()):
        record = session.record
        release = record['release']
        outstanding = list(release['outstanding'])
        before = list(outstanding)
        current = asyncio.current_task()
        store = _store_of(session)
        if not getattr(session, '_release_drained', True):
            if time.time() - record.get('exited_at', time.time()) >= RELEASE_STUCK_S:
                with _batch(store):
                    raise_item(session, 'release_stuck', {'outstanding': outstanding})
            continue
        detached_now = False
        if 'registry' in outstanding:
            if owner.sessions.get(session.sid) is session:
                owner.sessions.pop(session.sid)
                detached_now = True
            session._release_saved_state = (record.get('state'), record.get('owner'))
            session._release_detached = True
            outstanding.remove('registry')
        if 'tasks' in outstanding:
            tasks = [task for task in getattr(session, 'tasks', ()) if task is not None and task is not current]
            tasks += list(getattr(session, 'prompt_tasks', {}).values())
            tasks += list(getattr(session, 'control_tasks', ()))
            exit_task = getattr(session, '_exit_task', None)
            tasks = [task for task in tasks if task is not exit_task and task is not current]
            for task in tasks:
                if not task.done() and (_neon(session) or task not in getattr(session, 'tasks', ())):
                    task.cancel()
            setup = getattr(owner, 'setup_tasks', {}).get(session.sid)
            if setup is not None and setup.done():
                owner.setup_tasks.pop(session.sid, None)
            if all(task.done() for task in tasks):
                outstanding.remove('tasks')
        if 'readers' in outstanding:
            try:
                if session.process is not None and hasattr(session.process, 'close_readers'):
                    session.process.close_readers()
                outstanding.remove('readers')
            except OSError:
                pass  # named as outstanding; a later tick retries the descriptor release, not the close
        if 'owner_lock' in outstanding:
            try:
                if getattr(session, 'lock_fd', None) is not None:
                    os.close(session.lock_fd)
                    session.lock_fd = None
                outstanding.remove('owner_lock')
            except OSError:
                pass
        if 'syncer_watch' in outstanding:
            syncer = getattr(getattr(session, 'host', owner), 'syncer', None)
            if syncer is None:
                outstanding.remove('syncer_watch')
            elif hasattr(syncer, 'release_session_watches'):
                readers = {id(getattr(session.process, name, None)) for name in ('stdout', 'stderr')}
                result = syncer.release_session_watches(
                    session.sid, record['generation'], reader_ids=readers, timeout_s=0.05)
                if result['remaining'] == 0:
                    outstanding.remove('syncer_watch')
        stuck = bool(outstanding) and time.time() - record.get('exited_at', time.time()) >= RELEASE_STUCK_S
        if detached_now or outstanding != before or not outstanding or stuck:
            prior_release = copy.deepcopy(release)
            prior_close, prior_state = copy.deepcopy(record.get('close')), record.get('state')
            try:
                with _batch(store):
                    if detached_now and getattr(owner, 'catalog', None) is not None:
                        owner.catalog.touch(session.sid)
                    if outstanding != before:
                        release['outstanding'] = outstanding
                    if not outstanding:
                        release['released_at'] = time.time()
                        _end_items(session, {'release_stuck'})
                        record['state'] = 'closed' if _neon(session) else 'exited'
                        if isinstance(record.get('start_failure'), dict):
                            record['start_failure']['closed'] = True
                        record.pop('close_pending', None)
                        _close(session, state='closed', step=None, closed_at=time.time())
                    else:
                        if outstanding != before:
                            _save(session)
                        if stuck:
                            raise_item(session, 'release_stuck', {'outstanding': outstanding})
            except OSError as error:
                # Physical retirement is independent of a failed durability checkpoint.
                # Leave this generation owed and continue retiring the other sessions.
                record.update(release=prior_release, close=prior_close, state=prior_state)
                session._release_error = str(error)
                continue
            if not outstanding:
                owner.releasing.pop(key, None)


# @beacon[
#   id=opc@close_task.terminal,
#   slice_labels=opc-session-lifecycle,opc-neon-host,opc-claude-host-sessions,
#   kind=ast,
#   comment=The shared terminal owner for an exit observer and its close task: one binding census that never collects this host or its own service children (recording child failures without fabricating a clean census or stranding release), settled drains, checked owner evidence and an idempotent per-generation release checklist batched into single deferred Syncer commits; a lost Neon process's own turn is cleared to idle with its crash witness preserved for that generation only.,
# ]
async def terminal(owner, session, *, finished_by='natural_exit'):
    """The exit observer and close task share this one census-and-release owner per generation."""
    _state(owner)
    released = session.record.get('release') or {}
    if released.get('generation') == session.record['generation'] and released.get('released_at') is not None:
        return
    key = (session.sid, session.record['generation'])
    existing = owner.release_tasks.get(key)
    if existing is None:
        async def finish():
            record = session.record
            store = _store_of(session)
            with _batch(store):
                record.setdefault('exited_at', time.time())
                prior_close = record.get('close') if isinstance(record.get('close'), dict) else {}
                prior_close_state = prior_close.get('state')
                begin_release(owner, session)
                if _neon(session):
                    _clear_neon_own_turn(record, finished_by=finished_by, prior_close_state=prior_close_state)
                _close(session, step='release', finished_by=finished_by)
            found = await census_once(owner, session)  # ends binding orphans before they can hold an output pipe forever
            drains = [task for task in getattr(session, 'tasks', ())[1:3] if task is not None]
            if drains:
                await asyncio.gather(*drains, return_exceptions=True)
            session._release_drained = True
            if getattr(session, 'lock_fd', None) is not None:
                os.close(session.lock_fd)
                session.lock_fd = None
            census_error = (found or {}).get('error')
            if _neon(session):
                from .antigravity import owner_evidence
                previous = record.get('owner_evidence') or {}
                census_error = census_error or previous.get('census_error')
                fresh = await asyncio.to_thread(owner_evidence, record)
                fresh.update(
                    census_checked=False if census_error else previous.get('census_checked', False),
                    binding_processes=None if census_error else previous.get('binding_processes'),
                    frontend='absent' if fresh.get('process_absent') else 'alive',
                    lock_holders=[],
                )
                if census_error:
                    fresh['census_error'] = census_error
                if fresh.get('lock_held') is True:
                    try:
                        found = await asyncio.to_thread(census.snapshot, record)
                        fresh['lock_holders'] = [{'pid': row['pid'], 'binding': row['binding']}
                                                 for row in found['lock_holders']]
                    except _CENSUS_ERRORS as exc:
                        err = _census_error('terminal_snapshot', exc)
                        _record_census_failure(session, err)
                        census_error = census_error or err
                        fresh['census_checked'] = False
                        fresh['census_error'] = census_error
                record['owner_evidence'] = fresh
            with _batch(store):
                record['owner'] = 'gone'
                if _neon(session) and record.get('own_turn') != 'idle':
                    record['own_turn'] = 'idle'
                    record['stop_omission_due_at'] = None
                    record.setdefault('own_turn_end_source', 'close_admitted')
                evidence = record.get('owner_evidence') or {}
                if not census_error and not evidence.get('binding_processes'):
                    _end_items(session, {'close_stuck'})
                if _neon(session) and evidence.get('lock_held') is True:
                    record['owner'] = 'unknown'
                    raise_item(session, 'owner_uncertain', {'frontend': evidence.get('frontend', 'absent'),
                        'lock_holders': evidence.get('lock_holders', [])[:8]})
                elif not _neon(session) and session.process is None and any(
                        row['pid'] != os.getpid() for row in ((found or {}).get('lock_holders') or ())):
                    record['owner'] = 'unknown'
                    raise_item(session, 'owner_uncertain', {'frontend': 'absent',
                        'lock_holders': [{'pid': row['pid'], 'binding': row['binding']}
                                         for row in found['lock_holders'][:8]]})
                elif not census_error:
                    _end_items(session, {'owner_uncertain'})
                _save(session)
                release_tick(owner)
            while key in owner.releasing:
                await asyncio.sleep(1)
                release_tick(owner)
        existing = owner.release_tasks[key] = asyncio.create_task(finish())
        existing.add_done_callback(lambda done: owner.release_tasks.pop(key, None))
    await asyncio.shield(existing)


# @beacon[
#   id=opc@close_task.run,
#   slice_labels=opc-session-lifecycle,opc-neon-host,opc-claude-host-sessions,
#   kind=ast,
#   comment=Finish one admitted generation after serve with one native input close then bounded witnessed escalation and shared release. A restored Claude EOF needs no future or second write; writer failures resolve before escalation, and only the first irreversible effect can be preempted under command_lock.,
# ]
async def run(owner, session, first_step='rpc'):
    """Finish one generation, preserving restored EOF and irrevocable effects rather than replaying input."""
    await _after_serve(owner, session)
    record = session.record
    closing = record.get('close') or {}
    if (closing.get('close_id') and closing.get('preempted') and closing.get('state') != 'closing'
            and not closing.get('effect_started')):
        return
    changes = {'step': first_step}
    if record.get('close_pending') in ('setup_failed', 'abandoned'):
        changes['decider'] = decider('collector', record['close_pending'], attested=True)
    _close(session, **changes)
    if hasattr(session, 'durable'):
        await session.durable()
    engine_close = bool((record.get('close') or {}).get('close_id'))
    process = session.process
    alive = (process.returncode is None if process is not None else await asyncio.to_thread(_alive, record))
    finished_by = 'natural_exit'
    if alive:
        if first_step == 'rpc' and _neon(session):
            try:
                result = await asyncio.wait_for(
                    _close_rpc(session) if engine_close else
                    session.rpc('session/close', {'sessionId': record.get('native_session_id')}), RPC_S)
                if engine_close and result == 'preempted':
                    return
                finished_by = 'reply'
            except Exception:
                finished_by = 'rpc_bound'
        elif first_step == 'rpc':
            fallback_terminate = False
            if engine_close and not session.input_ended.is_set():
                effect = getattr(session, '_close_effect', None)
                status = await asyncio.shield(effect) if effect is not None else None
                if status == 'preempted':
                    return
                fallback_terminate = status == 'fallback_terminate'
            if not fallback_terminate:
                await session.input_ended.wait()  # only the writer's journaled stdin_closed
            if not fallback_terminate and await _wait_exit(owner, session, RPC_S):
                alive = False
        if process is not None and process.returncode is not None:
            alive, finished_by = False, 'natural_exit'
        if alive:
            if not engine_close:
                _close(session, step='terminate')
                if process is not None and getattr(process, 'stdin', None) is not None:
                    process.stdin.close()
            bound_targets = []
            if process is None:
                snap_record = copy.deepcopy(record)
                if not _neon(session) and getattr(owner, 'root', None):
                    snap_record['owner_lock_path'] = str(owner.root / session.sid / 'owner.lock')
                try:
                    found = await asyncio.to_thread(census.snapshot, snap_record)
                    infra_pids = _host_infra_pids(_infra_host(session, owner))
                    bound_targets = [row for row in found['processes']
                                     if row['pid'] != record.get('pid') and row['state'] != 'Z'
                                     and row['pid'] not in infra_pids]
                except _CENSUS_ERRORS as exc:
                    _record_census_failure(session, _census_error('terminate_snapshot', exc))
                    bound_targets = []
                session._close_bound_targets = bound_targets
            binding_hash, env_name = census.binding_of(record)
            for step, sig, bound, by in (('terminate', signal.SIGTERM, TERM_S, 'sigterm'),
                                         ('kill', signal.SIGKILL, KILL_S, 'sigkill')):
                if engine_close:
                    async with session.command_lock:
                        if hasattr(session, 'durable'):
                            await session.durable()
                        if not preflight(session):
                            return
                        intents = (record.get('close') or {}).get('signal_intents') or []
                        sent = False
                        if step not in intents:
                            # A durable intent makes each signal at most once across host restarts.
                            # A crash before its syscall advances to the next bounded escalation.
                            _close(session, step=step, signal_intents=[*intents, step])
                            if hasattr(session, 'durable'):
                                await session.durable()
                            if not preflight(session):
                                return
                            # No await between this fresh card and EOF / exact witnessed signals.
                            if process is not None and getattr(process, 'stdin', None) is not None:
                                process.stdin.close()
                            sent = _signal(record.get('process_witness'), sig)
                            for row in bound_targets:
                                sent = census._signal_bound(row, binding_hash, env_name, sig) or sent
                        effect_started(session)
                        _close(session, step=step)
                else:
                    _close(session, step=step)
                    sent = await asyncio.to_thread(_signal, record.get('process_witness'), sig)
                    for row in bound_targets:
                        sent = await asyncio.to_thread(census._signal_bound, row, binding_hash, env_name, sig) or sent
                if sent:
                    finished_by = by
                if await _wait_exit(owner, session, bound):
                    break
            else:
                raise_item(session, 'close_stuck', {'pid': record.get('pid'),
                    'start_ticks': (record.get('process_witness') or {}).get('start_ticks'), 'step': 'kill'})
                while not await _wait_exit(owner, session, 3600):
                    await asyncio.sleep(0)  # no further signal; only the kernel can end this process
    elif not record.get('process_witness'):
        finished_by = 'abandoned' if record.get('close_pending') == 'abandoned' else 'no_process'
    if first_step == 'release':
        finished_by = 'reconstruct'
    _close(session, step='exit', finished_by=finished_by)
    record.setdefault('exited_at', time.time())
    if engine_close:
        effect_started(session)
    if _neon(session) and process is not None and len(session.tasks) >= 4:
        await asyncio.shield(session.tasks[3])  # the ordinary exit path owns its final projection and receipts
    await terminal(owner, session, finished_by=finished_by)
    _close(session, finished_by=finished_by)
