"""Default-only selection and mixed-account admissions. Fake homes/CLI/IPC only, never live auth."""
import asyncio
import json
import os
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

import oc_backend
import oc_claude
import oc_claude_accounts
from claude_headless import accounts, launch
from claude_headless.client import Client
from claude_headless.host import Host
from test_claude_accounts import native, fake_native_status
from test_claude_fork_host import real_builder, ready, turn, fork, launch_base, manager_mid_turn
from test_claude_headless_host import auth, send, teardown, until
from test_oc_claude import FakeHost, live, done_receipt, S, nosleep


@pytest.fixture(autouse=True)
def logins(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('OC_CLAUDE_HOST_SOCKET', str(tmp_path / 'not-live.sock'))
    native(tmp_path)
    extra = tmp_path / '.claude-work'
    native(tmp_path, extra, 'work@example.test')
    (tmp_path / '.claude/projects').mkdir()
    accounts._write(accounts.registry_path(), {
        'emails': {'personal': 'personal@example.test', 'work': 'work@example.test'},
        'directories': [str(extra)]})
    monkeypatch.setattr(accounts, 'auth_status', fake_native_status)
    return accounts.selected_account(), accounts.resolve_account('work')


async def start_host(tmp_path, auth_check=auth):
    host = Host(tmp_path / 'state', tmp_path / 'h.sock', auth_check=auth_check)
    # The slow-auth case deliberately leaves auth_check unset. It still uses the pipe-only
    # fixture CLI, not the installed binary whose real stdio probe would select channels.
    host.stdio_probe = None
    serving = asyncio.create_task(host.serve())
    await until(lambda: host.socket_path.exists())
    return host, serving, Client(host.socket_path)


async def fresh(client, host, tmp_path, role='worker', **kwargs):
    sid = str(uuid.uuid4())
    record = await client.acall('launch', native_uuid=sid, cwd=str(tmp_path), model='haiku',
                                effort='low', system_prompt='BASE PERSONA', role=role, **kwargs)
    await until(lambda: ready(host, sid))
    return record


def test_default_choice_never_rewrites_live_private_config_or_credentials(tmp_path, logins, monkeypatch):
    a, b = logins
    extra = tmp_path / '.claude-work'
    (tmp_path / '.claude/.oauth_refresh.lock.owner').write_text('A lock owner')
    (extra / '.oauth_refresh.lock.owner').write_text('B lock owner')
    paths = [tmp_path / '.claude.json', extra / '.claude.json',
             tmp_path / '.claude/.credentials.json', extra / '.credentials.json']
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths}
    write = accounts._write
    def only_selector(path, value):
        assert path == accounts.selector_path(), 'no private native whole-file writes in a default choice'
        return write(path, value)
    monkeypatch.setattr(accounts, '_write', only_selector)
    with accounts.transition_lock(root=tmp_path / 'state', shared=True):
        first = accounts.use_for_new_work(b, root=tmp_path / 'state')
        assert first['changed'] and first['account']['epoch'] == 1
        assert not accounts.use_for_new_work(b, root=tmp_path / 'state')['changed']
    assert accounts.use_for_new_work(a, root=tmp_path / 'state')['account']['epoch'] == 2
    assert accounts._read(accounts.selector_path())['selection_kind'] == 'default_only'
    assert 'operation_id' not in accounts._read(accounts.selector_path())
    assert all((p.read_bytes(), p.stat().st_mtime_ns) == value for p, value in before.items())
    assert (extra / 'projects').resolve() == tmp_path / '.claude/projects'
    assert (extra / '.oauth_refresh.lock.owner').read_text() == 'B lock owner'
    assert not (extra / '.oauth_refresh.lock.owner').is_symlink()


def test_concurrent_same_default_choices_are_idempotent_not_failed_link_races(tmp_path, logins):
    _, b = logins
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(lambda _: accounts.use_for_new_work(b, root=tmp_path / 'state'), range(2)))
    assert sum(r['changed'] for r in answers) == 1
    assert {r['account']['epoch'] for r in answers} == {1}
    assert accounts.selected_account()['label'] == 'work'


