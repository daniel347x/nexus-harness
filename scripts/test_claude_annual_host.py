"""Production admission on a real scratch host and inert native processes. No provider I/O."""
import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
import uuid

import pytest

import oc_claude
from claude_headless import accounts, annual_enrollment as annual, host as host_module, launch, login_warnings
from claude_headless.client import Client, HostError
from claude_headless.host import Host, witness
from claude_headless.store import private_file
from test_claude_adoption import Scratch
from test_claude_headless_host import send, teardown, until


TOKEN_ENV = 'CLAUDE_CODE_OAUTH_TOKEN'
ENDPOINT = 'http://127.0.0.1:1/mcp'  # Native stand-in does not make HTTP requests.
MODEL = 'claude-haiku-5-5'
SNAPSHOTS = ('launch.json', 'settings.json', 'mcp.json', 'prompt.md')
NATIVE = r'''
import json, os, subprocess, sys, threading, time, uuid
from pathlib import Path

fixture = Path(__file__).parent
known = json.loads((fixture / 'private-canaries').read_text())
options = json.loads((fixture / 'options').read_text())
token_name = 'CLAUDE_CODE_OAUTH_TOKEN'
credential = os.environ.get(token_name)
source = next((name for name, value in known.items() if value == credential), 'stored' if not credential else 'other')
directory = os.environ.get('CLAUDE_CONFIG_DIR')
label = 'work' if directory and directory.endswith('.claude-work') else 'personal'
model = 'claude-haiku-5-5'
busy = threading.Event()

def witness(stage, **facts):
    with (fixture / 'observed').open('a') as out:
        out.write(json.dumps({'stage': stage, 'source': source, 'config_dir': directory,
                              'pid': os.getpid(), **facts}) + '\n')

def emit(frame):
    print(json.dumps(frame), flush=True)

def wait(marker):
    deadline = time.monotonic() + 15
    while not (fixture / marker).exists() and time.monotonic() < deadline:
        time.sleep(.01)

if '--version' in sys.argv:
    print('2.1.325 (Claude Code)')
    raise SystemExit(0)
if 'auth' in sys.argv:
    witness('auth', clean=not any(key in os.environ for key in (
        'ANTHROPIC_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR')))
    if options.get('pause_auth'):
        wait('auth-release')
    if not credential:
        folder = Path(directory) if directory else Path.home() / '.claude'
        # Only the disposable monthly fixture store is ever read here.
        oauth = json.loads((folder / '.credentials.json').read_text())['claudeAiOauth'] if (
            folder / '.credentials.json').exists() else {}
        emit({'loggedIn': bool(oauth.get('accessToken')), 'authMethod': 'claude.ai', 'apiProvider': 'firstParty',
              'email': label + '@example.invalid', 'subscriptionType': 'max'})
        raise SystemExit(0)
    disagreement = options.get('preflight')
    if disagreement == 'malformed':
        print(credential, file=sys.stderr)
        print('not JSON')
        raise SystemExit(1)
    facts = {'authMethod': 'oauth_token', 'apiProvider': 'firstParty', 'loggedIn': True,
             'fixture_untrusted_field': credential}
    if disagreement == 'email':
        facts['email'] = credential
    if disagreement == 'plan':
        facts['subscriptionType'] = 'Pro'
    if disagreement == 'billing':
        facts['apiKeySource'] = 'api_key'
    if disagreement == 'route':
        facts['authMethod'] = 'claude.ai'
    emit(facts)
    raise SystemExit(0)

def argument(flag):
    return sys.argv[sys.argv.index(flag) + 1]

sid = argument('--session-id') if '--session-id' in sys.argv else argument('--resume')
settings = json.loads(Path(argument('--settings')).read_text())
mcp = json.loads(Path(argument('--mcp-config')).read_text())['mcpServers']
os.environ.update(settings['env'])  # Effective SDK precedence, not just a view of launch env.
witness('spawn', same=os.environ.get(token_name) == credential, sid=sid, has_resume='--resume' in sys.argv,
        fork='--fork-session' in sys.argv,
        tools=(argument('--tools') == 'default' or 'Bash' in argument('--tools').split(','))
        and mcp['workflowy']['type'] == 'http' and mcp['context']['type'] == 'stdio')

def reply(frame, facts=None):
    emit({'type': 'control_response', 'response': {'subtype': 'success', 'request_id': frame['request_id'],
          'response': facts or {}}})

def level():
    emit({'type': 'system', 'subtype': 'session_state_changed', 'state': 'running' if busy.is_set() else 'idle'})
    emit({'type': 'system', 'subtype': 'background_tasks_changed', 'tasks': []})

def tools():
    # The stand-in models the native Bash environment scrub and the SDK stdio allowlist.
    bash_env = {key: value for key, value in os.environ.items() if key != token_name or options.get('leaky_bash')}
    bash = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', 'test -z "${CLAUDE_CODE_OAUTH_TOKEN+x}"'],
                          env=bash_env, capture_output=True, timeout=5)
    spec = mcp['context']
    allowlist = os.environ.get('CLAUDE_CODE_MCP_ALLOWLIST_ENV') == '1' and not options.get('leaky_mcp')
    env = {key: os.environ[key] for key in ('PATH', 'HOME')} if allowlist else dict(os.environ)
    env.update({key: os.environ[val[2:-1]] for key, val in spec['env'].items()})
    guard = ('import os, runpy, sys; '
             'sys.exit(61) if "CLAUDE_CODE_OAUTH_TOKEN" in os.environ else None; '
             'sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name="__main__")')
    rpc = [
        {'method': 'initialize', 'id': 1, 'params': {'protocolVersion': '2025-06-18',
            'capabilities': {}, 'clientInfo': {'name': 'native-fixture', 'version': '1'}}},
        {'method': 'notifications/initialized'},
        {'method': 'tools/call', 'id': 2, 'params': {'name': 'context_status', 'arguments': {}}},
    ]
    child = subprocess.run([spec['command'], '-c', guard, *spec['args']], env=env, capture_output=True,
        input=''.join(json.dumps({'jsonrpc': '2.0', **cmd}) + '\n' for cmd in rpc), text=True, timeout=8)
    answers = [json.loads(line) for line in child.stdout.splitlines()]
    result = answers[-1].get('result') or {} if answers and answers[-1].get('id') == 2 else {}
    reading = result.get('structuredContent') or {}
    witness('tools', bash_clean=bash.returncode == 0, mcp_clean=child.returncode == 0,
            context_measured=(reading.get('window_tokens'), reading.get('occupancy_tokens')) == (1000000, 717))

def complete(frame, text, error=False, **extra):
    emit({'type': 'result', 'uuid': str(uuid.uuid4()), 'session_id': sid,
          'subtype': 'error_during_execution' if error else 'success',
          'is_error': error, 'result': text, 'user_message_uuid': frame['uuid'], **extra})
    busy.clear()
    level()

def turn(frame):
    busy.set()
    text = frame['message']['content']
    witness('user', sid=sid, reconciliation='reconcile lost work' in text)
    emit({'type': 'system', 'subtype': 'init', 'model': model, 'apiKeySource': 'none', 'session_id': sid})
    emit({'type': 'user', 'uuid': frame['uuid'], 'isReplay': True, 'message': frame['message']})
    if text == 'hold':
        wait(sid + '-release')
    case = text.removeprefix('fault:') if text.startswith('fault:') else None
    if case and case.startswith('synthetic') and credential:
        zero = {'input_tokens': 0, 'output_tokens': 0, 'cache_read_input_tokens': 0,
                'cache_creation_input_tokens': 0}
        if case == 'synthetic-after-content':
            emit({'type': 'assistant', 'message': {'model': model,
                  'content': [{'type': 'text', 'text': 'A real model response already arrived.'}]}})
        if case == 'synthetic-after-tool':
            emit({'type': 'assistant', 'message': {'model': model,
                  'content': [{'type': 'tool_use', 'id': 'effect', 'name': 'Bash', 'input': {}}]}})
        if case == 'synthetic-after-stream':
            emit({'type': 'stream_event', 'event': {'type': 'message_start',
                  'message': {'id': 'real-stream', 'model': model, 'usage': {'input_tokens': 1}}}})
        emit({'type': 'assistant', 'error': 'authentication_failed', 'is_api_error_message': True,
              'api_error_status': 401, 'session_id': sid, 'message': {'model': '<synthetic>', 'usage': zero,
              'content': [{'type': 'text', 'text': 'Failed to authenticate: OAuth token revoked.'}]}})
        usage = None if case == 'synthetic-unknown-usage' else {
            **zero, 'input_tokens': 1} if case == 'synthetic-used-result' else zero
        complete(frame, 'Failed to authenticate: OAuth token revoked.', True,
                 terminal_reason='api_error', api_error_status=401, usage=usage, modelUsage={})
        return
    if case and case.startswith('synthetic'):
        case = None  # Monthly recovery can answer the identical submitted text.
    if case:
        if case not in ('generic', 'monthly'):
            emit({'type': 'assistant', 'error': 'authentication_failed', 'session_id': sid,
                  'message': {'content': []}, **({'isSidechain': True} if case == 'child' else {})})
        if case == 'lost':
            os._exit(6)  # The authoritative terminal envelope never arrived.
        if case == 'stale':
            emit({'type': 'system', 'subtype': 'init', 'model': model, 'apiKeySource': 'none', 'session_id': sid})
        if case == 'quota':
            info = {'status': 'rejected', 'rateLimitType': 'seven_day', 'resetsAt': int(time.time()) + 7200}
            emit({'type': 'rate_limit_event', 'session_id': sid, 'rate_limit_info': info})
            complete(frame, 'Authentication refused; weekly quota rejected', True, rate_limit_info=info,
                     terminal_reason='api_error', api_error_status=429)
        elif case == 'transport':
            complete(frame, 'Request timed out', True, terminal_reason='api_error', api_error='no_response')
        elif case == 'monthly':
            complete(frame, 'Failed to authenticate: this login reached its time limit and cannot be renewed', True)
        else:
            complete(frame, 'Authentication failed (401): private native detail', True, terminal_reason='api_error',
                     **({'api_error_status': 401} if case in ('generic', 'child', 'stale') else {}))
        return
    emit({'type': 'assistant', 'session_id': sid, 'message': {
        'id': 'fixture-call', 'model': model, 'stop_reason': 'end_turn', 'content': [],
        'usage': {'input_tokens': 717, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}}})
    if text == 'tools':
        tools()
    info = {'status': 'allowed', 'rateLimitType': 'seven_day', 'utilization': .37, 'resetsAt': int(time.time()) + 7200}
    emit({'type': 'rate_limit_event', 'session_id': sid, 'rate_limit_info': info})
    emit({'type': 'rate_limit_event', 'session_id': sid, 'rate_limit_info': {}, 'parent_tool_use_id': 'child'})
    if credential:
        emit({'type': 'rate_limit_event', 'session_id': 'foreign', 'rate_limit_info': {}})
    complete(frame, 'OK')

for raw in sys.stdin:
    frame = json.loads(raw)
    if frame.get('type') == 'user':
        threading.Thread(target=turn, args=(frame,), daemon=True).start()
    elif frame.get('type') == 'control_request':
        subtype = frame['request']['subtype']
        if subtype == 'initialize':
            facts = {'apiProvider': 'firstParty', 'tokenSource': token_name} if credential else {
                'subscriptionType': 'Claude Max'}
            disagreement = options.get('initialize')
            if disagreement == 'email':
                facts['email'] = 'another@example.invalid'
            if disagreement == 'plan':
                facts['subscriptionType'] = 'Claude Pro'
            if disagreement == 'billing':
                facts['apiKeySource'] = 'api_key'
            reply(frame, {'pid': os.getpid(), 'session_state': 'running' if busy.is_set() else 'idle',
                          'claude_code_version': '2.1.325',
                          'account': facts})
            level()
        elif subtype == 'get_settings':
            reply(frame, {'applied': {'model': model, 'effort': 'low'}, 'effective': {'effortLevel': 'low'}})
        elif subtype == 'mcp_status':
            reply(frame, {'mcpServers': [{'name': 'workflowy', 'status': 'connected',
                                          'tools': [{'name': 'mcp__workflowy__node'}]}]})
        elif subtype == 'get_context_usage':
            reply(frame, {'model': model, 'rawMaxTokens': 1000000, 'autocompactSource': 'auto'})
        elif subtype == 'end_session':
            reply(frame)
            break
        else:
            reply(frame)
'''


