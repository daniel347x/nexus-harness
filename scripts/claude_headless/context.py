"""On-demand native context, never transcript search or cumulative usage arithmetic."""
import hashlib
import hmac
import math
import time

from .controls import await_control, model_matches

NATIVE_TOOL = 'mcp__context__context_status'
MAX_FRESH_AGE = 30  # observation validity, never an execution/control deadline

RUNTIME = f"""\
## Native context binding
Whenever your instructions say `context_status`, call **`{NATIVE_TOOL}` with no arguments**.
It is bound to this launch, not a session/model supplied by you. It asks the running native CLI
for its current context usage and window, then applies the shared role profile or launch target.
Installed CLI 2.1.299 has NOT qualified a measured tool-time reading: it can publish final API
usage only after a tool returns, and its totalTokens may contain local estimates. UNKNOWN is expected
at such boundaries. Unattended Claude roles remain disabled; this is not a substitute rollout.
Call before large reads, at landing/handoff decisions and whenever instructed. No output reserve
is subtracted. Targets are goals: finish the thing in hand, then land or hand off as advised.
An unknown, unsupported or stale reading is NOT zero or permission for unattended continuation:
report it and preserve a PARTIAL rather than guess. Never substitute cumulative usage, byte ratios,
a catalog window or another conversation's transcript. The supervised Manager remains usable under
Dan's own context watch; UNKNOWN is not a rollback of that supervised path.
Auto-compaction stays off; silence never kills.
"""


def validate_target(value):
    if value is not None and (type(value) not in (int, float) or not math.isfinite(value)
                              or not 0 < value <= 1):
        raise ValueError('context_target must be a finite fraction in (0,1]')
    return value


def binding_matches(record, binding):
    expected = record.get('context_binding_sha256')
    return (isinstance(binding, str) and isinstance(expected, str)
            and hmac.compare_digest(hashlib.sha256(binding.encode()).hexdigest(), expected))


def unavailable(record, state, reason, provenance=None):
    return {'ok': False, 'state': state, 'execution_id': record['execution_id'],
        'generation': record['generation'], 'role': record.get('role'),
        'occupancy_tokens': None, 'window_tokens': None, 'fraction_used': None,
        'target': None, 'fresh': False, 'provenance': provenance,
        'advice': 'UNKNOWN: no unattended continuation based on this reading; preserve state/PARTIAL and report.',
        'reason': reason}


def normalize(record, native, provenance):
    """Qualify one provider-measured boundary; shared profile loader owns target normalization."""
    from oc_common import context_profile, profile_target
    if not isinstance(native, dict):
        return unavailable(record, 'unsupported', 'native response body is not an object', provenance)
    reported, window, maximum = (native.get(k) for k in ('totalTokens', 'rawMaxTokens', 'maxTokens'))
    # Do not turn missing/bool/NaN/rounded percentage into a count or borrow a catalog ceiling.
    if type(reported) is not int or reported < 0 or type(window) is not int or window <= 0:
        return unavailable(record, 'unsupported', 'native totalTokens >=0 and rawMaxTokens >0 required', provenance)
    if type(maximum) is not int or not 0 < maximum <= window:
        return unavailable(record, 'unsupported', 'native maxTokens must be positive and <= rawMaxTokens', provenance)
    if native.get('autocompactSource') != 'auto':
        return unavailable(record, 'unverified', 'native window is configured/overridden, not an unmodified model window (autocompactSource must be auto)', provenance)
    model = native.get('model')
    effective = record.get('controls_effective') or {}
    if not isinstance(model, str) or not model_matches(effective.get('model'), model):
        return unavailable(record, 'unverified', 'native measurement model differs from verified applied model', provenance)
    if native.get('isAutoCompactEnabled') is not False:
        return unavailable(record, 'unverified', 'native measurement did not confirm auto-compaction off', provenance)
    # Installed 2.1.299 XPn: totalTokens is latest API INPUT plus ajt's locally
    # estimated tail (or count-API-with-unobservable-local-fallback before an API).
    # It excludes the last assistant's output. Never label that hybrid as measured.
    usage = native.get('apiUsage')
    witness = record.get('native_api_usage')
    keys = ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens', 'output_tokens')
    if not isinstance(usage, dict) or any(type(usage.get(k)) is not int or usage[k] < 0 for k in keys):
        return unavailable(record, 'unverified', 'native apiUsage absent/incomplete; totalTokens may be local estimates', provenance)
    if (record.get('native_api_usage_generation') != record['generation']
            or record.get('native_api_usage_complete') is not True
            or not isinstance(witness, dict) or any(witness.get(k) != usage[k] for k in keys)):
        return unavailable(record, 'unverified', 'no matching current-generation assistant API usage witness; resume/initial readings are not borrowed', provenance)
    iterations = witness.get('iterations')
    if iterations is not None and (not isinstance(iterations, list) or len(iterations) != 1
                                  or not isinstance(iterations[0], dict)
                                  or iterations[0].get('type') != 'message'):
        return unavailable(record, 'unverified', 'multi-iteration provider usage is not a single measured prompt boundary', provenance)
    prompt_tokens = sum(usage[k] for k in keys[:3])  # ONE provider response, not cumulative turn usage
    if not prompt_tokens or reported != prompt_tokens:
        return unavailable(record, 'stale', 'native totalTokens differs from last measured API input; unmeasured tail/category drift is refused', provenance)
    used = prompt_tokens + usage['output_tokens']
    provenance = {**provenance, 'assistant_usage_cursor': record.get('native_api_usage_cursor'),
                  'assistant_usage_generation': record['generation']}
    profile = context_profile(model)
    worker = record['role'] in ('worker', 'helper', 'base')
    override = validate_target(record.get('context_target'))
    fraction = override if override is not None else profile_target(profile, window, worker=worker)
    target_tokens = math.floor(window * fraction + .5)
    crossed = used >= target_tokens
    action = 'LAND' if worker else 'HANDOFF'
    advice = (f'{action}: take on no new work; finish the current thing, then write output/PARTIAL'
              + (' and hand off to a fresh conversation.' if not worker else '.')
              if crossed else 'OK: below target; check again before large loads or new work.')
    return {'ok': True, 'state': 'measured', 'execution_id': record['execution_id'],
        'generation': record['generation'], 'role': record['role'],
        'profile_role': 'worker' if worker else 'primary', 'model': model,
        'profile': profile, 'profile_authority': 'plugins/context-status.ts via oc_common.context_profile/profile_target',
        'profile_fallback': bool(profile.get('fallback')), 'occupancy_tokens': used,
        'window_tokens': window, 'native_max_tokens': maximum, 'fraction_used': used / window,
        'native_reported_total_tokens': reported,
        'remaining_tokens': max(0, window-used), 'output_reserve_tokens': 0,
        'target': {'fraction': fraction, 'tokens': target_tokens, 'crossed': crossed,
                   'source': 'launch context_target' if override is not None else
                             'profile land_by' if worker else 'profile handoff',
                   'headroom_tokens': max(0, target_tokens-used)},
        'fresh': True, 'provenance': provenance, 'advice': advice,
        'native_categories': native.get('categories'),
        'native_categories_provenance': 'native diagnostic estimates/counts, not used as measured occupancy',
        'measurement_scope': 'Current verified API boundary: ONE native apiUsage input + cache creation + '
            'cache read + output, matched to this generation assistant usage. Not cumulative usage. '
            'Native estimated tail is refused. The pending tool result and subsequent tokens are not yet included.',
        'native_api_usage_snapshot': native.get('apiUsage'),
        'count_basis': 'measured native single API response at a verified clean context boundary',
        'window_source': 'native get_context_usage rawMaxTokens; maxTokens disclosed separately; no catalog fallback'}


