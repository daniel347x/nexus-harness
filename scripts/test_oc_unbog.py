"""oc_unbog: the operator's by-hand way to see and clear what blocks the guarded Claude host restart."""
import json

import pytest

import oc_unbog as U
from claude_headless.client import QUESTIONS, HostError
from claude_headless.errors import UNKNOWN_METHOD


class FakeClient:
    """Call-only, like the pane's launch adapter: it has no `.request`, so the shared adapter must preserve its policy.
    An older host: the question verbs are unknown (clarifications 55, 56), so the helpers take their old way."""
    def __init__(self, rows, close_ok=True, interrupt_error=None):
        self.rows, self.close_ok, self.interrupt_error, self.calls = rows, close_ok, interrupt_error, []

    def call(self, method, **params):
        if method in QUESTIONS:
            raise HostError('ValueError: unknown method', code=UNKNOWN_METHOD)
        self.calls.append((method, params))
        if method == 'list':
            return self.rows
        if method == 'health':
            return {'host_pid': 4242}
        if method == 'interrupt':
            if self.interrupt_error:
                raise RuntimeError(self.interrupt_error)
            return {'request_id': 'r-1', 'state': 'replied', 'settlement': {'settled': False}}
        if method == 'close_input':
            if not self.close_ok:
                raise RuntimeError('cannot close input with unsettled work: native retry active')
            return {'status': 'input_close_queued'}
        raise AssertionError(method)


STUCK = {'execution_id': 'cc-1', 'native_uuid': '1', 'role': 'worker', 'generation': 3, 'state': 'ready',
         'owner': 'host', 'native_session_state': 'running', 'primary_turn_open': True,
         'pending_message_uuids': ['m'], 'native_retry_active': True}
MANAGER = {'execution_id': 'cc-2', 'native_uuid': '2', 'role': 'Manager', 'generation': 1, 'state': 'ready',
           'owner': 'host', 'native_session_state': 'idle', 'last_input_at': 1.0}


def test_show_prints_the_host_pid_each_blocker_and_the_managers(monkeypatch, capsys):
    monkeypatch.setattr(U, 'partition_unsettled', lambda rows: ([(STUCK, ['native retry active'])], []))
    blocking = U.show(FakeClient([STUCK, MANAGER]))
    out = capsys.readouterr().out
    assert len(blocking) == 1
    assert 'host pid 4242' in out and 'native retry active' in out
    assert 'Manager conversations' in out and '2  ' in out


def test_interrupt_uses_the_exact_generation_and_an_authority_and_skips_unknown_ids(capsys):
    client = FakeClient([STUCK])
    U.interrupt(client, ['cc-1', 'cc-missing'])
    sent = [p for m, p in client.calls if m == 'interrupt']
    assert len(sent) == 1 and sent[0]['execution_id'] == 'cc-1' and sent[0]['generation'] == 3
    assert sent[0]['authority'] and sent[0]['cancel_queued'] is True
    assert 'cc-missing: not in the host list' in capsys.readouterr().out


def test_interrupt_prints_the_hosts_refusal_and_never_retries(capsys):
    client = FakeClient([STUCK], interrupt_error='stale generation')
    U.interrupt(client, ['cc-1'])
    assert [m for m, _ in client.calls].count('interrupt') == 1
    assert 'host refused' in capsys.readouterr().out


def test_stop_idle_prefers_the_hosts_own_close_and_refuses_a_busy_session(capsys):
    assert U.stop_idle(FakeClient([STUCK]), 'cc-1') == 0          # the host closed it: no signal at all
    assert 'no signal sent' in capsys.readouterr().out
    assert U.stop_idle(FakeClient([STUCK], close_ok=False), 'cc-1') == 3   # not idle: nothing signalled
    assert 'NOT idle' in capsys.readouterr().out
    assert U.stop_idle(FakeClient([]), 'cc-x') == 1


def test_an_explicit_control_uses_required_call_while_a_status_view_stays_fast(monkeypatch):
    """§10.3: the controls go through the one shared adapter (a real Client then waits before connect); show/watch
    are fast observers and never touch it. The fake has only `.call`, like the pane's launch adapter."""
    used = []

    def required(client, method, **params):
        used.append(method)
        return client.call(method, **params)

    monkeypatch.setattr(U, "required_call", required)
    client = FakeClient([STUCK])
    U.interrupt(client, ['cc-1'])
    # the control's own read (the question first, then this older host's list) and the control itself wait
    assert used == ['inventory', 'list', 'interrupt']
    client = FakeClient([STUCK])
    assert U.stop_idle(client, 'cc-1') == 0
    assert used == ['inventory', 'list', 'interrupt', 'inventory', 'list', 'close_input']
    U.show(FakeClient([STUCK]))
    assert used == ['inventory', 'list', 'interrupt', 'inventory', 'list', 'close_input']   # a status view stayed fast


def test_usage_without_a_verb_exits_2(capsys):
    assert U.main([]) == 2
    assert 'oc.sh unbog show' in capsys.readouterr().out