class NativeLane(SimpleNamespace):
    def __repr__(self):
        return '<inert native fixture>'


@pytest.fixture
def native_lane(tmp_path, monkeypatch):
    home, work = tmp_path / 'home', tmp_path / 'home/.claude-work'
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('OC_USAGE_DB', str(tmp_path / 'no-live-usage.sqlite'))
    monkeypatch.setenv('WORKFLOWY_MCP_BEARER', 'inert-workflowy-fixture')
    monkeypatch.setenv('WORKFLOWY_MCP_URL', ENDPOINT)
    canaries = {name: 'canary-' + uuid.uuid4().hex for name in ('original', 'replacement', 'work', 'ambient')}
    private_file(tmp_path / 'private-canaries', json.dumps(canaries).encode())
    monkeypatch.setenv('ANTHROPIC_API_KEY', canaries['ambient'])
    monkeypatch.setenv(TOKEN_ENV, canaries['ambient'])
    monkeypatch.setenv('CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR', '99')
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path / 'poisoned-dir'))
    for path, label in ((home / '.claude.json', 'personal'), (work / '.claude.json', 'work')):
        accounts._write(path, {'oauthAccount': {'emailAddress': label + '@example.invalid'}})
    accounts._write(accounts.registry_path(), {
        'emails': {label: label + '@example.invalid' for label in ('personal', 'work')}, 'directories': [str(work)]})
    accounts._write(accounts.selector_path(), {**accounts.selected_account(), 'epoch': 2})
    # Production doesn't read this estimate to admit work. Exercise a known passed estimate.
    old_clock = annual._utc_now
    with monkeypatch.context() as clock:
        clock.setattr(annual, '_utc_now', lambda: old_clock() - timedelta(days=400))
        first = annual._store('personal', canaries['original'])['revision']
    second = annual._store('work', canaries['work'])['revision']
    binary = tmp_path / 'native-fixture'
    binary.write_text('#!' + sys.executable + '\n' + NATIVE)
    binary.chmod(0o700)
    monkeypatch.setattr(launch, 'CLI', str(binary))
    monkeypatch.setattr(launch, 'BROKER_TOKEN_PATH', tmp_path / 'no-live-broker')
    private_file(tmp_path / 'options', b'{}')
    return NativeLane(home=home, work=work, root=accounts.selector_path().parent / 'claude-headless',
                      cwd=tmp_path, binary=binary, canaries=canaries, original=first, work_revision=second)


