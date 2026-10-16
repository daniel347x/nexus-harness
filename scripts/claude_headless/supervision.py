"""Small native-error registry and durable observations. Silence has NO execution effects."""
import asyncio
from datetime import datetime
from email.utils import parsedate_to_datetime
import hashlib
import json
import math
from pathlib import Path
import re
import time
import uuid

DEFAULT_RETRY_DELAY = 3600  # conservative one hour when no explicit reset/retry metadata exists
RECOVERY_TEXT = ('continue\nThe previous native turn ended or its process exited. Preserve uncertain '
    'effects: inspect native interrupted-tool/history receipts and actual postconditions before '
    'relying on or repeating any action. Do not replay the original input or assume rollback. '
    'Continue the authorized task only after reconciling that evidence.')


def user_origin(origin):
    return origin is None or origin == 'user' or isinstance(origin, dict) and origin.get('kind') in ('user', 'user-message')


# @beacon[
#   id=opc@clear_stale_native_markers,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Returns, then drops, the retry/background markers a proved-dead native owner can never clear; the caller journals the returned values as evidence.,
# ]
def clear_stale_native_markers(record: dict) -> dict:
    """Drop the marker values whose only clearing events can no longer arrive.

    Called only once a native exit is proved: ``process_exit`` plus settled drains, or a host
    reconstruction that observed the recorded PID/start witness absent and the UUID lock free.
    Returns the dropped values exactly as they were so the caller can journal them as evidence;
    an empty dict means there was nothing stale. Unfinished input, receipts and effects are
    deliberately untouched and still require review.
    """
    stale = {}
    if record.get('native_retry_active'):
        stale['native_retry_active'] = True
    if record.get('background_unsettled') or record.get('background_tasks'):
        stale['background_unsettled'] = record.get('background_unsettled') or False
        stale['background_tasks'] = record.get('background_tasks') or {}
    if not stale:
        return {}
    record['native_retry_active'] = False
    record['background_tasks'] = {}
    record['background_unsettled'] = False
    return stale


# @beacon[
#   id=opc@classify_native_result,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Classifies terminal envelopes only; denials and tool errors remain evidence not task verdicts.,
# ]
def classify_result(event, explicit_interrupt=False):
    subtype = str(event.get('subtype', ''))
    terminal = str(event.get('terminal_reason', ''))
    errors = event.get('errors')
    error = event.get('is_error') is True or subtype.startswith('error') or bool(errors)
    if not error:
        return {'category': 'turn_receipt', 'handler': 'retain', 'terminal_error': False,
                'task_acceptance': 'unjudged'}
    text = '\n'.join([str(event.get('result') or ''), json.dumps(errors or [])]).lower()
    if explicit_interrupt and (terminal in ('aborted_tools', 'interrupted', 'aborted') or 'interrupt' in text):
        category, handler = 'interrupted', 'record_only'
    elif re.search(r'not logged in|authentication|unauthorized|\b401\b|invalid api.?key|oauth|token expired', text):
        category, handler = 'auth', 'alert_no_retry'
    elif re.search(r'usage credits|extra usage|credit balance|billing|payment|spend limit|entitlement|not entitled|\b402\b|\b403\b', text):
        category, handler = 'financial_entitlement', 'alert_no_retry'
    elif re.search(r'context|prompt is too long|too many tokens', text) or 'context' in subtype:
        category, handler = 'context', 'continuation_needed'
    elif 'max_turns' in subtype or re.search(r'maximum number of turns|turn limit', text):
        category, handler = 'turn_limit', 'continuation_needed'
    elif 'budget' in subtype or re.search(r'budget|maximum cost', text):
        category, handler = 'budget', 'configuration_needed'
    elif re.search(r'unknown option|invalid (?:config|argument|setting)|configuration error', text):
        category, handler = 'invalid_config', 'configuration_needed'
    elif re.search(r'\b429\b|\b529\b|overloaded|hit your .*limit|quota|rate.?limit', text):
        category, handler = 'capacity_quota', 'wait_continue_once'
    elif re.search(r'\b500\b|request timed out|response stream was malformed', text):
        category, handler = 'native_api', 'escalate'
    else:
        category, handler = 'unknown', 'escalate'
    return {'category': category, 'handler': handler, 'terminal_error': True,
            'task_acceptance': 'unjudged'}


