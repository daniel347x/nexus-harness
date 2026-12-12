"""Taking over a generation from the previous host: the same PID, UUID, generation and binding.

Protocol 1 (`channels: 1`) promises fds 0, 1 and 2 are that generation's stdin.fifo, stdout.bin and stderr.bin,
every frame before stream_ends(stdout) is projected and none after it is, and the records keep their meaning.
So this module reads `channels` and the live process, never `state` or `owner`: a record one host could not
honour stays adoptable by the next. It never launches, resumes, signals or sends user input, and failing writes
nothing a later host cannot undo. Reconstruction has no loop: sessions are built here and started by `start`,
from the top of Host.serve, so a client's successful connect still means reconstruction is done.
"""
import asyncio
import json
import math
import os
import sqlite3

from . import channels
from .controls import _mark_uncertain, initialize_route_ready, restore_setting_gate
from .settlement import owner_proved_gone
from .supervision import quota_halt_active
from .wire import PARSE_LIMIT

PROTOCOL = 1
ADOPTION_FAILED = 'adoption_failed'
UNADOPTED_INCIDENTS = (ADOPTION_FAILED, 'reconstruction_failed')
"""What an earlier host left on a generation it could not honour; the host that adopts it answers them."""


def report(host, record, outcome):
    """health.warm: each generation in exactly one list, the latest thing known about it since this start."""
    execution_id = record.get('execution_id')
    if execution_id:
        for ids in host.warm.values():
            if execution_id in ids:
                ids.remove(execution_id)
        host.warm[outcome].append(execution_id)


# @beacon[
#   id=opc@adoption.takeover,
#   slice_labels=opc-basic,opc-claude-restart,opc-claude-host-sessions,
#   kind=ast,
#   comment=Decides one channels record at reconstruction or orphan recheck from its live witness and UUID lock, never state or owner: adopt the live process, drain a dead one through the normal exit path, or leave it uncertain and undamaged for a later host. Frozen retirements stay out of host.sessions.,
# ]
def takeover(host, record):
    """True when the record is settled here (adopted, or left uncertain); False when today's reconstruction applies."""
    if record.get('channels') is None:
        return False
    from .host import owner_lock, witness
    from .observations import _process_state
    proof, protocol, sid = record.get('process_witness'), record['channels'], record['native_uuid']
    alive = bool(proof and witness(record.get('pid')) == proof)
    if not alive and (not proof or owner_proved_gone(record)):
        return False  # never reached a process, or its exit already ran
    readable = type(protocol) is int and protocol == PROTOCOL
    if not alive:
        directory = host.root / sid
        if directory.is_dir():
            try:
                os.close(owner_lock(directory / 'owner.lock'))
            except RuntimeError:
                return leave_uncertain(host, record, 'uuid_lock_held', 'its process is gone, its UUID lock is still held')
        if not readable or not directory.is_dir():
            record['protocol_attention'] = True  # output this host cannot parse: reconcile, never replay
            return False
    elif not readable:
        return leave_uncertain(host, record, 'unknown_protocol', f'unknown channels protocol {protocol!r}')
    elif record.get('observation_transition') and _process_state(record['pid'], proof) in ('T', 't'):
        # recover_frozen_retirements skips anything in host.sessions; the ended path follows its exit.
        record.update(owner='unknown', state='ownership_unknown')
        host.store.put('sessions', sid, record)
        report(host, record, 'uncertain')
        return True
    try:
        build(host, record, alive)
    except Exception as error:
        committed = host.store.get('sessions', sid)
        record.clear()
        record.update(committed)
        if alive:
            return leave_uncertain(host, record, 'adoption_raised', f'adoption raised {type(error).__name__}')
        record['protocol_attention'] = True  # raw missing or shorter than its committed end: never empty genesis
        return False
    return True


def leave_uncertain(host, record, code, reason):
    """The owner is unknown and nothing else changes: no gap row, receipt or cleared marker, no signal. One
    escalation per generation and reason; a later host that can read the record adopts it and answers this."""
    record.update(owner='unknown', state='ownership_unknown')
    host.store.put('sessions', record['native_uuid'], record)
    host.supervisor.incident(record, ADOPTION_FAILED, 'escalate', attention=True,
        detail={'reason': reason, 'pid': record.get('pid'),
                'execution_action': 'none; any later host that can read this record adopts it'},
        key=f"adoption-{record['generation']}-{code}")
    report(host, record, 'uncertain')
    return True