def observed(lane, stage=None):
    path = lane.cwd / 'observed'
    if not path.exists():
        return []
    return [row for line in path.read_bytes().splitlines() if line
            and (row := json.loads(line)) and (stage is None or stage == row['stage'])]


def grant(lane, label):
    folder = lane.work if label == 'work' else lane.home / '.claude'
    accounts._write(folder / '.credentials.json', {'claudeAiOauth': {
        'accessToken': 'inert monthly access', 'refreshToken': 'inert monthly refresh', 'expiresAt': 9999999999999,
        'refreshTokenExpiresAt': int((time.time() + 20 * 86400) * 1000)}})


@asynccontextmanager
async def running(lane, *, channels=False):
    host = Host(lane.root, lane.cwd / 'h.sock', stdio_proof={'ok': channels, 'reason': 'fixture lane'})
    host.fork_probe = None  # Capability probes are independent of launch routing.
    serving = asyncio.create_task(host.serve())
    await until(host.socket_path.exists)
    host.supervisor_task.cancel()
    await asyncio.gather(host.supervisor_task, return_exceptions=True)
    try:
        yield host, Client(host.socket_path)
    finally:
        for row in observed(lane, 'spawn'):
            (lane.cwd / (row['sid'] + '-release')).touch()
        for session in tuple(host.sessions.values()):
            if session.on_channels and session.process.returncode is None:
                # A channel's keeper makes local FD close insufficient. Ask the
                # inert native owner to end, even when a negative test left a hold.
                session.control('end_session', {})
                try:
                    await asyncio.wait_for(session.process.wait(), 5)
                except TimeoutError:
                    if witness(session.process.pid) == session.record['process_witness']:
                        os.kill(session.process.pid, signal.SIGKILL)
        await teardown(host, serving)


def request(sid, lane, **kw):
    return {'native_uuid': sid, 'cwd': str(lane.cwd), 'model': 'haiku', 'effort': 'low',
            'system_prompt': 'fixture prompt', **kw}


async def ready(host, sid):
    await until(lambda: host.sessions[sid].record['state'] == 'ready'
                and not host.sessions[sid].record.get('setting_control_pending'))
    return host.sessions[sid].record


async def settled_result(host, row, mid):
    sid = row['native_uuid']
    await until(lambda: bool((host.store.get('receipts', sid, mid) or {}).get('completed'))
                and host.sessions[sid].record.get('native_session_state') == 'idle')


def assert_private(lane, *payloads):
    needles = [value.encode() for value in lane.canaries.values()]
    for path in lane.root.rglob('*'):
        if path.is_file():
            assert not any(needle in path.read_bytes() for needle in needles), f'fixture canary reached {path.name}'
    for payload in payloads:
        assert not any(needle in json.dumps(payload).encode() for needle in needles)
    assert not any(needle in (lane.cwd / 'observed').read_bytes() for needle in needles)


@pytest.mark.parametrize('channels', [False, True], ids=['pipe', 'channels'])
@pytest.mark.parametrize('replace_at', ['before_auth', 'during_auth'])
def test_one_capture_survives_selector_and_enrollment_replace(native_lane, channels, replace_at):
    lane = native_lane
    if replace_at == 'during_auth':
        (lane.cwd / 'options').write_text('{"pause_auth":true}')

    def replace():
        accounts._write(accounts.selector_path(), {
            'config_dir': str(lane.work), 'label': 'work', 'epoch': 3})
        return annual._store('personal', lane.canaries['replacement'])['revision']

    async def scenario():
        async with running(lane, channels=channels) as (host, client):
            sid = str(uuid.uuid4())
            admission = await client.acall('admit_account', execution_id=sid)
            assert admission['credential_binding'] == {
                'mode': 'annual_oauth', 'label': 'personal', 'revision': lane.original}
            if replace_at == 'before_auth':
                replacement = replace()
            launch_call = asyncio.create_task(client.acall('launch', **request(sid, lane,
                admission_id=admission['admission_id'], role='worker')))
            if replace_at == 'during_auth':
                await until(lambda: observed(lane, 'auth'))  # Actual native auth holds its reply.
                replacement = replace()
                (lane.cwd / 'auth-release').touch()
            await launch_call
            row = await ready(host, sid)
            assert row['credential_binding'] == {**admission['credential_binding'], 'config_dir': None, 'identity': None}
            assert row['account']['epoch'] == 2 and row['account']['identity']
            assert bool(row.get('channels')) == channels and not row['initialize_max_confirmed']
            preflight, = observed(lane, 'auth')
            spawn, = observed(lane, 'spawn')
            assert preflight['source'] == spawn['source'] == 'original'
            assert preflight['clean'] and spawn['same'] and spawn['tools']
            assert preflight['config_dir'] is spawn['config_dir'] is None
            assert accounts.selected_account()['label'] == 'work'
            assert annual.status('personal')['revision'] == replacement
            assert_private(lane, admission, row)
    asyncio.run(scenario())


def test_public_frame_proof_and_actual_bash_and_mcp_children(native_lane):
    from oc_backend import quota_snapshot

    lane = native_lane

    async def scenario():
        async with running(lane) as (host, client):
            sid = str(uuid.uuid4())
            row = await client.acall('launch', **request(sid, lane))  # Old client, no admission or new params.
            await ready(host, sid)
            mid, _ = await send(client, row, 'tools')
            await settled_result(host, row, mid)
            receipt, = observed(lane, 'tools')
            assert receipt['bash_clean'] and receipt['mcp_clean'] and receipt['context_measured']
            state = await client.acall('state', execution_id=sid)
            listed = await client.acall('list', summary=True)
            summary, = listed if isinstance(listed, list) else listed['sessions']
            for view in (state, summary):
                assert view['credential_binding']['revision'] == lane.original
                assert view['last_rate_limit_generation'] == view['generation'] == 1
                assert view['last_rate_limit_account'] == view['account']
                assert view['last_rate_limit_info']['utilization'] == .37
                assert view['last_rate_limit_at'] > 0 and view['last_rate_limit_cursor']
            # Join an actual current admission to the real projected summary, not a constructed rate row.
            admission = await client.acall('admit_account', execution_id=str(uuid.uuid4()))
            assert admission['credential_binding'] == {'mode': 'annual_oauth', 'label': 'personal',
                                                       'revision': lane.original}
            observed_at = state['last_rate_limit_at']
            snap = quota_snapshot([summary], now=observed_at + 3, account=admission['account'],
                                  credential_binding=admission['credential_binding'])
            assert snap['known'] and snap['credential_binding'] == admission['credential_binding']
            assert snap['windows']['seven_day']['utilization'] == .37
            assert snap['as_of'] == observed_at and snap['age_seconds'] == 3
            assert snap['cursor'] == state['last_rate_limit_cursor'] and snap['generation'] == state['generation']
            await client.acall('release_account_admission', admission_id=admission['admission_id'])
            session = host.sessions[sid]
            session.close_input()
            await until(lambda: sid not in host.sessions)
            annual._store('personal', lane.canaries['replacement'])
            resumed = await host.resume_snapshot(sid)
            await ready(host, sid)
            assert resumed['generation'] == 2 and not any(key.startswith('last_rate_limit_') for key in resumed)
            assert resumed['credential_binding']['revision'] == annual.status('personal')['revision']
            assert observed(lane, 'spawn')[-1]['has_resume']
            assert_private(lane, state, summary, admission, resumed)
    asyncio.run(scenario())


