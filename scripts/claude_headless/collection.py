"""Slow, native-proof-gated process collection; no model call or silence action."""
import asyncio

from .settlement import settlement_blockers

READBACK_FRESH_SECONDS = 30.0  # certificate validity only, never a native execution deadline


def eligible(session):
    launch = session.record.get('launch') or {}
    auth = session.record.get('auth') or {}
    if not isinstance(launch, dict) or not isinstance(auth, dict):
        return False
    envelope = launch.get('collector_envelope') or {}
    if not isinstance(envelope, dict):
        return False
    settings = session.record.get('native_effective_settings')
    if (not isinstance(settings, dict) or
            session.record.get('native_effective_settings_generation') != session.generation or
            any(settings.get(key) is not False for key in ('autoCompactEnabled', 'idleCompaction', 'autoMemoryEnabled', 'fastMode')) or
            settings.get('hooks')):
        return False
    for key, value in settings.items():
        feature = ''.join(character.lower() for character in key if character.isalnum())
        if any(part in feature for part in ('suggestion', 'progresssummar', 'sidequestion', 'observer', 'monitor', 'cron')):
            if value not in (None, False, 0, '', '0', 'false'):
                return False
    env = settings.get('env') or {}
    if (not isinstance(env, dict) or env.get('DISABLE_CRON', '1') != '1' or
            env.get('CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS', '1') != '1'):
        return False
    return (envelope.get('eligible') is True and
            auth.get('cli_version') in ('2.1.299', '2.1.299 (Claude Code)'))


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
        blockers = settlement_blockers(session.record, require_native=True)
        # 2.1.299's first initialize omits the task level on a never-tasked process.
        # Seed it with a repeat readback, never close on this first observation.
        seed_only = blockers == ['native background task level is unknown']
        if not eligible(session) or (blockers and not seed_only):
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
            while True:
                if (host.monotonic() - started > READBACK_FRESH_SECONDS or
                        session.process.returncode is not None or
                        host.sessions.get(session.sid) is not session or
                        session.work_revision != revision):
                    break
                if probe.get('response_frame') and not probe.get('valid'):
                    break
                holds = settlement_blockers(session.record, require_native=True,
                        ignore_control=probe['request_id'])
                if holds and not (seed_only and holds == ['native background task level is unknown']):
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
                    break
                await asyncio.sleep(.05)  # readback observer cadence, no tool/reply cancellation
            session.event('collection_skipped', {'reason': 'native proof unknown, changed, held or late',
                'request_id': probe['request_id'], 'execution_action': 'none'})
            return False
        finally:
            session.collection_in_progress = False
            session.settlement_probe = None
            session.update()
