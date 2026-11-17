"""The post-switch Conductor notice: a real throwaway Host with the inert fixture CLI, synthetic stores and
injected resolvers; never a live login, host, Workflowy or OpenCode."""
import asyncio
import uuid

import pytest

from claude_headless import conductor_notice
from claude_headless.conductor_notice import EXPIRY, ConductorNotices, compose, stage
from claude_headless.observer_recovery import ObserverRecovery
from claude_headless.restart_state import envelope, finalize_service, stage_episode
from claude_headless.store import Store
from test_claude_headless_restart import wit
from test_claude_headless_supervision import cleanup, setup
from test_claude_headless_host import until
from test_claude_observer_recovery import observation
from test_claude_quota_halt import input_lines


OLD = {'label': 'personal', 'config_dir': None, 'identity': 'old-id', 'epoch': 7}
NEW = {'label': 'work', 'config_dir': None, 'identity': 'work-id', 'epoch': 8}


def switch(store, operation, rows, *, kind='account_switch', mode=None, direction='continue_destination'):
    """An admitted switch with its observations and verified service, as the finalizer leaves it."""
    owner = ObserverRecovery(store)
    request = {'kind': kind, 'account': 'work' if kind == 'account_switch' else None, 'close_idle': True,
               'namespace': {'state_root': str(store.root), 'socket_path': str(store.root / 'fixture.sock')},
               'manager': {'policy': 'current'}, 'notify': False, **({'mode': mode} if mode else {})}
    recipe = {'episode_id': 'observer-switch:' + operation, 'old_host': {'host_pid': 4242, 'process_witness': wit(4242)},
              'old_selector': {'present': True, 'value': {}, 'account': OLD}}
    owner.admit_transition(operation, request, recipe)
    stage_episode(store, operation, recipe['episode_id'])
    owner.update(operation, rows)
    owner.transition_update(operation, fields={
        'direction': direction, 'host_stop_intended': True, 'old_host_exit_observed': True,
        'start_account': NEW, 'start_token': 'attempt',
        'candidate': {'host_pid': 5151, 'process_witness': wit(5151), 'account': NEW, 'start_token': 'attempt'}})
    return owner


def finalize(store, operation):
    health = {'host_pid': 5151, 'process_witness': wit(5151), 'state_root': str(store.root),
              'socket_path': str(store.root / 'fixture.sock')}
    return finalize_service(store, operation, health, {'account': NEW}, lambda pid: wit(pid), source='fixture health')


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / 'state')
    yield store
    store.db.close()


def own_wait(session, program='[ap:PROG1]', oid='own'):
    row = observation(oid, program=program, session=session, parent=None, role='conductor',
                      target={'backend': 'opencode', 'session': 'ses_worker'})
    row['purpose'] = 'Wait in background for the quick worker to finish'
    return row


def test_only_a_switch_that_reached_its_destination_stages_one_notice_per_program(store):
    rows = [own_wait('cc-conductor'), observation('helper', target={'backend': 'claude', 'session': 'cc-h'}),
            observation('other', program='[ap:PROG2]', session='cc-worker2', parent=None, role='worker'),
            observation('manager', program=None, session='cc-manager', parent=None, role='Manager')]
    switch(store, 'op-ok', rows)
    record = finalize(store, 'op-ok')
    assert set(record['conductor_notices']) == {'[ap:PROG1]', '[ap:PROG2]'}  # never the Manager's own wait
    assert {entry['status'] for entry in record['conductor_notices'].values()} == {'due'}
    staged = record['conductor_notices']['[ap:PROG1]']['staged_at']
    # A replayed finalizer (bound-host probe, recover) never resets or re-stages a notice.
    again = finalize(store, 'op-ok')
    assert again['conductor_notices']['[ap:PROG1]']['staged_at'] == staged
    status = envelope(again)['conductor_notices']['[ap:PROG2]']
    assert status['status'] == 'due' and status['message_id'] is None
    # The Manager's index says the Conductors are told directly, and what stays the Manager's.
    text = ObserverRecovery(store).notice_text('op-ok')
    assert "Each affected program's current Conductor (2) gets its own notice" in text
    for operation, options in (('op-restored', {'direction': 'restore_old'}), ('op-warm', {'mode': 'warm'}),
                               ('op-restart', {'kind': 'restart'})):
        switch(store, operation, rows, **options)
        record = finalize(store, operation)
        assert not record.get('conductor_notices'), operation
        assert 'gets its own notice' not in ObserverRecovery(store).notice_text(operation)


def test_a_staging_failure_never_fails_the_finalizer_or_the_manager_notice(store, monkeypatch):
    switch(store, 'op', [own_wait('cc-conductor')])
    def broken(*args):
        raise RuntimeError('synthetic staging failure')
    monkeypatch.setattr(conductor_notice, 'stage', broken)
    record = finalize(store, 'op')
    assert record['transition']['service']['state'] == 'ready' and not record.get('conductor_notices')
    assert record['facts']['conductor_notice_problem'] == 'RuntimeError: synthetic staging failure'
    assert store.get('quota_checks', '', 'observer-switch:op')['status'] == 'scheduled'


