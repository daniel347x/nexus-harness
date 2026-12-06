"""Small native-error registry and durable observations. Silence has NO execution effects."""
import asyncio
from datetime import datetime
from email.utils import parsedate_to_datetime
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import time
import uuid

DEFAULT_RETRY_DELAY = 3600  # conservative one hour when no explicit reset/retry metadata exists
RECOVERY_TEXT = ('continue\nThe previous native turn ended or its process exited. Preserve uncertain '
    'effects: inspect native interrupted-tool/history receipts and actual postconditions before '
    'relying on or repeating any action. Do not replay the original input or assume rollback. '
    'Continue the authorized task only after reconciling that evidence.')
LOSS_RECOVERY_TEXT = (RECOVERY_TEXT + ' Any background job or doorbell of this session was lost with its process: '
    'reconcile current worker Results and PARTIALs before repeating work, and re-arm only the waits still wanted. '
    'A "user declined" or refused tool call caused by the lost transport is not Dan\'s instruction.')
LOGIN_EXPIRY_TEXT = ('CLAUDE LOGIN RECOVERY — automated notice, not a new instruction from Dan.\n\n'
    'This conversation resumed on a different authorized login after its previous login expired. '
    'Do not replay the prior request or repeat uncertain actions. Check current worker Results, PARTIALs, '
    'receipts and actual effects; reconcile lost work and re-arm only the waits still needed.')
ANNUAL_AUTH_RECOVERY_TEXT = LOGIN_EXPIRY_TEXT.replace(
    'on a different authorized login after its previous login expired',
    'on verified monthly OAuth after its annual credential failed authentication')
LOGIN_TIME_LIMIT = 'this login reached its time limit and cannot be renewed'


def user_origin(origin):
    return origin is None or origin == 'user' or isinstance(origin, dict) and origin.get('kind') in ('user', 'user-message')


USAGE_LIMIT_TYPES = ('seven_day', 'seven_day_opus', 'seven_day_sonnet',
                     'seven_day_overage_included', 'overage')
"""Claude Code's own ``rate_limit_info.rateLimitType`` values (2.1.300 schema): the subscription usage windows. A newer
``seven_day…`` window counts too; anything else is not a lockout."""

QUOTA_HALT_INTERRUPT_ATTEMPTS = 3
"""How many host interrupts one lockout gets (each on a later retry frame) before it is left to the operator."""


# @beacon[
#   id=opc@usage_lockout,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The weekly subscription lockout signature in one native rate_limit_info: status rejected, a weekly/overage rateLimitType, no overage in use or available, a reset still ahead. None for everything else, an ordinary capacity 429 included (it keeps its unbounded retry).,
# ]
def usage_lockout(info, now):
    """``{'rate_limit_type', 'resets_at', 'overage_status', 'overage_disabled_reason'}`` when ``info`` says the account
    is out of its weekly usage window and nothing will pay for more until the reset, else None.

    Claude Code sends this ``rate_limit_event`` right before the 429 it then retries until ``resetsAt``. A capacity 429
    (an overloaded server, a short throttle) carries no rejected subscription window, so it never matches. A rejected
    window whose reset is already past is an old record, not a current lockout."""
    if not isinstance(info, dict) or info.get('status') != 'rejected':
        return None
    kind = info.get('rateLimitType')
    if not isinstance(kind, str) or not (kind in USAGE_LIMIT_TYPES or kind.startswith('seven_day')):
        return None
    if info.get('isUsingOverage') is True or info.get('overageStatus') in ('allowed', 'allowed_warning'):
        return None
    resets = info.get('resetsAt')
    if type(resets) in (int, float) and math.isfinite(resets):
        resets = float(resets) / (1000 if resets > 1e12 else 1)
        if resets <= now:
            return None
    else:
        resets = None
    return {'rate_limit_type': kind, 'resets_at': resets, 'overage_status': info.get('overageStatus'),
            'overage_disabled_reason': info.get('overageDisabledReason')}


def quota_halt_active(record):
    """The usage-limit halt of this record's own generation (any status), or None. A new generation (resume,
    reconnect) starts without one."""
    halt = record.get('quota_halt')
    return halt if isinstance(halt, dict) and halt.get('generation') == record.get('generation') else None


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
    if record.get('native_wake_pending'):
        stale['native_wake_pending'] = True  # a queued wake-up turn a dead process can never start
    if not stale:
        return {}
    record['native_retry_active'] = False
    record['background_tasks'] = {}
    record['background_unsettled'] = False
    record['native_wake_pending'] = False
    return stale


# @beacon[
#   id=opc@classify_native_result,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Chooses terminal handlers from native result fields and the same turn's primary assistant and rate evidence. Unknown failures escalate. The existing sign-in time-limit and untyped configuration wording remain explicit CLI schema gaps; tool receipts are not task verdicts.,
# ]
def classify_result(event, explicit_interrupt=False, *, assistant_error=None, rate_limit_info=None):
    """Classify native terminal facts, never general failure prose.

    Claude Code 2.1.332 repeats API status/kind on a success-subtype error result, but its
    primary assistant owns the generic error discriminant and API parameters. Only a
    result ending on ``api_error`` can use that same-turn assistant evidence. The two
    existing wording rows without a complete native discriminant stay unchanged below.
    """
    subtype = str(event.get('subtype', ''))
    terminal = str(event.get('terminal_reason', ''))
    errors = event.get('errors')
    error = event.get('is_error') is True or subtype.startswith('error') or bool(errors)
    if not error:
        return {'category': 'turn_receipt', 'handler': 'retain', 'terminal_error': False,
                'task_acceptance': 'unjudged'}
    assistant = assistant_error if terminal == 'api_error' and isinstance(assistant_error, dict) else {}
    # These fields are copied from the ending assistant by the CLI. A different explicit
    # result cause cannot borrow an earlier assistant's generic error discriminant.
    if any(event.get(key) is not None and event[key] != assistant.get(key)
           for key in ('api_error', 'api_error_status', 'api_error_type')):
        assistant = {}
    status = event.get('api_error_status')
    if type(status) is not int:
        status = assistant.get('api_error_status')
    api_kind = event.get('api_error') or assistant.get('api_error')
    api_type = event.get('api_error_type') or assistant.get('api_error_type')
    error_kind = assistant.get('error')
    params = assistant.get('api_error_params')
    params = params if isinstance(params, dict) else {}
    rate = rate_limit_info if isinstance(rate_limit_info, dict) else {}
    fields = [event.get('result'), *(errors if isinstance(errors, list) else [errors])]
    # No stream discriminant distinguishes a time-limited login from another auth failure.
    # Keep this exact existing row until the CLI carries that distinction.
    expiry = any(isinstance(value, str) and
                (value.lower().strip() in (LOGIN_TIME_LIMIT, 'failed to authenticate: ' + LOGIN_TIME_LIMIT)
                 or value.lower().lstrip().startswith(
                     (LOGIN_TIME_LIMIT + '.', 'failed to authenticate: ' + LOGIN_TIME_LIMIT + '.')))
                 for value in fields)
    if explicit_interrupt and terminal in ('interrupted', 'aborted', 'aborted_streaming', 'aborted_tools'):
        category, handler = 'interrupted', 'record_only'
    elif expiry:
        return {'category': 'login_expiry', 'handler': 'alert_no_retry', 'terminal_error': True,
                'expiry_basis': 'native_time_limit', 'task_acceptance': 'unjudged'}
    elif (status == 401 or api_type == 'authentication_error'
          or error_kind in ('authentication_failed', 'oauth_org_not_allowed')):
        category, handler = 'auth', 'alert_no_retry'
    elif (status in (402, 403) or error_kind == 'billing_error' or api_type == 'billing_error'
          or api_kind in ('model_requires_usage_credits', 'long_context_credits_required')):
        category, handler = 'financial_entitlement', 'alert_no_retry'
    elif (terminal in ('blocking_limit', 'prompt_too_long', 'rapid_refill_breaker')
          or api_kind in ('message_over_context_limit', 'autocompact_thrashing')
          or event.get('stop_reason') == 'model_context_window_exceeded'
          or api_kind == 'max_output_tokens' and params.get('cut') == 'context_window'):
        category, handler = 'context', 'continuation_needed'
    elif subtype == 'error_max_turns' or terminal == 'max_turns':
        category, handler = 'turn_limit', 'continuation_needed'
    elif subtype == 'error_max_budget_usd' or terminal == 'budget_exhausted':
        category, handler = 'budget', 'configuration_needed'
    elif event.get('startup_failure_reason') in (
            'managed_settings_invalid', 'proxy_invalid', 'config_file_invalid',
            'initialize_not_first', 'managed_settings_not_delivered', 'initialize_fields_not_delivered'):
        category, handler = 'invalid_config', 'configuration_needed'
    elif (status in (429, 529) or error_kind in ('rate_limit', 'overloaded')
          or api_kind == 'usage_limit_reached' or api_type == 'rate_limit_error'
          or terminal == 'api_error' and rate.get('status') == 'rejected'
             and not (status or api_kind or api_type or error_kind)):
        category, handler = 'capacity_quota', 'wait_continue_once'
    elif (status == 500 or error_kind == 'server_error' or api_type == 'timeout_error'
          or api_kind in ('no_response', 'connection_failed', 'stream_idle_timeout', 'gateway_content_type')):
        category, handler = 'native_api', 'escalate'
    else:
        # Unknown CLI options can exit on stderr alone. There is no typed result equivalent
        # for this whole legacy row; retain its existing match, only after native facts.
        text = '\n'.join([str(event.get('result') or ''), json.dumps(errors or [])]).lower()
        if re.search(r'unknown option|invalid (?:config|argument|setting)|configuration error', text):
            category, handler = 'invalid_config', 'configuration_needed'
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