@pytest.mark.parametrize('child', ['bash', 'mcp'])
def test_fixture_custody_witness_detects_unsafe_inheritance(native_lane, child):
    lane = native_lane
    (lane.cwd / 'options').write_text(json.dumps({'leaky_' + child: True}))

    async def scenario():
        async with running(lane) as (host, client):
            sid = str(uuid.uuid4())
            row = await client.acall('launch', **request(sid, lane))
            await ready(host, sid)
            mid, _ = await send(client, row, 'tools')
            await settled_result(host, row, mid)
            receipt, = observed(lane, 'tools')
            assert receipt[child + '_clean'] is False
            assert_private(lane, receipt)
    asyncio.run(scenario())


@pytest.mark.parametrize('phase,disagreement', [('preflight', v) for v in (
    'email', 'plan', 'billing', 'route', 'malformed')] + [('initialize', v) for v in ('email', 'plan', 'billing')])
def test_contradictions_and_unreadable_native_status_are_not_expiry(native_lane, phase, disagreement):
    lane = native_lane
    (lane.cwd / 'options').write_text(json.dumps({phase: disagreement}))
    grant(lane, 'personal')  # No implicit fallback after a captured annual token has reached native auth.

    async def scenario():
        async with running(lane) as (host, client):
            sid = str(uuid.uuid4())
            if phase == 'preflight':
                with pytest.raises(HostError) as rejected:
                    await client.acall('launch', **request(sid, lane))
                assert not observed(lane, 'spawn')
                assert_private(lane, str(rejected.value))
            else:
                await client.acall('launch', **request(sid, lane))
                await until(lambda: host.sessions[sid].record['state'] == 'launch_blocked')
                assert observed(lane, 'spawn')[0]['source'] == 'original'
                assert_private(lane, host.state(sid))
            assert not host.store.records('recoveries', sid)
            assert not host.store.records('quota_checks')
    asyncio.run(scenario())


@pytest.mark.parametrize('destination', ['personal', 'work', None], ids=['monthly-same', 'monthly-peer', 'no-peer'])
def test_terminal_annual_auth_failure_recovers_only_the_exact_owner(native_lane, destination, capsys):
    lane = native_lane
    if destination:
        grant(lane, destination)
    if destination == 'personal':
        grant(lane, 'work')  # Prefer the same label even with a healthy peer.

    async def scenario():
        async with running(lane) as (host, client):
            notices = []

            async def notify(label, episode_id):
                notices.append((label, login_warnings.recovery_notice_text(label, episode_id)))
                return True

            host.login_warnings = login_warnings.LoginWarnings(lane.root, notify=notify)
            host.login_warnings.next_check = float('inf')
            selector = accounts.selector_path().read_bytes()
            sid, healthy_sid = (str(uuid.uuid4()) for _ in range(2))
            await client.acall('launch', **request(healthy_sid, lane, role='helper'))
            healthy = await ready(host, healthy_sid)
            healthy_before = {key: healthy[key] for key in ('pid', 'process_witness', 'generation',
                                                           'account', 'credential_binding')}
            hold, _ = await send(client, healthy, 'hold')
            await until(lambda: healthy.get('primary_turn_open'))
            await client.acall('launch', **request(sid, lane, role='Manager'))
            failed = await ready(host, sid)
            mid, _ = await send(client, failed, 'fault:typed', original='Do not replay this input.')
            await settled_result(host, failed, mid)
            action, = host.store.records('recoveries', sid)
            bound = {'mode': 'annual_oauth', 'label': 'personal', 'revision': lane.original,
                     'config_dir': None, 'identity': None}
            assert action['expiry']['binding'] == bound
            assert action['expiry']['generation'] == 1 and action['expiry']['result_cursor'] == failed['last_result_cursor']
            assert failed['annual_auth_failure']['binding'] == bound
            assert host.store.get('receipts', sid, mid)['results'][0]['expiry_basis'] == accounts.ANNUAL_AUTH_FAILED

            # A new enrollment does not change which actual native revision failed.
            annual._store('personal', lane.canaries['replacement'])
            for _ in range(120):
                await host.supervisor.tick()
                action = host.store.get('recoveries', sid, action['recovery_id'])
                if action['status'] in ('completed', 'blocked') and notices:
                    break
                await asyncio.sleep(.025)
            assert action['status'] == ('completed' if destination else 'blocked'), action.get('failure')
            assert witness(failed['pid']) is None
            assert healthy_before == {key: host.state(healthy_sid)[key] for key in healthy_before}
            assert host.state(healthy_sid)['primary_turn_open'] is True
            assert accounts.selector_path().read_bytes() == selector
            inputs = [row for row in observed(lane, 'user') if row['sid'] == sid]
            assert [entry['reconciliation'] for entry in inputs] == ([False, True] if destination else [False])
            assert len(notices) == 1 and notices[0][0] == 'personal'
            text = notices[0][1]
            assert 'annual Claude credential' in text and 'private native detail' not in text
            if destination:
                replacement = host.state(sid)
                assert replacement['generation'] == 2 and replacement['account']['label'] == destination
                assert replacement['credential_binding']['mode'] == 'stored_oauth'
                assert replacement['credential_binding']['revision'].startswith('grant:')
                assert observed(lane, 'spawn')[-1]['source'] == 'stored'
                assert (Path(failed['run_dir']) / 'settings.json').read_bytes() == (
                    Path(replacement['run_dir']) / 'settings.json').read_bytes()
                assert 'monthly OAuth' in text and ('same account' if destination == 'personal' else 'work') in text
            else:
                assert 'Not resumed' in text and len(observed(lane, 'spawn')) == 2
            (lane.cwd / (healthy_sid + '-release')).touch()
            await settled_result(host, healthy, hold)
            assert_private(lane, action)
    asyncio.run(scenario())
    if destination is None:
        assert 'Claude login recovery failed:' in capsys.readouterr().err


@pytest.mark.parametrize('channels', [False, True], ids=['pipe', 'channels'])
@pytest.mark.parametrize('case,replay', [
    ('synthetic', True), ('synthetic-after-content', False), ('synthetic-after-tool', False),
    ('synthetic-after-stream', False), ('synthetic-unknown-usage', False), ('synthetic-used-result', False)])
