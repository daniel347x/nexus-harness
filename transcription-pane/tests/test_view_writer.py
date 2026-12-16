"""View's writing-conversation lookup: structural ancestry, Room's recorded facts, the one OpenCode reader.

Every source here is a test-named double or an injected Room; nothing opens a live store, host or archive unless the
test builds one in tmp_path.
"""
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent / 'scripts')]
from view_writer import RoomWriterSources, ancestors, resolve_writer, writing_call
from opencode_conversation import Message, build_rows

SID = 'ses_e58959c18ffesBEoIZ6wwKXAbS'
CC = 'cc-11111111-1111-4111-8111-111111111111'
NODE = {'uuid': 'fcbfb122-bd40-40f6-9088-c1184ea784b3', 'handle': '[ap:G47T06]', 'name': '[ap:G47T06] Report'}


def chain(*names):
    return '\n\n'.join('#' * (i + 1) + ' • ' + name + '\n`' + f'{i + 1:08x}-1111-4111-8111-111111111111`'
                        for i, name in enumerate(names))


class Client:
    def __init__(self, markdown, created=15):
        self.markdown, self.created, self.calls = markdown, created, []

    def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if (family, verb) == ('node', 'ancestors'):
            assert params['uuids'] == 'every-level'
            return self.markdown
        if (family, verb) == ('anchor', 'point.read'):
            assert params['size_only'] is True
            return f'created {self.created} · modified 100 · 01234567'
        pytest.fail('unexpected daemon call ' + str((family, verb, params)))


class Sources:
    """The lookup's own methods, doubled: which ancestor has a socket, which is a program, who holds the seats."""

    def __init__(self, sockets=None, writes=None, programs=(), owner=None, primary=None):
        self.sockets, self.writes, self.programs = sockets or {}, writes or {}, set(programs)
        self.owner, self.primary, self.visited, self.warnings = owner, primary, [], []

    def sessions_for_socket(self, handle):
        self.visited.append(handle)
        return self.sockets.get(handle, [])[:]

    def program_handles(self, handles):
        return self.programs & set(handles)

    def program_owner(self, handle):
        return self.owner if handle in self.programs else None

    def primary_manager(self):
        return self.primary

    def candidate(self, sid, row=None):
        return seat(sid, 10 if sid == SID else 20)

    def writing(self, candidate, node):
        return self.writes.get(candidate['id'], [])

    def turn(self, candidate, write):
        return {'session': {'descriptor': {'identity': candidate['id']}}, 'seq': 1, 'readOnly': True}, 'writing-call' if write else 'newest-row'


def seat(sid=SID, created=10, backend='opencode', **extra):
    return {'id': sid, 'backend': backend, 'created': created, 'title': sid, **extra}


# ------------------------------------------------------------------------------------------------ the structural read

def test_the_ancestry_is_structural_its_own_ap_then_nearest_first():
    nodes = ancestors(chain('🗡️ Workflowy Root', '[ap:ROOT01] Program', '[ap:G47T06] Report'))
    assert [n['handle'] for n in nodes] == ['[ap:G47T06]', '[ap:ROOT01]', '00000001-1111-4111-8111-111111111111']
    assert nodes[-1]['name'] == '🗡️ Workflowy Root'


@pytest.mark.parametrize('marker', ['•', '⦁', '⦿', ''])
def test_f2_bullet_variants(marker):
    assert ancestors('# ' + marker + ' [ap:SOCKET] title\n`11111111-1111-4111-8111-111111111111`')[0]['handle'] == '[ap:SOCKET]'


@pytest.mark.parametrize('text', ['', '# missing UUID', '# fake\n`11111111`', '# root\nplain prose\n`11111111-1111-4111-8111-111111111111`'])
def test_unreadable_chain_never_guesses(text):
    with pytest.raises(ValueError):
        ancestors(text)


@pytest.mark.parametrize('title', ['⚡ QUICK', '⚖️ Dispatch', '✍️ Prompt', '🔧 Helper', '📨 Steer', 'Manager-Session-254 ⚓', 'Plain title'])
def test_a_socket_ancestor_is_decided_by_room_not_by_its_title(title):
    sources = Sources({'[ap:SOCKET]': [seat()]})
    result = resolve_writer('[ap:LEAF01]', Client(chain('Root', '[ap:SOCKET] ' + title, '[ap:LEAF01] Report')), sources)
    assert result['found'] and result['via'] == 'socket' and result['chosen']['id'] == SID
    assert sources.visited == ['[ap:LEAF01]', '[ap:SOCKET]']


