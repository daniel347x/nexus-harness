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

    def request(self, method, *, connect_wait=False, **params):
        """Client.request's one connect-wait transport option (§10.3): an explicit control passes it, never a host param."""
        assert connect_wait is True, 'an explicit operator control must opt into the connect wait'
        return self.call(method, **params)


@pytest.mark.parametrize('consumer', ['window', 'socket', 'prefix', 'view', 'launch',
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


def test_claude_records_waits_only_where_a_launch_needs_the_host(monkeypatch):
    """A Claude launch's own record read is a required caller that waits out a warm restart (§10.2); a title glance
    is one fast attempt, so no launch ever hangs on a status read."""
    host, seen = PagedHost([record(1)]), []

    def connect(**kw):
        seen.append(kw)
        return host

    monkeypatch.setattr(oc_claude, 'connect', connect)
    assert oc_launch.claude_records(None, required=True)[0] is host
    assert oc_launch.claude_records(None, required=False)[0] is host
    assert [(kw['require_seats'], kw['wait']) for kw in seen] == [(True, True), (False, False)]


def test_an_unanswerable_host_is_unknown_never_an_empty_inventory(monkeypatch):
    """A missing/refused host is UNKNOWN (§10.3), never "no Claude record exists": a live generation can outlive its
    host, so an empty set would be a false statement about Dan's sessions."""
    def absent(**kw):
        raise oc_backend.SeatError("❌ no Claude host at /x (FileNotFoundError)", oc_backend.EXIT_NO_HOST)

    monkeypatch.setattr(oc_claude, 'connect', absent)
    host, records, problem = oc_launch.claude_records(None, required=False)
    assert host is None and records is None and "no Claude host" in problem
    with pytest.raises(oc_backend.SeatError):
        oc_launch.claude_records(None, required=True)


def test_a_supplied_host_takes_the_callers_explicit_policy():
    """The read's own wait policy is explicit, not inherited from whatever policy the supplied host was built with."""
    class H:
        def __init__(self):
            self.calls = []

        def call(self, method, *, wait=None, **params):
            self.calls.append((method, wait))
            return list_view([record(1)], {**params, 'limit': 100})

    host = H()
    assert oc_launch.claude_records(host, required=False)[1]
    assert host.calls == [('list', False)]


def test_the_live_checker_asks_for_one_id_never_the_whole_inventory(monkeypatch):
    rows = [record(n) for n in range(1, 6)]
    calls = []

    class ExactHost(PagedHost):
        def call(self, method, **params):
            calls.append((method, params))
            assert method == 'list' and 'all' not in params and params.get('summary') is True
            return list_view(self.rows, {**params, 'limit': 2})

    monkeypatch.setattr(oc_claude, 'connect', lambda **kwargs: ExactHost(rows))
    checker = oc_common.claude_live_checker()
    assert checker(rows[-1]['execution_id']) and not checker(record(99)['execution_id'])
    assert checker(rows[-1]['execution_id'])  # cached: no second read for the same id
    assert [params['execution_ids'] for _, params in calls] == [[rows[-1]['execution_id']], [record(99)['execution_id']]]