def test_json_open_count_pages_the_live_list_and_excludes_only_proved_gone(capsys):
    rows = [
        {**MANAGER, 'pid': 42, 'first_launched_at': 1},
        {**STUCK, 'pid': 42},
        {'execution_id': 'cc-unknown', 'owner': 'unknown', 'state': 'ownership_unknown'},
        {'execution_id': 'cc-draining', 'owner': 'draining', 'state': 'exited_draining'},
        {'execution_id': 'cc-collected', 'owner': 'gone', 'state': 'exited',
         'pending_message_uuids': ['stale marker']},
    ]
    class Paged:
        def __init__(self):
            self.calls = []
        def call(self, method, **params):
            self.calls.append((method, params))
            assert method == 'list' and params['live'] is True and params['summary'] is True
            assert 'all' not in params
            if params['cursor'] is None:
                return {'records': rows[:2], 'has_more': True, 'cursor': 'next'}
            assert params['cursor'] == 'next'
            return {'records': rows[2:], 'has_more': False, 'cursor': None}
    client = Paged()
    reading = U.show(client, json_output=True)
    assert reading['ok'] is True and reading['count'] == 4
    assert len(client.calls) == 2
    assert [r['execution_id'] for r in reading['sessions']] == ['cc-2', 'cc-1', 'cc-unknown', 'cc-draining']
    assert all(set(row) == {'execution_id', 'label', 'pid', 'owner'} for row in reading['sessions'])
    assert json.loads(capsys.readouterr().out) == reading


@pytest.mark.parametrize('rows', [[], [{'execution_id': 'cc-one', 'owner': 'host', 'state': 'ready'}]])
def test_json_cli_reads_only_and_returns_real_zero_or_one(monkeypatch, capsys, rows):
    client = FakeClient(rows)
    monkeypatch.setattr(U, 'Client', lambda *_: client)
    assert U.main(['show', '--json']) == 0
    reading = json.loads(capsys.readouterr().out)
    assert reading['count'] == len(rows) and reading['ok'] is True
    assert [method for method, _ in client.calls] == ['list']


@pytest.mark.parametrize('rows', [
    [{'owner': 'host'}], [{'execution_id': 'cc-one'}, {'execution_id': 'cc-one'}], ['not a record'],
])
def test_json_malformed_inventory_is_unavailable_not_a_partial_count(capsys, rows):
    reading = U.show(FakeClient(rows), json_output=True)
    assert reading['ok'] is False and 'count' not in reading
    assert json.loads(capsys.readouterr().out) == reading


def test_json_failure_never_prints_private_host_error_text(monkeypatch, capsys):
    class Down:
        def call(self, *_args, **_kwargs):
            raise OSError('PRIVATE_TOKEN from socket failure')
    monkeypatch.setattr(U, 'Client', lambda *_: Down())
    assert U.main(['show', '--json']) == 1
    text = capsys.readouterr().out
    assert 'PRIVATE_TOKEN' not in text and 'count' not in json.loads(text)


def test_show_caps_blockers_and_managers_prioritizes_active_and_expands_with_all_and_verbose(monkeypatch, capsys):
    idle_blockers = [
        ({'execution_id': f'cc-idle-{i:02d}', 'native_uuid': f'u-{i:02d}', 'role': 'worker', 'generation': 1,
          'state': 'ready', 'owner': 'host', 'native_session_state': 'idle', 'primary_turn_open': False,
          'last_input_at': 100.0 + i,
          'last_rate_limit_info': {'status': 'allowed_warning', 'rateLimitType': 'seven_day'}},
         ['native background task level is unknown'])
        for i in range(25)
    ]
    active = ({**STUCK, 'execution_id': 'cc-active-01', 'last_input_at': 50.0,
               'last_rate_limit_info': {'status': 'allowed_warning', 'rateLimitType': 'seven_day'}},
              ['native turn or required action in progress'])
    managers = [
        {'execution_id': f'cc-mgr-{i:02d}', 'native_uuid': f'mgr-uuid-{i:02d}', 'role': 'Manager', 'generation': 1,
         'state': 'ready', 'owner': 'host', 'native_session_state': 'idle', 'last_input_at': 200.0 + i}
        for i in range(8)
    ]
    all_rows = [r for r, _ in idle_blockers] + [active[0]] + managers
    monkeypatch.setattr(U, 'partition_unsettled', lambda rows: (idle_blockers + [active], []))
    monkeypatch.setattr(U, 'Client', lambda *_: FakeClient(all_rows))

    assert U.main(['show']) == 0
    compact = capsys.readouterr().out
    assert 'cc-active-01' in compact               # active turn prioritized above idle unknown-level blockers
    assert '+6 more blockers · --all' in compact   # 26 blockers -> 20 shown + 6 omitted
    assert 'allowed_warning' not in compact        # non-blocking ratelimit JSON dropped in default
    assert 'mgr-uuid-07' in compact and 'mgr-uuid-00' not in compact
    assert '+3 more managers · --all' in compact   # 8 managers -> 5 shown + 3 omitted

    assert U.main(['show', '--all']) == 0
    full = capsys.readouterr().out
    assert 'cc-idle-00' in full and 'mgr-uuid-00' in full
    assert 'more blockers' not in full and 'more managers' not in full

    assert U.main(['show', '--verbose']) == 0
    verb = capsys.readouterr().out
    assert 'allowed_warning' in verb and 'ratelimit:' in verb

    assert U.main(['show', '--bogus']) == 2