def test_the_ap_itself_a_socket_and_the_nearest_socket_wins():
    sources = Sources({'[ap:3OXL1Q]': [seat(CC, backend='claude')], '[ap:G47T06]': [seat()]})
    result = resolve_writer('[ap:3OXL1Q]', Client(chain('Root', '[ap:G47T06] Report', '[ap:3OXL1Q] leaf')), sources)
    assert result['chosen']['id'] == CC and sources.visited == ['[ap:3OXL1Q]']


def test_a_program_ancestor_is_room_program_plus_its_lead_seat_holder():
    sources = Sources(programs={'[ap:PROG01]'}, owner=seat(SID))
    result = resolve_writer('[ap:LEAF01]', Client(chain('Root', '[ap:PROG01] Program', '[ap:LEAF01] Report')), sources)
    assert result['via'] == 'program' and result['chosen']['id'] == SID and not result['ambiguous']
    assert result['owner']['handle'] == '[ap:PROG01]'
    assert result['turn']['readOnly'] and result['rule'] == "the program's lead seat holder"


def test_a_manager_dock_is_the_primary_seat_whose_recorded_socket_is_this_ancestry():
    primary = seat(SID, socket='[ap:MGR254]')
    sources = Sources(primary=primary)
    result = resolve_writer('[ap:LEAF01]', Client(chain('Root', '[ap:MGR254] Manager-Session-254', '[ap:LEAF01] hand-written')), sources)
    assert result['via'] == 'manager' and result['found'] and result['chosen']['id'] == SID
    assert result['owner']['handle'] == '[ap:MGR254]'


def test_a_mentioned_manager_number_with_no_recorded_primary_socket_is_quiet_not_found():
    sources = Sources(primary=seat(SID, socket='[ap:OTHER01]'))
    result = resolve_writer('[ap:LEAF01]', Client(chain('Root', '[ap:MGR254] Manager-Session-254', '[ap:LEAF01] hand-written')), sources)
    assert result['found'] is False and result['via'] is None and result['candidates'] == []
    assert result['message'] == 'No writing conversation found for [ap:LEAF01].'


def test_multiple_socket_seats_prefer_newest_proved_write_else_newest_and_disclose_ambiguity():
    older, newer = seat(SID, 10), seat('ses_newer123', 20)
    sources = Sources({'[ap:G47T06]': [newer, older]}, {SID: [{'key': 'k', 'call': 'c', 'writtenAt': 30}]})
    result = resolve_writer('[ap:3OXL1Q]', Client(chain('Root', '[ap:G47T06] Report', '[ap:3OXL1Q] leaf')), sources)
    assert result['chosen'] == older and result['ambiguous'] and 'Several candidate' in result['message']
    sources.writes = {}
    assert resolve_writer('[ap:3OXL1Q]', Client(chain('Root', '[ap:G47T06] Report', '[ap:3OXL1Q] leaf')), sources)['chosen'] == newer


def test_candidate_and_call_cap_discloses_every_omission_and_deduplicates_bindings():
    rows = [seat('ses_candidate%03d' % i, 100 - i) for i in range(55)]
    sources = Sources({'[ap:G47T06]': rows + [rows[0]]})
    result = resolve_writer('[ap:3OXL1Q]', Client(chain('Root', '[ap:G47T06] Report', '[ap:3OXL1Q] leaf')), sources)
    assert len(result['candidates']) == 50 and result['omittedCandidates'] == 5
    assert [c['id'] for c in result['candidates']] == [r['id'] for r in rows[:50]]
    calls = [{'key': 'key-' + str(i), 'call': 'call-' + str(i), 'writtenAt': 100 - i} for i in range(80)]
    sources = Sources({'[ap:G47T06]': [seat()]}, {SID: calls})
    result = resolve_writer('[ap:3OXL1Q]', Client(chain('Root', '[ap:G47T06] Report', '[ap:3OXL1Q] leaf')), sources)
    assert result['turn'] and len(result['candidates'][0]['calls']) == 49
    assert result['candidates'][0]['callCount'] == 80 and result['omittedCalls'] == 31


