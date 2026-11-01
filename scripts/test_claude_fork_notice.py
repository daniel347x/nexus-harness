"""The fork notice fix, offline (claude_headless/fork_notice.py): the sealed probe judged on fake binaries in both
directions, and the host giving a fork, and only a fork, one boundary frozen at its creation. No real CLI, no network,
never the live host; the real binaries' behaviour is in the job's receipts ([ap:E1X4GK])."""
import asyncio
import glob
import json
import os
import re
import stat
import sys
import tempfile
import uuid

import pytest

import oc_claude
from claude_headless import fork_notice, launch
from claude_headless.fork_notice import SOURCE_ALIVE_ENV, judge, probe, source_alive_value
from claude_headless.host import Host
from test_claude_fork_host import fork, launch_base, ready, real_builder, turn  # noqa: F401 (real_builder is a fixture)
from test_claude_headless_host import auth, teardown, until
from claude_headless.client import Client

ISO = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z')


def frame(task):
    return json.dumps({'type': 'system', 'subtype': 'task_notification', 'task_id': task, 'status': 'stopped'})


def fake_cli(tmp_path, reports, *, record=None, tail=''):
    """An executable that reports these task ids on the native stream and, with `record`, writes what it was given."""
    path = tmp_path / 'fake-claude'
    path.write_text(f"""#!{sys.executable}
import json, os, sys
record = {str(record)!r}
if record != 'None':
    json.dump({{'env': dict(os.environ), 'argv': sys.argv, 'stdin': sys.stdin.read(), 'cwd': os.getcwd()}}, open(record, 'w'))
for task in {reports!r}:
    print(json.dumps({{'type': 'system', 'subtype': 'task_notification', 'task_id': task, 'status': 'stopped'}}), flush=True)
{tail}
""")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def leftovers():
    return set(glob.glob(os.path.join(tempfile.gettempdir(), 'fork-notice-probe-*')))


def test_the_verdict_needs_both_directions():
    assert judge(frame('bownlost'))['ok'] is True
    ignored = judge(frame('binherited') + '\n' + frame('bownlost'))
    assert ignored['ok'] is False and 'before the boundary' in ignored['reason']
    hidden = judge('')
    assert hidden['ok'] is False and 'own lost task' in hidden['reason']
    assert judge('not json\n[1]\n' + frame('bownlost'))['ok'] is True


def test_the_value_names_the_fork_and_a_real_timestamp_never_the_tempting_one():
    boundary = fork_notice.boundary_now()
    assert ISO.fullmatch(boundary)
    assert source_alive_value('FORK', boundary) == f'FORK|{boundary}'


def test_the_probe_conversation_puts_one_launch_either_side_of_the_boundary(tmp_path):
    rows = [json.loads(line) for line in fork_notice._conversation(str(tmp_path), 'S').splitlines()]
    launches = {row['toolUseResult']['backgroundTaskId']: row['timestamp'] for row in rows if 'toolUseResult' in row}
    assert launches['binherited'] < fork_notice._PROBE_BOUNDARY < launches['bownlost']