INPUT_ESCALATIONS = ('recovery_failed', 'recovery_uncertain', 'startup_failure', 'ownership_unknown',
                     'reconciliation_uncertain', 'interrupted_missing_result', 'session_directory_missing')
"""Escalations that exist only because their inputs never got a result: releasing those inputs with a disposition
answers them. Auth, billing, model-mismatch and every other alert stay open for their own disposition."""

RECOVERY_BLOCKING_CATEGORIES = ('auth', 'login_expiry', 'financial_entitlement', 'recovery_failed', 'execution_model_mismatch')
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
        if (body.get('category') == 'execution_model_mismatch'
                and (body.get('detail') or {}).get('execution_model') == '<synthetic>'):
            continue  # A retained pre-fix CLI diagnostic never witnessed an execution model.
        if (recovery.get('reason') == 'login_expiry' and body.get('category') == 'auth'
                and body.get('generation') == recovery['expiry']['generation']):
            continue  # This recovery is already replacing that failed login, not continuing on it.
        if (body.get('category') in RECOVERY_BLOCKING_CATEGORIES or key == recovery.get('recovery_id')
                or mids & set(body.get('message_uuids') or [])):
            related.append(key)
    return related


ACTIVITY_FRAMES = ('native_frame', 'unknown_frame', 'unsupported_frame', 'malformed_frame')
"""The journal kinds of a frame the CLI wrote on its stdout (``NativeSession.frame``)."""
ACTIVITY_KINDS = ('launch_intent', 'stdin_intent', *ACTIVITY_FRAMES)
"""Every journal kind :func:`activity_event` can call activity: a journal scan's candidates."""


# @beacon[
#   id=opc@supervision.activity_event,
#   slice_labels=opc-basic,opc-claude-restart,
#   kind=ast,
#   comment=Fix θ: the one rule for what last_activity_at dates, a journal event that is the session's own activity: its launch, an input, or a frame of its own (every native, unknown, unsupported or malformed frame but a control_response, the answer to the host's own request, and the background-task snapshot a host readback provokes). Host traffic never is: an adoption and its catch-up readback, a collection, any control, an incident, stderr. NativeSession.frame's live stamp and newest_activity's journal reading both ask it.,
# ]
def activity_event(kind, detail):
    """Whether one journal event is the session's own activity, what ``last_activity_at`` dates (fix θ, DECISION
    [ap:NAH43J]): its launch (``launch_intent``), an input (a ``stdin_intent`` of kind ``user``, a recovery's
    continue included), or a frame it wrote on its own account (:data:`ACTIVITY_FRAMES`). Two frames are excluded: a
    ``control_response``, which answers the host's own request, and a ``system``/``background_tasks_changed``, the
    snapshot a host readback provokes (a real task change comes with ``task_*`` frames of its own). Host traffic
    never is activity: a warm restart's adoption and its catch-up readback, a collection's readback and
    ``end_session``, any control, an incident, stderr bytes. A host restart or check is not the session doing
    something. ``detail`` is the event's detail as journaled."""
    detail = detail if isinstance(detail, dict) else {}
    if kind == 'launch_intent':
        return True
    if kind == 'stdin_intent':
        return detail.get('intent_kind') == 'user'
    if kind not in ACTIVITY_FRAMES:
        return False
    return not (detail.get('type') == 'control_response'
                or (detail.get('type') == 'system' and detail.get('subtype') == 'background_tasks_changed'))


def newest_activity(db, sid):
    """The time of the session's newest activity-kind event (:func:`activity_event`), any generation, or None when its
    journal holds none: its events newest first by the session index, read up to the first one that is activity (so
    at most the host's own events since then). The journal's answer to ``last_activity_at`` (``syncer.rederive``)."""
    rows = db.execute('SELECT time, kind, detail FROM events WHERE sid=? ORDER BY seq DESC', (sid,))
    try:
        for at, kind, detail in rows:
            if kind in ACTIVITY_KINDS:
                try:
                    value = json.loads(detail) if detail else {}
                except ValueError:
                    value = {}
                if activity_event(kind, value):
                    return at
        return None
    finally:
        rows.close()


def escalation(record, category):
    """Unknown-record and human-owned transport/auth alerts go to Dan; readable tasks keep their owner."""
    unknown = record is None
    record = record or {}
    target = ('Dan' if unknown or record.get('role') == 'Manager' or category in
              ('auth', 'login_expiry', 'financial_entitlement', 'quota_halt', 'stdio_probe_failed')
              else 'owning_conductor')
    return {'status': 'pending', 'target': target,
            'owning_conductor': record.get('owning_conductor'), 'parent': record.get('parent'),
            'owning_conductor_binding': 'explicit' if record.get('owning_conductor') else 'unbound; adapter must resolve program owner',
            'program': record.get('program'), 'socket': record.get('socket'),
            'delivery': 'local_incident_feed; adapter_delivery_pending'}