def test_mixed_native_owners_fresh_fork_ended_resume_and_a_b_a(tmp_path, real_builder, logins):
    async def scenario():
        host, serving, client = await start_host(tmp_path)
        try:
            old = await fresh(client, host, tmp_path)
            base = await launch_base(client, host, tmp_path)
            await turn(client, host, base, 'base reading on A')
            mid, _ = await send(client, old, 'hold')
            await until(lambda: (host.store.get('receipts', old['native_uuid'], mid) or {}).get('started'))
            pid, generation = old['pid'], old['generation']
            changed = await asyncio.wait_for(client.acall('use_account', label='work'), 2)
            assert changed['changed'] and not changed['restarted'] and changed['account']['epoch'] == 1
            assert host.sessions[old['native_uuid']].process.pid == pid
            assert not host.store.get('receipts', old['native_uuid'], mid).get('completed')
            assert host.state(old['execution_id'])['account']['label'] == 'personal'
            assert host.state(old['execution_id'])['generation'] == generation
            for role in ('worker', 'helper', 'conductor', 'Manager'):
                record = await fresh(client, host, tmp_path, role=role)
                assert record['account']['label'] == 'work'
                assert record['account']['epoch'] == 1
                assert real_builder[-1]['env']['CLAUDE_CONFIG_DIR'] == str(tmp_path / '.claude-work')
            child = await fork(client, host, base, tmp_path)
            assert child['account']['label'] == 'work' and child['forked_from'] == base['execution_id']
            assert '--fork-session' in child['launch']['argv']
            await client.acall('close_input', execution_id=base['execution_id'], generation=base['generation'])
            await until(lambda: host.state(base['execution_id'])['owner'] == 'gone')
            resumed = await client.acall('resume', execution_id=base['execution_id'])
            await until(lambda: ready(host, base['native_uuid']))
            assert resumed['native_uuid'] == base['native_uuid'] and resumed['generation'] == 2
            assert resumed['account']['label'] == 'work'
            assert len(host.store.receipts(base['native_uuid'])) == 1  # same history, no replay
            back = await client.acall('use_account', label='personal')
            assert back['account']['epoch'] == 2 and not back['restarted']
            after = await fresh(client, host, tmp_path)
            assert after['account']['label'] == 'personal' and after['account']['epoch'] == 2
            assert 'CLAUDE_CONFIG_DIR' not in real_builder[-1]['env']
            # An A frame arriving AFTER selection of B/A still belongs to the original generation.
            old_session = host.sessions[old['native_uuid']]
            frame = {'type': 'rate_limit_event', 'rate_limit_info': {'status': 'allowed'}}
            cursor = host.store.event(old_session.sid, old_session.generation, 'fixture_frame')
            old_session.project(frame, json.dumps(frame), cursor)
            assert old_session.record['last_rate_limit_account'] == old['account']
            status = await client.acall('account_status')
            assert {r['label'] for r in status['running_accounts']} == {'personal', 'work'}
            assert host.store.records('observer_recoveries') == []
            assert host.store.records('quota_checks') == []  # no forged restart/outcome notice
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_selector_change_does_not_wait_for_auth_or_redirect_queued_admissions(tmp_path, real_builder, logins, monkeypatch):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        checked = []
        async def slow_auth(account):
            checked.append(dict(account))
            if len(checked) == 1:
                entered.set()
                await release.wait()
            return await auth()
        import claude_headless.host as module
        monkeypatch.setattr(module, 'subscription_preflight', slow_auth)
        host, serving, client = await start_host(tmp_path, auth_check=None)
        first = second = None
        try:
            first = asyncio.create_task(fresh(client, host, tmp_path))
            await entered.wait()
            await asyncio.wait_for(client.acall('use_account', label='work'), 2)
            second = asyncio.create_task(fresh(client, host, tmp_path))
            await asyncio.sleep(.05)  # B captured, queued behind A's deliberately held preflight
            await asyncio.wait_for(client.acall('use_account', label='personal'), 2)
            release.set()
            a, b = await asyncio.gather(first, second)
            assert [(r['account']['label'], r['account']['epoch']) for r in (a, b)] == [('personal', 0), ('work', 1)]
            assert [r['label'] for r in checked] == ['personal', 'work']
            assert ['CLAUDE_CONFIG_DIR' in spec['env'] for spec in real_builder] == [False, True]
            assert accounts.selected_account()['epoch'] == 2
        finally:
            release.set()
            await asyncio.gather(*(t for t in (first, second) if t), return_exceptions=True)
            await teardown(host, serving)
    asyncio.run(scenario())