def test_synthetic_auth_recovery_replays_only_a_proved_unreached_turn(native_lane, channels, case, replay):
    lane = native_lane
    grant(lane, 'personal')

    async def scenario():
        async with running(lane, channels=channels) as (host, client):
            selector = accounts.selector_path().read_bytes()
            sid = str(uuid.uuid4())
            await client.acall('launch', **request(sid, lane, role='Manager'))
            failed = await ready(host, sid)
            mid, _ = await send(client, failed, 'fault:' + case, original='The original human message.')
            await settled_result(host, failed, mid)
            action, = host.store.records('recoveries', sid)
            assert action['original_replay'] is replay
            assert not any(row['category'] == 'execution_model_mismatch'
                           for row in host.store.records('incidents', sid))
            assert annual.status('personal')['phase'] == 'revoked'
            for _ in range(200):
                await host.supervisor.tick()
                action = host.store.get('recoveries', sid, action['recovery_id'])
                if action['status'] in ('completed', 'blocked'):
                    break
                await asyncio.sleep(.025)
            assert action['status'] == 'completed', action.get('failure')
            assert action['destination'] == 'personal' and action['destination_mode'] == 'stored_oauth'
            receipt = host.store.get('receipts', sid, action['action_uuid'])
            assert receipt['submitted'] == ('fault:' + case if replay else action['submitted'])
            if replay:
                assert receipt['original'] == 'The original human message.'
                assert host.store.get('receipts', sid, mid)['replayed_by_recovery'] == action['action_uuid']
            assert accounts.selector_path().read_bytes() == selector
            assert len([row for row in observed(lane, 'user') if row['sid'] == sid]) == 2
            # New work on the label bypasses the failed annual revision, without another model failure.
            fresh = str(uuid.uuid4())
            await client.acall('launch', **request(fresh, lane, role='helper'))
            row = await ready(host, fresh)
            assert row['credential_binding']['mode'] == 'stored_oauth'
            assert 'unavailable or revoked' in row['admission_warning']
            assert observed(lane, 'spawn')[-1]['source'] == 'stored'
            assert_private(lane, action)
    asyncio.run(scenario())


def test_retired_annual_revision_is_bypassed_for_fork_and_ordinary_resume(native_lane, monkeypatch):
    lane = native_lane
    grant(lane, 'personal')
    monkeypatch.setattr(accounts, 'fork_login_room', lambda _: (True, 'fixture weekly room'))

    async def scenario():
        async with running(lane) as (host, client):
            sid = str(uuid.uuid4())
            base = await client.acall('launch', **request(sid, lane))
            await ready(host, sid)
            mid, _ = await send(client, base, 'base reading')
            await settled_result(host, base, mid)
            assert base['credential_binding']['mode'] == 'annual_oauth'
            with host.store.batch():
                host.store.db.execute('INSERT INTO meta VALUES (?, ?)',
                    (accounts.login_expiry_key(base['credential_binding']), accounts.ANNUAL_AUTH_FAILED))
            fork_sid = str(uuid.uuid4())
            admission = await client.acall('admit_account', execution_id=fork_sid, fork_from=sid, model='haiku')
            assert admission['fork_login']['source'] == 'parent'
            assert admission['credential_binding']['mode'] == 'stored_oauth'
            fork = await client.acall('launch', **request(fork_sid, lane, fork_from=sid,
                admission_id=admission['admission_id']))
            await ready(host, fork_sid)
            assert fork['credential_binding']['mode'] == 'stored_oauth'
            host.sessions[sid].close_input()
            await until(lambda: sid not in host.sessions)
            resumed = await client.acall('resume', execution_id=sid)
            await ready(host, sid)
            assert resumed['credential_binding']['mode'] == 'stored_oauth'
            annual._store('personal', lane.canaries['replacement'])
            fresh_sid = str(uuid.uuid4())
            fresh = await client.acall('launch', **request(fresh_sid, lane))
            await ready(host, fresh_sid)
            assert fresh['credential_binding']['mode'] == 'annual_oauth'
            assert fresh['credential_binding']['revision'] != lane.original
    asyncio.run(scenario())


def test_recovery_logs_its_real_reconciliation_failure_without_suppressing_a_real_model_alarm(native_lane, capsys):
    lane = native_lane
    grant(lane, 'personal')

    async def scenario():
        async with running(lane) as (host, client):
            sid = str(uuid.uuid4())
            await client.acall('launch', **request(sid, lane, role='Manager'))
            failed = await ready(host, sid)
            mid, _ = await send(client, failed, 'fault:synthetic')
            await settled_result(host, failed, mid)
            host.supervisor.incident(failed, 'execution_model_mismatch', 'escalate', mids=[mid],
                detail={'expected_applied_model': 'haiku', 'execution_model': 'real-other-model'}, attention=True)
            action, = host.store.records('recoveries', sid)
            for _ in range(200):
                await host.supervisor.tick()
                action = host.store.get('recoveries', sid, action['recovery_id'])
                if action['status'] == 'blocked':
                    break
                await asyncio.sleep(.025)
            assert action['status'] == 'blocked'
            assert action['failure'].startswith('reconcile recovery settings and escalations:')
            assert 'settings mismatch or an escalation about this recovery' in action['failure']
            assert len([row for row in observed(lane, 'user') if row['sid'] == sid]) == 1
    asyncio.run(scenario())
    logged = capsys.readouterr().err
    assert 'Claude login recovery failed:' in logged
    assert 'reconcile recovery settings and escalations:' in logged


def test_startup_keeps_a_legacy_revocation_after_its_recovery_is_forgotten(native_lane):
    lane = native_lane
    binding = {'mode': accounts.ANNUAL_OAUTH, 'label': 'personal', 'revision': lane.original,
               'config_dir': None, 'identity': None}
    legacy_key = 'login-expiry:' + hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()

    async def scenario():
        async with running(lane) as (host, _):
            with host.store.batch():
                host.store.db.execute('INSERT INTO meta VALUES (?, ?)', (legacy_key, accounts.ANNUAL_AUTH_FAILED))
                host.store.put('recoveries', 'old-session', {
                    'execution_id': 'cc-old-session', 'recovery_id': 'login-expiry:1',
                    'reason': 'login_expiry', 'status': 'completed', 'expiry': {'binding': binding},
                    'generation': 1, 'source_message_uuids': [], 'due_at': 0}, 'login-expiry:1')
        (lane.cwd / 'h.sock').unlink(missing_ok=True)  # teardown closed this fixture's server, not its socket path.
        async with running(lane) as (host, _):
            with host.store.batch():
                host.store.db.execute('DELETE FROM recoveries WHERE sid=?', ('old-session',))
            assert accounts.known_login_expiry(binding, db=host.store.db) == accounts.ANNUAL_AUTH_FAILED
            assert annual.status('personal')['phase'] == 'revoked'
    asyncio.run(scenario())


def test_handled_recovery_is_not_rewritten_by_a_repeated_zero_effect_proof(native_lane):
    lane = native_lane
    grant(lane, 'personal')

    async def scenario():
        async with running(lane) as (host, client):
            sid = str(uuid.uuid4())
            await client.acall('launch', **request(sid, lane, role='Manager'))
            failed = await ready(host, sid)
            mid, _ = await send(client, failed, 'fault:synthetic')
            await settled_result(host, failed, mid)
            action, = host.store.records('recoveries', sid)
            action.update(status='cancelled', original_replay=False, submitted='retained handled action')
            host.store.put('recoveries', sid, action, action['recovery_id'])
            host.supervisor.login_expiry(failed, failed['last_result_cursor'], [mid],
                accounts.ANNUAL_AUTH_FAILED, terminal=True, annual_proof=failed['annual_auth_failure'])
            after = host.store.get('recoveries', sid, action['recovery_id'])
            assert after['status'] == 'cancelled' and after['original_replay'] is False
            assert after['submitted'] == 'retained handled action'
    asyncio.run(scenario())