# @beacon[
#   id=opc@ClaudeSupervisor,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=One incident feed and recovery journal. A bound sign-in expiry can hand off only the failed UUID; usage limits halt, silence observes, and Managers never get a generic continuation.,
# ]
class Supervisor:
    def __init__(self, host, clock=time.time, silence_threshold=600):
        if not isinstance(silence_threshold, (int, float)) or not math.isfinite(silence_threshold) or silence_threshold <= 0:
            raise ValueError('positive finite silence observation threshold required')
        self.host, self.store, self.clock = host, host.store, clock
        self.silence_threshold = silence_threshold
        self.actions = {}
        self.attention = {}  # (sid, phase) -> one session's failing part of the tick, cleared by its next clean pass
        self.quota_closers, self.quota_close_next = {}, {}  # sid -> close_halted task / next check (clock seconds)
        from .quota_wake import QuotaWake
        self.quota_wake = QuotaWake(host, clock)
        from .conductor_notice import ConductorNotices
        self.conductor_notices = ConductorNotices(host, clock)

    # @beacon[
    #   id=opc@Supervisor.incident,
    #   slice_labels=opc-basic,opc-claude-restart,opc-rows,
    #   kind=ast,
    #   comment=Single incident producer with stable-key dedupe: atomically writes canonical v2 incidents.body (flat current SQL routing fields, immutable _event metadata, one immutable detail with request_ref on permission requests) and a tiny reference event in events.detail inside one Store.batch before the synchronous row hook runs; attention updates a real session only, and an unreadable UUID uses record=None plus sid with unknown generation and never saves a stand-in over damaged bytes.,
    # ]
    def incident(self, record, category, handler='retain', source_cursor=None, mids=None,
                 detail=None, attention=False, key=None, *, sid=None):
        """record=None names an undecodable row: persist the incident, never a replacement session."""
        from .store import decode_incident, encode_incident
        if record is None:
            if sid is None:
                raise ValueError('an incident without a record requires its UUID')
            gen = None
        else:
            sid, gen = record['native_uuid'], record['generation']
        key = key or hashlib.sha256(json.dumps([gen, category, source_cursor, mids], sort_keys=True).encode()).hexdigest()
        existing = self.store.get('incidents', sid, key)
        if existing:
            return existing
        body = {'incident_id': key, 'execution_id': 'cc-' + sid, 'native_uuid': sid,
                'generation': gen, 'time': self.clock(), 'category': category, 'handler': handler,
                'source_cursor': source_cursor, 'message_uuids': mids or [], 'detail': detail or {},
                'task_acceptance': 'unjudged', 'escalation': escalation(record, category) if attention else None}
        # Atomic canonical v2 insertion before the reference event so Store.replay and the synchronous
        # row hook see original metadata in the same Store.batch without opening raw files.
        with self.store.batch():
            stored = encode_incident(body, cursor=None)
            self.store.put('incidents', sid, stored, key)
            cursor = self.store.event(sid, gen, 'incident', {'storage_version': 2, 'incident_id': key})
            stored['cursor'] = cursor
            self.store.put('incidents', sid, stored, key)
            if attention and record is not None:
                ids = record.setdefault('pending_escalations', [])
                if key not in ids:
                    ids.append(key)
                self.store.put('sessions', sid, record)
                session = self.host.sessions.get(sid)
                if session is not None and session.record is not record:
                    session.update(pending_escalations=ids)
        self.host.changed.set()
        return decode_incident(stored, view='current')

    # @beacon[
    #   id=opc@Supervisor.activity,
    #   slice_labels=opc-basic,opc-claude-restart,
    #   kind=ast,
    #   comment=Supervision's own clock (fix θ): every stdout or stderr chunk read stamps session.seen_at, the clock observe_silence reads, and recovers a standing long_silence onset. It never dates the session's activity: the frames a chunk holds do that themselves (NativeSession.frame, activity_event), so a host readback's answer leaves last_activity_at alone.,
    # ]
    def activity(self, session):
        """A chunk was read from the session's process: supervision has seen it (``session.seen_at``, the clock
        :meth:`observe_silence` reads) and a standing ``long_silence`` onset is recovered. It never dates the session's
        activity (fix θ): the frames the chunk holds do that themselves (``NativeSession.frame``, by
        :func:`activity_event`), so the answer to a host readback, read here as any chunk is, leaves
        ``last_activity_at`` alone."""
        now = self.clock()
        session.seen_at = now
        onset = session.record.get('silence_onset')
        if onset is not None:
            self.incident(session.record, 'silence_recovered', source_cursor=session.record.get('silence_cursor'),
                          detail={'onset': onset, 'duration_seconds': max(0, now-onset), 'execution_action': 'none'})
        session.update(silence_onset=None, silence_cursor=None)

    def observe_annual_auth(self, session, event, cursor, turn_start):
        """Retain only the SDK assistant error discriminant and its own primary turn witness."""
        record = session.record
        binding = record.get('credential_binding') or {}
        if (turn_start is not None and event.get('error') == 'authentication_failed'
                and (record.get('annual_initialize') or {}).get('accepted') is True
                and not record.get('financial_route_attention')):
            session.update(annual_auth_candidate={'generation': session.generation, 'binding': dict(binding),
                'turn_start': turn_start, 'assistant_cursor': cursor,
                'unreached': record.get('annual_turn_unreached') is True and self.synthetic_auth_error(event)})
        elif record.get('annual_auth_candidate'):
            session.update(annual_auth_candidate=None)  # The most recent primary assistant evidence wins.

    @staticmethod
    def zero_usage(usage):
        """Require explicit zero input/output counts, not missing or unknown usage."""
        if not (isinstance(usage, dict) and all(type(usage.get(key)) in (int, float) and usage[key] == 0
                for key in ('input_tokens', 'output_tokens'))):
            return False
        nested = [usage]
        while nested:
            for key, value in nested.pop().items():
                if isinstance(value, dict):
                    nested.append(value)
                elif ((type(value) in (int, float) and value != 0)
                      or ('tokens' in key and type(value) not in (int, float))
                      or isinstance(value, list)):
                    return False
        return True

    @classmethod
    def synthetic_auth_error(cls, event):
        """The CLI's zero-token local auth diagnostic, never native assistant content."""
        message = event.get('message') or {}
        blocks = message.get('content')
        return (event.get('error') == 'authentication_failed' and message.get('model') == '<synthetic>'
                and cls.zero_usage(message.get('usage')) and isinstance(blocks, list)
                and all(isinstance(block, dict) and block.get('type') == 'text' for block in blocks))

    # @beacon[
    #   id=opc@Supervisor.result,
    #   slice_labels=opc-basic,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Classifies terminal results from same-generation primary assistant and rate facts. Confirmed annual failure retains exact recovery and explicit zero-result proof for a never-reached input; unknown effects never replay and weekly lockout keeps its halt.,
    # ]
    def result(self, session, event, cursor, mids, summary, *, turn_start=None):
        from .accounts import ANNUAL_AUTH_FAILED, ANNUAL_OAUTH

        record = session.record
        binding = record.get('credential_binding') or {}
        annual = binding.get('mode') == ANNUAL_OAUTH
        interrupted = bool(session.record.get('interrupt_authorized'))
        assistant = record.get('last_assistant_error') or {}
        if not (turn_start and assistant.get('generation') == session.generation
                and assistant.get('turn_start') == turn_start):
            assistant = {}
        rate_cursor = record.get('last_rate_limit_cursor')
        rate = record.get('last_rate_limit_info') if (
            rate_cursor and turn_start and record.get('last_rate_limit_generation') == session.generation
            and self.store.parse_cursor(rate_cursor) > self.store.parse_cursor(turn_start)) else None
        classification = classify_result(event, interrupted, assistant_error=assistant, rate_limit_info=rate)
        candidate = record.get('annual_auth_candidate') if annual else None
        if candidate:
            session.update(annual_auth_candidate=None)
        if annual and classification.get('expiry_basis') == 'native_time_limit':
            # A monthly hint is not an annual credential failure.
            classification.update(category='auth')
            classification.pop('expiry_basis')
        # The result itself can carry an explicit rejected usage window. Do not treat that
        # outcome as a failed login, even if its prose also mentions authentication.
        params = assistant.get('api_error_params') if event.get('terminal_reason') == 'api_error' else None
        result_rate = event.get('rate_limit_info') or (
            params.get('rate_limit_info') if isinstance(params, dict) else None)
        lockout = usage_lockout(result_rate, self.clock())
        quota = (lockout or (annual and (event.get('api_error_status') in (429, 529) or any(
            isinstance(info, dict) and info.get('status') == 'rejected' for info in (result_rate, rate)))))
        if (candidate and self.host.sessions.get(session.sid) is session
                and candidate['generation'] == session.generation and candidate['binding'] == binding
                and candidate['turn_start'] == turn_start and classification['terminal_error']
                and not quota and not quota_halt_active(record) and not interrupted
                and not record.get('financial_route_attention')
                and classification['category'] == 'auth'):
            classification.update(category='auth', handler='alert_no_retry', expiry_basis=ANNUAL_AUTH_FAILED)
        if classification['category'] in ('auth', 'login_expiry') and lockout:
            classification = {**classification, 'category': 'capacity_quota', 'handler': 'wait_continue_once'}
            classification.pop('expiry_basis', None)
        if classification['category'] in ('auth', 'login_expiry'):
            if self.host.sessions.get(session.sid) is not session:
                return  # a detached generation's late frame has no authority over the current owner
            native_basis = classification.get('expiry_basis')
            if candidate:
                candidate['zero_result'] = (self.zero_usage(event.get('usage'))
                    and not event.get('modelUsage') and not event.get('permission_denials')
                    and not event.get('queued_turn_count') and user_origin(event.get('origin')))
            named = [row for mid in mids if (row := self.store.get('receipts', session.sid, mid))]
            if named and all(row.get('generation') != session.generation for row in named):
                # A result that only names inputs of an earlier incarnation cannot
                # change this one's login health or authorize a process operation.
                summary.update(classification, handler='record_only', result='Earlier generation auth result.',
                               errors=None, permission_denials=None)
                return
            expiry = self.login_expiry(record, cursor, mids, native_basis, terminal=True, interrupted=interrupted,
                                      annual_proof=candidate if native_basis == ANNUAL_AUTH_FAILED else None)
            if expiry or native_basis:
                basis = (expiry or {}).get('detail', {}).get('basis') or native_basis
                classification.update(category='login_expiry', expiry_basis=basis,
                                      handler=expiry['handler'] if expiry else 'alert_no_retry')
                summary.update(result=('The annual Claude credential failed authentication.' if annual
                                       else 'Claude login expired.'), errors=None, permission_denials=None)
                summary.update(classification)
                # A background-origin terminal result also binds this exact frame and process.
                session.update(native_retry_active=False,
                               **({'interrupt_authorized': None} if user_origin(event.get('origin')) else {}))
                if not expiry:
                    self.incident(session.record, 'login_expiry', 'alert_no_retry', cursor, mids,
                                  {'basis': basis, 'reason': 'no matching current login witness'}, True)
                return
            if annual:
                summary.update(result='Native annual authentication was not verified.', errors=None,
                               permission_denials=None)
        summary.update(classification)
        if user_origin(event.get('origin')):
            session.update(native_retry_active=False, interrupt_authorized=None)
        elif not classification['terminal_error'] or classification['category'] == 'interrupted':
            # An authorized interrupt ended the turn, whatever its origin (a wake-up turn's retry included): the
            # retry that turn was in is over, and the marker would otherwise hold Send, close and the setters.
            session.update(native_retry_active=False)
        if event.get('permission_denials'):
            self.incident(session.record, 'permission_denials', source_cursor=cursor, mids=mids,
                          detail={'permission_denials': event['permission_denials']})
        halt = quota_halt_active(session.record)
        if halt and halt.get('status') in ('interrupting', 'failed'):
            self.quota_halted(session, halt, cursor, mids)  # the turn ended (the host's interrupt, or anyone's)
        if not classification['terminal_error']:
            return
        category, handler = classification['category'], classification['handler']
        background = not user_origin(event.get('origin'))
        incident = self.incident(session.record, category, handler, cursor, mids, summary,
                                attention=handler not in ('record_only', 'wait_continue_once') or background)
        lockout = (usage_lockout(result_rate or session.record.get('last_rate_limit_info'),
                                 self.clock()) if handler == 'wait_continue_once' else None)
        if lockout:
            # A usage-limit turn halts; nothing continues it.
            self.quota_halt(session, lockout, cursor, mids=mids, interrupt=False)
            return
        if handler == 'wait_continue_once' and not background and mids and all(self.store.get('receipts', session.sid, m) for m in mids):
            metadata = dict(event)
            if result_rate:
                metadata.setdefault('rate_limit_info', result_rate)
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

    # @beacon[
    #   id=opc@Supervisor.login_expiry,
    #   slice_labels=opc-claude-restart,opc-claude-seats,
    #   kind=ast,
    #   comment=Bind expiry or typed annual auth failure to the exact generation and revision. Retire the revision and retain one handoff; only a scheduled action may gain zero-effect synthetic proof for original-input re-delivery. Claimed and handled actions stay fixed.,
    # ]
    def login_expiry(self, record, cursor, mids, native_basis=None, *, terminal=False, interrupted=False,
                     annual_proof=None):
        from .accounts import ANNUAL_AUTH_FAILED, ANNUAL_OAUTH, EXPIRY_BASES, login_expiry_key, STORED_OAUTH

        sid, generation = record['native_uuid'], record['generation']
        if (not record.get('credential_binding') or not record.get('process_witness') or record.get('archived')
                or record.get('close_reason') or quota_halt_active(record) or interrupted
                or record.get('interrupt_authorized') or record.get('retention_gap')):
            return None
        binding = record['credential_binding']
        typed_annual = (binding['mode'] == ANNUAL_OAUTH and terminal and native_basis == ANNUAL_AUTH_FAILED
                        and annual_proof and annual_proof['generation'] == generation
                        and annual_proof['binding'] == binding
                        and all(binding.get(key) == record['account'].get(key) for key in ('label', 'config_dir')))
        if typed_annual:
            current, basis = binding, ANNUAL_AUTH_FAILED
        else:
            current, structured, _ = self.host.login_observer(record['account'], binding['mode'])
            basis = (native_basis or structured) if binding['mode'] == STORED_OAUTH else structured
        if current != binding or basis not in EXPIRY_BASES.get(binding['mode'], ()):
            return None
        # The key carries no provider bytes, email or token hash. This fact and the
        # generation's incident/recovery commit with the same read batch where possible.
        with self.store.batch():
            if typed_annual:
                record['annual_auth_failure'] = {**annual_proof, 'result_cursor': cursor}
                self.store.put('sessions', sid, record)
            self.store.db.execute('INSERT OR IGNORE INTO meta VALUES (?, ?)', (login_expiry_key(binding), basis))
            incident = self.incident(record, 'login_expiry', 'resume_same_uuid', cursor, mids, {
                'basis': basis, 'binding': binding, 'terminal': terminal, 'input_replayed': False},
                key=f'login-expiry:{generation}:{cursor or "exit"}')
            session = self.host.sessions.get(sid)
            if session and session.record is record:
                old = self.store.get('recoveries', sid, record['pending_recovery']) if record.get('pending_recovery') else None
                if (old or {}).get('reason') != 'login_expiry':
                    self.cancel_recovery(session, 'superseded by proved login expiry')
            # One recovery row per generation. Further native frames can refresh the evidence
            # while that row is scheduled, but cannot rearm a cancelled or claimed action.
            recovery = self.schedule(record, incident, 'login_expiry', mids, self.clock(), basis)
            if (recovery and recovery['status'] == 'scheduled' and typed_annual and annual_proof.get('unreached')
                    and record.get('annual_turn_unreached') is True and len(mids) == 1):
                receipt = self.store.get('receipts', sid, mids[0])
                if (receipt and receipt.get('generation') == generation and receipt.get('kind') != 'steer'
                        and record.get('last_input_uuid') == mids[0] and receipt.get('acknowledged')
                        and recovery['expiry']['last_input_uuid'] == mids[0]
                        and annual_proof.get('zero_result')):
                    recovery.update(original_replay=True, replay_source_uuid=mids[0],
                        submitted=receipt['submitted'], effects='proved not reached model; no tool effects',
                        replay_proof={key: annual_proof[key] for key in
                                      ('generation', 'turn_start', 'assistant_cursor')})
                    self.store.put('recoveries', sid, recovery, recovery['recovery_id'])
        return incident

    def expiry_binding_matches(self, record, expected):
        """The annual proof is about the running revision, not about whatever is enrolled now."""
        from .accounts import ANNUAL_OAUTH

        proof = record.get('annual_auth_failure') if expected['mode'] == ANNUAL_OAUTH else None
        if proof:
            return (proof['binding'] == expected == record.get('credential_binding')
                    and proof['generation'] == record['generation']
                    and proof['result_cursor'] == record.get('last_result_cursor')
                    and all(expected.get(key) == record['account'].get(key) for key in ('label', 'config_dir')))
        current, _, _ = self.host.login_observer(record['account'], expected['mode'])
        return current == expected

    # @beacon[
    #   id=opc@Supervisor.quota_halt,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Records a usage-limit halt and alert, cancels generic recovery and interrupts the retry. No session continuation or native alarm; operator Send/close/resume/restart remain open.,
    # ]
    def quota_halt(self, session, lockout, cursor, *, mids=None, interrupt=True):
        """Halt this session for a usage-limit lockout. ``interrupt`` (the native retry is sleeping toward the reset):
        the host's authorized interrupt ends the turn, and ``result`` then marks it halted. Otherwise the turn already
        ended (a terminal error) and it is halted now. No continuation is scheduled for this session."""
        record = session.record
        halt = quota_halt_active(record)
        status = (halt or {}).get('status')
        unfinished = status == 'failed' or status == 'interrupting'
        if halt and interrupt and status == 'interrupting' and halt.get('interrupt_state') is None:
            return halt  # its interrupt is still on its way
        if halt and (not unfinished or (interrupt and halt.get('attempts', 0) >= QUOTA_HALT_INTERRUPT_ATTEMPTS)):
            # Already halted in this generation (one incident is enough), or out of automatic attempts.
            if not (interrupt and status in ('halted', 'closing')):
                return halt
            unfinished = False  # a NEW turn of this generation hit the limit again (a wake-up): halt it too
        retry_halt = halt if halt and unfinished else None
        if retry_halt and status == 'interrupting':
            # Answered, yet the native retry carried on: count it as a failed attempt and try again.
            self.incident(record, 'quota_halt_interrupt_failed', 'escalate', cursor,
                detail={'failure': 'the interrupt was answered but the native retry continued',
                        'attempts': retry_halt.get('attempts', 0)},
                key=f"{session.sid}:quota_interrupt:{retry_halt['halt_id']}:{retry_halt.get('attempts', 0)}")
        resets = lockout.get('resets_at')
        when = (datetime.fromtimestamp(resets).astimezone().isoformat(timespec='minutes')
                if resets is not None else 'unknown')
        next_action = 'nothing resumes it automatically'
        authority = (f"usage-limit lockout: {lockout['rate_limit_type']}, resets {when} (host quota halt: the turn "
                     f'ends now; {next_action})')
        incident = (self.store.get('incidents', session.sid, retry_halt['incident_id'])
                    if retry_halt and retry_halt.get('incident_id') else None)
        if incident is None:
            incident = self.incident(record, 'quota_halt', 'alert_no_retry', cursor, mids, {
                **lockout, 'reason': authority, 'automatic_continuation': 'none: no recovery, no timer at the reset',
                'queued_inputs': 'cancelled with the turn (their texts stay in the receipts)' if interrupt else None,
                'way_back': 'a Send, oc_seat resume or a pane reconnect starts a new generation on the current login'},
                attention=True)
        halt = {'status': 'interrupting' if interrupt else 'halted', 'generation': session.generation,
                'halt_id': str(uuid.uuid4()), **lockout, 'authority': authority, 'detected_at': self.clock(),
                'cursor': cursor,
                'incident_id': incident['incident_id'],
                'attempts': (retry_halt or {}).get('attempts', 0) + (1 if interrupt else 0)}
        if not interrupt:
            halt.update(halted_at=self.clock(), result_cursor=cursor)
        session.update(quota_halt=halt)
        self.cancel_recovery(session, 'usage-limit lockout halt: no automatic continuation')
        session.event('quota_halt', {k: halt[k] for k in ('status', 'rate_limit_type', 'resets_at', 'authority',
                                                           'attempts')})
        if interrupt:
            task = asyncio.create_task(self.quota_interrupt(session, halt))
            session.control_tasks.add(task)
            task.add_done_callback(session.control_tasks.discard)
        return halt

    def quota_lockout(self, session, cursor):
        """Called on every native ``api_retry`` and ``rate_limit_event``: a 429 retry under a rejected usage window is a
        lockout (halt it); a capacity 429, or any other retry, keeps its native retry untouched."""
        record = session.record
        retry = record.get('last_retry') or {}
        if not record.get('native_retry_active') or not (retry.get('error_status') == 429
                                                          or retry.get('error') == 'rate_limit'):
            return None
        lockout = usage_lockout(record.get('last_rate_limit_info'), self.clock())
        return self.quota_halt(session, lockout, cursor) if lockout else None

    async def quota_interrupt(self, session, halt):
        """The host's own authorized interrupt for a quota halt (the documented control path, never a signal); a
        failure is recorded and the next retry frame tries again, up to QUOTA_HALT_INTERRUPT_ATTEMPTS times."""
        from .controls import dispatch_control
        try:
            receipt = await dispatch_control(session, 'interrupt', {'generation': halt['generation'],
                'authority': halt['authority'], 'cancel_queued': True, 'reason': 'usage-limit lockout'})
            state, failure = receipt.get('state'), receipt.get('disclosure')
        except Exception as error:
            receipt, state, failure = {}, 'failed', type(error).__name__ + ': ' + str(error)[:200]
        current = quota_halt_active(session.record)
        if not current or current.get('halt_id') != halt['halt_id']:
            return  # cleared by an operator Send, or a newer halt replaced this one
        current = {**current, 'interrupt_request_id': receipt.get('request_id'), 'interrupt_state': state}
        if current.get('status') != 'interrupting' or (state in ('replied', 'uncertain')
                                                        and session.process.returncode is None):
            session.update(quota_halt=current)  # the interrupted turn's result marks (or already marked) it halted
            return
        if session.process.returncode is not None:
            current.update(status='halted', halted_at=self.clock())  # the process ended: nothing sleeps any more
            session.update(quota_halt=current)
            return
        current.update(status='failed', failure=failure or state)
        session.update(quota_halt=current)
        self.incident(session.record, 'quota_halt_interrupt_failed', 'escalate', current.get('cursor'),
            detail={'failure': current['failure'], 'attempts': current['attempts'],
                    'next': ('the next native retry frame tries again' if current['attempts'] <
                             QUOTA_HALT_INTERRUPT_ATTEMPTS else 'interrupt it from the pane or the host by hand')},
            attention=current['attempts'] >= QUOTA_HALT_INTERRUPT_ATTEMPTS,
            key=f"{session.sid}:quota_interrupt:{current['halt_id']}:{current['attempts']}")

    def quota_halted(self, session, halt, cursor, mids):
        """The interrupted turn's result arrived: the session is halted (its process closes once provably idle)."""
        session.update(quota_halt={**halt, 'status': 'halted', 'halted_at': self.clock(), 'result_cursor': cursor,
                                   'result_message_uuids': mids or []})
        session.event('quota_halted', {'result_cursor': cursor, 'message_uuids': mids or []})

    def cancel_recovery(self, session, disposition):
        """A still-scheduled automatic continue of this session is cancelled (journaled), never sent."""
        rid = session.record.get('pending_recovery')
        recovery = self.store.get('recoveries', session.sid, rid) if rid else None
        if recovery and recovery.get('status') == 'scheduled' and ('cc-' + session.sid, rid) not in self.actions:
            recovery.update(status='cancelled', operator_disposition=disposition)
            self.store.put('recoveries', session.sid, recovery, rid)
            session.update(pending_recovery=None)

    def consider_quota_close(self, session, now):
        """A halted session's process holds the old login and nothing useful: close its input once it is provably
        idle (the operator-close rule, plus no wake-up due), so the guarded restart is never blocked by it and the next
        Send or resume starts a new generation. Checked every few seconds; never a signal, never a refusal."""
        halt = quota_halt_active(session.record)
        if (not halt or halt.get('status') != 'halted' or session.process.returncode is not None
                or session.record.get('state') not in ('ready', 'launch_blocked')):
            return
        sid = session.sid
        running = self.quota_closers.get(sid)
        if (running is not None and not running.done()) or now < self.quota_close_next.get(sid, 0):
            return
        self.quota_close_next[sid] = now + 5
        self.quota_closers[sid] = asyncio.create_task(self.close_halted(session))

    async def close_halted(self, session):
        from .collection import UNKNOWN_LEVEL, settle_for_restart
        from .settlement import settlement_blockers
        if session.command_lock.locked() or session.collection_in_progress:
            return 'busy'
        holds = settlement_blockers(session.record, automatic=False)
        if session.record.get('native_wake_pending'):
            holds.append('a background task ended; its wake-up turn is due')
        if holds == [UNKNOWN_LEVEL]:
            # The guarded restart's own readback (no stop): idle with an empty fresh task level settles it.
            outcome = await settle_for_restart(self.host, session, allow_stop=False)
            if outcome['outcome'] != 'settled':
                return outcome['outcome']
        elif holds:
            return 'held'
        async with session.command_lock:
            halt = quota_halt_active(session.record)
            if not halt or halt.get('status') != 'halted' or session.record.get('native_wake_pending'):
                return 'changed'
            try:
                session.close_input(reason='quota_halt')
            except RuntimeError:
                return 'held'
            session.update(quota_halt={**halt, 'status': 'closing', 'closing_at': self.clock()})
        return 'closing'

    def schedule(self, record, incident, reason, mids, due, basis):
        sid = record['native_uuid']
        if quota_halt_active(record):
            # A usage-limit halt is a stopped session: only the operator's Send, resume or reconnect runs it again.
            self.incident(record, 'recovery_withheld', 'retain', incident['cursor'], mids,
                          {'reason': 'usage-limit lockout halt: no automatic continuation', 'would_be': reason})
            return None
        if record.get('role') == 'Manager' and reason != 'login_expiry':
            # Dan's ruling (Manager-Session-208): a Manager is NEVER continued automatically after a crash, lockout or
            # restart. Only Dan knows what changed meanwhile; an automatic `continue` acts on stale context. His next
            # Send reconnects it.
            self.incident(record, 'recovery_withheld', 'escalate', incident['cursor'], mids,
                          {'reason': 'Managers are never continued automatically (Dan); his next Send reconnects it',
                           'would_be': reason}, True)
            return None
        # One automatic continuation per recovery lineage. A second failing recovery blocks loudly.
        source_receipts = [self.store.get('receipts', sid, mid) for mid in mids]
        if any(r and r.get('recovery_id') for r in source_receipts) or record.get('recovery_attempt_failed'):
            self.incident(record, 'recovery_failed', 'escalate', incident['cursor'], mids,
                          {'reason': 'automatic recovery already attempted; no respawn/resend storm'}, True)
            record['recovery_attempt_failed'] = True
            self.store.put('sessions', sid, record)
            return None
        expiry = reason == 'login_expiry'
        rid = f"login-expiry:{record['generation']}" if expiry else incident['incident_id']
        existing = self.store.get('recoveries', sid, rid)
        if existing:
            if expiry and existing['status'] == 'scheduled' and record.get('pending_recovery') == rid:
                existing.update(incident_cursor=incident['cursor'], source_message_uuids=sorted(
                    set(existing['source_message_uuids']) | set(mids)),
                    expiry={**existing['expiry'], 'result_cursor': incident['source_cursor']
                            if incident['detail']['terminal'] else existing['expiry']['result_cursor']})
                self.store.put('recoveries', sid, existing, rid)
            return existing
        if any(r['status'] not in ('completed', 'blocked', 'cancelled') for r in self.store.records('recoveries', sid)):
            return None
        recovery = {'recovery_id': rid, 'execution_id': 'cc-' + sid, 'generation': record['generation'],
            'reason': reason, 'incident_cursor': incident['cursor'], 'source_message_uuids': mids,
            'due_at': due, 'delay_basis': basis, 'action_uuid': str(uuid.uuid4()),
            'submitted': LOGIN_EXPIRY_TEXT if expiry else LOSS_RECOVERY_TEXT if reason == 'crash' else RECOVERY_TEXT,
            'status': 'scheduled', 'original_replay': False,
            'effects': 'uncertain; inspect receipts/postconditions; never assume rollback'}
        if expiry:
            recovery['expiry'] = {'generation': record['generation'], 'binding': incident['detail']['binding'],
                                  'last_input_uuid': record.get('last_input_uuid'),
                                  'result_cursor': incident['source_cursor'] if incident['detail']['terminal'] else None}
            from .accounts import ANNUAL_OAUTH

            if recovery['expiry']['binding']['mode'] == ANNUAL_OAUTH:
                recovery['submitted'] = ANNUAL_AUTH_RECOVERY_TEXT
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
            session.update(native_retry_active=False, background_tasks={}, background_unsettled=False,
                           native_wake_pending=False)
            self.incident(session.record, 'native_markers_cleared', 'retain', cursor,
                detail={'reason': 'proved process exit; the retry/background clearing events can no '
                                 'longer arrive, so the stale markers are dropped, not blocking',
                        'cleared': stale})
        self.proved_loss(session.record, cursor, sorted(session.pending), stale, 'proved_exit', session.update)

    # @beacon[
    #   id=opc@Supervisor.proved_loss,
    #   slice_labels=opc-basic,opc-claude-restart,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=The one proved-loss classifier: retain exact login expiry before the distinct quota, interruption and crash cases. An unconfirmed annual auth hint is retained rather than treated as either a login failure or a generic resume.,
    # ]
    def proved_loss(self, record, cursor, pending, stale, basis, save=None):
        """What a proved loss of this generation's process owes. ``pending`` is its unanswered input, ``stale`` the
        markers clear_stale_native_markers returned, taken before they were cleared, and ``basis`` the delay basis of
        any recovery. ``save`` writes record fields (a live session's update); ``cursor`` is None when a reconstruction
        found the process gone, so there is no exit of its own to judge. Repeated reconstruction cannot make a second
        recovery: the background incident's key is stable per lost generation and a recovery is keyed by its incident."""
        def recorded(**values):
            record.update(values)
            self.store.put('sessions', record['native_uuid'], record)
        save = save or recorded
        pending_id = record.get('pending_recovery')
        active = self.store.get('recoveries', record['native_uuid'], pending_id) if pending_id else None
        if (active and active.get('reason') == 'login_expiry' and active['status'] in ('claimed', 'accepted')
                and record['generation'] == active.get('resumed_generation')):
            self.expiry_failed(record, active, 'replacement exited before reconciliation completed')
            return
        exit_detail = {'exit_code': record.get('exit_code'),
                       **({'exit_code_unknown': True} if record.get('exit_code_unknown') else {})}
        if pending and record.get('retention_gap'):
            # Output was lost while storage failed: a result may have answered these inputs unseen, so a
            # generic `continue` is not judged here. Inspect, then release or follow up.
            self.incident(record, 'reconciliation_uncertain', 'escalate', cursor, pending,
                {'reason': 'proved exit after a durability gap; a result may have been lost, no automatic continue',
                 'retention_gap': record['retention_gap']}, True)
            return
        halt = quota_halt_active(record)
        if halt and halt.get('status') != 'closed':
            save(quota_halt={**halt, 'status': 'closed', 'closed_at': self.clock(), **exit_detail})
        if pending and halt:
            # Halted for a usage limit: its unanswered inputs wait for the operator, never for a crash recovery.
            self.incident(record, 'quota_halt_missing_result', 'escalate', cursor, pending,
                {'effects': 'uncertain; usage-limit halt: no automatic continue', 'authority': halt.get('authority')},
                True)
            return
        rid = f"login-expiry:{record['generation']}"
        expiry = self.store.get('recoveries', record['native_uuid'], rid)
        if expiry and expiry['status'] == 'scheduled' and self.expiry_matches(record, expiry):
            # A buffered exit may leave other exact inputs uncertain. Preserve their
            # receipts and retire their old holds with the same action, never write them.
            expiry['source_message_uuids'] = sorted(set(expiry['source_message_uuids']) | set(pending))
            self.store.put('recoveries', record['native_uuid'], expiry, rid)
            return
        if expiry and expiry['expiry']['last_input_uuid'] == record.get('last_input_uuid'):
            return  # This loss was already handled or cancelled; never rearm it as a generic crash.
        if record.get('annual_auth_candidate') and not expiry and not halt:
            self.incident(record, 'auth', 'alert_no_retry', cursor, pending,
                {'reason': 'native annual auth hint had no confirming terminal result'}, True)
            return
        if (not expiry and not halt and basis == 'proved_exit' and not record.get('exit_code_unknown')
                and record.get('initialized') and (pending or stale or record.get('primary_turn_open'))
                and self.login_expiry(record, cursor, pending)):
            return  # A matching clearance at a newly witnessed unexpected exit, never old history.
        lost = bool(stale.get('background_unsettled') or stale.get('background_tasks'))
        wake = bool(stale.get('native_wake_pending') or record.get('primary_turn_open') is True)
        if pending:
            if record.get('interrupt_authorized'):
                self.incident(record, 'interrupted_missing_result', 'escalate', cursor, pending,
                              {'effects': 'uncertain; explicit interrupt never auto-continues'}, True)
                return
            incident = self.incident(record, 'crash_missing_result', 'resume_same_uuid', cursor, pending,
                                     {**exit_detail, 'effects': 'uncertain', 'basis': basis})
            if (not record.get('initialized') or not record.get('process_witness')
                    or record.get('state_before_exit') == 'launch_blocked'):
                self.incident(record, 'startup_failure', 'alert_no_retry', cursor, pending, attention=True)
                return
            self.schedule(record, incident, 'crash', pending, self.clock(), basis)
        elif ((lost or wake) and record.get('role') != 'Manager' and not record.get('close_reason')
                and not record.get('interrupt_authorized') and record.get('initialized')
                and record.get('process_witness')):
            # Every Conductor on a doorbell: its turn closed, so nothing was pending when its process was lost.
            incident = self.incident(record, 'background_lost', 'resume_same_uuid', cursor, detail={
                'background_tasks': stale.get('background_tasks'), 'native_wake_pending': bool(stale.get('native_wake_pending')),
                'wake_turn_open': record.get('primary_turn_open') is True, **exit_detail, 'effects': 'uncertain',
                'basis': basis}, key=f"background-lost-{record['generation']}")
            self.schedule(record, incident, 'crash', [], self.clock(), basis)
        elif cursor and lost:
            # A child task may outlive the CLI; that observation stays visible evidence, never a
            # lockout: the stale markers are already cleared above.
            self.incident(record, 'background_exit_unknown', 'retain', cursor,
                detail={'background_tasks': stale.get('background_tasks'),
                        'reason': 'proved process exit with background tasks unsettled; stale markers '
                                  'cleared, child exit/effects require review'})
        elif (cursor and record.get('exit_code') and not record.get('last_result_cursor')
                and record.get('close_reason') != 'restart_process_stop'):
            # A guarded restart's proved stop (collection.settle_for_restart) is no startup failure.
            self.incident(record, 'startup_failure', 'alert_no_retry', record.get('last_stderr_cursor') or cursor,
                          detail=exit_detail, attention=True)

    # @beacon[
    #   id=opc@Supervisor.run,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=The one-second observation loop. A failure inside one session's part of a tick stays that session's (Supervisor.session_failure); only an unattributable one sets the host's supervision_error, which the next clean tick clears. No session is ever marked failed_storage from here.,
    # ]
    async def run(self):
        while True:
            try:
                await self.tick()
            except Exception as error:
                self.host_failure(error)
            else:
                self.host_passed()
            await asyncio.sleep(1)  # observation cadence, NEVER an execution deadline

    def host_failure(self, error):
        """A tick failure no single session explains (the recovery journal itself unreadable). It is a host-level
        observation in health, cleared by the next clean tick; it never marks a session: each session's own writes
        declare its own durability."""
        now, name = self.clock(), type(error).__name__
        detail = self.host.supervision_error_detail
        if not detail or detail.get('error') != name:
            detail = {'error': name, 'first_at': now, 'count': 0}
        detail.update(last_at=now, count=detail['count'] + 1)
        self.host.supervision_error, self.host.supervision_error_detail = name, detail

    def host_passed(self):
        if self.host.supervision_error is not None:
            self.host.last_supervision_error = {**(self.host.supervision_error_detail or {}), 'cleared_at': self.clock()}
            self.host.supervision_error = self.host.supervision_error_detail = None

    def session_failure(self, sid, phase, error):
        """One session's part of a tick failed (a malformed record, a missing directory, a bug): recorded for that
        session alone, in health, its state and one incident. Never a durability verdict on it or on any other
        session; its next clean pass clears it. Only the exception's type is kept, never its text."""
        now, name = self.clock(), type(error).__name__
        entry = self.attention.get((sid, phase))
        if entry and entry['error'] == name:
            entry.update(last_at=now, count=entry['count'] + 1)
            if getattr(self.host, 'catalog', None) is not None:
                self.host.catalog.touch(sid)  # the card's attention: count and last_at, no record write
            return
        self.attention[(sid, phase)] = {'phase': phase, 'error': name, 'first_at': now, 'last_at': now, 'count': 1}
        if getattr(self.host, 'catalog', None) is not None:
            self.host.catalog.touch(sid)  # the card's attention (an incident write is not the record's)
        try:
            record = self.store.get('sessions', sid)
            if record:
                self.incident(record, 'supervision_failure', 'retain',
                    detail={'phase': phase, 'failure': name, 'execution_action': 'none; other sessions unaffected'},
                    key=f"{sid}:supervision:{phase}:{name}:{record.get('generation')}")
        except Exception:
            pass  # the in-memory entry (health, state) is the truthful surface then
        self.host.changed.set()

    def session_passed(self, sid, phase):
        if self.attention.pop((sid, phase), None) is not None:
            if getattr(self.host, 'catalog', None) is not None:
                self.host.catalog.touch(sid)  # the card's attention clears with no record write
            self.host.changed.set()

    def attention_for(self, sid):
        return [dict(entry) for (key, _), entry in self.attention.items() if key == sid]

    # @beacon[
    #   id=opc@Supervisor.tick,
    #   slice_labels=opc-basic,opc-host-core,
    #   kind=ast,
    #   comment=The one-second supervision pass over what is live and what is due only (contract rev 1 §9): the host's lifecycle tick, the notice and sign-in passes, silence and quota-close for each live session, then each recovery the agenda names as due (a recovery's row read by its key); a recovery whose attention was set and that is no longer due passes. Without an agenda (a stand-in host), every recovery row, as before.,
    # ]
    async def tick(self):
        """Observe coverage and live-host sign-in deadlines without holding this lifecycle loop."""
        await self.host.lifecycle_tick()
        now = self.clock()
        self.quota_wake.tick(now)
        self.conductor_notices.tick(now)
        if getattr(self.host, 'login_warnings', None) is not None:
            self.host.login_warnings.tick(now)
        for session in list(self.host.sessions.values()):
            try:
                self.observe_silence(session, now)
            except Exception as error:
                self.session_failure(session.sid, 'silence', error)
            else:
                self.session_passed(session.sid, 'silence')
            try:
                self.consider_quota_close(session, now)
            except Exception as error:
                self.session_failure(session.sid, 'quota_halt', error)
            else:
                self.session_passed(session.sid, 'quota_halt')
        agenda = getattr(self.host, 'agenda', None)
        if agenda is None:
            recoveries = self.store.records('recoveries')
        else:
            # The agenda names every scheduled recovery as due (consider_recovery acts on nothing else); each is read
            # by its key, and one whose row is gone (a forget) owes nothing.
            recoveries = []
            for kind, sid, rid, _ in agenda.due(now):
                if kind == 'recovery':
                    recovery = self.store.get('recoveries', sid, rid)
                    if recovery is None:
                        agenda.cancel(kind, sid, rid)
                    else:
                        recoveries.append(recovery)
        visited = set()
        for recovery in recoveries:
            sid = str(recovery.get('execution_id') or '')[3:] or '?'
            visited.add(sid)
            try:
                self.consider_recovery(recovery, now)
            except Exception as error:
                self.session_failure(sid, 'recovery', error)
            else:
                self.session_passed(sid, 'recovery')
        if agenda is not None:
            # A recovery no longer due is passed as every recovery row once was: its failure no longer stands.
            for sid in [key for key, phase in self.attention if phase == 'recovery' and key not in visited]:
                self.session_passed(sid, 'recovery')

    def observe_silence(self, session, now):
        """``long_silence`` for a session with work open and nothing seen for the threshold. The clock is supervision's
        own, ``session.seen_at`` (fix θ): the last chunk read from the process, or input or control written to it,
        since this host attached it, so a restart starts it at the attach. Never the record's ``last_activity_at``,
        which is the session's own activity."""
        record = session.record
        observable = (session.pending or not record.get('initialized') or record.get('native_retry_active')
                      or record.get('background_unsettled') or record.get('setting_control_pending'))
        if (session.process.returncode is None and observable and not session.infrastructure_error
                and record.get('silence_onset') is None):
            last = session.seen_at if session.seen_at is not None else now
            if now-last >= self.silence_threshold:
                incident = self.incident(record, 'long_silence', source_cursor=record.get('last_native_cursor'),
                    detail={'onset': last, 'duration_seconds': now-last, 'execution_action': 'none'})
                session.update(silence_onset=last, silence_cursor=incident['cursor'])

    def consider_recovery(self, recovery, now):
        key = (recovery['execution_id'], recovery['recovery_id'])
        if recovery['status'] != 'scheduled' or key in self.actions:
            return
        sid = recovery['execution_id'][3:]
        record = self.host.state(sid)
        if record.get('archived'):
            return  # forget owns the remaining rows; never schedule a tombstone's recovery
        if recovery['reason'] == 'login_expiry':
            if not self.expiry_matches(record, recovery):
                self.cancel_expiry(record, recovery, 'failed generation or its terminal result was superseded')
                return
            session = self.host.sessions.get(sid)
            if session is not None and record.get('owner') == 'host':
                self.consider_expiry_close(session, recovery)
            elif (record.get('owner') == 'gone' and session is None and not record.get('infrastructure_error')
                  and not record.get('retention_gap')):
                self.actions[key] = asyncio.create_task(self.execute(recovery))
            return
        if record.get('role') == 'Manager':
            # Never run, even if scheduled before Dan's ruling (Manager-Session-208): cancel it at once, journaled,
            # not only when it falls due (a pending recovery would otherwise hold close/restart until then).
            recovery.update(status='cancelled', operator_disposition='Managers are never continued automatically (Dan)')
            self.store.put('recoveries', sid, recovery, recovery['recovery_id'])
            if record.get('pending_recovery') == recovery['recovery_id']:
                live = self.host.sessions.get(sid)
                if live:
                    live.update(pending_recovery=None)
                else:
                    record['pending_recovery'] = None
                    self.store.put('sessions', sid, record)
            return
        if (record.get('native_retry_active') or record.get('background_unsettled') or quota_halt_active(record)
                or recovery_escalations(self.store, record, recovery) or record.get('infrastructure_error')):
            return
        session = self.host.sessions.get(sid)
        if recovery['reason'] == 'crash' or record.get('owner') == 'gone':
            if record.get('owner') != 'gone':
                return  # EOF/draining/live/unknown never proves a safe resume
        elif not session or session.pending or record.get('setting_control_pending'):
            return
        self.actions[key] = asyncio.create_task(self.execute(recovery))

    @staticmethod
    def expiry_matches(record, recovery):
        """This is still the same failure, not a newer turn, owner or manual close."""
        expiry = recovery['expiry']
        return (not record.get('archived') and record.get('pending_recovery') == recovery['recovery_id']
                and record['generation'] == expiry['generation']
                and record.get('credential_binding') == expiry['binding']
                and record.get('last_input_uuid') == expiry['last_input_uuid']
                and not quota_halt_active(record) and not record.get('interrupt_authorized')
                and record.get('close_reason') in (None, 'login_expiry')
                and (expiry['result_cursor'] is None or record.get('last_result_cursor') == expiry['result_cursor']))

    def cancel_expiry(self, record, recovery, reason):
        """Dispose only the retained action, never a newer process or its input."""
        sid, rid = recovery['execution_id'][3:], recovery['recovery_id']
        recovery.update(status='cancelled', operator_disposition=reason)
        with self.store.batch():
            self.store.put('recoveries', sid, recovery, rid)
            if record['generation'] == recovery['expiry']['generation'] and record.get('pending_recovery') == rid:
                session = self.host.sessions.get(sid)
                if session:
                    session.update(pending_recovery=None)
                else:
                    stored = self.store.get('sessions', sid)
                    stored['pending_recovery'] = None
                    self.store.put('sessions', sid, stored)
        self.host.changed.set()

    # @beacon[
    #   id=opc@Supervisor.consider_expiry_close,
    #   slice_labels=opc-claude-restart,
    #   kind=ast,
    #   comment=On the ordinary lifecycle tick, close only the exact settled failed process through the shared writer. No signals or authority to close sibling owners. The writer rechecks the handoff before EOF.,
    # ]
    def consider_expiry_close(self, session, recovery):
        """Observe settlement in the ordinary tick, then queue one exact native close."""
        from .settlement import settlement_blockers
        from .host import witness

        record = session.record
        # This check and admission share one event-loop step with no await.
        if (recovery.get('close_admitted') or session.command_lock.locked() or session.collection_in_progress
                or not record.get('initialized') or record['state'] != 'ready' or record.get('native_wake_pending')
                or record.get('primary_turn_open') or session.process.returncode is not None
                or settlement_blockers({**record, 'pending_recovery': None}, automatic=False)):
            return
        if witness(session.process.pid) == record['process_witness']:
            try:
                session.close_input(reason='login_expiry')
            except RuntimeError:
                self.cancel_expiry(record, recovery, 'the exact close no longer has its failed login proof')
                return
            recovery['close_admitted'] = True
            self.store.put('recoveries', session.sid, recovery, recovery['recovery_id'])

    # @beacon[
    #   id=opc@Supervisor.execute,
    #   slice_labels=opc-basic,opc-claude-restart,
    #   kind=ast,
    #   comment=Claims the exact recovery before resume or Send. Annual failure pins a verified monthly route and re-delivers only an input proved never to have reached a model; all other recoveries reconcile without replay. Failure stages and controlled reasons are logged to service.log.,
    # ]
    async def execute(self, recovery):
        """Run one claimed continuation; a transition-gate refusal before resume is still scheduled work."""
        sid, rid = recovery['execution_id'][3:], recovery['recovery_id']
        record = self.host.state(sid)
        if record.get('archived'):
            return
        expiry = recovery['reason'] == 'login_expiry'
        if expiry:
            recovery = self.store.get('recoveries', sid, rid)
            if not recovery or recovery['status'] != 'scheduled' or not self.expiry_matches(record, recovery):
                return
        # Durable claim precedes ANY launch/write: restart cannot repeat an uncertain action.
        recovery['status'] = 'claimed'
        self.store.put('recoveries', sid, recovery, rid)
        stage = 'choose recovery route'
        try:
            if record.get('owner') == 'gone':
                try:
                    if expiry:
                        binding = recovery['expiry']['binding']
                        peer = await self.host.expiry_peer(binding)
                        current = self.host.state(sid)
                        if not self.expiry_matches(current, recovery):
                            self.cancel_expiry(current, recovery, 'another action replaced the failed generation')
                            return
                        if not self.expiry_binding_matches(current, binding):
                            self.cancel_expiry(current, recovery, 'the observed login no longer matches the failed grant')
                            return
                        if peer is None:
                            self.expiry_failed(record, recovery, 'no healthy authorized peer')
                            return
                        recovery['destination'] = peer['label']
                        self.store.put('recoveries', sid, recovery, rid)
                        stage = 'capture monthly recovery grant'
                        admission = self.host.bind_account(sid, peer, recovery_id=rid)
                        try:
                            stage = 'resume same conversation'
                            resumed = await self.host.resume_snapshot(sid, admission_id=admission['admission_id'])
                        finally:
                            self.host.account_admissions.pop(admission['admission_id'], None)
                    else:
                        resumed = await self.host.resume_snapshot(sid)
                except RuntimeError as error:
                    if expiry or str(error) != 'Claude account/host transition in progress; retry after it settles':
                        raise
                    # capture_selection/launch_gate refused before any launch effect. Keep the same
                    # action UUID and due time, with no wait limit; the existing tick tries it again.
                    recovery['status'] = 'scheduled'
                    self.store.put('recoveries', sid, recovery, rid)
                    self.actions.pop((recovery['execution_id'], rid), None)
                    return
                recovery['resumed_generation'] = resumed['generation']
                if expiry:
                    recovery['destination_mode'] = (resumed.get('credential_binding') or {}).get('mode')
                self.store.put('recoveries', sid, recovery, rid)
            session = self.host.sessions[sid]
            stage = 'initialize recovered conversation'
            while not session.record.get('initialized') or session.record.get('setting_control_pending'):
                if session.process.returncode is not None or session.record.get('state') == 'launch_blocked':
                    raise RuntimeError('recovery initialization failed')
                await asyncio.sleep(.05)  # pending native initialize/readback has no deadline
            if session.record.get('native_retry_active') or session.record.get('background_unsettled'):
                raise RuntimeError('native work became unsettled; no recovery input sent')
            stage = 'reconcile recovery settings and escalations'
            if session.record.get('settings_mismatch') or recovery_escalations(self.store, session.record, recovery):
                raise RuntimeError('settings mismatch or an escalation about this recovery; recovery input withheld')
            for mid in recovery['source_message_uuids']:
                receipt = self.store.get('receipts', sid, mid)
                if receipt and recovery.get('original_replay') and mid == recovery.get('replay_source_uuid'):
                    receipt.update(replayed_by_recovery=recovery['action_uuid'], effects='proved not reached model')
                    self.store.put('receipts', sid, receipt, mid)
                if receipt and not receipt.get('completed'):
                    receipt['superseded_by_recovery'] = recovery['action_uuid']
                    receipt['effects'] = 'uncertain'
                    self.store.put('receipts', sid, receipt, mid)
                session.pending.discard(mid)
            session.update(pending_message_uuids=sorted(session.pending))
            source = (self.store.get('receipts', sid, recovery['replay_source_uuid'])
                      if recovery.get('original_replay') else None)
            stage = 'send recovered input'
            receipt = await session.send(recovery['action_uuid'], recovery['submitted'],
                                         source['original'] if source else recovery['submitted'], recovery_id=rid,
                                         stamp=source.get('stamp') if source else {
                                             'v': 1, 'kind': 'recovery', 'sender': 'host', 'sender_kind': 'host'},
                                         **({'only_if_idle': True} if expiry else {}))
            recovery.update(status='accepted', message_receipt=receipt['message_uuid'], generation=session.generation)
            self.store.put('recoveries', sid, recovery, rid)
            self.incident(session.record, 'recovery_continue', 'inspect_then_continue', receipt['intent_cursor'],
                          [receipt['message_uuid']], {'recovery_id': rid,
                                                     'original_replay': recovery.get('original_replay', False)})
        except Exception as error:
            if (self.store.get('sessions', sid) or {}).get('archived'):
                return  # forget may have committed while auth yielded; do not recreate its journal
            if expiry:
                # Only host-owned messages enter the log, never native diagnostics or credentials.
                known = {
                    'The chosen monthly recovery route no longer has its verified grant.',
                    'The exact monthly recovery grant changed before spawn.',
                    'recovery initialization failed',
                    'native work became unsettled; no recovery input sent',
                    'settings mismatch or an escalation about this recovery; recovery input withheld',
                }
                reason = str(error) if isinstance(error, RuntimeError) and str(error) in known else type(error).__name__
                self.expiry_failed(self.host.state(sid), recovery, f'{stage}: {reason}')
                return
            recovery.update(status='blocked', failure=type(error).__name__)
            self.store.put('recoveries', sid, recovery, rid)
            session = self.host.sessions.get(sid)
            if session is not None:
                session.update(recovery_attempt_failed=True)  # the live record, never a copy of it
                record = session.record
            else:
                record = self.store.get('sessions', sid)
                record['recovery_attempt_failed'] = True
                self.store.put('sessions', sid, record)
            self.incident(record, 'recovery_failed', 'escalate', recovery['incident_cursor'],
                          recovery['source_message_uuids'], {'failure': type(error).__name__}, True)

    def expiry_failed(self, record, recovery, failure):
        """One final outcome, with no fallback loop or write to an unrelated owner."""
        sid, rid = recovery['execution_id'][3:], recovery['recovery_id']
        try:
            print(f'{datetime.now().astimezone().isoformat(timespec="seconds")} Claude login recovery failed: '
                  f'cc-{sid}; recovery {rid}; {failure}', file=sys.stderr, flush=True)
        except OSError:
            pass  # A diagnostic write cannot alter the committed recovery outcome.
        with self.store.batch():
            recovery.update(status='blocked', failure=failure)
            self.store.put('recoveries', sid, recovery, rid)
            if (record.get('pending_recovery') == rid and
                    record['generation'] in (recovery['expiry']['generation'], recovery.get('resumed_generation'))):
                live = self.host.sessions.get(sid)
                if live:
                    live.update(recovery_attempt_failed=True)
                    record = live.record
                else:
                    record['recovery_attempt_failed'] = True
                    self.store.put('sessions', sid, record)
                self.incident(record, 'recovery_failed', 'escalate',
                              recovery['incident_cursor'], recovery['source_message_uuids'],
                              {'failure': failure, 'original_replay': False}, True)
            self.quota_wake.stage_login_expiry(recovery)

    def recovery_result(self, session, receipt, classification):
        rid = receipt.get('recovery_id')
        if not rid:
            return
        recovery = self.store.get('recoveries', session.sid, rid)
        if recovery:
            recovery['status'] = 'blocked' if classification['terminal_error'] else 'completed'
            recovery['result_cursor'] = receipt['results'][-1]['cursor']
            expiry = recovery['reason'] == 'login_expiry'
            if expiry and classification['terminal_error']:
                recovery['failure'] = 'the reconciliation turn failed'
            self.store.put('recoveries', session.sid, recovery, rid)
            session.update(pending_recovery=None, recovery_attempt_failed=classification['terminal_error'])
            if expiry:
                self.quota_wake.stage_login_expiry(recovery)

    def resolve_incident(self, sid, incident_id, disposition):
        if not isinstance(disposition, str) or not disposition.strip():
            raise ValueError('explicit nonempty operator disposition required')
        body = self.store.get('incidents', sid, incident_id)
        if body is None:
            raise ValueError('unknown incident')
        # Mutate only flat current disposition and escalation status; _event and detail stay immutable.
        body['disposition'] = disposition
        if isinstance(body.get('escalation'), dict):
            body['escalation'] = {**body['escalation'], 'status': 'acknowledged'}
        with self.store.batch():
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
        # Only work a live owner may still be doing holds it; a proved-gone owner, or inputs an earlier
        # generation accepted, never do (no process can still answer them).
        holds = self.host.live_work(sid)
        if holds:
            raise RuntimeError('native work still unsettled (' + '; '.join(holds) + '); inspect/wait or explicitly '
                               'interrupt first')
        session = self.host.sessions.get(sid)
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

    # @beacon[
    #   id=opc@Supervisor.release_input,
    #   slice_labels=opc-basic,opc-claude-seats,
    #   kind=ast,
    #   comment=The operator's general way out of a pending input no process can answer (owner proved gone, an earlier generation's input, a never-written one, or a live idle process whose result was lost): released with a disposition, never replayed, effects uncertain; the recovery covering it and the escalations only about it are dispositioned too. One a process may still answer is held, with the reason.,
    # ]
    def release_input(self, sid, disposition, message_uuids=None, recovery_id=None):
        """Release unfinished inputs: every unreleased one (default), the named ``message_uuids``, or the source
        inputs of ``recovery_id``. Returns what was released, what is held (and why), and what it dispositioned."""
        from .host import native_id, released_receipt
        if not isinstance(disposition, str) or not disposition.strip():
            raise ValueError('explicit nonempty operator disposition required')
        if message_uuids is not None and (not isinstance(message_uuids, list) or
                                          not all(isinstance(mid, str) for mid in message_uuids)):
            raise ValueError('message_uuids must be a list of message UUIDs')
        record = self.host.state(sid)
        rid = recovery_id or record.get('pending_recovery')
        recovery = self.store.get('recoveries', sid, rid) if rid else None
        if recovery_id and recovery is None:
            raise ValueError('unknown recovery')
        action = self.actions.get(('cc-' + sid, rid))
        if recovery and (recovery['status'] in ('claimed', 'accepted') or (action is not None and not action.done())):
            raise RuntimeError('an automatic recovery is sending its continue right now; wait a moment, then release')
        receipts = {r['message_uuid']: r for r in self.store.receipts(sid)}
        if message_uuids is not None:
            targets = [native_id(mid) for mid in message_uuids]
        elif recovery_id:
            targets = list(recovery.get('source_message_uuids') or [])
        else:
            targets = sorted(mid for mid, r in receipts.items() if not r.get('completed') and not released_receipt(r))
        answer = {'execution_id': 'cc-' + sid, 'released': [], 'held': [], 'completed': [], 'already_released': [],
                  'recovery': None, 'acknowledged_escalations': [], 'message_replayed': False}
        for mid in targets:
            receipt = receipts.get(mid)
            if receipt is None:
                raise ValueError(f'unknown message UUID {mid}')
            if receipt.get('completed'):
                answer['completed'].append(mid)
            elif released_receipt(receipt):
                answer['already_released'].append(mid)
            elif (reason := self.host.input_hold(sid, receipt)):
                answer['held'].append({'message_uuid': mid, 'reason': reason})
            else:
                receipt['released_by_operator'] = {'disposition': disposition, 'at': time.time(),
                    'from_generation': receipt.get('generation'), 'released_at_generation': record.get('generation'),
                    'effects': 'uncertain; inspect the transcript and postconditions before relying on or repeating it'}
                if receipt.get('status') != 'withheld':
                    receipt['status'] = 'uncertain'
                self.store.put('receipts', sid, receipt, mid)
                answer['released'].append(mid)
        released = set(answer['released'])
        session = self.host.sessions.get(sid)
        if released:
            if session is not None:
                session.pending -= released
                session.update(pending_message_uuids=sorted(session.pending))
            else:
                stored = self.store.get('sessions', sid)
                stored['pending_message_uuids'] = [m for m in stored.get('pending_message_uuids') or [] if m not in released]
                self.store.put('sessions', sid, stored)
            self.incident(self.host.state(sid), 'input_released', 'retain', mids=sorted(released),
                detail={'disposition': disposition, 'message_replayed': False,
                        'effects': 'uncertain; never replayed, never called completed'})
        # The recovery covering these inputs has nothing left to continue once none of its inputs is held.
        if recovery and recovery['status'] in ('scheduled', 'blocked', 'completed'):
            sources = set(recovery.get('source_message_uuids') or [])
            held = {row['message_uuid'] for row in answer['held']}
            settled = {mid for mid, r in receipts.items() if r.get('completed') or released_receipt(r)} | released
            if not (sources & held) and (recovery_id or sources <= settled):
                answer['recovery'] = self.resolve_recovery(sid, recovery['recovery_id'], 'inputs released: ' + disposition)
        # Escalations that exist only because these inputs never got a result are answered by this disposition.
        settled = {mid for mid, r in receipts.items() if r.get('completed') or released_receipt(r)} | released
        for iid in list(self.host.state(sid).get('pending_escalations') or []):
            body = self.store.get('incidents', sid, iid) or {}
            mids = set(body.get('message_uuids') or [])
            if body.get('category') in INPUT_ESCALATIONS and mids & released and mids <= settled:
                self.resolve_incident(sid, iid, disposition)
                answer['acknowledged_escalations'].append(iid)
        answer['pending_escalations'] = list(self.host.state(sid).get('pending_escalations') or [])
        return answer
