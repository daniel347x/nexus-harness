"""Slow, native-proof-gated process collection; no model call or silence action.

Version-independent: a process is collected on any Claude Code version once its OWN native
readback proves every capability the collector relies on; a missing or malformed signal refuses
that one process (logged), never a whole version, and never closes it.
"""
import asyncio
import re

from .settlement import settlement_blockers

READBACK_FRESH_SECONDS = 30.0  # certificate validity only, never a native execution deadline

NATIVE_PROOF = (
    'launch envelope qualified (state events on, cron off, explicit tools without Monitor, no hooks)',
    "this generation's effective-settings readback: compaction, memory and fast mode false, no hooks, "
    'no auxiliary feature on, DISABLE_CRON and the session-state event variable reported as 1',
    'native session_state_changed pushes observed once the generation has run a turn',
    'no unrecognised native system subtype in this generation',
    'at the boundary: an initialize readback with this PID, a well-formed claude_code_version and '
    'session_state idle, then a fresh empty background task snapshot',
)
"""What the collector requires of each process, on any Claude Code version (host health, docs)."""

_VERSION = re.compile(r'\d+\.\d+\.\d+(?:[-+.][0-9A-Za-z.-]+)?')


def well_formed_version(value):
    """A native ``claude_code_version`` the readback can be trusted to carry (e.g. ``2.1.300``)."""
    return isinstance(value, str) and _VERSION.fullmatch(value) is not None


# @beacon[
#   id=opc@collection_refusal,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Version-independent collector admission: the plain reason this one process may not be collected (a missing or malformed native capability signal), or None.,
# ]
def collection_refusal(session):
    """Why this process may not be collected, or None: its own native capability evidence.

    Never a version check. Every signal is read from this generation's own native output, so a
    Claude Code release that drops or renames one refuses exactly the processes that lack it.
    """
    record = session.record
    launch = record.get('launch') or {}
    if not isinstance(launch, dict):
        return 'launch record malformed'
    envelope = launch.get('collector_envelope') or {}
    if not isinstance(envelope, dict) or envelope.get('eligible') is not True:
        return 'launch envelope not collectable: ' + '; '.join(
            (envelope.get('reasons') if isinstance(envelope, dict) else None) or ['no qualified envelope'])
    settings = record.get('native_effective_settings')
    if not isinstance(settings, dict) or record.get('native_effective_settings_generation') != session.generation:
        return 'no native effective-settings readback for this generation'
    for key in ('autoCompactEnabled', 'idleCompaction', 'autoMemoryEnabled', 'fastMode'):
        if settings.get(key) is not False:
            return f'native effective setting {key} is not reported false'
    if settings.get('hooks'):
        return 'native effective settings carry hooks'
    for key, value in settings.items():
        feature = ''.join(character.lower() for character in key if character.isalnum())
        if any(part in feature for part in ('suggestion', 'progresssummar', 'sidequestion', 'observer', 'monitor', 'cron')):
            if value not in (None, False, 0, '', '0', 'false'):
                return f'native effective setting {key} enables an auxiliary feature'
    env = settings.get('env')
    if not isinstance(env, dict):
        return 'native effective settings report no env block'
    if env.get('DISABLE_CRON') != '1':
        return 'native effective env does not report DISABLE_CRON=1'
    if not any(env.get(name) == '1' for name in
               ('CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS', 'CLAUDE_CODE_SDK_READS_SESSION_STATE')):
        return 'native effective env does not report session-state events on'
    turned = any(record.get(key) is not None for key in
                 ('primary_turn_cursor', 'last_result_cursor', 'last_assistant_cursor'))
    if turned and record.get('native_state_push_cursor') is None:
        return 'ran a turn but never pushed session_state_changed (session-state events missing)'
    if record.get('unknown_system_subtypes'):
        return 'unrecognised native system subtype(s): ' + ', '.join(record['unknown_system_subtypes'])
    return None


def eligible(session):
    return collection_refusal(session) is None