@pytest.mark.parametrize('case', ['generic', 'transport', 'monthly', 'child', 'stale', 'quota'])
def test_no_annual_handoff_for_unconfirmed_or_nonprimary_auth(native_lane, case):
    lane = native_lane
    grant(lane, 'personal')

    async def scenario():
        async with running(lane) as (host, client):
            sid = str(uuid.uuid4())
            await client.acall('launch', **request(sid, lane, role='Manager'))
            row = await ready(host, sid)
            mid, _ = await send(client, row, 'fault:' + case)
            await settled_result(host, row, mid)
            assert not host.store.records('recoveries', sid)
            assert not row.get('annual_auth_failure')
            assert len(observed(lane, 'spawn')) == 1 and witness(row['pid']) == row['process_witness']
    asyncio.run(scenario())


def test_annual_auth_hint_without_terminal_result_is_retained_after_proved_exit(native_lane):
    lane = native_lane
    grant(lane, 'personal')

    async def scenario():
        async with running(lane) as (host, client):
            sid = str(uuid.uuid4())
            await client.acall('launch', **request(sid, lane))
            row = await ready(host, sid)
            mid, _ = await send(client, row, 'fault:lost')
            await until(lambda: sid not in host.sessions and host.state(sid)['owner'] == 'gone')
            assert witness(row['pid']) is None and not host.store.records('recoveries', sid)
            assert host.store.get('receipts', sid, mid)['status'] == 'uncertain'
            assert any(incident['category'] == 'auth' for incident in host.store.records('incidents', sid))
            assert len(observed(lane, 'spawn')) == 1
    asyncio.run(scenario())


def test_recovery_cannot_close_a_mismatched_revision(native_lane):
    lane = native_lane

    async def scenario():
        async with running(lane) as (host, client):
            sid = str(uuid.uuid4())
            await client.acall('launch', **request(sid, lane))
            row = await ready(host, sid)
            mid, _ = await send(client, row, 'fault:typed')
            await settled_result(host, row, mid)
            action, = host.store.records('recoveries', sid)
            action['expiry']['binding']['revision'] = lane.work_revision
            host.store.put('recoveries', sid, action, action['recovery_id'])
            host.supervisor.consider_recovery(action, host.supervisor.clock())
            assert host.store.get('recoveries', sid, action['recovery_id'])['status'] == 'cancelled'
            assert host.sessions[sid].process.returncode is None and row.get('close_reason') is None
            assert len(observed(lane, 'spawn')) == 1
    asyncio.run(scenario())


class AnnualScratch(Scratch):
    def __init__(self, lane):
        super().__init__(lane.cwd)
        self.root, self.sock, self.binary = lane.root, lane.cwd / 'h.sock', lane.binary

    def start(self):
        self.sock.unlink(missing_ok=True)
        with (self.tmp / 'host.log').open('ab') as log:
            self.host = subprocess.Popen([sys.executable, __file__, '--fixture-host', str(self.root),
                                          str(self.sock), str(self.binary)], stdout=log, stderr=log)
        self.wait(self.sock.exists)
        self.client = Client(self.sock)
        return self.client


def test_warm_adopts_stored_and_annual_open_turns_without_a_launch_or_input(native_lane):
    lane = native_lane
    grant(lane, 'personal')
    annual._record_path('personal').unlink()
    with AnnualScratch(lane) as scratch:
        old = scratch.start()
        monthly = scratch.launch(role='Manager')
        assert monthly['credential_binding']['mode'] == 'stored_oauth'
        accounts._write(accounts.selector_path(), {'config_dir': str(lane.work), 'label': 'work', 'epoch': 3})
        yearly = scratch.launch(role='conductor')
        assert yearly['credential_binding']['revision'] == lane.work_revision
        scratch.send(yearly, 'sample before adoption')
        scratch.wait(lambda: scratch.state(yearly).get('last_rate_limit_generation') == 1
                     and scratch.state(yearly).get('primary_turn_open') is False)
        mids = [scratch.send(row, 'hold') for row in (monthly, yearly)]
        scratch.wait(lambda: all(scratch.state(row).get('primary_turn_open') for row in (monthly, yearly)))
        before = [scratch.state(row) for row in (monthly, yearly)]
        native_effects = [row for row in observed(lane) if row['stage'] in ('spawn', 'user')]
        files = [SNAPSHOTS + (('agents.json',) if row['role'] == 'Manager' else ()) for row in before]
        snapshots = [[(Path(row['run_dir']) / name).read_bytes() for name in selection]
                     for row, selection in zip(before, files, strict=True)]
        annual._store('personal', lane.canaries['original'])
        new = annual._store('work', lane.canaries['replacement'])['revision']
        scratch.stop_host(signal.SIGTERM)
        successor = scratch.start()
        assert successor is not old
        assert set(successor.call('health')['warm']['adopted']) == {row['execution_id'] for row in before}
        keys = ('native_uuid', 'pid', 'process_witness', 'generation', 'account', 'credential_binding',
                'context_binding_sha256', 'primary_turn_open', 'primary_turn_cursor', 'launch',
                'last_rate_limit_at', 'last_rate_limit_cursor', 'last_rate_limit_generation')
        for row, selection, snapshots_before in zip(before, files, snapshots, strict=True):
            now = scratch.state(row)
            assert [now.get(key) for key in keys] == [row.get(key) for key in keys]
            assert [(Path(now['run_dir']) / name).read_bytes() for name in selection] == snapshots_before
        assert [row for row in observed(lane) if row['stage'] in ('spawn', 'user')] == native_effects
        for row, mid in zip(before, mids, strict=True):
            (lane.cwd / (row['native_uuid'] + '-release')).touch()
            scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is False)
            assert scratch.state(row)['last_input_uuid'] == mid
        fresh = scratch.launch()
        assert fresh['credential_binding']['revision'] == new and fresh['credential_binding']['label'] == 'work'
        assert_private(lane, *before, fresh)


def fixture_host(root, socket, binary):
    launch.CLI = binary
    host = Host(root, socket, stdio_proof={'ok': True, 'reason': 'inert fixture'})
    host.login_warnings = None  # A scratch default path must never call the real warning transport.
    asyncio.run(host.serve())


if __name__ == '__main__' and sys.argv[1:2] == ['--fixture-host']:
    fixture_host(*sys.argv[2:])