def retry_due(event, now):
    """Only explicit machine metadata; human reset text is retained, never guessed as a timestamp."""
    containers = [event]
    for key in ('rate_limit_info', 'retry', 'metadata'):
        if isinstance(event.get(key), dict):
            containers.append(event[key])
    candidates = []
    for value in containers:
        for key, divisor in (('retry_after_ms', 1000), ('retry_delay_ms', 1000), ('retry_after_seconds', 1)):
            seconds = value.get(key)
            if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and math.isfinite(seconds) and seconds >= 0:
                candidates.append((now + seconds / divisor, key))
        for key in ('resets_at', 'reset_at', 'resetsAt', 'retry_at', 'retry_after'):
            stamp = value.get(key)
            try:
                if key == 'retry_after' and isinstance(stamp, (int, float, str)) and str(stamp).replace('.', '', 1).isdigit():
                    parsed = now + float(stamp)
                elif isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
                    if key == 'retry_after' and stamp < 0:
                        continue
                    parsed = float(stamp) / (1000 if stamp > 1e12 else 1)
                elif isinstance(stamp, str):
                    parsed = (parsedate_to_datetime(stamp).timestamp() if key == 'retry_after'
                              else datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp())
                else:
                    continue
                if math.isfinite(parsed):
                    candidates.append((max(now, parsed), key))
            except (ValueError, TypeError, OverflowError):
                pass
    return max(candidates) if candidates else (now + DEFAULT_RETRY_DELAY, 'conservative_one_hour')


RECOVERY_BLOCKING_CATEGORIES = ('auth', 'financial_entitlement', 'recovery_failed', 'execution_model_mismatch')
"""Escalations that stop every automatic continue of their session, whatever input they name: no login, a billing or
entitlement problem (no API/overage spend), a recovery that already failed (no resend storm), a native model that
differs from the applied one (cost)."""


def recovery_escalations(store, record, recovery):
    """The pending escalations that concern this recovery: a blocking category, or an incident naming one of the
    recovery's own source inputs. Any other open escalation (an old unrelated error, a settings warning) never
    silently disables a later capacity or crash recovery; it stays listed for its own disposition."""
    sid = record.get('native_uuid') or recovery['execution_id'][3:]
    mids = set(recovery.get('source_message_uuids') or [])
    related = []
    for key in record.get('pending_escalations') or []:
        body = store.get('incidents', sid, key) or {}
        if (body.get('category') in RECOVERY_BLOCKING_CATEGORIES or key == recovery.get('recovery_id')
                or mids & set(body.get('message_uuids') or [])):
            related.append(key)
    return related


def escalation(record, category):
    target = 'Dan' if record.get('role') == 'Manager' or category in ('auth', 'financial_entitlement') else 'owning_conductor'
    return {'status': 'pending', 'target': target,
            'owning_conductor': record.get('owning_conductor'), 'parent': record.get('parent'),
            'owning_conductor_binding': 'explicit' if record.get('owning_conductor') else 'unbound; adapter must resolve program owner',
            'program': record.get('program'), 'socket': record.get('socket'),
            'delivery': 'local_incident_feed; adapter_delivery_pending'}