class AdmittingHost(FakeHost):
    def __init__(self, tmp_path, a, b, *records):
        super().__init__(tmp_path, *records)
        self.health['account_admission'] = 1
        self.selected, self.a, self.b, self.admissions = a, a, b, {}

    def m_admit_account(self, execution_id):
        key = str(uuid.uuid4())
        self.admissions[key] = dict(self.selected)
        return {'admission_id': key, 'account': dict(self.selected)}

    def m_release_account_admission(self, admission_id):
        self.admissions.pop(admission_id, None)

    def m_launch(self, native_uuid, admission_id, **kwargs):
        account = self.admissions.pop(admission_id)
        result = super().m_launch(native_uuid, **kwargs)
        self.records[result['execution_id']]['account'] = account
        return {**result, 'account': account}

    def m_resume(self, execution_id, admission_id):
        account = self.admissions.pop(admission_id)
        result = super().m_resume(execution_id)
        self.records[execution_id]['account'] = account
        return {**result, 'account': account}


def test_client_quota_and_launch_share_admission_during_default_race(tmp_path, logins, monkeypatch):
    a, b = logins
    host = AdmittingHost(tmp_path, a, b)
    checked = []
    guard = oc_claude.quota_guard
    def racing_guard(*args, **kwargs):
        checked.append(kwargs['account'])
        host.selected = b
        return guard(*args, **kwargs)
    monkeypatch.setattr(oc_claude, 'quota_guard', racing_guard)
    result = oc_claude.start(model='haiku', effort='low', system_prompt='fixture', prompt='job',
                            role='worker', cwd=str(tmp_path), host=host, settings=S(), sleep=nosleep, out=lambda _: None)
    assert checked == [a] and host.records[result['execution_id']]['account'] == a
    assert host.selected == b and not host.admissions


def frame_record(n, account, utilization, overage=False):
    return live(n, account=account, last_rate_limit_account=account, last_rate_limit_at=2_000_000_000,
                last_rate_limit_info={'status': 'allowed', 'isUsingOverage': overage,
                    'unifiedWindows': {'seven_day': {'utilization': utilization, 'resetsAt': 3_000_000_000}}})


def test_live_followup_info_wait_use_actual_a_not_default_b(tmp_path, logins, monkeypatch):
    a, b = logins
    record = frame_record(1, a, .99)
    host = AdmittingHost(tmp_path, a, b, record, frame_record(2, b, .1, overage=True))
    host.selected = b
    monkeypatch.setattr(oc_claude, 'selected_account', lambda: b)
    lines = []
    result = oc_claude.follow_up(record['execution_id'], 'more', host=host, settings=S(),
                                check_context=False, sleep=nosleep, out=lines.append)
    assert result['account'] == a and not result['resumed']
    assert any('personal' in line and '99%' in line for line in lines)
    assert any('process login: personal' in line for line in lines)
    assert not any(method == 'admit_account' for method, _ in host.calls)
    done_receipt(host, record['execution_id'])
    host.records[record['execution_id']]['pending_message_uuids'] = []
    lines.clear()
    oc_claude.info(record['execution_id'], host=host, out=lines.append)
    assert any('process login: personal' in line for line in lines)
    assert any('default for new work: work' in line for line in lines)
    generic = oc_claude._quota(host)
    assert generic.startswith('default for new work (not a process reading):') and 'work' in generic
    lines.clear()
    assert oc_claude.wait(record['execution_id'], host=host, max_s=0, out=lines.append) == 0
    assert any('99%' in line and 'personal' in line for line in lines)
    import oc_steer
    assert 'personal' in oc_steer.claude_quota(host, record) and '99%' in oc_steer.claude_quota(host, record)