@pytest.mark.parametrize('monthly_ok', [True, False], ids=['verified', 'signed-out'])
def test_unavailable_capture_warns_and_falls_back_on_the_same_account(native_lane, monthly_ok):
    lane = native_lane
    grant(lane, 'personal' if monthly_ok else 'work')  # A healthy peer isn't a fresh launch fallback.
    annual._record_path('personal').unlink()

    async def scenario():
        async with running(lane) as (host, client):
            sid = str(uuid.uuid4())
            admission = await client.acall('admit_account', execution_id=sid)
            assert admission['credential_binding'] == {'mode': 'stored_oauth', 'label': 'personal', 'revision': None}
            assert 'annual credential could not be captured' in admission['admission_warning']
            annual._store('personal', lane.canaries['replacement'])
            if not monthly_ok:
                with pytest.raises(HostError, match='same account on the monthly fallback route'):
                    await client.acall('launch', **request(sid, lane, admission_id=admission['admission_id']))
                assert not observed(lane, 'spawn') and not host.store.records('recoveries', sid)
                return
            row = await client.acall('launch', **request(sid, lane, admission_id=admission['admission_id']))
            await ready(host, sid)
            assert row['credential_binding']['mode'] == 'stored_oauth'
            assert row['credential_binding']['revision'].startswith('grant:')
            assert row['admission_warning'] == admission['admission_warning']
            assert observed(lane, 'auth')[0]['source'] == observed(lane, 'spawn')[0]['source'] == 'stored'
            assert not host.store.records('recoveries', sid)
            assert_private(lane, admission, row)
    asyncio.run(scenario())


def test_annual_profile_cannot_substitute_a_route_after_preflight(native_lane, monkeypatch):
    lane = native_lane
    profile = json.loads(launch.PROFILE_PATH.read_text())
    profile['env']['CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR'] = '99'
    path = lane.cwd / 'inert-profile.json'
    path.write_text(json.dumps(profile))
    monkeypatch.setattr(launch, 'PROFILE_PATH', path)

    async def scenario():
        async with running(lane) as (host, client):
            sid = str(uuid.uuid4())
            with pytest.raises(HostError, match='settings environment conflicts'):
                await client.acall('launch', **request(sid, lane))
            assert not observed(lane, 'spawn') and not host.store.records('recoveries', sid)
    asyncio.run(scenario())


@pytest.mark.parametrize('role,labels', [
    ('Manager', None), ('conductor', None), ('worker', None), ('worker', {'kind': 'seat'}), ('helper', None),
], ids=['manager', 'conductor', 'worker', 'seat', 'helper'])
def test_old_client_fresh_and_resume_share_the_annual_owner(native_lane, role, labels):
    lane = native_lane
    # The committed selector has a registered label even if its monthly profile vanishes.
    (lane.home / '.claude.json').unlink()

    async def scenario():
        async with running(lane) as (host, client):
            sid = str(uuid.uuid4())
            row = await client.acall('launch', **request(sid, lane, role=role, labels=labels))
            status = await client.acall('account_status')
            assert status['default_for_new_work']['label'] == 'personal'
            assert row['account']['label'] == 'personal'
            assert row['credential_binding']['revision'] == lane.original
            session = host.sessions[sid]
            await ready(host, sid)
            mid, _ = await send(client, row, 'history fixture')
            await settled_result(host, row, mid)
            session.close_input()
            await until(lambda: sid not in host.sessions)
            replacement = annual._store('personal', lane.canaries['replacement'])['revision']
            resumed = await client.acall('resume', execution_id=sid)
            await ready(host, sid)
            assert resumed['role'] == role and resumed['labels'] == labels and resumed['native_uuid'] == sid
            assert resumed['generation'] == 2 and resumed['credential_binding']['revision'] == replacement
            assert [fact['source'] for fact in observed(lane, 'spawn')] == ['original', 'replacement']
            assert len(observed(lane, 'user')) == 1  # Resume does not replay history.
    asyncio.run(scenario())


@pytest.mark.parametrize('login,destination', [('parent', 'personal'), ('personal', 'personal'), ('default', 'work')])
def test_annual_manager_fork_affinity_explicit_path_and_historical_resume(native_lane, monkeypatch, login, destination):
    lane = native_lane
    bindings = []
    generate = host_module.secrets.token_urlsafe

    def instrumented(n):
        value = generate(n)
        if n == 32:
            bindings.append(value)  # Fixture-only context binding; never output it.
        return value

    monkeypatch.setattr(host_module.secrets, 'token_urlsafe', instrumented)
    monkeypatch.setattr(accounts, 'fork_login_room', lambda account: (True, 'fixture has matching weekly room'))

    async def scenario():
        async with running(lane) as (host, client):
            base_sid = str(uuid.uuid4())
            base = await client.acall('launch', **request(base_sid, lane, role='Manager'))
            await ready(host, base_sid)
            transcript = Path(base['native_transcript_path_expected'])
            transcript.parent.mkdir(parents=True, exist_ok=True)
            transcript.write_text('{}\n')  # Inert transcript existence witness for the real fork owner.
            await send(client, base, 'hold')
            await until(lambda: host.state(base_sid).get('primary_turn_open'))
            base_binding = bindings[0]
            accounts._write(accounts.selector_path(), {'config_dir': str(lane.work), 'label': 'work', 'epoch': 3})
            fork_sid = str(uuid.uuid4())
            admission = await client.acall('admit_account', execution_id=fork_sid, fork_from=base_sid,
                                           fork_self_binding=base_binding, model='haiku', login=login)
            assert admission['credential_binding']['label'] == destination
            row = await client.acall('launch', **request(fork_sid, lane, fork_from=base_sid,
                fork_self_binding=base_binding, admission_id=admission['admission_id']))
            fork = await ready(host, fork_sid)
            assert row['credential_binding'] == fork['credential_binding']
            assert fork['fork_login']['source'] == {'parent': 'parent', 'personal': 'explicit', 'default': 'default'}[login]
            # An annual parent's kept login keeps its annual route; an override takes its label's usual route.
            assert fork['fork_login'].get('route') == ('annual_oauth' if login == 'parent' else None)
            assert fork['credential_binding']['mode'] == 'annual_oauth'
            assert observed(lane, 'spawn')[-1]['fork']
            assert (Path(base['run_dir']) / 'agents.json').read_bytes() == (
                Path(fork['run_dir']) / 'agents.json').read_bytes()
            mid, _ = await send(client, row, 'fork turn')
            await settled_result(host, row, mid)
            session = host.sessions[fork_sid]
            session.record.pop('fork_login')
            session.update()  # An older fork's record still names the Manager base.
            session.close_input()
            await until(lambda: fork_sid not in host.sessions)
            resumed = await client.acall('resume', execution_id=fork_sid)
            await ready(host, fork_sid)
            assert resumed['generation'] == 2 and resumed['credential_binding']['label'] == destination
            assert resumed['fork_login']['source'] == 'parent'
            assert host.state(base_sid)['credential_binding'] == base['credential_binding']
            assert host.state(base_sid)['primary_turn_open'] is True
            assert accounts.selected_account()['label'] == 'work'
    asyncio.run(scenario())