def test_compose_names_the_waits_and_says_nothing_else_wakes_it(store):
    rows = [own_wait('cc-conductor'),
            observation('helper', session='cc-helper', target={'socket': '[ap:WORKSOCKET]'}, status='raced_completion')]
    switch(store, 'op', rows)
    record = finalize(store, 'op')
    text = compose(record, '[ap:PROG1]', {'backend': 'claude', 'session': 'cc-conductor'})
    assert text.startswith('🔁 ACCOUNT SWITCH NOTICE from the Claude host') and 'not Dan' in text.splitlines()[0]
    assert 'to the `work` login' in text and 'ended 2 background waits in [ap:PROG1]' in text
    assert '- cc-conductor (you): "Wait in background for the quick worker to finish": waiting on ses_worker; ended' in text
    assert '- cc-helper (helper)' in text and 'waiting on socket [ap:WORKSOCKET]' in text and 'read its result' in text
    assert 'Nothing else will wake you' in text and 'keep your halt' in text
    assert text.endswith('bash scripts/claude_restart.sh --status op')


def test_an_idle_claude_conductor_gets_exactly_one_notice_as_its_next_turn(tmp_path):
    async def scenario():
        host, conductor, clock = await setup(tmp_path, role='conductor')
        eid = conductor.record['execution_id']
        resolved = []
        def resolve(program):
            resolved.append(program)
            return eid, 7
        host.supervisor.conductor_notices.resolve = resolve
        try:
            switch(host.store, 'op', [own_wait(eid)])
            finalize(host.store, 'op')
            # Through the supervisor's own tick, as the live host runs it.
            await host.supervisor.tick()
            await asyncio.gather(*host.supervisor.conductor_notices.tasks.values())
            [line] = input_lines(host, conductor.sid)
            assert line['message']['content'].startswith('🔁 ACCOUNT SWITCH NOTICE')
            entry = host.store.get('observer_recoveries', '', 'op')['conductor_notices']['[ap:PROG1]']
            assert entry['status'] == 'sent' and entry['recipient'] == {'status': 'resolved', 'backend': 'claude',
                                                                        'session': eid, 'number': 7}
            assert host.store.get('receipts', conductor.sid, entry['message_id'])['submitted'] == entry['text']
            for _ in range(3):
                clock[0] += 60
                await host.supervisor.tick()
                await asyncio.gather(*host.supervisor.conductor_notices.tasks.values())
            assert len(input_lines(host, conductor.sid)) == 1 and resolved == ['[ap:PROG1]']
        finally:
            await cleanup(host)
    asyncio.run(scenario())


def test_an_ended_conductor_is_resumed_on_the_new_login_then_notified_once(tmp_path):
    async def scenario():
        host, conductor, clock = await setup(tmp_path, role='conductor')
        eid = conductor.record['execution_id']
        try:
            await host.dispatch({'method': 'close_input', 'params': {'execution_id': eid, 'generation': 1}})
            await until(lambda: conductor.record.get('owner') == 'gone')
            switch(host.store, 'op', [own_wait(eid)])
            finalize(host.store, 'op')
            notices = ConductorNotices(host, lambda: clock[0], resolve=lambda program: eid)
            await notices.advance('op', '[ap:PROG1]')
            entry = host.store.get('observer_recoveries', '', 'op')['conductor_notices']['[ap:PROG1]']
            assert entry['status'] == 'sending' and 'resumed the same conversation' in entry['problem']
            assert host.state(eid)['generation'] == 2  # one resume, same conversation
            resumed = host.sessions[conductor.sid]
            await until(lambda: resumed.record.get('initialized') and not resumed.record.get('setting_control_pending'))
            await notices.advance('op', '[ap:PROG1]')
            await notices.advance('op', '[ap:PROG1]')
            [line] = input_lines(host, conductor.sid, 2)
            assert 'ACCOUNT SWITCH NOTICE' in line['message']['content']
            assert host.state(eid)['generation'] == 2 and input_lines(host, conductor.sid, 1) == []
            assert host.store.get('observer_recoveries', '', 'op')['conductor_notices']['[ap:PROG1]']['status'] == 'sent'
        finally:
            await cleanup(host)
    asyncio.run(scenario())