def test_a_pick_opens_the_chosen_conversation_or_the_exact_writing_call():
    calls = [{'key': 'new', 'call': 'c2', 'writtenAt': 40}, {'key': 'old', 'call': 'c1', 'writtenAt': 30}]
    sources = Sources({'[ap:G47T06]': [seat('ses_newer123', 20), seat()]}, {SID: calls})
    sources.turn = Mock(wraps=sources.turn)
    result = resolve_writer('[ap:3OXL1Q]', Client(chain('Root', '[ap:G47T06] Report', '[ap:3OXL1Q] leaf')), sources)
    assert result['found'] and result['ambiguous'] and result['turn'] is None
    sources.turn.assert_not_called()
    picked = resolve_writer('[ap:3OXL1Q]', Client(chain('Root', '[ap:G47T06] Report', '[ap:3OXL1Q] leaf')), sources, candidate_id=SID, call_key='old')
    assert picked['position'] == 'writing-call'
    sources.turn.assert_called_with(picked['chosen'], calls[1])
    for candidate, key in [('not-a-candidate', None), (SID, 'not-a-writing-call')]:
        absent = resolve_writer('[ap:3OXL1Q]', Client(chain('Root', '[ap:G47T06] Report', '[ap:3OXL1Q] leaf')), sources,
                                candidate_id=candidate, call_key=key)
        assert absent['turn'] is None and 'no longer' in absent['message']


def test_an_unreadable_optional_history_keeps_the_owner_and_a_quiet_newest_row():
    sources = Sources({'[ap:G47T06]': [seat()]})
    sources.writing = Mock(side_effect=RuntimeError('unavailable'))
    result = resolve_writer('[ap:3OXL1Q]', Client(chain('Root', '[ap:G47T06] Report', '[ap:3OXL1Q] leaf')), sources)
    assert result['found'] and result['position'] == 'newest-row'


# ------------------------------------------------------------------------------------------------ Room's own facts

class FakeRoom:
    """A Room double: the exact methods RoomWriterSources calls, answering Room's envelope shape."""

    def __init__(self, sessions=None, sockets=None, programs=None, seats=None):
        self.sessions, self.sockets, self.programs, self.seats = sessions or {}, sockets or {}, programs or {}, seats or {}

    def open_sessions(self, *, socket):
        items = [self.sessions[sid] for sid in self.sockets.get(socket, [])]
        return {'ok': True, 'items': items}

    def program(self, handle, *, live=True):
        assert live is False, 'a title read asks for no live engine read'
        return {'ok': True, 'data': self.programs[handle]} if handle in self.programs else {'ok': False, 'code': 'not_found', 'message': 'nope'}

    def seat(self, name, **kwargs):
        holder = self.seats.get(name)
        return {'ok': True, 'data': {'seat': name, 'status': 'held' if holder else 'no_holder', 'holder': holder or None}}

    def session(self, sid, *, live=True):
        assert live is False
        return {'ok': True, 'data': self.sessions[sid]} if sid in self.sessions else {'ok': False, 'code': 'not_found', 'message': 'nope'}


def row(sid, engine='opencode', socket=None, label=None, started=1000.0):
    return {'id': sid, 'engine': engine, 'socket': socket, 'label': label, 'started_at': started}


def test_room_answers_every_identity_without_an_engine_prefix_or_title_rule():
    room = FakeRoom(sessions={SID: row(SID, 'opencode', '[ap:SOCKET]', 'worker', 1_700_000_000.0),
                              CC: row(CC, 'claude', '[ap:PROG01]', 'lead', 1_700_000_100.0)},
                    sockets={'[ap:SOCKET]': [SID]},
                    programs={'[ap:PROG01]': {'id': '[ap:PROG01]', 'title': '[ap:PROG01] Program'}},
                    seats={'program:[ap:PROG01]': CC})
    sources = RoomWriterSources(room=room)
    assert sources.sessions_for_socket('[ap:SOCKET]')[0] == {'backend': 'opencode', 'id': SID, 'socket': '[ap:SOCKET]',
                                                              'title': 'worker', 'created': 1_700_000_000.0}
    assert sources.program_handles(['[ap:SOCKET]', '[ap:PROG01]']) == {'[ap:PROG01]'}
    assert sources.program_owner('[ap:PROG01]')['id'] == CC
    assert sources.primary_manager() is None


def test_a_session_whose_engine_is_not_recorded_is_a_loud_refusal():
    room = FakeRoom(sessions={SID: row(SID, None)}, sockets={'[ap:SOCKET]': [SID]})
    with pytest.raises(RuntimeError, match='recorded engine'):
        RoomWriterSources(room=room).sessions_for_socket('[ap:SOCKET]')