def restored_state(record, closing):
    """Restore readiness from this generation's durable route fact, never from new admission."""
    if record.get('infrastructure_error'):
        return 'infrastructure_error'
    if closing:
        return 'input_closing'
    initialized = record.get('initialized')
    if record.get('financial_route_attention') or (initialized and not initialize_route_ready(record)):
        return 'launch_blocked'
    if not initialized or (record.get('workflowy_readiness_required') and not record.get('workflowy_ready')):
        return 'initializing'
    return 'ready'


# @beacon[
#   id=opc@invocation_facts,
#   slice_labels=opc-claude-restart,opc-claude-seats,
#   kind=ast,
#   comment=Read only active-generation Workflowy associations and committed outcomes from workflowy_invocations for warm adoption; no permissions table, cross-generation import or event-history scan.,
# ]
def invocation_facts(store, sid, generation):
    """The generation's control facts, never unrelated historical calls."""
    return store.workflowy_invocation_facts(sid, generation)


def workflowy_bearer(record):
    """The route every launch uses, never /proc/<pid>/environ; the value is never logged. A missing token only
    leaves this generation's Workflowy permissions waiting for one, as a daemon outage does."""
    if not record.get('workflowy_readiness_required'):
        return None
    from .launch import _resolve_bearer
    try:
        return _resolve_bearer(dict(os.environ))
    except RuntimeError:
        return None


# @beacon[
#   id=opc@adoption.resolve_unwritten,
#   slice_labels=opc-basic,opc-claude-restart,
#   kind=ast,
    #   comment=Resolve unwritten receipts at adoption from their typed generation and durable queued acceptance facts, never their ordering or event history; queued inputs become uncertain and never-queued inputs withheld unless delivery or exit already resolves them.,
# ]
def resolve_unwritten(store, sid, generation, *, exiting=()):
    """A queued acceptance may have reached stdin; an unqueued admission provably did not.

    Delivery evidence and a dead generation's exiting pending set retain their existing treatment.
    Nothing is sent, requeued or inferred from the order of other receipts.
    """
    from .host import released_receipt
    for body, queued, accepted_seq in store.db.execute(
            'SELECT body,queued,accepted_seq FROM receipts WHERE sid=? AND generation=?', (sid, generation)):
        receipt = json.loads(body)
        if (receipt.get('written') or receipt.get('status') != 'accepted'
                or released_receipt(receipt) or receipt.get('message_uuid') in exiting
                or any(receipt.get(key) for key in ('acknowledged', 'delivered', 'queued', 'started', 'completed'))):
            continue  # its arrival, the writer, the storage guard or the exit path already says what is known
        if queued and accepted_seq is not None:
            receipt['status'] = 'uncertain'  # queued, so it may have reached the CLI: nothing proves it unwritten
        else:
            receipt.update(status='withheld', withheld=True)  # never queued: no intent of it was ever journaled
        store.put('receipts', sid, receipt, receipt['message_uuid'])


# @beacon[
#   id=opc@build,
#   slice_labels=opc-claude-host-sessions,opc-claude-restart,
#   kind=ast,
    #   comment=Rebuild the exact channel generation and same-boot settled span from direct stream, closed-input, pending-request and Workflowy control facts; retain engine-close continuation without an event-history lookup or input replay.,
