"""Seat consumers exhaust the default-window selection, never silently all ages."""
import oc_seat


class Host:
    def __init__(self, rows, old=False):
        self.rows, self.old, self.calls = rows, old, []

    def call(self, method, **params):
        self.calls.append((method, params))
        assert method == 'list'
        assert 'all' not in params and 'window_days' not in params
        if self.old:
            return self.rows
        later = params.get('cursor') == 'later'
        return {'records': self.rows if later else [{}],
                'cursor': None if later else 'later', 'has_more': not later}


def test_fork_consumers_use_late_page_and_old_array(monkeypatch):
    monkeypatch.setattr(oc_seat.oc_backend, 'seat_busy', lambda row: row.get('primary_turn_open', False))
    monkeypatch.setattr(oc_seat.oc_claude, '_fork_input_failure',
                        lambda *a: type('Missing', (), {'is_file': lambda self: False})())
    row = {'execution_id': 'cc-fork', 'forked_from': 'cc-manager',
           'last_input_uuid': 'sent', 'first_launched_at': 1,
           'primary_turn_open': True, 'labels': {'fork_call': 'tool-late'}}
    for old in (False, True):
        host = Host([row], old)
        assert oc_seat.live_manager_forks(host, 'cc-manager') == [row]
        assert oc_seat.claimed_fork_calls(host) == {'tool-late'}
        assert len(host.calls) == (2 if old else 4)
        assert all(p['summary'] is True for _, p in host.calls)


def test_manager_subagent_holders_uses_late_full_record_page(monkeypatch):
    for old in (False, True):
        host = Host([{'execution_id': 'cc-late'}], old)
        monkeypatch.setattr(oc_seat.oc_claude, 'connect', lambda **kw: host)
        monkeypatch.setattr(oc_seat.oc_socket_wait, 'subagent_holders', lambda rows, since: (rows, since))
        rows, since = oc_seat._manager_subagents(123, None)()
        assert rows[-1]['execution_id'] == 'cc-late' and since == 123
        assert len(host.calls) == (1 if old else 2)
        assert all('summary' not in p for _, p in host.calls)
