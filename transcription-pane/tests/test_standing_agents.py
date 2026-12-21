"""🎛️ 📥 Standing agents (standing_agents.py): each held role's seat, the engine loop, the inbox's messages.

No engine store, no oc.sh child and no systemctl run: the Room read, the engine read and the clock are
injected. The route (/api/standing-agents) is C5's.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
import inspect
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import standing_agents  # noqa: E402

CLOCK = 1800000000.0


class FakeStore:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeRoom:
    """One request's read-only Room: seats, their holder sessions, and the inbox's message pages."""

    def __init__(self, seats=None, sessions=None, messages=None, seat_error=None, message_error=None, stood_down_seats=()):
        self.seats = seats or {}
        self.sessions = sessions or {}
        self.message_pages = messages or {}
        self.seat_error = seat_error
        self.message_error = message_error
        self.stood_down_seats = set(stood_down_seats)
        self.calls = []
        self.store = FakeStore()

    def stood_down(self, row, tx=None):  # §2.2 / §5.1 / P11
        return row.get('seat') in self.stood_down_seats

    def seat(self, seat):
        self.calls.append(('seat', seat))
        if self.seat_error is not None:
            return {'ok': False, 'message': self.seat_error}
        return self.seats.get(seat, {'ok': True, 'data': {'seat': seat, 'status': 'no_holder', 'holder': None}})

    def session(self, session_id):
        self.calls.append(('session', session_id))
        return self.sessions.get(session_id, {'ok': False, 'message': 'not_found: no session row'})

    def messages(self, *, to=None, state=None, limit=None, cursor=None, created_after=None):
        self.calls.append(('messages', to, state, limit, cursor, created_after))
        if self.message_error is not None:
            return {'ok': False, 'message': self.message_error}
        pages = self.message_pages.get(state)
        if pages is None:
            return {'ok': True, 'items': [], 'has_more': False, 'next_cursor': None}
        index = int(cursor[1:]) if isinstance(cursor, str) else 0
        page = pages[index]
        more = index + 1 < len(pages)
        return {'ok': True, 'items': page, 'has_more': more, 'next_cursor': f'p{index + 1}' if more else None}


def seat(session_id=None, number=37):
    if session_id is None:
        return {'ok': True, 'data': {'seat': 'role:x', 'status': 'no_holder', 'holder': None}}
    return {'ok': True, 'data': {'seat': 'role:x', 'status': 'held', 'holder': session_id,
                                 'seat_number': number, 'engine': 'claude', 'program': None,
                                 'live_state': 'running', 'ended_by_act': False, 'purge_state': None,
                                 'seat_input': None}}


def session_row(process='alive', *, live_state='running', ended_by_act=False, purge_state=None, seat='role:inbox'):
    return {'ok': True, 'data': {'id': 'sess-1', 'socket': '[ap:0DDZHV]', 'engine': 'claude',
                                 'seat': seat, 'holds_seat': True, 'seat_number': 37,
                                 'process': process, 'live_state': live_state,
                                 'ended_by_act': ended_by_act, 'purge_state': purge_state}}


class Engine:
    def __init__(self):
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return {'ok': True, 'activeState': 'active', 'subState': 'running', 'result': 'success',
                'nRestarts': 0, 'invocationId': 'fixture'}


def owner(room, roles=('inbox', 'allocator'), engine=None):
    return standing_agents.StandingAgents(room=lambda: room, roles=roles,
                                          clock=lambda: CLOCK, engine=engine or Engine())


def test_a_held_live_seat_covers_and_an_empty_seat_is_stopped():
    room = FakeRoom(seats={'role:inbox': seat('sess-1')}, sessions={'sess-1': session_row()})
    engine = Engine()
    code, payload = owner(room, engine=engine).status()
    assert code == 200 and payload['ok'] is True and payload['readAt'] == int(CLOCK * 1000)
    inbox = payload['agents']['inbox']['status']
    assert inbox['status'] == 'covering' and inbox['session'] == 'sess-1'
    assert inbox['title'] == 'Inbox-037' and inbox['page'] == '[ap:0DDZHV]' and inbox['host'] == 'claude'
    assert inbox['holder_exists'] is True and inbox['reason'] is None
    allocator = payload['agents']['allocator']['status']
    assert allocator['status'] == 'stopped' and allocator['holder_exists'] is False
    assert payload['engine']['activeState'] == 'active' and engine.calls == 1
    assert room.store.closed is True


def test_a_stopped_stood_down_purged_or_gone_holder_is_stopped_with_its_recorded_reason():
    # §2.2 / §4.3 / §5.1 / P11: act-stopped wakes, stood-down does not wake, purged is deleted, crashed is gone.
    for row, stood, reason in (
        (session_row(live_state='stopped', ended_by_act=True, process='gone'), (), 'its holder is stopped; a message wakes it'),
        (session_row(live_state='stopped', ended_by_act=True, process='gone'), ('role:inbox',), 'its holder is stood down'),
        (session_row(live_state='stopped', ended_by_act=True, purge_state='purged', process='gone'), (), 'its holder has been deleted from disk'),
        (session_row(live_state='stopped', ended_by_act=False, process='gone'), (), 'its holder process is gone'),
    ):
        room = FakeRoom(seats={'role:inbox': seat('sess-1')}, sessions={'sess-1': row}, stood_down_seats=stood)
        reading = owner(room, roles=('inbox',)).status()[1]['agents']['inbox']['status']
        assert reading['status'] == 'stopped' and reading['reason'] == reason


def test_a_holder_whose_process_cannot_be_read_is_unknown_never_covering():
    room = FakeRoom(seats={'role:inbox': seat('sess-1')}, sessions={'sess-1': session_row(process='not known')})
    reading = owner(room, roles=('inbox',)).status()[1]['agents']['inbox']['status']
    assert reading['status'] == 'unknown' and reading['reason'] == 'its holder process could not be read'


def test_opencode_holder_passes_through_live_context_and_last_turn_outcome_without_fabricating_process():
    lc = {'state': 'measured', 'tokens': 200000, 'window': 500000, 'model': 'xai/grok-4.7'}
    lto = {'state': 'observed', 'source': 'opencode_idle', 'outcome': 'failed', 'error': {'type': 'provider.invalid-request', 'message': 'wall'}}
    row = {'ok': True, 'data': {'id': 'ses_1', 'socket': None, 'engine': 'opencode',
                                'seat': 'role:inbox', 'holds_seat': True, 'seat_number': 37,
                                'process': 'not known', 'live_state': 'running', 'ended_by_act': False, 'purge_state': None,
                                'live_context': lc, 'last_turn_outcome': lto}}
    room = FakeRoom(seats={'role:inbox': seat('ses_1')}, sessions={'ses_1': row})
    reading = owner(room, roles=('inbox',)).status()[1]['agents']['inbox']['status']
    assert reading['status'] == 'unknown' and reading['reason'] == 'its holder process could not be read'
    assert reading['live_context'] == lc
    assert reading['last_turn_outcome'] == lto


def test_a_held_seat_whose_holder_row_is_missing_is_named_not_guessed():
    room = FakeRoom(seats={'role:inbox': seat('sess-missing')})
    with pytest.raises(standing_agents.StandingError, match='Room.session'):
        owner(room, roles=('inbox',)).status()


def test_an_unreadable_seat_is_named():
    room = FakeRoom(seat_error='unknown_coverage: the store is not built')
    with pytest.raises(standing_agents.StandingError, match='Room.seat'):
        owner(room, roles=('inbox',)).status()


def test_every_status_request_reads_the_core_and_the_engine_again():
    room = FakeRoom(seats={'role:inbox': seat('sess-1')}, sessions={'sess-1': session_row()})
    engine = Engine()
    reader = owner(room, engine=engine)
    reader.status()
    reader.status()
    assert engine.calls == 2
    assert [call for call in room.calls if call[0] == 'seat'] == [
        ('seat', 'role:inbox'), ('seat', 'role:allocator'),
        ('seat', 'role:inbox'), ('seat', 'role:allocator')]


def test_an_empty_standing_role_declaration_is_refused_by_name(tmp_path, monkeypatch):
    empty = tmp_path / 'standing_roles.toml'
    empty.write_text('[role.primary]\nadopt = "manager-sessions"\n', encoding='utf-8')
    monkeypatch.setenv('OC_STANDING_ROLES', str(empty))
    with pytest.raises(standing_agents.StandingError, match='declared no held standing roles'):
        standing_agents.standing_roles()


def test_the_inbox_log_reads_the_core_messages_addressed_to_the_inbox():
    room = FakeRoom(messages={
        'waiting': [[{'id': 7, 'key': 'ask:7', 'kind': 'ask', 'state': 'waiting', 'sender': 'agent:primary',
                      'to': 'role:inbox', 'created_at': 1799999000.0, 'passed_at': None}]],
        'passed': [[{'id': 2, 'key': 'steer:2', 'kind': 'steer', 'state': 'passed', 'sender': 'agent:primary',
                     'to': 'role:inbox', 'created_at': 1799998000.0, 'passed_at': 1799998100.0}]],
    })
    code, payload = owner(room, roles=('inbox',)).inbox_log('24h')
    assert code == 200 and payload['since'] == '24h' and payload['readAt'] == int(CLOCK * 1000)
    assert [event['messageId'] for event in payload['events']] == [2, 7]
    assert [event['event'] for event in payload['events']] == ['message.passed', 'message.waiting']
    assert payload['events'][1]['summary'] == 'ask:7 (ask) waiting'
    reads = [call for call in room.calls if call[0] == 'messages']
    assert {call[1] for call in reads} == {'role:inbox'}
    assert {call[2] for call in reads} == set(standing_agents.MESSAGE_STATES)
    assert all(call[5] == CLOCK - 24 * 60 * 60 for call in reads)


def test_the_all_window_reads_without_a_time_floor_and_pages_through_the_core_cursor():
    pages = [[{'id': 1, 'key': 'a', 'kind': 'notice', 'state': 'passed', 'sender': 'x', 'to': 'role:inbox',
               'created_at': 1.0}],
             [{'id': 3, 'key': 'b', 'kind': 'notice', 'state': 'passed', 'sender': 'x', 'to': 'role:inbox',
               'created_at': 3.0}]]
    room = FakeRoom(messages={'passed': pages})
    _, payload = owner(room, roles=('inbox',)).inbox_log('all')
    assert [event['messageId'] for event in payload['events']] == [1, 3]
    reads = [call for call in room.calls if call[0] == 'messages' and call[2] == 'passed']
    assert reads[0][4] is None and reads[0][5] is None
    assert reads[1][4] == 'p1'


@pytest.mark.parametrize('since', ['1h', '', '24H', None, '0'])
def test_any_other_window_is_refused_before_any_read(since):
    room = FakeRoom()
    with pytest.raises(standing_agents.StandingError) as caught:
        owner(room, roles=('inbox',)).inbox_log(since)
    assert caught.value.code == 400 and room.calls == []


def test_an_unreadable_message_page_is_named():
    room = FakeRoom(message_error='unknown_coverage: the store is not built')
    with pytest.raises(standing_agents.StandingError, match='Room.messages'):
        owner(room, roles=('inbox',)).inbox_log('24h')


def test_the_child_runner_has_no_wall_clock_cutoff():
    assert list(inspect.signature(standing_agents.run_child).parameters) == ['argv', 'cwd']


def test_the_engine_loop_is_read_from_systemd_show(monkeypatch):
    class Done:
        returncode = 0
        stdout = ('ActiveState=active\nSubState=running\nResult=success\nNRestarts=2\n'
                  'InvocationID=abcdef\n')
        stderr = ''

    monkeypatch.setattr(standing_agents.subprocess, 'run', lambda *args, **kwargs: Done())
    assert standing_agents.engine_reading() == {
        'ok': True, 'activeState': 'active', 'subState': 'running', 'result': 'success',
        'nRestarts': 2, 'invocationId': 'abcdef'}

    def refuse(*args, **kwargs):
        raise OSError('systemctl missing')
    monkeypatch.setattr(standing_agents.subprocess, 'run', refuse)
    failed = standing_agents.engine_reading()
    assert failed['ok'] is False and 'systemctl missing' in failed['error']