def test_ended_followup_captures_b_once_for_guard_and_resume(tmp_path, logins, monkeypatch):
    a, b = logins
    record = live(1, account=a, owner='gone', state='exited', initialized=True, last_input_uuid='old')
    host = AdmittingHost(tmp_path, a, b, record)
    host.selected = b
    guard = oc_claude.quota_guard
    checked = []
    def racing_guard(*args, **kwargs):
        checked.append(kwargs['account'])
        host.selected = a
        return guard(*args, **kwargs)
    monkeypatch.setattr(oc_claude, 'quota_guard', racing_guard)
    result = oc_claude.follow_up(record['execution_id'], 'more', host=host, settings=S(),
                                check_context=False, sleep=nosleep, out=lambda _: None)
    assert checked == [b] and result['account'] == b and result['resumed']
    assert result['generation'] == 2 and not host.admissions


def test_global_cap_does_not_reset_with_default_account(tmp_path, logins):
    a, b = logins
    host = FakeHost(tmp_path, *[live(n, account=a if n % 2 else b, pending_message_uuids=['busy'])
                                for n in range(1, 6)])
    with pytest.raises(oc_backend.SeatError, match='seat cap'):
        oc_backend.quota_guard(host, role='worker', settings=S(), account=b, out=lambda _: None)


def test_cli_use_is_default_only_and_old_host_has_no_restart_fallback(tmp_path, logins, monkeypatch, capsys):
    class Connection:
        health = {'default_account_switch': 1}
        def call(self, method, **kwargs):
            assert method == 'use_account' and kwargs == {'label': 'work'}
            return {'action': 'default_only', 'restarted': False, 'account': {'label': 'work'}}
    connection = Connection()
    monkeypatch.setattr(oc_claude_accounts, 'connect', lambda **_: connection)
    assert oc_claude_accounts.main(['use', 'work', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['restarted'] is False
    connection.health = {}
    assert oc_claude_accounts.main(['use', 'work']) == 1
    assert 'activate' in capsys.readouterr().out


def test_credential_directory_override_cannot_escape_captured_account():
    env, removed = launch.sanitize_environment({'CLAUDE_SECURESTORAGE_CONFIG_DIR': '/wrong', 'PATH': '/usr/bin'})
    assert env == {'PATH': '/usr/bin'} and removed == ['CLAUDE_SECURESTORAGE_CONFIG_DIR']


@pytest.fixture
def weekly_meter(tmp_path, monkeypatch):
    """Only recorded evidence, in a private ledger. Never reads a live meter or network."""
    from usage_db_quota import SCHEMA
    path = tmp_path / 'usage.sqlite'
    monkeypatch.setenv('OC_USAGE_DB', str(path))
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)

    def reading(account, percent=40, *, age=300, reset=None, identity=None, raw=None):
        now = time.time()
        with sqlite3.connect(path) as db:
            db.execute("DELETE FROM quota_readings WHERE account=?", (account['label'],))
            db.execute("INSERT INTO quota_readings "
                "(id, provider, account, window, observed_at, sampled_at, used_percent, resets_at, age_seconds, raw) "
                "VALUES (?, 'claude', ?, 'weekly', ?, ?, ?, ?, ?, ?)",
                (str(uuid.uuid4()), account['label'], now - age, now, percent,
                 now + 3600 if reset is None else reset, age,
                 raw if raw is not None else json.dumps({'account': {
                     'identity': identity if identity is not None else account['identity']}})))
    return reading


def test_manager_fork_admission_and_launch_keep_parent_but_nested_fresh_work_keeps_default(
        tmp_path, real_builder, logins, weekly_meter, monkeypatch):
    """Exercise production Host, account admission, build_launch and client start with inert native processes."""
    async def scenario():
        host, serving, client = await start_host(tmp_path)
        try:
            manager, binding = await manager_mid_turn(client, host, tmp_path, real_builder)
            weekly_meter(logins[0], 88)
            await client.acall('use_account', label='work')
            connection = oc_backend.HostConnection(host.socket_path)
            connection.health = await client.acall('health')
            checked, lines = [], []
            monkeypatch.setattr(oc_claude, 'quota_guard', lambda *a, **kw: checked.append(kw['account']['label']))
            result = await asyncio.to_thread(oc_claude.start, model='haiku', effort='low', system_prompt=None,
                prompt='the fork job', role='worker', cwd=str(tmp_path), host=connection,
                fork_from=manager['execution_id'], fork_self_binding=binding, out=lines.append, poll=.01)
            row = host.state(result['execution_id'])
            assert checked == ['personal'] and row['account']['label'] == 'personal'
            assert connection.health['fork_login'] == 1
            assert row['fork_login']['source'] == 'parent'
            assert 'CLAUDE_CONFIG_DIR' not in real_builder[-1]['env']
            assert sum('fork login: personal' in line and '88%' in line for line in lines) == 1
            assert accounts.selected_account()['label'] == 'work'

            # A forklift runs oc.sh quick/launch from its process environment. Neither the caller's account
            # nor its parent identity can leak into these fresh admissions.
            monkeypatch.setenv('CC_CONTEXT_EXECUTION_ID', row['execution_id'])
            monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path / '.claude'))
            for role in ('worker', 'helper', 'conductor', 'Manager'):
                child = await fresh(client, host, tmp_path, role=role, parent=row['execution_id'])
                assert child['account']['label'] == 'work' and 'fork_login' not in child
                assert real_builder[-1]['env']['CLAUDE_CONFIG_DIR'] == str(tmp_path / '.claude-work')
            assert host.state(manager['execution_id'])['generation'] == manager['generation']
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