# ]
def build(host, record, alive):
    """Rebuild the one NativeSession on channels.attach: what the record holds stays, every other in-memory field
    starts as the constructor sets it. For a live process (same boot, proved by witness), a valid saved monotonic
    ``settled_since`` (finite, ``0 <= saved <= host.monotonic()``) is restored before ``session.update(**values)``
    so warm restarts preserve an idle countdown while blockers and gap work frames still reset it. Nothing here
    touches the native process. A reused PID names someone
    else's process, so a dead generation is attached with none. A live generation's inputs its dead writer never
    journaled as written are resolved in their receipts, never sent (:func:`resolve_unwritten`). A dead one's pending
    inputs become uncertain through its exit, as before, and its inputs in no pending set are resolved the same way.
    Only journaled ``stdin_closed`` proves input ended. An admitted engine close survives before that journal and
    resumes once the host serves; an unwritten legacy authorization restores readiness and is never reissued."""
    from .host import NativeSession
    store, sid, generation = host.store, record['native_uuid'], record['generation']
    process = channels.attach(record['pid'] if alive else None, run_dir=store.path(sid, generation, 'stdout').parent,
        proof=record['process_witness'], stdout_offset=channels.stream_end(store, sid, generation, 'stdout'),
        stderr_offset=channels.stream_end(store, sid, generation, 'stderr'))
    alive = process.returncode is None
    control_facts = store.db.execute(
        'SELECT stdin_closed_generation,pending_native_requests_json FROM sessions WHERE sid=?', (sid,)).fetchone()
    pending = json.loads(control_facts['pending_native_requests_json'] or '{}') if control_facts else {}
    record['pending_native_requests'] = pending
    controls = list(record.get('pending_control_requests') or [])
    try:
        with store.batch():
            session = NativeSession(host, record, process, None)
            if alive:
                saved = record.get('settled_since')
                if type(saved) in (int, float) and math.isfinite(saved) and 0 <= saved <= host.monotonic():
                    session.settled_since = saved
            session.workflowy_invocations.restore(*invocation_facts(store, sid, generation))
            session.workflowy_bearer = workflowy_bearer(record)
            session.adopted = True
            session.adopted_turn = alive and record.get('primary_turn_open') is not False
            if record.get('infrastructure_error'):
                session.infrastructure_error = record['infrastructure_error']
                process.pause()  # its reader waits for the release; nothing unread is dropped as lost
            closing = alive and control_facts is not None and control_facts['stdin_closed_generation'] == generation
            engine_close = ((record.get('close') or {}).get('close_id')
                            and (record.get('close') or {}).get('state') == 'closing')
            values = {'owner': 'host', 'state': restored_state(record, closing or engine_close)}
            if closing:
                session.input_ended.set()
                from session_card import _close
                values['close'] = {**_close(record.get('close'), generation), 'state': 'closing',
                                   'step': 'rpc', 'generation': generation}
            if alive:
                values['observation_transition'] = None
                if not closing and not engine_close:
                    values.update(close_reason=None, collected_settled_age_seconds=None, collection_proof=None)
                    if ((record.get('close') or {}).get('state') == 'closing'
                            or record.get('state') == 'input_closing'
                            or record.get('state_before_infrastructure_error') == 'input_closing'):
                        values['close'] = {'state': 'none', 'generation': generation}
                        session.event('close_not_written', {'reason': 'no stdin_closed journal; nothing is reissued'})
                    if record.get('state_before_infrastructure_error') == 'input_closing':
                        # H1: a storage failure's release target is no close that never ended input either (147)
                        values['state_before_infrastructure_error'] = restored_state(
                            {**record, 'infrastructure_error': None}, False)
            if 'reconstruction_error' in record:
                values['reconstruction_error'] = None
            host.sessions[sid] = session
            session.update(**values)
            if alive:
                host.index_raw_gaps(record, reason='host stopped before indexing this input intent')
                resolve_unwritten(store, sid, generation)  # item 108: never left accepted, never sent
            else:  # its exit makes the pending ones uncertain; an input in no pending set is this rule's
                resolve_unwritten(store, sid, generation, exiting=set(session.pending))
            for action in store.records('recoveries', sid):
                if action['status'] == 'claimed':
                    host.settle_recovery(record, action)
            for iid in list(record.get('pending_escalations') or []):
                if (store.incident(sid, iid) or {}).get('category') in UNADOPTED_INCIDENTS:
                    host.supervisor.resolve_incident(sid, iid, 'a later host took this generation over')
            session.event('generation_adopted', {'pid': record.get('pid'), 'alive': alive,
                'stdout_offset': process.stdout.offset, 'stderr_offset': process.stderr.offset,
                'pending_native_requests': sorted(pending), 'pending_control_requests': controls})
    except BaseException:
        host.sessions.pop(sid, None)
        process.close_readers()
        raise
    host.adopted_starts.append((session, pending, controls))
    report(host, record, 'adopted' if alive else 'ended')


# @beacon[
#   id=opc@adoption.start,
#   slice_labels=opc-basic,opc-claude-restart,
#   kind=ast,
#   comment=Start adopted catch-up and ordinary I/O. Only journal-proved legacy EOF resumes here; retained engine closes resume once in Host.serve under their exact generation key, without inventing input_ended or a second EOF.,
# ]
def start(host):
    """Start I/O without treating an admitted pre-EOF engine close as journaled EOF."""
    starting, host.adopted_starts = host.adopted_starts, []
    for session, pending, controls in starting:
        if session.process.returncode is None:
            task = asyncio.create_task(catch_up(session, pending, controls))
            session.control_tasks.add(task)
            task.add_done_callback(session.control_tasks.discard)
        session.start()
        closing = session.record.get('close') or {}
        if closing.get('state') == 'closing' and not closing.get('close_id'):
            from . import close_task
            close_task.start(host, session)