def test_a_history_copy_is_the_recorded_archived_flag_not_a_live_error():
    class Archive:
        def sessions(self, keys):
            return {'claude': [], 'antigravity': [],
                    'opencode': [{'archived': {'key': keys[0]}, 'sessionRef': 'h_1', 'scopes': [{'scopeRef': 'h_2'}]}]}

        def events(self, key):
            return {'events': [{'seq': 3, 'uuid': 'row-3'}]}

    room = FakeRoom(sessions={SID: row(SID)}, sockets={'[ap:SOCKET]': [SID]})
    sources = RoomWriterSources(room=room, archive=Archive())
    candidate = sources.sessions_for_socket('[ap:SOCKET]')[0]
    assert candidate['archived'] is True
    turn, position = sources.turn(candidate, None)
    descriptor = turn['session']['descriptor']
    assert descriptor == {'backend': 'history', 'identity': 'history:opencode:' + SID, 'key': 'opencode:' + SID,
                          'sessionRef': 'h_1', 'scopeRef': 'h_2', 'scopeLabel': 'main', 'title': SID}
    assert (turn['seq'], turn['uuid'], position) == (3, 'row-3', 'newest-row')
    assert turn['readOnly']


# ------------------------------------------------------------------------------------------------ writing evidence

def tool(verb='append_note', handle='[ap:G47T06]', name='workflowy_node', status='completed', **extra):
    return {'type': 'tool', 'id': 'call_1', 'name': name, 'state': {'status': status, 'input': {'verb': verb, 'params': {'node_handle': handle, 'text': '## Result'}}, **extra}}


def message(*parts, at=30, mid='msg_write'):
    return {'id': mid, 'type': 'assistant', 'sessionID': SID, 'time': {'created': at * 1000, 'completed': at * 1000 + 1}, 'finish': 'stop', 'content': list(parts)}


@pytest.mark.parametrize('handle', ['[ap:G47T06]', NODE['uuid'], NODE['uuid'][:8]])
def test_writing_call_accepts_exact_target_spellings_and_skips_reads_failures_mentions_and_copied_history(handle):
    calls = [message(tool(handle=handle)), message(tool('read'), at=31), message(tool(status='error'), at=32),
             message(tool(handle='[ap:OTHER1]', content=[{'type': 'text', 'text': '[ap:G47T06]'}]), at=33),
             message(tool(), at=1)]
    got = writing_call(calls, NODE, created=10)
    assert got == [{'key': f'item:opencode:{SID}@msg_write/call_1', 'call': 'call_1', 'writtenAt': 30, 'verb': 'node.append_note'}]


def test_capture_matches_created_identity_never_parent_or_quoted_text():
    node = {'uuid': '00000003-1111-4111-8111-111111111111', 'handle': '[ap:LEAF01]', 'name': 'Report'}
    made = tool('point.capture', name='workflowy_anchor')
    made['state']['input']['params'] = {'parent_handle': '[ap:G47T06]', 'name': 'Report', 'content': 'mentions [ap:G47T06]'}
    made['state']['content'] = [{'type': 'text', 'text': json.dumps({'nodes': [{'ap_id': '[ap:LEAF01]', 'uuid': node['uuid']}]})}]
    assert writing_call([message(made)], node)
    assert writing_call([message(made)], NODE) == []


def test_writing_call_lists_every_proved_write_newest_first_and_excludes_structured_failures():
    first, second = tool('edit'), tool('prepend_note')
    first['id'], second['id'] = 'c1', 'c2'
    failed = tool(content=[{'type': 'text', 'text': '{"success":false,"error":"frozen_target"}'}])
    got = writing_call([message(tool(), at=50, mid='latest'),
                        message(first, second, at=30, mid='earlier'),
                        message(failed, at=60), message(tool(), at=1)], NODE, created=10)
    assert [(c['writtenAt'], c['call'], c['verb']) for c in got] == [
        (50, 'call_1', 'node.append_note'), (30, 'c2', 'node.prepend_note'), (30, 'c1', 'node.edit')]