@pytest.mark.parametrize('case', ['high', 'unknown', 'stale', 'different identity', 'model'])
def test_manager_fork_room_falls_back_to_default_before_quota_check(
        tmp_path, real_builder, logins, weekly_meter, monkeypatch, case):
    async def scenario():
        host, serving, client = await start_host(tmp_path)
        try:
            manager, binding = await manager_mid_turn(client, host, tmp_path, real_builder)
            if case != 'unknown':
                weekly_meter(logins[0], 90 if case == 'high' else 40, age=7201 if case == 'stale' else 300,
                             identity='another identity' if case == 'different identity' else None)
            await client.acall('use_account', label='work')
            sid = str(uuid.uuid4())
            admission = await client.acall('admit_account', execution_id='cc-' + sid,
                fork_from=manager['execution_id'], fork_self_binding=binding,
                model='sonnet' if case == 'model' else 'haiku')
            assert admission['account']['label'] == 'work'
            assert admission['fork_login']['source'] == 'default'
            row = await client.acall('launch', native_uuid=sid, cwd=str(tmp_path),
                model='sonnet' if case == 'model' else 'haiku', effort='low', role='worker',
                fork_from=manager['execution_id'], fork_self_binding=binding, admission_id=admission['admission_id'])
            # The inert fixture always reports haiku/low; model routing is proved by the captured
            # account and launch snapshot, not by pretending that fixture can apply Sonnet.
            if case != 'model':
                await until(lambda: ready(host, sid))
            assert row['account']['label'] == 'work'
            assert real_builder[-1]['env']['CLAUDE_CONFIG_DIR'] == str(tmp_path / '.claude-work')
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


@pytest.mark.parametrize('login,expected', [('parent', 'personal'), ('default', 'work'), ('personal', 'personal')])
def test_fork_login_override_captures_once_without_switching_the_default(
        tmp_path, real_builder, logins, weekly_meter, login, expected):
    async def scenario():
        host, serving, client = await start_host(tmp_path)
        try:
            manager, binding = await manager_mid_turn(client, host, tmp_path, real_builder)
            weekly_meter(logins[0], 40 if login == 'parent' else 99)  # Explicit labels bypass affinity's margin.
            await client.acall('use_account', label='work')
            sid = str(uuid.uuid4())
            admission = await client.acall('admit_account', execution_id='cc-' + sid,
                fork_from=manager['execution_id'], fork_self_binding=binding, model='haiku', login=login)
            assert admission['account']['label'] == expected
            if login == 'personal':
                assert admission['fork_login']['reason'] == 'explicit override'
            # Selection can change after quota checks without redirecting this exact ticket.
            await client.acall('use_account', label='personal')
            row = await client.acall('launch', native_uuid=sid, cwd=str(tmp_path), model='haiku', effort='low',
                role='worker', fork_from=manager['execution_id'], fork_self_binding=binding,
                admission_id=admission['admission_id'])
            assert row['account']['label'] == expected
            assert accounts.selected_account()['label'] == 'personal'
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