def test_a_lost_send_reply_reconciles_the_exact_receipt_and_never_resends(tmp_path):
    async def scenario():
        host, conductor, clock = await setup(tmp_path, role='conductor')
        eid = conductor.record['execution_id']
        try:
            switch(host.store, 'op', [own_wait(eid)])
            finalize(host.store, 'op')
            notices = ConductorNotices(host, lambda: clock[0], resolve=lambda program: eid)
            send = conductor.send
            async def lost(*args, **kwargs):
                await send(*args, **kwargs)
                raise ConnectionError('admitted, reply lost')
            conductor.send = lost
            await notices.advance('op', '[ap:PROG1]')
            entry = host.store.get('observer_recoveries', '', 'op')['conductor_notices']['[ap:PROG1]']
            assert entry['status'] == 'sending' and 'reply lost' in entry['problem']
            conductor.send = send
            await notices.advance('op', '[ap:PROG1]')
            assert host.store.get('observer_recoveries', '', 'op')['conductor_notices']['[ap:PROG1]']['status'] == 'sent'
            assert len(input_lines(host, conductor.sid)) == 1
        finally:
            await cleanup(host)
    asyncio.run(scenario())


@pytest.mark.parametrize('case', ['manager', 'old_login'])
def test_never_a_manager_and_never_a_generation_on_the_old_login(tmp_path, case):
    async def scenario():
        host, session, clock = await setup(tmp_path, role='Manager' if case == 'manager' else 'conductor')
        eid = session.record['execution_id']
        try:
            if case == 'old_login':
                session.record['account'] = dict(OLD)  # still running on the login the switch left
            switch(host.store, 'op', [own_wait(eid)])
            finalize(host.store, 'op')
            notices = ConductorNotices(host, lambda: clock[0], resolve=lambda program: eid)
            for _ in range(2):
                await notices.advance('op', '[ap:PROG1]')
            entry = host.store.get('observer_recoveries', '', 'op')['conductor_notices']['[ap:PROG1]']
            if case == 'manager':
                assert entry['status'] == 'refused' and entry['message_id'] is None
            else:
                assert entry['status'] == 'sending' and 'still on the login the switch left' in entry['problem']
            assert input_lines(host, session.sid) == []
        finally:
            await cleanup(host)
    asyncio.run(scenario())


class FakeOpenCode:
    def __init__(self, replies):
        self.replies, self.prompts, self.lookups = list(replies), [], []

    def prompt(self, sid, text, delivery=None, id=None, metadata=None):
        self.prompts.append((sid, delivery, id))
        self.metadata = metadata                    # the notice's send stamp (kind restart, from the host)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply(id) if callable(reply) else reply

    def evidence(self, sid, mid):
        self.lookups.append(mid)
        return 'missing', None


def test_an_opencode_conductor_gets_one_prompt_under_one_retained_id(store):
    async def scenario():
        switch(store, 'op', [observation('worker', session='cc-worker', parent=None, role='worker')])
        staged = finalize(store, 'op')['conductor_notices']['[ap:PROG1]']['staged_at']
        host = type('Host', (), {'store': store, 'sessions': {}})()
        opencode = FakeOpenCode([OSError('refused'), lambda mid: (200, {'id': mid})])
        notices = ConductorNotices(host, lambda: staged + 60, resolve=lambda program: ('ses_conductor', 3),
                                   opencode=opencode)
        await notices.advance('op', '[ap:PROG1]')
        await notices.advance('op', '[ap:PROG1]')
        entry = store.get('observer_recoveries', '', 'op')['conductor_notices']['[ap:PROG1]']
        assert entry['status'] == 'sent' and entry['recipient']['backend'] == 'opencode'
        assert [p[2] for p in opencode.prompts] == [entry['message_id']] * 2 and entry['message_id'].startswith('msg_')
        assert {p[1] for p in opencode.prompts} == {'steer'} and opencode.lookups == [entry['message_id']]
        assert '- cc-worker (worker)' in entry['text']
        await notices.advance('op', '[ap:PROG1]')
        assert len(opencode.prompts) == 2
    asyncio.run(scenario())


def test_an_unresolvable_program_is_retried_then_expires_never_sent_late(store):
    async def scenario():
        switch(store, 'op', [own_wait('cc-conductor')])
        finalize(store, 'op')
        clock = [store.get('observer_recoveries', '', 'op')['conductor_notices']['[ap:PROG1]']['staged_at']]
        host = type('Host', (), {'store': store, 'sessions': {}})()
        notices = ConductorNotices(host, lambda: clock[0], resolve=lambda program: None)
        await notices.advance('op', '[ap:PROG1]')
        entry = store.get('observer_recoveries', '', 'op')['conductor_notices']['[ap:PROG1]']
        assert entry['status'] == 'due' and entry['attempts'] == 1 and 'No current Conductor' in entry['problem']
        assert entry['next_attempt_at'] == clock[0] + conductor_notice.RETRY
        clock[0] += EXPIRY + 1
        await notices.advance('op', '[ap:PROG1]')
        assert store.get('observer_recoveries', '', 'op')['conductor_notices']['[ap:PROG1]']['status'] == 'expired'
    asyncio.run(scenario())
