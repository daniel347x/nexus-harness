"""Every unbounded script consumer reads the final page. Fake transports only, including controls."""
import json
import uuid

import pytest

import oc_backend
import oc_claude
import oc_claude_view
import oc_common
import oc_launch
import oc_preflight
import oc_seal
import oc_unbog
from claude_headless.host import list_view


def record(n, **extra):
    sid = str(uuid.UUID(int=n << 96))
    return {'execution_id': 'cc-' + sid, 'native_uuid': sid, 'generation': 1, 'role': 'worker',
            'owner': 'gone', 'state': 'exited', 'exit_code': 0, 'first_launched_at': n, 'labels': {},
            'socket': '[ap:SOCKET]', **extra}


class PagedHost:
    socket_path = '/no-live-host/fixture.sock'
    health = {'seat_interface': 1}

    def __init__(self, rows):
        self.rows, self.calls = rows, []

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == 'list':
            # A consumer that still requests the unpaged array fails, rather than quietly passing this test.
            assert params.get('paged') is True and params.get('all') is True
            return list_view(self.rows, {**params, 'limit': 2})
        if method == 'state':
            return next(row for row in self.rows if row['execution_id'] == params['execution_id'])
        assert method in ('interrupt', 'close_input')  # Never reach any actual process or control.
        assert params['execution_id'] == self.rows[-1]['execution_id']
        return {'request_id': 'fixture', 'state': 'accepted'}


@pytest.mark.parametrize('consumer', ['window', 'socket', 'prefix', 'live-checker', 'view', 'launch',
                                      'preflight', 'seal', 'unbog-snapshot', 'unbog-interrupt', 'unbog-stop-idle'])
def test_each_script_consumer_reaches_the_last_page(consumer, monkeypatch):
    rows = [record(n) for n in range(1, 6)]
    target = rows[-1]
    host = PagedHost(rows)
    monkeypatch.setattr(oc_claude, 'connect', lambda **kwargs: host)
    if consumer == 'window':
        target['context_windows'] = {'claude-opus-5-5': 1_000_000}
        assert oc_claude.known_window(host, 'claude-opus-5-5') == 1_000_000
    elif consumer == 'socket':
        assert oc_claude.sessions_on_socket('[ap:SOCKET]', host=host)[0]['id'] == target['execution_id']
    elif consumer == 'prefix':
        assert oc_backend.resolve_claude_id('cc-00000005', host) == target['execution_id']
    elif consumer == 'live-checker':
        checker = oc_common.claude_live_checker()
        assert checker(target['execution_id']) and not checker(record(99)['execution_id'])
    elif consumer == 'view':
        result = oc_claude_view.inventory(host)
        assert result['ok'] and target['execution_id'] in {r['id'] for r in result['sessions']}
    elif consumer == 'launch':
        assert oc_launch.claude_records(host, required=True)[1][target['execution_id']] == target
    elif consumer == 'preflight':
        target.update(native_retry_active=True, owner='host', state='ready')
        registry = [{'number': 1, 'execution': {'backend': 'claude', 'id': target['execution_id']}}]
        assert target['execution_id'] in oc_preflight.other_busy_conductors(registry, None, {}, True, {})[0][0]
    elif consumer == 'seal':
        target.update(program='[ap:PROGRM]', native_retry_active=True, owner='host', state='ready')
        _, blockers = oc_seal.claude_quiescence([], '[ap:PROGRM]', set())
        assert any(target['execution_id'] in text for text in blockers)
    elif consumer == 'unbog-snapshot':
        assert len(oc_unbog.snapshot(host)[0]) == len(rows)
    elif consumer == 'unbog-interrupt':
        oc_unbog.interrupt(host, [target['execution_id']])
        assert host.calls[-1][0] == 'interrupt'
    elif consumer == 'unbog-stop-idle':
        assert oc_unbog.stop_idle(host, target['execution_id']) == 0
        assert host.calls[-1][0] == 'close_input'
    assert sum(method == 'list' for method, _ in host.calls) == 3


def test_doorbell_main_reads_every_summary_page(monkeypatch, capsys, tmp_path):
    import oc_doorbells as doorbells
    from test_oc_doorbells import record as manager_record
    rows = [manager_record(record(n)['execution_id']) for n in range(1, 6)]
    host = PagedHost(rows)
    monkeypatch.setattr(oc_backend, 'connect', lambda *args, **kwargs: host)
    monkeypatch.setattr(doorbells, 'oc_list', lambda *args, **kwargs: [])
    monkeypatch.setattr(doorbells, 'oc_get', lambda *args, **kwargs: {})
    monkeypatch.setattr(doorbells, 'registered_waiters', lambda *args, **kwargs: [])
    assert doorbells.main(['--all'], environ={}) == 0
    assert sum(method == 'list' for method, _ in host.calls) == 3
    # All the Manager scopes, including the final page, reached the rendered inventory.
    assert rows[-1]['execution_id'] in capsys.readouterr().out
