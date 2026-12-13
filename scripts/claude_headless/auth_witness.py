"""Compact generation billing evidence, shared by live projection and raw retirement."""
import json
from pathlib import Path


def _object(value):
    return value if isinstance(value, dict) else {}


# @beacon[
#   id=opc@generation_auth_witness,
#   slice_labels=opc-host-store,
#   kind=ast,
#   comment=Build the identical compact billing witness from a launch and its correlated SDK initialize reply and primary init; never borrow a later generation or account.,
# ]
def generation_auth_witness(launch, sid, generation, request_id, response, init):
    """Pure verification and encoding; all writers use this exact shape."""
    launch, response, init = _object(launch), _object(response), _object(init)
    reply = _object(response.get('response'))
    body = _object(reply.get('response'))
    if (not request_id or launch.get('session_id') != sid
            or response.get('type') != 'control_response' or reply.get('request_id') != request_id
            or reply.get('subtype') != 'success' or body.get('auth_conflict')
            or body.get('apiKeySource') not in (None, 'none') or body.get('apiKey')
            or init.get('type') != 'system' or init.get('subtype') != 'init'
            or init.get('session_id') != sid or init.get('parent_tool_use_id') is not None
            or init.get('isSidechain') is True):
        return {}
    account = _object(body.get('account'))
    if not account:
        return {}
    token_source = account.get('tokenSource')
    method = ('oauth_token' if token_source == 'CLAUDE_CODE_OAUTH_TOKEN'
              else 'claude.ai' if token_source is None else 'other')
    if account.get('authMethod') not in (None, method) or account.get('auth_conflict'):
        return {}
    plan = account.get('subscriptionType')
    if isinstance(plan, str):
        plan = plan.lower().removeprefix('claude ')
    return {'generation': generation, 'account': _object(launch.get('account')),
            'launch': {'effort': launch.get('effort')}, '_retained_token_source': token_source,
            'auth': {'loggedIn': True, 'authMethod': method,
                     'apiProvider': account.get('apiProvider'), 'subscriptionType': plan,
                     'apiKey': (init.get('apiKeySource') != 'none'
                                or account.get('apiKeySource') not in (None, 'none')
                                or bool(account.get('apiKey')))}}


def generation_init_proof(frame, sid):
    """The tiny primary init fact needed until its SDK reply has also committed."""
    frame = _object(frame)
    if (frame.get('type') != 'system' or frame.get('subtype') != 'init'
            or frame.get('session_id') != sid
            or frame.get('parent_tool_use_id') is not None or frame.get('isSidechain') is True):
        return None
    return {key: frame.get(key) for key in
            ('type', 'subtype', 'session_id', 'apiKeySource', 'parent_tool_use_id', 'isSidechain')}


# @beacon[
#   id=opc@retained_generation_initialization,
#   slice_labels=opc-host-store,
#   kind=ast,
#   comment=Read only the retained launch and first initialization facts for startup transfer or pre-truncation capture, preserving partial startup facts without an event query or a later-turn identity guess.,
# ]
def retained_generation_initialization(run_dir, sid, request_id=None):
    """Read retained first initialization, including partial facts at a mid-startup host change."""
    folder = Path(run_dir)
    launch, response, init = {}, None, None
    try:
        launch = _object(json.loads((folder / 'launch.json').read_bytes()))
        if not request_id:
            # The exact initialize request also survives in stdin.bin. Do not guess a readback response ID.
            with (folder / 'stdin.bin').open('rb') as stream:
                for line in stream:
                    frame = _object(json.loads(line))
                    if (frame.get('type') == 'control_request'
                            and _object(frame.get('request')).get('subtype') == 'initialize'):
                        request_id = frame.get('request_id')
                        break
        with (folder / 'stdout.bin').open('rb') as stream:
            for line in stream:
                frame = _object(json.loads(line))
                if (frame.get('type') == 'control_response'
                        and _object(frame.get('response')).get('request_id') == request_id):
                    response = frame
                if (frame.get('type') == 'system' and frame.get('subtype') == 'init'
                        and frame.get('session_id') == sid and frame.get('parent_tool_use_id') is None
                        and frame.get('isSidechain') is not True and init is None):
                    init = frame
                if response is not None and init is not None:
                    break
                if frame.get('type') in ('assistant', 'result'):
                    break
    except (OSError, ValueError, UnicodeError):
        pass
    return launch, request_id, response, init


def retained_generation_auth(run_dir, sid, generation, request_id=None):
    """Verify retained initialization through the exact same pure encoder as live ingress."""
    launch, request_id, response, init = retained_generation_initialization(run_dir, sid, request_id)
    return request_id, generation_auth_witness(launch, sid, generation, request_id, response, init)


# @beacon[
#   id=opc@ensure_generation_auth_witness,
#   slice_labels=opc-host-store,
#   kind=ast,
#   comment=Persist a missing generation billing witness from retained initialization before a caller truncates stdout; reusable by Phase 3 with zero event reads and no truncation here.,
# ]
def ensure_generation_auth_witness(store, run_dir, sid, generation, *, initialize_request_id=None,
                                   started_at=None, ended_at=None):
    """Idempotent pre-truncation seam; an uninitialized generation returns no invented witness."""
    entries = store.generation_auth_entries(sid)
    existing = next((entry for entry in entries if entry['generation'] == generation), None)
    if existing and existing.get('auth_witness'):
        if ((started_at is not None and existing.get('started_at') is None)
                or (ended_at is not None and existing.get('ended_at') != ended_at)):
            return store.upsert_generation_auth(sid, generation, started_at, ended_at,
                existing.get('initialize_request_id'), existing['auth_witness'])
        return existing
    record = store.get('sessions', sid) or {}
    request_id = initialize_request_id or (existing or {}).get('initialize_request_id')
    if request_id is None and record.get('generation') == generation:
        request_id = record.get('initialize_request_id')
    request_id, witness = retained_generation_auth(run_dir, sid, generation, request_id)
    if not witness:
        return None
    if started_at is None:
        started_at = (existing or {}).get('started_at')
    if started_at is None and record.get('generation') == generation:
        started_at = record.get('context_generation_started_at') or record.get('first_launched_at')
    return store.upsert_generation_auth(sid, generation, started_at, ended_at, request_id, witness)