def committed_frame(session, cursor):
    """Read an open request's persisted raw coordinates; readback envelopes redeliver nested requests."""
    row = session.store.db.execute('SELECT pending_native_requests_json FROM sessions WHERE sid=?',
                                   (session.sid,)).fetchone()
    pending = json.loads(row[0] or '{}') if row else {}
    entry = next((item for item in pending.values() if item.get('cursor') == cursor), None)
    if (entry is None or entry.get('source_path') or type(entry.get('offset')) is not int
            or type(entry.get('length')) is not int or entry['length'] > PARSE_LIMIT):
        return None
    with session.store.path(session.sid, session.generation, 'stdout').open('rb') as stream:
        stream.seek(entry['offset'])
        text = stream.read(entry['length']).decode('utf-8')
    event = json.loads(text)
    return (event, text) if isinstance(event, dict) and event.get('type') == 'control_request' else None


def answer_pending(session, pending):
    """Run permission() on each request the record held at adoption. It is idempotent through Store.permission:
    a decided request resends its cached bytes, an undecided one is decided now, and an unknown or dialog control
    keeps its escalation. A request the suffix delivered is answered by the normal loop, once."""
    for rid, entry in pending.items():
        if rid in (session.record.get('pending_native_requests') or {}):
            frame = committed_frame(session, entry['cursor'])
            if frame is not None and frame[0].get('request_id') == rid:
                session.permission(frame[0], frame[1], entry['cursor'])


def abandon_controls(session, controls):
    """A control still unanswered after the readback becomes uncertain and leaves the list; it is never
    reissued, and a late reply is consumed under its ID as usual."""
    open_controls = session.record.get('pending_control_requests') or []
    left = [rid for rid in controls if rid in open_controls]
    for rid in left:
        if session.store.get('controls', session.sid, rid) is not None:  # listed a moment before its row commits
            _mark_uncertain(session, rid, disclosure='the host changed before its native reply; never reissued')
    if left:
        session.update(pending_control_requests=[rid for rid in open_controls if rid not in left])
    halt = quota_halt_active(session.record)
    if halt and halt.get('status') == 'interrupting' and halt.get('interrupt_state') is None:
        session.update(quota_halt={**halt, 'interrupt_state': 'uncertain'})  # the next retry frame tries again


# @beacon[
#   id=opc@adoption.catch_up,
#   slice_labels=opc-basic,opc-claude-restart,opc-claude-host-sessions,
#   kind=ast,
#   comment=Holds Send from attach until the suffix read and permission answers are done, then one observation readback (or the launch's initialize for a process never initialized), pending controls uncertain and settings and Workflowy readiness restored. Protocol replies and readbacks only, never user input; adoption does not depend on any answer.,
# ]
async def catch_up(session, pending, controls):
    from .host import INITIALIZE_HOOKS
    reader = session.process.stdout
    try:
        target = reader.size()
        while True:
            async with session.command_lock:
                while reader.offset < target and not session.infrastructure_error:
                    await asyncio.sleep(.01)  # no await inside a batch: at this offset its read is committed
                if not session.infrastructure_error:
                    if session.process.returncode is None:
                        answer_pending(session, pending)
                    break
            while session.infrastructure_error:
                await asyncio.sleep(.05)  # input stays refused by state, not parked behind this lock
        if session.process.returncode is not None:
            return
        if session.record.get('initialized'):
            await session.gap_readback()
        else:
            # A readback carries no hooks, so it can never be this process's first initialize.
            session.update(initialize_request_id=session.control('initialize', {'hooks': INITIALIZE_HOOKS})['request_id'])
        abandon_controls(session, controls)
        restore_setting_gate(session)
        if session.record.get('initialized') and session.record.get('state') != 'input_closing':
            if session.record.get('setting_control_pending'):
                await session.verify_initial_settings()
            if session.record.get('workflowy_readiness_required') and not session.record.get('workflowy_ready'):
                await session.wait_workflowy_tools()
        session.event('adoption_caught_up', {'read_through': target})
    except (OSError, sqlite3.Error) as error:
        session.failed_storage(error)
    except Exception as error:
        session.event('adoption_catch_up_failed', {'failure': type(error).__name__})