@pytest.mark.parametrize('login', ['missing', 'work'])
def test_bad_explicit_login_is_refused_before_a_ticket_or_process_exists(
        tmp_path, real_builder, logins, monkeypatch, login):
    async def scenario():
        host, serving, client = await start_host(tmp_path)
        try:
            manager, binding = await manager_mid_turn(client, host, tmp_path, real_builder)
            if login == 'work':
                monkeypatch.setattr(accounts, 'auth_status', lambda directory=None: {'loggedIn': False})
            before = len(real_builder)
            sid = str(uuid.uuid4())
            from claude_headless.client import HostError
            with pytest.raises(HostError, match='not enrolled|no enrolled native Max login'):
                await client.acall('admit_account', execution_id='cc-' + sid,
                    fork_from=manager['execution_id'], fork_self_binding=binding, model='haiku', login=login)
            assert not host.account_admissions and len(real_builder) == before
            assert host.store.get('sessions', sid) is None
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


def test_ended_manager_fork_followup_keeps_own_login_with_room_then_falls_back(
        tmp_path, real_builder, logins, weekly_meter, monkeypatch):
    async def scenario():
        host, serving, client = await start_host(tmp_path)
        try:
            manager, binding = await manager_mid_turn(client, host, tmp_path, real_builder)
            weekly_meter(logins[0], 40)
            await client.acall('use_account', label='work')
            row = await fork(client, host, manager, tmp_path, fork_self_binding=binding)
            assert row['account']['label'] == 'personal' and row['fork_login']['source'] == 'parent'
            await turn(client, host, row, 'fork first turn')
            await client.acall('close_input', execution_id=row['execution_id'], generation=1)
            await until(lambda: host.state(row['execution_id'])['owner'] == 'gone')
            # A fork created by the previous host has immutable Manager provenance but no new decision field.
            legacy = host.store.get('sessions', row['native_uuid'])
            legacy.pop('fork_login')
            legacy['labels']['fork_source'] = 'manager'
            host.store.put('sessions', row['native_uuid'], legacy)
            connection = oc_backend.HostConnection(host.socket_path)
            connection.health = await client.acall('health')
            checked, lines = [], []
            monkeypatch.setattr(oc_claude, 'quota_guard', lambda *a, **kw: checked.append(kw['account']['label']))
            result = await asyncio.to_thread(oc_claude.follow_up, row['execution_id'], 'next job',
                host=connection, check_context=False, out=lines.append, poll=.01)
            assert result['resumed'] and result['account']['label'] == 'personal' and checked == ['personal']
            assert any('fork login: personal' in line for line in lines)
            await until(lambda: (host.store.get('receipts', row['native_uuid'], result['message_uuid']) or {}).get('completed'))
            await client.acall('close_input', execution_id=row['execution_id'], generation=2)
            await until(lambda: host.state(row['execution_id'])['owner'] == 'gone')
            weekly_meter(logins[0], 90)
            again = await client.acall('resume', execution_id=row['execution_id'])
            assert again['generation'] == 3 and again['account']['label'] == 'work'
            assert again['fork_login']['source'] == 'default'
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())


@pytest.mark.parametrize('percent,age,reset,raw,expected', [
    (89.99, 300, None, None, True), (90, 300, None, None, False),
    (None, 300, None, None, False), (40, 7201, None, None, False),
    (40, -60, None, None, False), (40, 300, 1, None, False),
    (40, 300, None, '[]', False), (40, 300, None, '{', False),
])
def test_recorded_fork_room_uses_real_observation_age_and_exact_identity(
        logins, weekly_meter, percent, age, reset, raw, expected):
    weekly_meter(logins[0], percent, age=age, reset=reset, raw=raw)
    assert accounts.fork_login_room(logins[0])[0] is expected


def test_new_fork_client_keeps_old_host_api_and_says_why_it_takes_default(tmp_path, logins):
    a, b = logins
    host = AdmittingHost(tmp_path, a, b)
    host.selected = b
    lines = []
    with oc_claude.account_admission(host, 'cc-' + str(uuid.uuid4()), fork_from='cc-parent',
                                   fork_self_binding='private', model='haiku', login='parent', out=lines.append) as admission:
        assert admission['account'] == b
    assert len(lines) == 1 and 'predates fork login selection' in lines[0]
    assert all(set(params) == {'execution_id'} for method, params in host.calls if method == 'admit_account')