# @beacon[
#   id=opc@read_native_context,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Correlates an on-demand native context control with generation/revision freshness and shared role targets; unknown is never zero.,
# ]
async def read_native_context(session):
    record = session.record
    if (session.process.returncode is not None or record.get('state') != 'ready'
            or record.get('stdout_eof') or session.infrastructure_error):
        return unavailable(record, 'unavailable', 'no ready live owned native reply channel')
    if record.get('setting_control_pending') or record.get('settings_mismatch'):
        return unavailable(record, 'unverified', 'model settings pending/unverified')
    generation, revision = session.generation, session.context_revision
    if record.get('native_api_usage_revision') != revision or record.get('native_api_usage_complete') is not True:
        return unavailable(record, 'unverified', 'no clean completed API boundary for this observed context; initial/resumed/in-flight/tail state is unmeasured')
    requested_at = time.time()
    # Summary avoids category count-API calls. Its estimates are diagnostic ONLY;
    # occupancy below requires the matched single-response provider usage witness.
    control = session.control('get_context_usage', {'detail': 'summary'})
    reply = await await_control(session, control['request_id'])  # no native/SDK wait deadline
    provenance = {'mechanism': 'native control_request.get_context_usage', 'detail': 'summary',
        'request_id': control['request_id'], 'generation': generation,
        'request_cursor': control['intent_cursor'], 'requested_at': requested_at,
        'response_cursor': (reply or {}).get('response_cursor'),
        'response_received_at': (reply or {}).get('response_at'), 'native_measured_at': None,
        'freshness_basis': 'correlated live native reply with unchanged observed context revision; '
                           'CLI supplies no measurement timestamp',
        'context_revision': revision,
        'cli_version': (record.get('auth') or {}).get('cli_version')}
    if reply is None:
        return unavailable(record, 'unavailable', 'native process exited before context reply', provenance)
    age = time.time() - (reply.get('response_at') or requested_at)
    provenance['age_seconds'] = max(0, age)
    if not reply.get('response_at') or not reply.get('response_cursor'):
        return unavailable(record, 'unverified', 'native reply freshness/provenance unavailable', provenance)
    if (generation != session.generation or revision != session.context_revision
            or session.host.sessions.get(session.sid) is not session or age > MAX_FRESH_AGE
            or session.process.returncode is not None or record.get('stdout_eof')
            or record.get('setting_control_pending') or record.get('settings_mismatch')):
        return unavailable(record, 'stale', 'context/generation/model changed or reply aged while awaiting measurement', provenance)
    if reply.get('status') != 'success':
        return unavailable(record, 'unsupported', (reply.get('response') or {}).get('error')
                           or 'native context control not successful', provenance)
    result = normalize(record, (reply.get('response') or {}).get('response'), provenance)
    session.event('context_observation', {'request_id': control['request_id'], 'state': result['state'],
        'fresh': result['fresh'], 'occupancy_tokens': result['occupancy_tokens'],
        'window_tokens': result['window_tokens']})
    return result
