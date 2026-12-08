"""Exact-episode CLI adapter; no production host connection."""
import oc_claude_notices as cli


class Client:
    def __init__(self):
        self.calls = []

    @staticmethod
    def _record(params):
        return {'episode_id': params.get('episode', '123'), 'status': 'deferred_by_operator',
                'due_at': None, 'message_uuid': 'retained-exact-uuid'}

    def call(self, method, **params):
        self.calls.append((method, params))
        record = self._record(params)
        return [record] if method == 'quota_checks' else {'record': record, 'display': record}



def test_exact_control_and_display(capsys, monkeypatch):
    client = Client()
    used = []

    def required(adapter, method, **params):
        used.append(method)
        return adapter.call(method, **params)

    monkeypatch.setattr(cli, "required_call", required)
    assert cli.main(['defer', '123'], client=client) == 0
    assert used == ['quota_check_control']
    assert client.calls == [('quota_check_control', {
        'episode': '123', 'action': 'defer', 'authority': 'operator CLI: defer episode 123'})]
    assert 'NOT ARMED' in capsys.readouterr().out
    assert cli.main(['cancel', '123', '--authority', 'Dan requested', '--json'], client=client) == 0
    assert client.calls[-1][1]['authority'] == 'Dan requested'


def test_list_never_controls_or_sends(capsys, monkeypatch):
    client = Client()
    used = []
    monkeypatch.setattr(cli, "required_call", lambda adapter, method, **params: used.append(method))
    assert cli.main(['list'], client=client) == 0
    assert used == []                                    # a list is a fast read, never the required adapter
    assert client.calls == [('quota_checks', {})]
    out = capsys.readouterr().out
    assert out == 'No pending or armed recovery-notice episodes.\n+1 more historical · --all\n'
    assert cli.main(['list', '--all'], client=client) == 0
    assert 'NOT ARMED' in capsys.readouterr().out


def test_list_shows_only_pending_and_armed_by_default_and_preserves_json(capsys):
    import json

    rows = [
        {'episode_id': 'ep-armed', 'status': 'scheduled', 'due_at': 1800000100.0, 'message_uuid': 'u1'},
        {'episode_id': 'ep-prob', 'status': 'delivery_problem', 'due_at': 1800000200.0, 'message_uuid': 'u2'},
        {'episode_id': 'ep-sent', 'status': 'sent', 'due_at': 1799000000.0, 'message_uuid': 'u3'},
        {'episode_id': 'ep-sub', 'status': 'submitted', 'due_at': None, 'message_uuid': 'u4'},
        {'episode_id': 'ep-def', 'status': 'deferred_by_operator', 'due_at': None, 'message_uuid': 'u5'},
        {'episode_id': 'ep-stub', 'status': 'pending_switch', 'due_at': None, 'message_uuid': 'u6'},
    ]

    class ListClient:
        def call(self, method, **params):
            assert method == 'quota_checks'
            return rows

    assert cli.main(['list'], client=ListClient()) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3
    assert lines[0].startswith('ep-armed: scheduled; due_at=1800000100.0')
    assert lines[1].startswith('ep-prob: delivery_problem; due_at=1800000200.0')
    assert lines[2] == '+4 more historical · --all'

    assert cli.main(['list', '--all'], client=ListClient()) == 0
    out_all = capsys.readouterr().out
    assert len(out_all.splitlines()) == 6 and 'ep-sent' in out_all and 'ep-stub' in out_all

    assert cli.main(['list', '--json'], client=ListClient()) == 0
    assert json.loads(capsys.readouterr().out) == rows