def test_an_opencode_turn_uses_the_one_reader_rows_and_locate_item_for_the_exact_call():
    m = message({'type': 'text', 'text': 'before'}, tool(), {'type': 'text', 'text': 'after'})
    source = Message(m, json.dumps(m))
    rows = build_rows(SID, [source])
    room = FakeRoom(sessions={SID: row(SID)}, sockets={'[ap:SOCKET]': [SID]})
    sources = RoomWriterSources(room=room)
    with patch('view_writer.opencode_records.read_conversation',
               return_value={'messages': [m], 'last_message_id': 'msg_write', 'next_cursor': None}):
        write = sources.writing(seat(), NODE)
        assert [c['call'] for c in write] == ['call_1']
        turn, position = sources.turn(seat(), write[0])
    assert position == 'writing-call' and turn['seq'] == 1 and turn['call'] == 'call_1'
    assert turn['session']['kind'] == 'viewer' and turn['session']['descriptor'] == {
        'backend': 'opencode', 'id': SID, 'identity': 'opencode:' + SID}
    assert turn['readOnly'] and turn['key'] == write[0]['key']
    with patch('view_writer.opencode_records.read_conversation',
               return_value={'messages': [m], 'last_message_id': 'msg_write', 'next_cursor': None}):
        turn, position = sources.turn(seat(), None)
    assert position == 'newest-row' and 'key' not in turn


def test_a_live_read_error_is_named_and_never_answered_from_history():
    room = FakeRoom(sessions={SID: row(SID)}, sockets={'[ap:SOCKET]': [SID]})
    sources = RoomWriterSources(room=room)
    with patch('view_writer.opencode_records.read_conversation', side_effect=RuntimeError('copy_unavailable')):
        with pytest.raises(RuntimeError, match='copy_unavailable'):
            sources.writing(seat(), NODE)


def test_claude_turns_use_the_host_facade_refs_and_one_events_page():
    facade = Mock()
    facade._inventory_call.return_value = [{'execution_id': CC, 'native_uuid': CC[3:], 'generation': 2}]
    facade._ref.side_effect = ['opaque-session', 'opaque-scope']
    facade.events.return_value = {'events': [{'seq': 7, 'uuid': 'r7'}, {'seq': 9, 'uuid': 'r9'}]}
    turn, position = RoomWriterSources(claude=facade).turn(seat(CC, backend='claude'), None)
    assert turn['seq'] == 9 and turn['uuid'] == 'r9' and position == 'newest-row' and turn['readOnly']
    d = turn['session']['descriptor']
    assert (d['identity'], d['sessionRef'], d['scopeRef']) == ('host:' + CC, 'opaque-session', 'opaque-scope')
    assert facade._ref.call_args_list[0].args == ('session', (CC, 2))
    facade.events.assert_called_once_with(sessionRef='opaque-session', scopeRef='opaque-scope')


def test_a_writer_route_accepts_only_its_candidate_and_call_selection_and_keeps_the_dan_door_guard():
    from test_glimpse_routes import RouteTests
    from test_app_door import access_token, verifier
    routes = RouteTests()
    routes.setUp()
    routes.httpd.access_verifier = verifier()
    # Class A POST routes require a Dan door (Cloudflare Access here), never bare loopback.
    dan_door = lambda: {'Cf-Access-Jwt-Assertion': access_token()}  # noqa: E731
    routes.httpd.glimpse_client_factory = lambda: Client(chain('Root', '[ap:G47T06] Report', '[ap:3OXL1Q] leaf'))
    routes.httpd.view_writer_sources = lambda: Sources({'[ap:G47T06]': [seat(), seat(CC)]},
                                                       {SID: [{'key': 'k', 'call': 'c', 'writtenAt': 30}]})
    try:
        request = lambda data, **kwargs: routes.request('/api/glimpse/writer', data=data,
                                                         headers={**dan_door(), **kwargs.get('headers', {})})
        code, _, result = request({'handle': '[ap:3OXL1Q]'})
        assert code == 200 and result['ambiguous'] and result['turn'] is None
        code, _, result = request({'handle': '[ap:3OXL1Q]', 'candidate': SID, 'call': 'k'})
        assert code == 200 and result['chosen']['id'] == SID and result['turn']['readOnly']
        for data in [{'handle': '[ap:3OXL1Q]', 'call': 'k'}, {'handle': '[ap:3OXL1Q]', 'candidate': None},
                     {'handle': '[ap:3OXL1Q]', 'candidate': ''}, {'handle': '[ap:3OXL1Q]', 'extra': True}]:
            assert request(data)[0] == 400
        bare = routes.request('/api/glimpse/writer', data={'handle': '[ap:3OXL1Q]'},
                              headers={'Origin': 'https://not-the-app.example'})
        assert bare[0] == 403 and bare[2]['status'] == 'dan_door_required'
    finally:
        routes.tearDown()