def test_the_probe_is_sealed_no_login_no_input_and_cleans_up(tmp_path, monkeypatch):
    for secret in ('CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'WORKFLOWY_MCP_BEARER'):
        monkeypatch.setenv(secret, 'must-not-reach-the-probe')
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', '/the/real/login')
    before = leftovers()
    record = tmp_path / 'given.json'
    assert asyncio.run(probe(fake_cli(tmp_path, ['bownlost'], record=record)))['ok'] is True
    given = json.loads(record.read_text())
    env = given['env']
    assert not {'CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'WORKFLOWY_MCP_BEARER'} & set(env)
    assert env['CLAUDE_CONFIG_DIR'].startswith(env['HOME']) and env['CLAUDE_CONFIG_DIR'] != '/the/real/login'
    assert given['stdin'] == '' and given['cwd'].startswith(os.path.realpath(env['HOME']))
    argv = given['argv']
    fork_id = argv[argv.index('--session-id') + 1]
    assert env[SOURCE_ALIVE_ENV] == f'{fork_id}|{fork_notice._PROBE_BOUNDARY}'
    assert '--fork-session' in argv and argv[argv.index('--resume') + 1] != fork_id
    assert leftovers() == before


@pytest.mark.parametrize('reports,reason', [(['binherited', 'bownlost'], 'before the boundary'),
                                            ([], 'own lost task')])
def test_a_binary_failing_either_direction_is_not_proved(tmp_path, reports, reason):
    verdict = asyncio.run(probe(fake_cli(tmp_path, reports)))
    assert verdict['ok'] is False and reason in verdict['reason']


def test_a_probe_that_crashes_or_cannot_start_answers_and_never_raises(tmp_path):
    assert asyncio.run(probe(fake_cli(tmp_path, [], tail='sys.exit(3)')))['ok'] is False
    missing = asyncio.run(probe(str(tmp_path / 'no-such-binary')))
    assert missing['ok'] is False and 'could not run' in missing['reason']


def test_a_probe_that_hangs_runs_out_its_budget_and_stops_only_itself(tmp_path):
    before = leftovers()
    verdict = asyncio.run(probe(fake_cli(tmp_path, ['bownlost'], tail='import time; time.sleep(120)'), budget=1))
    assert verdict['ok'] is False and 'did not finish' in verdict['reason'] and leftovers() == before


def test_an_inherited_value_never_reaches_a_host_session():
    clean, removed = launch.sanitize_environment({SOURCE_ALIVE_ENV: 'x|2026-01-01T00:00:00.000Z', 'KEPT': '1'})
    assert SOURCE_ALIVE_ENV not in clean and SOURCE_ALIVE_ENV in removed and clean['KEPT'] == '1'


# ------------------------------------------------------------------------------------ the host

class Probe:
    def __init__(self, ok=True, reason=None):
        self.answer, self.calls = {'ok': ok, 'reason': reason}, 0

    async def __call__(self, cli):
        self.calls += 1
        return dict(self.answer)


async def started(tmp_path, proof):
    host = Host(tmp_path / 'state', tmp_path / 'h.sock', auth_check=auth, fork_probe=proof)
    serving = asyncio.create_task(host.serve())
    await until(lambda: host.socket_path.exists())
    return host, serving, Client(host.socket_path)


async def end(client, host, row, generation):
    await client.acall('close_input', execution_id=row['execution_id'], generation=generation)
    await until(lambda: host.state(row['native_uuid']).get('owner') == 'gone')


def test_a_fork_alone_gets_the_boundary_and_every_resume_reuses_it(tmp_path, real_builder):  # noqa: F811
    async def scenario():
        proof = Probe()
        host, serving, client = await started(tmp_path, proof)
        try:
            base = await launch_base(client, host, tmp_path)
            await turn(client, host, base, 'base reading')
            assert SOURCE_ALIVE_ENV not in real_builder[-1]['env'] and 'fork_boundary_at' not in host.state(base['native_uuid'])
            assert proof.calls == 0                             # only a fork pays for the proof

            row = await fork(client, host, base, tmp_path)
            sid = row['native_uuid']
            boundary = row['fork_boundary_at']
            assert ISO.fullmatch(boundary) and real_builder[-1]['env'][SOURCE_ALIVE_ENV] == f'{sid}|{boundary}'
            assert row['fork_notice']['state'] == 'on' and row['fork_notice']['fresh'] is True
            assert row['launch']['collector_envelope']['eligible'] == base['launch']['collector_envelope']['eligible']
            assert SOURCE_ALIVE_ENV not in json.dumps(row['launch'])   # nothing of it in the launch record
            assert oc_claude.fork_notice_line(row) is None

            await turn(client, host, row, 'fork job')
            await end(client, host, row, 1)
            await asyncio.sleep(0.01)                           # a new "now" would differ
            resumed = await client.acall('resume', execution_id=row['execution_id'])
            await until(lambda: ready(host, sid))
            assert resumed['fork_boundary_at'] == boundary and resumed['fork_notice']['fresh'] is False
            assert real_builder[-1]['env'][SOURCE_ALIVE_ENV] == f'{sid}|{boundary}'
            assert proof.calls == 1                             # one proof per binary

            await turn(client, host, base, 'the base goes on')
            await end(client, host, base, 1)
            await client.acall('resume', execution_id=base['execution_id'])   # a real resume stays untouched
            await until(lambda: ready(host, base['native_uuid']))
            assert SOURCE_ALIVE_ENV not in real_builder[-1]['env']
            assert 'fork_notice' not in host.state(base['native_uuid'])
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_a_binary_that_fails_its_check_keeps_todays_fork_and_warns_once(tmp_path, real_builder):  # noqa: F811
    async def scenario():
        host, serving, client = await started(tmp_path, Probe(False, 'it did not report a fork\'s own lost task'))
        try:
            base = await launch_base(client, host, tmp_path)
            await turn(client, host, base, 'base reading')
            row = await fork(client, host, base, tmp_path)      # the fork still starts
            assert SOURCE_ALIVE_ENV not in real_builder[-1]['env']
            assert row['fork_notice']['state'] == 'off' and ISO.fullmatch(row['fork_boundary_at'])
            line = oc_claude.fork_notice_line(row)
            assert line.startswith('⚠️') and 'fix off' in line and "own lost task" in line and '\n' not in line
            await turn(client, host, row, 'fork job')
            assert host.state(row['native_uuid'])['fork_first_call']['usage']
            # A notice is expected while the fix is off: the outcome check stays silent.
            host.sessions[row['native_uuid']].fork_notice_witness({'task_id': 'x'}, 'c')
            assert 'came_back' not in host.state(row['native_uuid'])['fork_notice']
            assert (await client.acall('health'))['fork_notice_proof']['ok'] is False
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_an_update_is_proved_again_and_then_the_stored_boundary_is_used(tmp_path, real_builder, monkeypatch):  # noqa: F811
    async def scenario():
        proof = Probe(False, 'no')
        host, serving, client = await started(tmp_path, proof)
        identity = ['one']
        monkeypatch.setattr('claude_headless.host.binary_identity', lambda cli: identity)
        try:
            base = await launch_base(client, host, tmp_path)
            await turn(client, host, base, 'base reading')
            row = await fork(client, host, base, tmp_path)
            sid = row['native_uuid']
            await turn(client, host, row, 'fork job')
            await end(client, host, row, 1)
            identity, proof.answer = ['two'], {'ok': True, 'reason': None}
            monkeypatch.setattr('claude_headless.host.binary_identity', lambda cli: identity)
            resumed = await client.acall('resume', execution_id=row['execution_id'])
            await until(lambda: ready(host, sid))
            assert proof.calls == 2 and resumed['fork_notice']['state'] == 'on'
            assert real_builder[-1]['env'][SOURCE_ALIVE_ENV] == f"{sid}|{row['fork_boundary_at']}"
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_a_re_fork_takes_a_new_boundary_and_a_fork_from_before_this_has_none(tmp_path, real_builder):  # noqa: F811
    async def scenario():
        host, serving, client = await started(tmp_path, Probe())
        try:
            base = await launch_base(client, host, tmp_path)
            await turn(client, host, base, 'base reading')
            row = await fork(client, host, base, tmp_path)
            sid = row['native_uuid']
            await end(client, host, row, 1)                     # ended before its first message: forked again
            await asyncio.sleep(0.01)
            again = await client.acall('resume', execution_id=row['execution_id'])
            await until(lambda: ready(host, sid))
            assert again['launch']['resume_strategy'].startswith('re-fork')
            assert again['fork_boundary_at'] > row['fork_boundary_at'] and again['fork_notice']['fresh'] is True
            assert real_builder[-1]['env'][SOURCE_ALIVE_ENV] == f"{sid}|{again['fork_boundary_at']}"

            await turn(client, host, again, 'fork job')
            await end(client, host, again, 2)
            stored = host.store.get('sessions', sid)
            stored.pop('fork_boundary_at')                      # as a fork from before this was stored
            host.store.put('sessions', sid, stored)
            resumed = await client.acall('resume', execution_id=row['execution_id'])
            await until(lambda: ready(host, sid))
            assert SOURCE_ALIVE_ENV not in real_builder[-1]['env']
            assert resumed['fork_notice']['state'] == 'no_boundary' and oc_claude.fork_notice_line(resumed) is None
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_a_notice_on_a_fixed_fork_before_its_first_input_warns_and_nothing_else_does(tmp_path, real_builder):  # noqa: F811
    async def scenario():
        host, serving, client = await started(tmp_path, Probe())
        try:
            base = await launch_base(client, host, tmp_path)
            await turn(client, host, base, 'base reading')
            row = await fork(client, host, base, tmp_path)
            sid = row['native_uuid']
            session = host.sessions[sid]
            event = {'type': 'system', 'subtype': 'task_notification', 'task_id': 'binherited', 'status': 'stopped',
                     'session_id': sid}
            session.project(event, json.dumps(event), 'c1')     # through the real frame path
            assert host.state(sid)['fork_notice']['came_back'] == 1
            line = oc_claude.fork_notice_line(host.state(sid))
            assert line.startswith('⚠️') and 'with the fix on' in line and '\n' not in line

            await turn(client, host, row, 'fork job')
            session.fork_notice_witness(event, 'c2')            # its own tasks may notify from here on
            assert host.state(sid)['fork_notice']['came_back'] == 1

            await end(client, host, row, 1)
            await client.acall('resume', execution_id=row['execution_id'])
            await until(lambda: ready(host, sid))
            host.sessions[sid].fork_notice_witness(event, 'c3')  # on a resume a notice is the fork's own, and true
            assert 'came_back' not in host.state(sid)['fork_notice']
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_a_host_with_no_probe_changes_nothing(tmp_path, real_builder):  # noqa: F811
    async def scenario():
        host, serving, client = await started(tmp_path, None)
        try:
            base = await launch_base(client, host, tmp_path)
            await turn(client, host, base, 'base reading')
            row = await fork(client, host, base, tmp_path)
            assert SOURCE_ALIVE_ENV not in real_builder[-1]['env'] and 'fork_notice' not in row
            assert oc_claude.fork_notice_line(row) is None
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_the_warning_names_the_version_and_the_reason_and_stays_quiet_otherwise():
    off = {'state': 'off', 'reason': 'because', 'claude_code_version': '9.9.9 (Claude Code)'}
    assert 'Claude Code 9.9.9 failed its check (because)' in oc_claude.fork_notice_line({'fork_notice': off})
    assert oc_claude.fork_notice_line({'fork_notice': {'state': 'on'}}) is None
    assert oc_claude.fork_notice_line({'fork_notice': {'state': 'no_boundary'}}) is None
    assert oc_claude.fork_notice_line({}) is None