# @beacon[
#   id=opc@ClaudeSupervisor,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=One incident feed and journaled single continuations after terminal errors or proved exits; silence only observes.,
# ]
class Supervisor:
    def __init__(self, host, clock=time.time, silence_threshold=600):
        if not isinstance(silence_threshold, (int, float)) or not math.isfinite(silence_threshold) or silence_threshold <= 0:
            raise ValueError('positive finite silence observation threshold required')
        self.host, self.store, self.clock = host, host.store, clock
        self.silence_threshold = silence_threshold
        self.actions = {}

    def incident(self, record, category, handler='retain', source_cursor=None, mids=None,
                 detail=None, attention=False, key=None):
        sid, gen = record['native_uuid'], record['generation']
        key = key or hashlib.sha256(json.dumps([gen, category, source_cursor, mids], sort_keys=True).encode()).hexdigest()
        existing = self.store.get('incidents', sid, key)
        if existing:
            return existing
        body = {'incident_id': key, 'execution_id': 'cc-' + sid, 'native_uuid': sid,
                'generation': gen, 'time': self.clock(), 'category': category, 'handler': handler,
                'source_cursor': source_cursor, 'message_uuids': mids or [], 'detail': detail or {},
                'task_acceptance': 'unjudged', 'escalation': escalation(record, category) if attention else None}
        cursor = self.store.event(sid, gen, 'incident', body)
        body['cursor'] = cursor
        self.store.put('incidents', sid, body, key)
        if attention:
            ids = record.setdefault('pending_escalations', [])
            if key not in ids:
                ids.append(key)
            self.store.put('sessions', sid, record)
            session = self.host.sessions.get(sid)
            if session is not None and session.record is not record:
                session.update(pending_escalations=ids)
        self.host.changed.set()
        return body

    def activity(self, session):
        now = self.clock()
        onset = session.record.get('silence_onset')
        if onset is not None:
            self.incident(session.record, 'silence_recovered', source_cursor=session.record.get('silence_cursor'),
                          detail={'onset': onset, 'duration_seconds': max(0, now-onset), 'execution_action': 'none'})
        session.update(last_activity_at=now, silence_onset=None, silence_cursor=None)

    def result(self, session, event, cursor, mids, summary):
        interrupted = bool(session.record.get('interrupt_authorized'))
        classification = classify_result(event, interrupted)
        summary.update(classification)
        if user_origin(event.get('origin')):
            session.update(native_retry_active=False, interrupt_authorized=None)
        elif not classification['terminal_error']:
            session.update(native_retry_active=False)
        if event.get('permission_denials'):
            self.incident(session.record, 'permission_denials', source_cursor=cursor, mids=mids,
                          detail={'permission_denials': event['permission_denials']})
        if not classification['terminal_error']:
            return
        category, handler = classification['category'], classification['handler']
        background = not user_origin(event.get('origin'))
        incident = self.incident(session.record, category, handler, cursor, mids, summary,
                                attention=handler not in ('record_only', 'wait_continue_once') or background)
        if handler == 'wait_continue_once' and not background and mids and all(self.store.get('receipts', session.sid, m) for m in mids):
            metadata = dict(event)
            rate_info = session.record.get('last_rate_limit_info') or {}
            if rate_info.get('status') in ('rejected', 'limited', 'rate_limited', 'blocked'):
                metadata.setdefault('rate_limit_info', rate_info)
            retry = session.record.get('last_retry') or {}
            if retry.get('error_status') in (429, 529):
                metadata.setdefault('retry', retry)
            due, basis = retry_due(metadata, self.clock())
            self.schedule(session.record, incident, 'terminal_error', mids, due, basis)
        elif handler == 'wait_continue_once' and not background:
            self.incident(session.record, 'unattributed_terminal_error', 'escalate', cursor,
                          mids, {'reason': 'no matching accepted input; no automatic continue'}, True)

    def schedule(self, record, incident, reason, mids, due, basis):
        sid = record['native_uuid']
        # One automatic continuation per recovery lineage. A second failing recovery blocks loudly.
        source_receipts = [self.store.get('receipts', sid, mid) for mid in mids]
        if any(r and r.get('recovery_id') for r in source_receipts) or record.get('recovery_attempt_failed'):
            self.incident(record, 'recovery_failed', 'escalate', incident['cursor'], mids,
                          {'reason': 'automatic recovery already attempted; no respawn/resend storm'}, True)
            record['recovery_attempt_failed'] = True
            self.store.put('sessions', sid, record)
            return None
        rid = incident['incident_id']
        existing = self.store.get('recoveries', sid, rid)
        if existing:
            return existing
        if any(r['status'] not in ('completed', 'blocked', 'cancelled') for r in self.store.records('recoveries', sid)):
            return None
        recovery = {'recovery_id': rid, 'execution_id': 'cc-' + sid, 'generation': record['generation'],
            'reason': reason, 'incident_cursor': incident['cursor'], 'source_message_uuids': mids,
            'due_at': due, 'delay_basis': basis, 'action_uuid': str(uuid.uuid4()),
            'submitted': RECOVERY_TEXT, 'status': 'scheduled', 'original_replay': False,
            'effects': 'uncertain; inspect receipts/postconditions; never assume rollback'}
        self.store.put('recoveries', sid, recovery, rid)
        record['pending_recovery'] = rid
        self.store.put('sessions', sid, record)
        self.incident(record, 'recovery_scheduled', 'wait', incident['cursor'], mids,
                      {'recovery_id': rid, 'action_uuid': recovery['action_uuid'], 'due_at': due, 'delay_basis': basis})
        return recovery

    def exited(self, session, cursor):
        # Called only AFTER both drains; a buffered matching result may follow PID exit.
        stale = clear_stale_native_markers(session.record)
        if stale:
            session.update(native_retry_active=False, background_tasks={}, background_unsettled=False)
            self.incident(session.record, 'native_markers_cleared', 'retain', cursor,
                detail={'reason': 'proved process exit; the retry/background clearing events can no '
                                 'longer arrive, so the stale markers are dropped, not blocking',
                        'cleared': stale})
        if session.pending:
            if session.record.get('interrupt_authorized'):
                self.incident(session.record, 'interrupted_missing_result', 'escalate', cursor,
                    sorted(session.pending), {'effects': 'uncertain; explicit interrupt never auto-continues'}, True)
                return
            incident = self.incident(session.record, 'crash_missing_result', 'resume_same_uuid', cursor,
                sorted(session.pending), {'exit_code': session.process.returncode, 'effects': 'uncertain'})
            if not session.record.get('initialized') or session.record.get('state_before_exit') == 'launch_blocked':
                self.incident(session.record, 'startup_failure', 'alert_no_retry', cursor,
                              sorted(session.pending), attention=True)
                return
            self.schedule(session.record, incident, 'crash', sorted(session.pending), self.clock(), 'proved_exit')
        elif stale.get('background_unsettled') or stale.get('background_tasks'):
            # A child task may outlive the CLI; that observation stays visible evidence, never a
            # lockout: the stale markers are already cleared above.
            self.incident(session.record, 'background_exit_unknown', 'retain', cursor,
                detail={'background_tasks': stale.get('background_tasks'),
                        'reason': 'proved process exit with background tasks unsettled; stale markers '
                                  'cleared, child exit/effects require review'})
        elif (session.process.returncode and not session.record.get('last_result_cursor')
                and session.record.get('close_reason') != 'restart_process_stop'):
            # A guarded restart's proved stop (collection.settle_for_restart) is no startup failure.
            self.incident(session.record, 'startup_failure', 'alert_no_retry', session.record.get('last_stderr_cursor') or cursor,
                          detail={'exit_code': session.process.returncode}, attention=True)

    async def run(self):
        while True:
            try:
                await self.tick()
            except Exception as error:
                self.host.supervision_error = type(error).__name__
                for session in self.host.sessions.values():
                    session.failed_storage(error)
            await asyncio.sleep(1)  # observation cadence, NEVER an execution deadline

    async def tick(self):
        await self.host.lifecycle_tick()
        now = self.clock()
        for session in list(self.host.sessions.values()):
            record = session.record
            observable = (session.pending or not record.get('initialized') or record.get('native_retry_active')
                          or record.get('background_unsettled') or record.get('setting_control_pending'))
            if (session.process.returncode is None and observable and not session.infrastructure_error
                    and record.get('silence_onset') is None):
                last = record.get('last_activity_at', now)
                if now-last >= self.silence_threshold:
                    incident = self.incident(record, 'long_silence', source_cursor=record.get('last_native_cursor'),
                        detail={'onset': last, 'duration_seconds': now-last, 'execution_action': 'none'})
                    session.update(silence_onset=last, silence_cursor=incident['cursor'])
        for recovery in self.store.records('recoveries'):
            key = (recovery['execution_id'], recovery['recovery_id'])
            if recovery['status'] != 'scheduled' or recovery['due_at'] > now or key in self.actions:
                continue
            sid = recovery['execution_id'][3:]
            record = self.host.state(sid)
            if (record.get('native_retry_active') or record.get('background_unsettled')
                    or recovery_escalations(self.store, record, recovery) or record.get('infrastructure_error')):
                continue
            session = self.host.sessions.get(sid)
            if recovery['reason'] == 'crash' or record.get('owner') == 'gone':
                if record.get('owner') != 'gone':
                    continue  # EOF/draining/live/unknown never proves a safe resume
            elif not session or session.pending or record.get('setting_control_pending'):
                continue
            self.actions[key] = asyncio.create_task(self.execute(recovery))

    async def execute(self, recovery):
        sid, rid = recovery['execution_id'][3:], recovery['recovery_id']
        record = self.host.state(sid)
        # Durable claim precedes ANY launch/write: restart cannot repeat an uncertain action.
        recovery['status'] = 'claimed'
        self.store.put('recoveries', sid, recovery, rid)
        try:
            if record.get('owner') == 'gone':
                resumed = await self.host.resume_snapshot(sid)
                recovery['resumed_generation'] = resumed['generation']
                self.store.put('recoveries', sid, recovery, rid)
            session = self.host.sessions[sid]
            while not session.record.get('initialized') or session.record.get('setting_control_pending'):
                if session.process.returncode is not None or session.record.get('state') == 'launch_blocked':
                    raise RuntimeError('recovery initialization failed')
                await asyncio.sleep(.05)  # pending native initialize/readback has no deadline
            if session.record.get('native_retry_active') or session.record.get('background_unsettled'):
                raise RuntimeError('native work became unsettled; no recovery input sent')
            if session.record.get('settings_mismatch') or recovery_escalations(self.store, session.record, recovery):
                raise RuntimeError('settings mismatch or an escalation about this recovery; recovery input withheld')
            for mid in recovery['source_message_uuids']:
                receipt = self.store.get('receipts', sid, mid)
                if receipt and not receipt.get('completed'):
                    receipt['superseded_by_recovery'] = recovery['action_uuid']
                    receipt['effects'] = 'uncertain'
                    self.store.put('receipts', sid, receipt, mid)
                session.pending.discard(mid)
            session.update(pending_message_uuids=sorted(session.pending))
            receipt = await session.send(recovery['action_uuid'], recovery['submitted'], recovery['submitted'], recovery_id=rid)
            recovery.update(status='accepted', message_receipt=receipt['message_uuid'], generation=session.generation)
            self.store.put('recoveries', sid, recovery, rid)
            self.incident(session.record, 'recovery_continue', 'inspect_then_continue', receipt['intent_cursor'],
                          [receipt['message_uuid']], {'recovery_id': rid, 'original_replay': False})
        except Exception as error:
            recovery.update(status='blocked', failure=type(error).__name__)
            self.store.put('recoveries', sid, recovery, rid)
            record = self.host.state(sid)
            record['recovery_attempt_failed'] = True
            self.incident(record, 'recovery_failed', 'escalate', recovery['incident_cursor'],
                          recovery['source_message_uuids'], {'failure': type(error).__name__}, True)
            self.store.put('sessions', sid, record)

    def recovery_result(self, session, receipt, classification):
        rid = receipt.get('recovery_id')
        if not rid:
            return
        recovery = self.store.get('recoveries', session.sid, rid)
        if recovery:
            recovery['status'] = 'blocked' if classification['terminal_error'] else 'completed'
            recovery['result_cursor'] = receipt['results'][-1]['cursor']
            self.store.put('recoveries', session.sid, recovery, rid)
            session.update(pending_recovery=None, recovery_attempt_failed=classification['terminal_error'])

    def resolve_incident(self, sid, incident_id, disposition):
        if not isinstance(disposition, str) or not disposition.strip():
            raise ValueError('explicit nonempty operator disposition required')
        body = self.store.get('incidents', sid, incident_id)
        if body is None:
            raise ValueError('unknown incident')
        body['disposition'] = disposition
        if body.get('escalation'):
            body['escalation']['status'] = 'acknowledged'
        self.store.put('incidents', sid, body, incident_id)
        record = self.host.state(sid)
        record['pending_escalations'] = [i for i in record.get('pending_escalations', []) if i != incident_id]
        self.store.put('sessions', sid, record)
        if sid in self.host.sessions:
            self.host.sessions[sid].update(pending_escalations=record['pending_escalations'])
        self.incident(record, 'incident_disposition', source_cursor=body['cursor'],
                      detail={'incident_id': incident_id, 'disposition': disposition},
                      key=incident_id + ':disposition:' + hashlib.sha256(disposition.encode()).hexdigest())
        return body

    def resolve_recovery(self, sid, recovery_id, disposition):
        if not isinstance(disposition, str) or not disposition.strip():
            raise ValueError('explicit nonempty operator disposition required')
        recovery = self.store.get('recoveries', sid, recovery_id)
        if recovery is None or recovery['status'] not in ('scheduled', 'blocked', 'completed'):
            raise RuntimeError('claimed/accepted recovery is uncertain or active; never cancel/replay blindly')
        session = self.host.sessions.get(sid)
        if session and (session.pending or session.record.get('background_unsettled') or session.record.get('native_retry_active')):
            raise RuntimeError('native work still unsettled; inspect/wait or explicitly interrupt first')
        recovery['operator_disposition'] = disposition
        if recovery['status'] == 'scheduled':
            recovery['status'] = 'cancelled'
        self.store.put('recoveries', sid, recovery, recovery_id)
        record = self.host.state(sid)
        if record.get('pending_recovery') in (None, recovery_id):
            record.update(pending_recovery=None, recovery_attempt_failed=False)
            self.store.put('sessions', sid, record)
            if session:
                session.update(pending_recovery=None, recovery_attempt_failed=False)
        self.incident(record, 'recovery_disposition', source_cursor=recovery['incident_cursor'],
                      detail={'recovery_id': recovery_id, 'disposition': disposition})
        return recovery