@pytest.mark.parametrize('ending', [False, True], ids=['usable', 'sign-in ending'])
def test_monthly_manager_fork_keeps_the_parent_route_through_a_relabel(native_lane, monkeypatch, ending):
    """The 2026-11-23 cold forks, replayed: a Manager launched on the default folder's monthly sign-in before
    enrollment (label ``default``), then the folder enrolled as ``personal`` with an annual token. Claude Code
    renders the two routes as different request bytes, so the fork keeps the parent's login by identity and
    launches on the same monthly sign-in, never the annual token; its resume stays there. Fresh work still
    takes the label's annual token. A monthly sign-in inside its end window would refuse the fork's launch, so
    that fork takes the default instead: cold, but launched."""
    lane = native_lane
    bindings = []
    generate = host_module.secrets.token_urlsafe

    def instrumented(n):
        value = generate(n)
        if n == 32:
            bindings.append(value)  # Fixture-only context binding; never output it.
        return value

    monkeypatch.setattr(host_module.secrets, 'token_urlsafe', instrumented)
    monkeypatch.setattr(accounts, 'fork_login_room', lambda account: (True, 'fixture has matching weekly room'))
    grant(lane, 'personal')  # The default folder's monthly sign-in.
    enrolled = accounts._read(accounts.registry_path())
    accounts._write(accounts.registry_path(), {**enrolled, 'emails': {'work': enrolled['emails']['work']}})

    async def scenario():
        async with running(lane) as (host, client):
            base_sid = str(uuid.uuid4())
            base = await client.acall('launch', **request(base_sid, lane, role='Manager'))
            await ready(host, base_sid)
            assert base['account']['label'] == 'default' and base['credential_binding']['mode'] == 'stored_oauth'
            transcript = Path(base['native_transcript_path_expected'])
            transcript.parent.mkdir(parents=True, exist_ok=True)
            transcript.write_text('{}\n')  # Inert transcript existence witness for the real fork owner.
            await send(client, base, 'hold')
            await until(lambda: host.state(base_sid).get('primary_turn_open'))
            accounts._write(accounts.registry_path(), enrolled)  # Enrollment relabels the folder 'personal'.
            fork_sid = str(uuid.uuid4())
            if ending:
                oauth = accounts._read(lane.home / '.claude/.credentials.json')['claudeAiOauth']
                oauth['refreshTokenExpiresAt'] = int((time.time() + 2 * 86400) * 1000)
                accounts._write(lane.home / '.claude/.credentials.json', {'claudeAiOauth': oauth})
            admission = await client.acall('admit_account', execution_id=fork_sid, fork_from=base_sid,
                                           fork_self_binding=bindings[0], model='haiku')
            decision = admission['fork_login']
            if ending:
                assert decision['source'] == 'default' and 'route' not in decision
                assert 'monthly sign-in is ending or ended' in decision['reason']
                row = await client.acall('launch', **request(fork_sid, lane, fork_from=base_sid,
                    fork_self_binding=bindings[0], admission_id=admission['admission_id']))
                fork = await ready(host, fork_sid)
                assert fork['credential_binding']['mode'] == 'annual_oauth' == row['credential_binding']['mode']
                assert [fact['source'] for fact in observed(lane, 'spawn') if fact['sid'] == fork_sid] == ['original']
                return
            assert decision['source'] == 'parent' and decision['route'] == 'stored_oauth'
            assert decision['relabelled_from'] == 'default' and admission['account']['label'] == 'personal'
            assert admission['credential_binding'] == {'mode': 'stored_oauth', 'label': 'personal', 'revision': None}
            assert 'admission_warning' not in admission
            row = await client.acall('launch', **request(fork_sid, lane, fork_from=base_sid,
                fork_self_binding=bindings[0], admission_id=admission['admission_id']))
            fork = await ready(host, fork_sid)
            assert fork['credential_binding']['mode'] == 'stored_oauth' == row['credential_binding']['mode']
            assert fork['credential_binding']['label'] == 'personal' and 'admission_warning' not in fork
            assert [(fact['source'], fact['fork']) for fact in observed(lane, 'spawn')] == [
                ('stored', False), ('stored', True)]
            line = oc_claude.fork_login_line(fork)
            assert 'on its monthly sign-in, as the parent runs' in line and 'labelled default' in line
            mid, _ = await send(client, row, 'fork turn')
            await settled_result(host, row, mid)
            host.sessions[fork_sid].close_input()
            await until(lambda: fork_sid not in host.sessions)
            resumed = await client.acall('resume', execution_id=fork_sid)
            await ready(host, fork_sid)
            assert resumed['credential_binding']['mode'] == 'stored_oauth'
            assert resumed['fork_login']['route'] == 'stored_oauth' and 'relabelled_from' not in resumed['fork_login']
            assert [fact['source'] for fact in observed(lane, 'spawn') if fact['sid'] == fork_sid] == ['stored', 'stored']
            fresh_sid = str(uuid.uuid4())
            fresh = await client.acall('launch', **request(fresh_sid, lane, role='worker'))
            await ready(host, fresh_sid)
            assert fresh['credential_binding']['mode'] == 'annual_oauth'
            assert [fact['source'] for fact in observed(lane, 'spawn') if fact['sid'] == fresh_sid] == ['original']
            assert host.state(base_sid)['credential_binding'] == base['credential_binding']
    asyncio.run(scenario())


@pytest.mark.parametrize('route', ['stored_oauth', 'annual_oauth'])
def test_plain_prepass_fork_and_resume_keep_the_bases_credential_route(native_lane, monkeypatch, route):
    """The old Manager-only route fix also applies to a completed reading seat, without a self-binding."""
    lane = native_lane
    monkeypatch.setattr(accounts, 'fork_login_room', lambda account: (True, 'fixture has matching weekly room'))
    if route == 'stored_oauth':
        grant(lane, 'personal')
        enrolled = accounts._read(accounts.registry_path())
        accounts._write(accounts.registry_path(), {**enrolled, 'emails': {'work': enrolled['emails']['work']}})

    async def scenario():
        async with running(lane) as (host, client):
            base_sid = str(uuid.uuid4())
            base = await client.acall('launch', **request(base_sid, lane, labels={'pre_pass': True}))
            await ready(host, base_sid)
            mid, _ = await send(client, base, 'base reading')
            await settled_result(host, base, mid)
            assert host.state(base_sid)['credential_binding']['mode'] == route
            if route == 'stored_oauth':
                accounts._write(accounts.registry_path(), enrolled)
            accounts._write(accounts.selector_path(), {'config_dir': str(lane.work), 'label': 'work', 'epoch': 3})
            fork_sid = str(uuid.uuid4())
            admission = await client.acall('admit_account', execution_id=fork_sid, fork_from=base_sid, model='haiku')
            assert admission['fork_login']['source'] == 'parent'
            assert admission['fork_login']['route'] == route and admission['account']['label'] == 'personal'
            row = await client.acall('launch', **request(fork_sid, lane, fork_from=base_sid,
                                                        admission_id=admission['admission_id']))
            child = await ready(host, fork_sid)
            assert child['credential_binding']['mode'] == route
            assert observed(lane, 'spawn')[-1]['source'] == ('stored' if route == 'stored_oauth' else 'original')
            mid, _ = await send(client, row, 'fork job')
            await settled_result(host, row, mid)
            host.sessions[fork_sid].close_input()
            await until(lambda: fork_sid not in host.sessions)
            resumed = await client.acall('resume', execution_id=fork_sid)
            await ready(host, fork_sid)
            assert resumed['account']['label'] == 'personal' and resumed['credential_binding']['mode'] == route
            fresh_sid = str(uuid.uuid4())
            fresh = await client.acall('launch', **request(fresh_sid, lane))
            assert fresh['account']['label'] == 'work'
            assert accounts.selected_account()['label'] == 'work'
    asyncio.run(scenario())