# @beacon[
#   id=opc@collect_settled_process,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Under the Send gate reinitializes an owned PID and requires its fresh idle empty-task snapshot plus every shared hold before EOF; unknown or late readback never closes.,
# ]
async def collect_session(host, session):
    """No reference counts: a push-observed age followed by native state/level readback.

    The two-frame native readback has no lease. We serialize companion admissions and recheck
    every observed native change up to EOF; the execution envelope excludes unenumerated wakes.
    Native readback lateness abandons only collection; its control stays journaled, not cancelled.
    """
    if session.command_lock.locked() or session.collection_in_progress:
        return False
    async with session.command_lock:
        refusal = collection_refusal(session)
        if refusal != session.record.get('collection_refusal'):
            # Logged once per change: a missing capability refuses this process, loudly.
            if refusal:
                session.event('collection_refused', {'reason': refusal, 'execution_action': 'none; left running'})
            session.update(collection_refusal=refusal)
        blockers = settlement_blockers(session.record, require_native=True)
        # The first initialize omits the task level on a never-tasked process (2.1.299, 2.1.300).
        # Seed it with a repeat readback, never close on this first observation.
        seed_only = blockers == ['native background task level is unknown']
        if refusal or (blockers and not seed_only):
            return False
        since = session.settled_since
        if not seed_only and (since is None or host.monotonic() - since < host.collection_threshold):
            return False
        age = host.monotonic() - since if since is not None else None
        if host.sessions.get(session.sid) is not session or session.process.returncode is not None:
            return False
        from .host import witness
        if not session.record.get('process_witness') or witness(session.process.pid) != session.record['process_witness']:
            return False
        session.collection_in_progress = True
        revision = session.work_revision
        started = host.monotonic()
        probe = {'generation': session.generation, 'started': started, 'revision': revision}
        session.settlement_probe = probe
        try:
            # Set the ID before control/update so this one observer request is not its own hold.
            import uuid
            probe['request_id'] = str(uuid.uuid4())
            session.control('initialize', request_id=probe['request_id'], settlement_readback=True)
            session.event('collection_readback_requested', {'request_id': probe['request_id'],
                'settled_age_seconds': age, 'generation': session.generation, 'pid': session.process.pid})
            reason = 'native proof unknown, changed, held or late'
            while True:
                if host.monotonic() - started > READBACK_FRESH_SECONDS:
                    reason = ('no fresh background task snapshot followed the readback'
                              if probe.get('response_frame') else 'no initialize readback answered in time')
                    break
                if (session.process.returncode is not None or
                        host.sessions.get(session.sid) is not session or
                        session.work_revision != revision):
                    reason = 'native work, exit or replacement during the readback'
                    break
                if probe.get('response_frame') and not probe.get('valid'):
                    reason = ('initialize readback missing or malformed (this PID, a well-formed '
                              'claude_code_version, a known session_state, no pending requests)')
                    break
                holds = settlement_blockers(session.record, require_native=True,
                        ignore_control=probe['request_id'])
                if holds and not (seed_only and holds == ['native background task level is unknown']):
                    reason = 'held: ' + '; '.join(holds)
                    break
                if probe.get('snapshot_cursor'):
                    blockers = settlement_blockers(session.record, require_native=True,
                        ignore_control=probe['request_id'])
                    if (probe.get('valid') is True and probe.get('session_state') == 'idle' and
                            probe.get('tasks') == [] and not blockers and eligible(session) and
                            probe.get('snapshot_revision') == revision and
                            witness(session.process.pid) == session.record['process_witness']):
                        if seed_only:
                            session.event('settlement_baseline_observed', {
                                'request_id': probe['request_id'], 'snapshot_cursor': probe['snapshot_cursor'],
                                'execution_action': 'none; start monotonic settled span, do not close'})
                            return False
                        # No await between the final recheck and EOF admission. Input has been
                        # gated throughout the query; the ordinary writer/drains prove exit.
                        session.close_input(reason='collected', settled_age=age)
                        proof = {'settled_age_seconds': age,
                            'request_id': probe['request_id'], 'response_cursor': probe['response_cursor'],
                            'snapshot_cursor': probe['snapshot_cursor'], 'pid': session.process.pid}
                        session.update(collection_proof=proof)
                        session.event('collection_close_authorized', proof)
                        return True
                    reason = ('readback not idle with an empty task snapshot, or the process changed: '
                              f"session_state {probe.get('session_state')!r}, "
                              f"{len(probe.get('tasks') or [])} task(s) in the snapshot")
                    break
                await asyncio.sleep(.05)  # readback observer cadence, no tool/reply cancellation
            session.event('collection_skipped', {'reason': reason,
                'request_id': probe['request_id'], 'execution_action': 'none'})
            return False
        finally:
            session.collection_in_progress = False
            session.settlement_probe = None
            session.update()
